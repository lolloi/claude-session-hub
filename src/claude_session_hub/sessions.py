"""Read Claude Code sessions from local files (read-only) and work out their state.

Two sources, both written by Claude itself on this computer:

* the Claude desktop app keeps one small JSON file per Code session
  (title, model, folder, last activity, and a short summary of the last turn,
  including whether the session needs something from you);
* Claude Code writes every conversation as a JSONL transcript under
  ``~/.claude/projects``; its last lines tell whether a turn is still running
  or is stuck on a question for you.

Nothing here writes to those folders.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections import deque
import platform
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

# A turn whose transcript has not moved for this long is not "working" any more
# (the app was closed, the turn crashed, ...).
WORKING_WINDOW_S = 10 * 60
# A background job (tests, a build, a sub-agent...) started this long ago with no
# "finished" notice is most likely a server left running: no longer shown as work.
BACKGROUND_WINDOW_S = 3 * 60 * 60
# How much of a transcript is read the first time it is seen. After that only
# the new bytes are read. Images and long tool outputs make transcripts grow
# by megabytes in minutes, so the start of a running job can be far back.
FIRST_READ_BYTES = 16 * 1024 * 1024
KEEP_RECORDS = 20000
TEXT_KEEP = 400

QUESTION_TOOLS = {"AskUserQuestion", "ExitPlanMode"}


# --------------------------------------------------------------------------- paths

def desktop_sessions_dir() -> Optional[Path]:
    """Folder where the Claude desktop app keeps its Code sessions."""
    env = os.environ.get("CLAUDE_SESSION_HUB_DESKTOP_DIR")
    if env:
        path = Path(env).expanduser()
        return path if path.is_dir() else None
    home = Path.home()
    system = platform.system()
    if system == "Darwin":
        base = home / "Library" / "Application Support" / "Claude"
    elif system == "Windows":
        base = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming")) / "Claude"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")) / "Claude"
    path = base / "claude-code-sessions"
    return path if path.is_dir() else None


def projects_dir() -> Path:
    """Folder where Claude Code writes its transcripts."""
    env = os.environ.get("CLAUDE_SESSION_HUB_PROJECTS_DIR")
    if env:
        return Path(env).expanduser()
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(config).expanduser() if config else Path.home() / ".claude"
    return base / "projects"


def live_dir() -> Path:
    """Folder where Claude Code keeps one small file per running session (<pid>.json)."""
    return projects_dir().parent / "sessions"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) would stop the process on Windows: ask without touching it.
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def live_cli_sessions(folder: Optional[Path] = None) -> Optional[dict]:
    """Claude Code sessions whose process is running now: {session id: status}.

    None when the folder is missing (an older Claude Code): then nothing can be
    said about which sessions are closed. A file can outlive its process (a
    closed terminal window), so the process itself is checked.
    """
    folder = folder or live_dir()
    if not folder.is_dir():
        return None
    out = {}
    for f in folder.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            pid = int(data.get("pid") or f.stem)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        sid = data.get("sessionId")
        if sid and _pid_alive(pid):
            out[sid] = data.get("status") or ""
    return out


# --------------------------------------------------------------------------- model

@dataclass
class Session:
    id: str
    title: str
    model: str = ""
    folder: str = ""
    branch: str = ""
    archived: bool = False
    source: str = "desktop"             # desktop (Claude app) | terminal (claude in a terminal)
    last_activity: float = 0.0          # unix seconds
    state: str = "idle"                 # working | background | waiting | idle (shown as "Done")
    doing: str = ""                     # one line: what it is doing / did last
    needs: str = ""                     # what it needs from you, if anything
    waiting_since: float = 0.0          # unix seconds, when state is waiting
    transcript: str = ""
    background: list = field(default_factory=list)  # [{"what": str, "since": unix}]
    said_first: str = ""                # first sentence of its last message to you
    said_last: str = ""                 # last sentence of that message (often the question)
    points_to: str = ""                 # another session this one sends you to ("go to Evolution")
    cli_session_ids: list = field(default_factory=list)
    left_question: str = ""             # a terminal session closed while it was asking this
    next_step: str = ""                 # the app says the next move is yours, but nothing was asked

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- transcript tail

def find_transcript(cli_id: str, root: Optional[Path] = None) -> Optional[Path]:
    if not cli_id:
        return None
    root = root or projects_dir()
    if not root.is_dir():
        return None
    for path in root.glob(f"*/{cli_id}.jsonl"):
        return path
    return None


def read_tail(path: Path, nbytes: int = FIRST_READ_BYTES) -> list:
    """Last JSON records of a transcript (only the end of the file is read)."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > nbytes:
                fh.seek(size - nbytes)
                fh.readline()  # drop the partial first line
            data = fh.read()
    except OSError:
        return []
    out = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        try:
            out.append(slim(json.loads(line)))
        except ValueError:
            continue
    return out


