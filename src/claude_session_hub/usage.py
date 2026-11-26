"""Token use per session and per day, read from Claude Code transcripts.

Every answer Claude writes in a transcript carries a ``usage`` block with the
tokens of that API call. The same answer is written once per content block and
is often copied into a new transcript when a session is resumed or forked, so
answers are counted once by their message id.

Reading every transcript takes a few seconds, so the scan runs in a background
thread and only re-reads files that changed.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Optional

from . import sessions as S
from .notes import refs_from_tool_use

KINDS = ("input", "output", "cache_read", "cache_write")
GIT_COMMIT = re.compile(r"\bgit\b[^\n|;&]*?\scommit\b")
USAGE_KEYS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_input_tokens",
    "cache_write": "cache_creation_input_tokens",
}


def owner_of(path: Path, root: Path) -> str:
    """CLI session id a transcript belongs to (sub-agents belong to their parent)."""
    rel = path.relative_to(root).parts
    # <project>/<cli>.jsonl  or  <project>/<cli>/subagents/<agent>.jsonl
    if len(rel) >= 3:
        return rel[1]
    return Path(rel[-1]).stem


def scan_file(path: Path) -> dict:
    """Answers in one transcript: {"msgs": [(id, unix_ts, model, (in,out,cr,cw))], "title", "cost", "cwd"}."""
    msgs, seen, note_refs, commit_calls = [], set(), [], []
    title, cost, cwd = "", None, ""
    try:
        fh = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return {"msgs": msgs, "title": title, "cost": cost, "cwd": cwd, "note_refs": note_refs,
                "commit_calls": commit_calls}
    with fh:
        for line in fh:
            if '"tool_use"' in line and "git" in line and " commit" in line and '"Bash"' in line:
                try:
                    d = json.loads(line)
                except ValueError:
                    d = {}
                if d.get("type") == "assistant" and not d.get("isSidechain"):
                    for c in (d.get("message") or {}).get("content") or []:
                        if (isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Bash"
                                and GIT_COMMIT.search(str((c.get("input") or {}).get("command", "")))):
                            commit_calls.append((S._iso_to_unix(d.get("timestamp", "")), d.get("cwd", "")))
            if '"tool_use"' in line and '.md' in line:
                try:
                    d = json.loads(line)
                except ValueError:
                    d = {}
                if d.get("type") == "assistant" and not d.get("isSidechain"):
                    for c in (d.get("message") or {}).get("content") or []:
                        if isinstance(c, dict) and c.get("type") == "tool_use":
                            note_refs.extend(refs_from_tool_use(c.get("name", ""), c.get("input") or {}))
            if '"usage"' in line:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("type") != "assistant":
                    continue
                m = d.get("message") or {}
                mid = m.get("id")
                u = m.get("usage") or {}
                if not mid or mid in seen or not u:
                    continue
                seen.add(mid)
                ts = S._iso_to_unix(d.get("timestamp", ""))
                msgs.append((mid, ts, m.get("model", ""), tuple(int(u.get(USAGE_KEYS[k]) or 0) for k in KINDS)))
                if not cwd:
                    cwd = d.get("cwd", "")
            elif '"custom-title"' in line or '"cost-state"' in line:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("type") == "custom-title":
                    title = d.get("customTitle") or title
                elif d.get("type") == "cost-state":
                    cost = d.get("totalCostUSD", cost)
    return {"msgs": msgs, "title": title, "cost": cost, "cwd": cwd, "note_refs": note_refs,
            "commit_calls": commit_calls}


def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


class UsageIndex:
    """Keeps per-file scans in memory and adds them up per session and per day."""

    def __init__(self, root: Optional[Path] = None, clock: Callable[[], float] = time.time):
        self.root = root or S.projects_dir()
        self.clock = clock
        self.files: Dict[str, tuple] = {}   # path -> ((mtime_ns, size), scan)
        self.lock = threading.Lock()
        self.ready = False
        self.last_scan = 0.0
        self.commits: dict = {}

    def refresh(self) -> None:
        if not self.root.is_dir():
            self.ready = True
            return
        found = {}
        for path in self.root.glob("**/*.jsonl"):
            try:
                st = path.stat()
            except OSError:
                continue
            key = str(path)
            stamp = (st.st_mtime_ns, st.st_size)
            old = self.files.get(key)
            found[key] = old if old and old[0] == stamp else (stamp, scan_file(path))
        with self.lock:
            self.files = found
            self.ready = True
            self.last_scan = self.clock()

    def totals(self, owner_to_session: Dict[str, str], days: int = 14) -> dict:
        """Add everything up.

        ``owner_to_session`` maps CLI session ids to hub session ids (desktop
        sessions); other transcripts are grouped as their own session.
        """
        with self.lock:
            files = dict(self.files)
        today = day_of(self.clock())
        first_day = day_of(self.clock() - (days - 1) * 86400)
        per_session: Dict[str, dict] = {}
        per_day: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        names: Dict[str, str] = {}
        note_refs: Dict[str, list] = defaultdict(list)
        commit_calls: Dict[str, list] = defaultdict(list)
        seen = set()
        # Oldest files first, so a copied answer is counted where it was written.
        for key, (_, scan) in sorted(files.items(), key=lambda kv: kv[1][0][0]):
            path = Path(key)
            owner = owner_of(path, self.root)
            sid = owner_to_session.get(owner, f"cli:{owner}")
            if sid not in names and scan["title"]:
                names[sid] = scan["title"]
            if sid.startswith("cli:") and sid not in names and scan["cwd"]:
                names[sid] = Path(scan["cwd"]).name
            agg = per_session.setdefault(sid, {"today": 0, "today_output": 0, "week": 0, "all": 0,
                                               "api_value": 0.0, "last": 0.0})
            if path.parent.name != "subagents":
                note_refs[sid].extend(scan.get("note_refs", []))
                commit_calls[sid].extend(scan.get("commit_calls", []))
            if scan["cost"] and path.parent.name != "subagents":
                agg["api_value"] += float(scan["cost"])
            for mid, ts, _model, toks in scan["msgs"]:
                if mid in seen:
                    continue
                seen.add(mid)
                total = sum(toks)
                day = day_of(ts) if ts else ""
                agg["all"] += total
                agg["last"] = max(agg["last"], ts)
                if day == today:
                    agg["today"] += total
                    agg["today_output"] += toks[1]
                if ts and ts >= self.clock() - 7 * 86400:
                    agg["week"] += total
                if day >= first_day:
                    per_day[day][sid] += total
        day_list = []
        for i in range(days - 1, -1, -1):
            d = day_of(self.clock() - i * 86400)
            day_list.append({"day": d, "by_session": dict(per_day.get(d, {}))})
        return {"ready": self.ready, "per_session": per_session, "days": day_list, "names": names,
                "scanned_at": self.last_scan, "note_refs": dict(note_refs), "commit_calls": dict(commit_calls)}


class Scanner(threading.Thread):
    """Refreshes a UsageIndex every ``every`` seconds."""

    def __init__(self, index: UsageIndex, every: float = 30.0):
        super().__init__(daemon=True)
        self.index = index
        self.every = every

    def run(self):
        while True:
            try:
                self.index.refresh()
                refresh_commits(self.index)
            except Exception:  # never let a bad file stop the page
                pass
            time.sleep(self.every)


def refresh_commits(index: "UsageIndex") -> dict:
    """Recount which session landed which commit on main (runs after a token scan)."""
    from .commits import CommitIndex

    everything = S.load_desktop_sessions(include_archived=True)
    owners = {cli: s.id for s in everything for cli in s.cli_session_ids if cli}
    calls = index.totals(owners)["commit_calls"]
    index.commits = CommitIndex(index.clock).refresh(everything, calls)
    return index.commits
