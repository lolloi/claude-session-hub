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
TAIL_BYTES = 1024 * 1024

QUESTION_TOOLS = {"AskUserQuestion", "ExitPlanMode"}


# --------------------------------------------------------------------------- paths

def desktop_sessions_dir() -> Optional[Path]:
    """Folder where the Claude desktop app keeps its Code sessions."""
    env = os.environ.get("CLAUDE_SESSION_HUB_DESKTOP_DIR")
    if env:
        return Path(env).expanduser()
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


# --------------------------------------------------------------------------- model

@dataclass
class Session:
    id: str
    title: str
    model: str = ""
    folder: str = ""
    branch: str = ""
    archived: bool = False
    last_activity: float = 0.0          # unix seconds
    state: str = "idle"                 # working | background | waiting | review | idle
    doing: str = ""                     # one line: what it is doing / did last
    needs: str = ""                     # what it needs from you, if anything
    waiting_since: float = 0.0          # unix seconds, when state is waiting/review
    transcript: str = ""
    background: list = field(default_factory=list)  # [{"what": str, "since": unix}]
    cli_session_ids: list = field(default_factory=list)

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


def read_tail(path: Path, nbytes: int = TAIL_BYTES) -> list:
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
            out.append(json.loads(line))
        except ValueError:
            continue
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
              "background": background_jobs(records), "ask": open_ask(records)}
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
_STARTED_ID = re.compile(r"(?:running in (?:the )?background|background task)[^\n]*?\bID:?\s*([A-Za-z0-9_-]+)", re.I)


def background_jobs(records: list) -> list:
    """Jobs Claude started in the background that have not reported back yet.

    A job counts as started when a tool call asked for ``run_in_background`` (or its
    result says it runs in the background); it counts as finished when a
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
                m = _STARTED_ID.search(text or "")
                tid = c.get("tool_use_id")
                if m and tid in calls:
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


_CACHE: dict = {}


def cached_turn_state(path: Path) -> dict:
    """turn_state of a transcript, re-read only when the file changed."""
    try:
        st = path.stat()
    except OSError:
        return {"running": False, "question": "", "last_prompt": "", "last_ts": "", "background": [], "ask": ""}
    key = str(path)
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    result = turn_state(read_tail(path))
    _CACHE[key] = (stamp, result)
    return result


# --------------------------------------------------------------------------- desktop sessions

def _iso_to_unix(ts: str) -> float:
    if not ts:
        return 0.0
    from datetime import datetime

    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _session_from_desktop(data: dict, projects: Path, now: float) -> Session:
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

    path = find_transcript(cli_id, projects)
    tail = {"running": False, "question": "", "last_prompt": "", "last_ts": "", "background": [], "ask": ""}
    mtime = 0.0
    if path:
        s.transcript = str(path)
        mtime = path.stat().st_mtime
        tail = cached_turn_state(path)
        s.last_activity = max(s.last_activity, mtime)
    s.background = [j for j in tail["background"] if now - j["since"] < BACKGROUND_WINDOW_S]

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
    elif summary_is_current and (category == "blocked" or needs):
        s.state, s.needs = "waiting", needs or s.doing
        s.waiting_since = s.last_activity
    elif summary_is_current and category == "review_ready":
        s.state, s.needs = "review", s.doing
        s.waiting_since = s.last_activity
    else:
        s.state = "idle"
    return s


def load_desktop_sessions(root: Optional[Path] = None, projects: Optional[Path] = None,
                          include_archived: bool = False, now: Optional[float] = None) -> list:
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
        s = _session_from_desktop(data, projects, now)
        old = sessions.get(s.id)
        if old is None or s.last_activity > old.last_activity:
            sessions[s.id] = s
    return sort_sessions(sessions.values())


STATE_ORDER = {"waiting": 0, "review": 1, "working": 2, "background": 3, "idle": 4}


def sort_sessions(items: Iterable[Session]) -> list:
    return sorted(items, key=lambda s: (STATE_ORDER.get(s.state, 9), -s.last_activity))


def snapshot(include_archived: bool = False, usage_index=None) -> dict:
    """Everything the page needs, as plain JSON."""
    everything = load_desktop_sessions(include_archived=True)
    sessions = [x for x in everything if include_archived or not x.archived]
    out = {
        "generated_at": time.time(),
        "sources": {
            "desktop": str(desktop_sessions_dir() or ""),
            "projects": str(projects_dir()),
        },
        "sessions": [x.to_dict() for x in sessions],
        "waiting": [x.id for x in sessions if x.state == "waiting"],
        "usage": None,
    }
    if usage_index is not None:
        owners = {cli: x.id for x in everything for cli in x.cli_session_ids if cli}
        totals = usage_index.totals(owners)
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