_TOOL_INPUT_KEEP = ("description", "run_in_background", "task_id", "shell_id", "ask", "questions", "name")


def _short(value, n=TEXT_KEEP):
    return value[:n] if isinstance(value, str) else value


def slim(r: dict) -> dict:
    """Keep only what the state logic needs: transcripts carry images and long outputs."""
    t = r.get("type")
    out = {k: r[k] for k in ("type", "timestamp", "isSidechain", "isMeta", "origin", "lastPrompt", "cwd",
                             "gitBranch", "entrypoint", "customTitle", "summary") if k in r}
    if t in ("queue-operation", "attachment", "system"):
        raw = json.dumps(r, ensure_ascii=False)
        if "task-notification" in raw:
            out["notice"] = raw[:4000]
        return out
    msg = r.get("message")
    if not isinstance(msg, dict):
        return out
    content = msg.get("content")
    if isinstance(content, str):
        new_content = _short(content, 4000)
    else:
        new_content = []
        for c in content or []:
            if not isinstance(c, dict):
                continue
            kind = c.get("type")
            if kind == "tool_use":
                inp = c.get("input") or {}
                small = {k: inp[k] for k in _TOOL_INPUT_KEEP if k in inp}
                if "command" in inp:
                    small["command"] = _short(str(inp["command"]))
                new_content.append({"type": "tool_use", "id": c.get("id"), "name": c.get("name"), "input": small})
            elif kind == "tool_result":
                body = c.get("content")
                text = body if isinstance(body, str) else _text_of(body)
                new_content.append({"type": "tool_result", "tool_use_id": c.get("tool_use_id"),
                                    "content": _short(text or "")})
            elif kind == "text":
                new_content.append({"type": "text", "text": _short(c.get("text", ""), 4000)})
    out["message"] = {"role": msg.get("role"), "stop_reason": msg.get("stop_reason"), "content": new_content,
                      "model": msg.get("model", "")}
    return out


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        return " ".join(p for p in parts if p)
    return ""


def turn_state(records: list) -> dict:
    """Look at the end of a transcript.

    Returns ``{"running": bool, "question": str, "last_prompt": str, "last_ts": str}``.
    ``running`` means the last turn has not finished; ``question`` is set when it
    stopped on a question tool that has no answer yet.
    """
    convo = [r for r in records if r.get("type") in ("user", "assistant") and not r.get("isSidechain")]
    result = {"running": False, "question": "", "last_prompt": "", "last_ts": "",
              "background": background_jobs(records), "ask": open_ask(records),
              "said": last_message(records)}
    for r in reversed(records):
        if r.get("type") == "last-prompt" and r.get("lastPrompt"):
            result["last_prompt"] = r["lastPrompt"]
            break
    if not convo:
        return result
    last = convo[-1]
    result["last_ts"] = last.get("timestamp", "")
    msg = last.get("message") or {}
    if last.get("type") == "assistant":
        stop = msg.get("stop_reason")
        if stop == "tool_use":
            pending = [c for c in msg.get("content", []) if isinstance(c, dict) and c.get("type") == "tool_use"]
            asks = [c for c in pending if c.get("name") in QUESTION_TOOLS]
            if asks:
                result["question"] = _question_text(asks[0])
            else:
                result["running"] = True
        elif stop is None:
            result["running"] = True  # still streaming
    else:  # user: a new prompt or a tool result; Claude has not answered yet
        text = _text_of(msg.get("content"))
        if "[Request interrupted by user" not in text:
            result["running"] = True
    return result


def is_human_prompt(r: dict) -> bool:
    """A message you typed (or a button you clicked), not a tool result or an automatic notice."""
    if r.get("type") != "user" or r.get("isSidechain") or r.get("isMeta"):
        return False
    origin = r.get("origin")
    if isinstance(origin, dict) and origin.get("kind"):
        return origin.get("kind") == "human"
    content = (r.get("message") or {}).get("content")
    if isinstance(content, list) and any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
        return False
    text = _text_of(content).lstrip()
    return bool(text) and not text.startswith("<")


_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=[\"«“(*_A-ZÀ-ÖØ-Þ0-9])")
_LINKS_ONLY = re.compile(r"^(sources?|fonti|links?)\s*:", re.I)


def plain(text: str) -> str:
    """Markdown to one plain line: no bold, code marks, links or list bullets."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\*\*|__|`", "", text)
    text = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"^#+\s*", "", text, flags=re.M)
    return " ".join(text.split())


def _cut(text: str, n: int = 220) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def first_and_last_sentence(message: str) -> tuple:
    paras = [p.strip() for p in re.split(r"\n\s*\n", message or "") if p.strip()]
    # Drop trailing lists of sources or links: they are not what the session wants from you.
    while paras and (_LINKS_ONLY.match(plain(paras[-1])) or all(
            ln.strip().startswith(("-", "*", "http")) and "](" in ln for ln in paras[-1].splitlines())):
        paras.pop()
    if not paras:
        return "", ""
    first_par, last_par = plain(paras[0]), plain(paras[-1])
    first = _SENTENCE_END.split(first_par)[0] if first_par else ""
    last_parts = _SENTENCE_END.split(last_par) if last_par else []
    last = last_parts[-1] if last_parts else ""
    if last == first or (len(paras) == 1 and len(last_parts) == 1):
        last = ""
    return _cut(first), _cut(last)


def last_message(records: list) -> str:
    """The text Claude wrote at the end of its last finished turn."""
    latest, final = "", ""
    for r in records:
        if r.get("type") != "assistant" or r.get("isSidechain"):
            if is_human_prompt(r):
                latest = ""
            continue
        msg = r.get("message") or {}
        texts = [c.get("text", "") for c in msg.get("content") or []
                 if isinstance(c, dict) and c.get("type") == "text" and c.get("text", "").strip()]
        if texts:
            latest = texts[-1]
        elif any(isinstance(c, dict) and c.get("type") == "tool_use" for c in msg.get("content") or []):
            latest = latest  # tool calls between texts keep the latest text
        if msg.get("stop_reason") == "end_turn" and latest:
            final = latest
    return final


def open_ask(records: list) -> str:
    """The question Claude asked you at the end of a turn and you have not answered yet.

    In the Claude desktop app a session closes its turn with a "next step" box
    (the ``wrap_up`` tool); when that box has an ``ask``, the session is waiting
    for you even if it keeps running tests in the background.
    """
    ask = ""
    for r in records:
        if is_human_prompt(r):
            ask = ""
            continue
        if r.get("type") != "assistant" or r.get("isSidechain"):
            continue
        for c in (r.get("message") or {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "tool_use" and str(c.get("name", "")).endswith("wrap_up"):
                ask = str((c.get("input") or {}).get("ask") or "").strip()
    return ask


_NOTICE_IDS = re.compile(r"<(tool-use-id|task-id)>([^<]+)</\1>")
# A helper agent started with the Agent tool keeps working after the turn ends.
_AGENT_STARTED = re.compile(r"Async agent launched[\s\S]*?agentId:\s*([A-Za-z0-9_-]+)")
_STARTED_ID = re.compile(r"(?:running in (?:the )?background|background task)[^\n]*?\bID:?\s*([A-Za-z0-9_-]+)", re.I)


def background_jobs(records: list) -> list:
    """Jobs Claude started in the background that have not reported back yet.

    A job counts as started when a tool call asked for ``run_in_background`` (or its
    result says it runs in the background, or a helper agent was launched to work on
    its own); it counts as finished when a
    ``<task-notification>`` names it, or Claude stopped it with TaskStop.
    """
    calls = {}      # tool_use id -> (name, description, timestamp)
    started = {}    # tool_use id -> {"what", "since", "task_id"}
    done = set()    # tool_use ids and task ids
    for r in records:
        if r.get("isSidechain"):
            continue
        raw = None
        msg = r.get("message") or {}
        content = msg.get("content") if isinstance(msg.get("content"), list) else []
        if r.get("type") == "assistant":
            for c in content:
                if not isinstance(c, dict) or c.get("type") != "tool_use":
                    continue
                inp = c.get("input") or {}
                what = inp.get("description") or inp.get("command", "")[:80] or c.get("name", "")
                calls[c.get("id")] = (c.get("name"), what, r.get("timestamp", ""))
                if inp.get("run_in_background"):
                    started[c.get("id")] = {"what": what, "since": _iso_to_unix(r.get("timestamp", "")), "task_id": ""}
                if c.get("name") == "TaskStop":
                    done.add(str(inp.get("task_id") or inp.get("shell_id") or ""))
        elif r.get("type") == "user":
            for c in content:
                if not isinstance(c, dict) or c.get("type") != "tool_result":
                    continue
                text = _text_of(c.get("content")) if not isinstance(c.get("content"), str) else c["content"]
                # Only the tool's own first line counts: a command can print these words too
                # (reading a file or a log that contains them).
                head = (text or "").lstrip()
                m = _STARTED_ID.search(head.split("\n", 1)[0])
                tid = c.get("tool_use_id")
                agent = _AGENT_STARTED.match(head)
                if agent and tid in calls:
                    started[tid] = {"what": "Helper: " + calls[tid][1], "since": _iso_to_unix(calls[tid][2]),
                                    "task_id": agent.group(1)}
                elif m and tid in calls:
                    job = started.setdefault(tid, {"what": calls[tid][1], "since": _iso_to_unix(calls[tid][2]), "task_id": ""})
                    job["task_id"] = m.group(1)
        if r.get("type") in ("queue-operation", "attachment", "user", "system"):
            raw = json.dumps(r, ensure_ascii=False)
            if "task-notification" in raw:
                for _, ident in _NOTICE_IDS.findall(raw.replace("\\u003c", "<").replace("\\u003e", ">")):
                    done.add(ident.strip())
    return [
        {"what": j["what"], "since": j["since"]}
        for tid, j in started.items()
        if tid not in done and (not j["task_id"] or j["task_id"] not in done)
    ]


def _question_text(tool_use: dict) -> str:
    inp = tool_use.get("input") or {}
    if tool_use.get("name") == "ExitPlanMode":
        return "A plan is waiting for your approval"
    questions = inp.get("questions") or []
    if questions and isinstance(questions[0], dict):
        return questions[0].get("question", "") or "A question is waiting for you"
    return "A question is waiting for you"


class TranscriptTail:
    """The slimmed end of one transcript, kept up to date by reading only new bytes."""

    def __init__(self, path: Path):
        self.path = path
        self.offset = 0
        self.inode = None
        self.records: deque = deque(maxlen=KEEP_RECORDS)
        self.partial = b""
        self.state: Optional[dict] = None
        self.meta: dict = {}
        self.lock = threading.Lock()

    def update(self) -> dict:
        with self.lock:
            return self._update()

    def _note_meta(self, r: dict) -> None:
        """Facts about the session itself: where it runs, its name, its model."""
        m = self.meta
        for key, field_name in (("entrypoint", "entrypoint"), ("cwd", "cwd"), ("gitBranch", "branch")):
            if r.get(key):
                m[field_name] = r[key]
        if r.get("type") == "custom-title" and r.get("customTitle"):
            m["custom_title"] = r["customTitle"]
        elif r.get("type") == "summary" and r.get("summary"):
            m["summary"] = r["summary"]
        elif r.get("type") == "assistant" and (r.get("message") or {}).get("model"):
            m["model"] = r["message"]["model"]
        elif is_human_prompt(r) and "first_prompt" not in m:
            text = plain(_text_of((r.get("message") or {}).get("content")))
            if text:
                m["first_prompt"] = text

    def _update(self) -> dict:
        try:
            st = self.path.stat()
        except OSError:
            return empty_state()
        if self.inode != st.st_ino or st.st_size < self.offset:
            # New or rewritten file: start again from its last FIRST_READ_BYTES.
            self.inode, self.records, self.partial, self.state = st.st_ino, deque(maxlen=KEEP_RECORDS), b"", None
            self.meta = {}
            self.offset = max(0, st.st_size - FIRST_READ_BYTES)
            skip_first = self.offset > 0
        else:
            skip_first = False
        if st.st_size > self.offset:
            try:
                with self.path.open("rb") as fh:
                    fh.seek(self.offset)
                    data = fh.read()
            except OSError:
                return self.state or empty_state()
            self.offset += len(data)
            data = self.partial + data
            lines = data.split(b"\n")
            self.partial = lines.pop()  # unfinished last line, completed on the next read
            if skip_first and lines:
                lines = lines[1:]
            for raw in lines:
                try:
                    rec = slim(json.loads(raw))
                except ValueError:
                    continue
                self.records.append(rec)
                self._note_meta(rec)
            self.state = None
        if self.state is None:
            self.state = turn_state(list(self.records))
        return self.state


def empty_state() -> dict:
    return {"running": False, "question": "", "last_prompt": "", "last_ts": "", "background": [], "ask": "",
            "said": ""}


_TAILS: dict = {}
_TAILS_LOCK = threading.Lock()


def tail_of(path: Path) -> TranscriptTail:
    key = str(path)
    with _TAILS_LOCK:
        tail = _TAILS.get(key)
        if tail is None:
            tail = _TAILS[key] = TranscriptTail(path)
    return tail


def cached_turn_state(path: Path) -> dict:
    """turn_state of a transcript, reading only what was appended since last time."""
    return tail_of(path).update()


# --------------------------------------------------------------------------- desktop sessions

def _iso_to_unix(ts: str) -> float:
    if not ts:
        return 0.0
    from datetime import datetime

    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _session_from_desktop(data: dict, projects: Path, now: float, read_transcripts: bool = True) -> Session:
    summary = data.get("postTurnSummary") or {}
    wrap = data.get("turnWrapUp") or {}
    cli_id = data.get("cliSessionId") or data.get("lastAssistantCliSessionId") or ""
    s = Session(
        id=data.get("sessionId", ""),
        title=data.get("title") or "Untitled session",
        model=data.get("model") or "",
        folder=data.get("cwd") or "",
        branch=data.get("branch") or "",
        archived=bool(data.get("isArchived")),
        last_activity=(data.get("lastActivityAt") or 0) / 1000.0,
        cli_session_ids=[cli_id] + list(data.get("priorCliSessionIds") or []),
    )
    s.doing = summary.get("status_detail") or wrap.get("description") or data.get("lastTurnReport") or ""

    category = summary.get("status_category") or ""
    needs = summary.get("needs_action") or ""
    summary_is_current = data.get("postTurnSummaryFor") == data.get("lastAssistantUuid")

    path = find_transcript(cli_id, projects) if read_transcripts else None
    tail = empty_state()
    mtime = 0.0
    if path:
        s.transcript = str(path)
        mtime = path.stat().st_mtime
        tail = cached_turn_state(path)
        # The file's modification time can change without any new message (other
        # tools touch transcripts): activity comes from the last message itself.
        s.last_activity = max(s.last_activity, _iso_to_unix(tail.get("last_ts", "")))
    s.background = [j for j in tail["background"] if now - j["since"] < BACKGROUND_WINDOW_S]
    s.said_first, s.said_last = first_and_last_sentence(tail.get("said", ""))

    if tail["question"]:
        s.state, s.needs = "waiting", tail["question"]
        s.waiting_since = _iso_to_unix(tail["last_ts"]) or mtime
    elif tail.get("ask"):
        # A question for you beats everything else: the session may still be
        # running tests, but it cannot go on with your request without you.
        s.state, s.needs = "waiting", tail["ask"]
        s.waiting_since = s.last_activity
    elif tail["running"] and now - mtime < WORKING_WINDOW_S:
        s.state = "working"
        if tail["last_prompt"]:
            s.doing = f"«{tail['last_prompt'][:140]}»"
    elif s.background:
        # The turn is over but a job it started (tests, a build...) is still going:
        # the session will pick up again when the job reports back.
        s.state = "background"
    elif data.get("interruptedAwaitingPerson"):
        s.state, s.needs = "waiting", "Stopped and waiting for you"
        s.waiting_since = s.last_activity
    elif summary_is_current and (category == "blocked" or needs) and s.said_last.rstrip().endswith("?"):
        # The app says it is blocked on you and its last words are a question.
        s.state, s.needs = "waiting", s.said_last
        s.waiting_since = s.last_activity
    elif summary_is_current and (category == "blocked" or needs):
        # The app also says "blocked" when the next move is yours but nothing was
        # asked ("send me the screenshot when they reply"): Done, with that note.
        s.state = "idle"
        s.next_step = needs or summary.get("status_detail") or ""
    else:
        # The app also has a "review_ready" label, but it puts it on almost every
        # finished turn (even when the session is only waiting for a queued test):
        # a finished turn is "Done", and a real request to you is a question.
        s.state = "idle"
    return s


# --------------------------------------------------------------------------- terminal sessions

# Terminal sessions have no app summary: a turn that ends on a question is the
# clearest sign that Claude is waiting for you.
TERMINAL_MAX_AGE_DAYS = 30
STALL_S = 90


_ENTRYPOINTS: dict = {}
_ENTRY_RE = re.compile(rb'"entrypoint":\s*"([^"]+)"')


def entrypoint_of(path: Path) -> str:
    """Which program wrote a transcript, from its first lines (cached)."""
    key = str(path)
    if key not in _ENTRYPOINTS:
        try:
            with path.open("rb") as fh:
                m = _ENTRY_RE.search(fh.read(256 * 1024))
        except OSError:
            m = None
        _ENTRYPOINTS[key] = m.group(1).decode() if m else ""
    return _ENTRYPOINTS[key]


def _session_from_transcript(path: Path, now: float, live: Optional[dict] = None) -> Optional[Session]:
    if entrypoint_of(path) == "claude-desktop" and desktop_sessions_dir():
        return None  # a desktop session whose app record is gone (deleted): keep it hidden
    tail = tail_of(path)
    state = tail.update()
    meta = dict(tail.meta)
    if meta.get("entrypoint") == "claude-desktop" and desktop_sessions_dir():
        return None  # same as above, decided from the records read
    if not state.get("last_ts"):
        return None  # nothing said yet
    cli_id = path.stem
    folder = meta.get("cwd", "")
    title = (meta.get("custom_title") or meta.get("summary") or
             (_cut(meta["first_prompt"], 70) if meta.get("first_prompt") else "") or Path(folder).name or cli_id[:8])
    source = "desktop" if meta.get("entrypoint") == "claude-desktop" else "terminal"
    s = Session(id=f"cli:{cli_id}", title=title, model=meta.get("model", ""), folder=folder,
                branch=meta.get("branch", ""), source=source, transcript=str(path),
                cli_session_ids=[cli_id])
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    s.last_activity = _iso_to_unix(state["last_ts"])
    s.background = [j for j in state["background"] if now - j["since"] < BACKGROUND_WINDOW_S]
    s.said_first, s.said_last = first_and_last_sentence(state.get("said", ""))
    if state["question"]:
        s.state, s.needs = "waiting", state["question"]
        s.waiting_since = s.last_activity
    elif state["running"] and now - mtime < WORKING_WINDOW_S:
        s.state = "working"
        if state["last_prompt"]:
            s.doing = f"«{state['last_prompt'][:140]}»"
        if now - mtime > STALL_S:
            s.needs = "No progress for a while: it may be waiting for your permission in the terminal"
    elif s.background:
        s.state = "background"
    elif s.said_last.rstrip().endswith("?") or (not s.said_last and s.said_first.rstrip().endswith("?")):
        s.state, s.needs = "waiting", s.said_last or s.said_first
        s.waiting_since = s.last_activity
    else:
        s.state = "idle"
    if live is not None and source == "terminal" and cli_id not in live and s.state != "idle":
        # Its `claude` has exited: nobody can answer it any more, and nothing runs.
        if s.state == "waiting":
            s.left_question = s.needs
        s.state, s.needs, s.waiting_since, s.background = "idle", "", 0.0, []
    return s


def load_terminal_sessions(projects: Optional[Path] = None, exclude: Iterable = (),
                           now: Optional[float] = None, max_age_days: int = TERMINAL_MAX_AGE_DAYS) -> list:
    """Sessions run with `claude` in a terminal (or any transcript the desktop app does not list)."""
    projects = projects or projects_dir()
    now = now if now is not None else time.time()
    if not projects.is_dir():
        return []
    skip = set(exclude)
    live = live_cli_sessions(projects.parent / "sessions")
    out = []
    for path in projects.glob("*/*.jsonl"):
        if path.stem in skip:
            continue
        try:
            if now - path.stat().st_mtime > max_age_days * 86400:
                continue
        except OSError:
            continue
        s = _session_from_transcript(path, now, live)
        if s:
            out.append(s)
    return out


def load_all_sessions(include_archived: bool = False, read_transcripts: bool = True,
                      now: Optional[float] = None) -> list:
    """Desktop app sessions first, then terminal sessions it does not know about."""
    desktop = load_desktop_sessions(include_archived=True, read_transcripts=read_transcripts, now=now)
    known = {cli for s in desktop for cli in s.cli_session_ids if cli}
    terminal = load_terminal_sessions(exclude=known, now=now)
    everything = desktop + terminal
    if not include_archived:
        everything = [s for s in everything if not s.archived]
    return sort_sessions(everything)


def load_desktop_sessions(root: Optional[Path] = None, projects: Optional[Path] = None,
                          include_archived: bool = False, now: Optional[float] = None,
                          read_transcripts: bool = True) -> list:
    root = root if root is not None else desktop_sessions_dir()
    projects = projects or projects_dir()
    now = now if now is not None else time.time()
    if not root or not root.is_dir():
        return []
    sessions = {}
    for path in root.glob("*/*/local_*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("isArchived") and not include_archived:
            continue
        s = _session_from_desktop(data, projects, now, read_transcripts)
        old = sessions.get(s.id)
        if old is None or s.last_activity > old.last_activity:
            sessions[s.id] = s
    return sort_sessions(sessions.values())


_POINTER_WORDS = re.compile(r"\b(finestra|window|sessione|session|scheda|tab|chat|in|nella|to)\b", re.I)


def short_names(sessions: list) -> dict:
    """Session id -> the words that tell it apart ("Shop Backend" -> "Backend")."""
    from collections import Counter

    common = Counter(w.lower() for s in sessions for w in set(s.title.split()))
    out = {}
    for s in sessions:
        words = [w for w in s.title.split() if common[w.lower()] < 3 and len(w) > 2]
        out[s.id] = " ".join(words) if words else s.title
    return out


def link_sessions(sessions: list) -> None:
    """When a session tells you to answer in another session's window, say which one."""
    names = short_names(sessions)
    for s in sessions:
        text = " ".join(x for x in (s.needs, s.said_last) if x)
        if not text or not _POINTER_WORDS.search(text):
            continue
        for other in sessions:
            if other.id == s.id:
                continue
            short = names[other.id]
            pattern = r"\b(" + re.escape(other.title) + "|" + re.escape(short) + r")\b"
            if re.search(pattern, text, re.I):
                s.points_to = other.title
                break


STATE_ORDER = {"waiting": 0, "working": 1, "background": 2, "idle": 3}


def sort_sessions(items: Iterable[Session]) -> list:
    return sorted(items, key=lambda s: (STATE_ORDER.get(s.state, 9), -s.last_activity))


LIGHT_FIELDS = ("id", "title", "state", "source", "archived", "last_activity", "waiting_since")


def light_snapshot(include_archived: bool = False) -> dict:
    """Only what a small client (the Stream Deck plugin) needs: no tokens, limits or notes.

    Much cheaper than snapshot(), so it can be asked for every few seconds.
    """
    everything = load_all_sessions(include_archived=True)
    sessions = [x for x in everything if include_archived or not x.archived]
    link_sessions(sessions)
    return {
        "generated_at": time.time(),
        "sessions": [{k: getattr(x, k) for k in LIGHT_FIELDS} for x in sessions],
        "waiting": [x.id for x in sessions if x.state == "waiting"],
    }


def snapshot(include_archived: bool = False, usage_index=None) -> dict:
    """Everything the page needs, as plain JSON."""
    everything = load_all_sessions(include_archived=True)
    sessions = [x for x in everything if include_archived or not x.archived]
    link_sessions(sessions)
    out = {
        "generated_at": time.time(),
        "sources": {
            "desktop": str(desktop_sessions_dir() or ""),
            "projects": str(projects_dir()),
        },
        "sessions": [x.to_dict() for x in sessions],
        "waiting": [x.id for x in sessions if x.state == "waiting"],
        "usage": None,
        "limits": None,
    }
    from .autostart import blocked_folders

    out["blocked_folders"] = blocked_folders(x.folder for x in sessions)
    if out["blocked_folders"]:
        import sys

        out["python"] = str(Path(sys.executable).resolve())
    from .limits import read_limits

    ready = usage_index is not None and usage_index.ready
    out["limits"] = read_limits(events=usage_index.token_events() if ready else None)
    if usage_index is not None:
        owners = {cli: x.id for x in everything for cli in x.cli_session_ids if cli}
        week = (out["limits"] or {}).get("week_tokens") or {}
        totals = usage_index.totals(owners, plan_week_since=week.get("since"))
        names = {x.id: x.title for x in everything}
        names.update({k: v for k, v in totals["names"].items() if k not in names})
        from .notes import NoteFinder, preview

        finder = NoteFinder()
        for d in out["sessions"]:
            d["tokens"] = totals["per_session"].get(d["id"], {})
            note = finder.pick(totals["note_refs"].get(d["id"], []))
            d["note"] = preview(note) if note else None
            d["commits"] = (usage_index.commits.get("per_session") or {}).get(d["id"], {})
        out["usage"] = {
            "ready": totals["ready"],
            "scanned_at": totals["scanned_at"],
            "days": totals["days"],
            "names": names,
        }
        out["commits"] = {
            "ready": bool(usage_index.commits),
            "today": usage_index.commits.get("today", {}),
            "unmatched_today": usage_index.commits.get("unmatched_today", 0),
            "repos": usage_index.commits.get("repos", []),
        }
    return out
