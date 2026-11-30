"""Token use per session and per day, read from Claude Code transcripts.

Every answer Claude writes in a transcript carries a ``usage`` block with the
tokens of that API call. The same answer is written once per content block and
is often copied into a new transcript when a session is resumed or forked, so
answers are counted once by their message id.

Reading every transcript takes a few seconds, so the scan runs in a background
thread, reads only what was appended to a file since the last scan, and keeps
its results in a small cache file so the page has numbers as soon as it opens.
"""

from __future__ import annotations

import json
import os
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


def empty_scan() -> dict:
    return {"msgs": [], "title": "", "cost": None, "cwd": "", "note_refs": [], "commit_calls": [], "offset": 0}


def scan_file(path: Path, prev: Optional[dict] = None) -> dict:
    """Answers and other facts in one transcript.

    ``prev`` is the result of an earlier scan of the same file: only the bytes
    written after it are read. Returns {"msgs": [(id, unix_ts, model, [in, out,
    cache_read, cache_write])], "title", "cost", "cwd", "note_refs",
    "commit_calls", "offset"}.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return prev or empty_scan()
    if prev is None or size < prev.get("offset", 0):
        prev = empty_scan()
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in prev.items()}
    if size == out["offset"]:
        return out
    try:
        with path.open("rb") as fh:
            fh.seek(out["offset"])
            data = fh.read()
    except OSError:
        return out
    end = data.rfind(b"\n")
    if end < 0:
        return out  # no complete line yet
    out["offset"] += end + 1
    seen = {m[0] for m in out["msgs"]}
    for raw in data[:end].split(b"\n"):
        line = raw.decode("utf-8", errors="replace")
        if '"tool_use"' in line and "git" in line and " commit" in line and '"Bash"' in line:
            try:
                d = json.loads(line)
            except ValueError:
                d = {}
            if d.get("type") == "assistant" and not d.get("isSidechain"):
                for c in (d.get("message") or {}).get("content") or []:
                    if (isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Bash"
                            and GIT_COMMIT.search(str((c.get("input") or {}).get("command", "")))):
                        out["commit_calls"].append([S._iso_to_unix(d.get("timestamp", "")), d.get("cwd", "")])
        if '"tool_use"' in line and '.md' in line:
            try:
                d = json.loads(line)
            except ValueError:
                d = {}
            if d.get("type") == "assistant" and not d.get("isSidechain"):
                for c in (d.get("message") or {}).get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        out["note_refs"].extend(refs_from_tool_use(c.get("name", ""), c.get("input") or {}))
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
            out["msgs"].append([mid, ts, m.get("model", ""), [int(u.get(USAGE_KEYS[k]) or 0) for k in KINDS]])
            if not out["cwd"]:
                out["cwd"] = d.get("cwd", "")
        elif '"custom-title"' in line or '"cost-state"' in line:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("type") == "custom-title":
                out["title"] = d.get("customTitle") or out["title"]
            elif d.get("type") == "cost-state":
                out["cost"] = d.get("totalCostUSD", out["cost"])
    return out


# Dollars per million tokens: input, output, cache read, cache write (5-minute cache),
# from Anthropic's public API prices. Only the ratios matter: they weigh tokens so that
# a cache re-read counts much less than an answer, and Opus more than Sonnet.
PRICES = (
    ("fable-5-2", (8.0, 40.0, 0.20, 10.0)),
    ("fable", (10.0, 50.0, 1.0, 12.5)),
    ("mythos", (10.0, 50.0, 1.0, 12.5)),
    ("opus-5-5", (4.0, 20.0, 0.20, 5.0)),
    ("opus", (5.0, 25.0, 0.50, 6.25)),
    ("sonnet-5-5", (2.0, 10.0, 0.10, 2.5)),
    ("sonnet-5", (2.0, 10.0, 0.20, 2.5)),
    ("sonnet", (3.0, 15.0, 0.30, 3.75)),
    ("haiku-5-5", (0.10, 0.50, 0.01, 0.125)),
    ("haiku", (1.0, 5.0, 0.10, 1.25)),
)
DEFAULT_PRICE = dict(PRICES)["opus-5-5"]


def weight(model: str, toks) -> float:
    """Tokens of one answer weighed by price (dollars at API prices)."""
    model = model or ""
    if model.startswith("<"):  # "<synthetic>": written by Claude Code, not a model
        return 0.0
    price = next((p for key, p in PRICES if key in model), DEFAULT_PRICE)
    return sum(n * p for n, p in zip(toks, price)) / 1e6


def cache_file() -> Path:
    env = os.environ.get("CLAUDE_SESSION_HUB_CACHE")
    if env:
        return Path(env).expanduser()
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "claude-session-hub" / "usage-v1.json"


def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


class UsageIndex:
    """Keeps per-file scans in memory and adds them up per session and per day."""

    def __init__(self, root: Optional[Path] = None, clock: Callable[[], float] = time.time,
                 cache: Optional[Path] = None):
        self.root = root or S.projects_dir()
        self.cache = cache
        self.clock = clock
        self.files: Dict[str, tuple] = {}   # path -> ((mtime_ns, size), scan)
        self.lock = threading.Lock()
        self.ready = False
        self.last_scan = 0.0
        self.commits: dict = {}

    def refresh(self) -> bool:
        """Rescan; returns True when something changed."""
        if not self.root.is_dir():
            self.ready = True
            return False
        found, changed = {}, False
        for path in self.root.glob("**/*.jsonl"):
            try:
                st = path.stat()
            except OSError:
                continue
            key = str(path)
            stamp = (st.st_mtime_ns, st.st_size)
            old = self.files.get(key)
            if old and tuple(old[0]) == stamp:
                found[key] = old
            else:
                found[key] = (stamp, scan_file(path, old[1] if old else None))
                changed = True
        changed = changed or len(found) != len(self.files)
        with self.lock:
            self.files = found
            self.ready = True
            self.last_scan = self.clock()
        if changed and self.cache:
            self.save()
        return changed

    def save(self) -> None:
        """Write the per-file results to the cache (outside Claude's folders)."""
        with self.lock:
            data = {"version": 1, "root": str(self.root),
                    "files": {k: {"stamp": list(stamp), "scan": scan} for k, (stamp, scan) in self.files.items()}}
        try:
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self.cache)
        except OSError:
            pass

    def load(self) -> bool:
        """Start from the cache, if there is one for the same folder."""
        if not self.cache:
            return False
        try:
            data = json.loads(self.cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if data.get("version") != 1 or data.get("root") != str(self.root):
            return False
        files = {}
        for k, v in (data.get("files") or {}).items():
            try:
                files[k] = (tuple(v["stamp"]), v["scan"])
            except (KeyError, TypeError):
                continue
        with self.lock:
            self.files = files
            self.ready = bool(files)
            self.last_scan = self.clock()
        return bool(files)

    def token_events(self) -> list:
        """(unix time, tokens) of every answer, each counted once."""
        with self.lock:
            files = dict(self.files)
        seen = {}
        for _, scan in files.values():
            for mid, ts, _model, toks in scan["msgs"]:
                if ts and mid not in seen:
                    seen[mid] = (ts, sum(toks))
        return list(seen.values())

    def totals(self, owner_to_session: Dict[str, str], days: int = 14,
               plan_week_since: Optional[float] = None) -> dict:
        """Add everything up.

        ``owner_to_session`` maps CLI session ids to hub session ids (desktop
        sessions); other transcripts are grouped as their own session.
        ``plan_week_since`` is when the plan's week began: each session gets
        ``plan_week_share``, its percent of the price-weighed work done since then.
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
                                               "api_value": 0.0, "last": 0.0, "plan_week_value": 0.0})
            if path.parent.name != "subagents":
                note_refs[sid].extend(scan.get("note_refs", []))
                commit_calls[sid].extend(scan.get("commit_calls", []))
            if scan["cost"] and path.parent.name != "subagents":
                agg["api_value"] += float(scan["cost"])
            for mid, ts, model, toks in scan["msgs"]:
                if mid in seen:
                    continue
                seen.add(mid)
                total = sum(toks)
                if plan_week_since is not None and ts and ts >= plan_week_since:
                    agg["plan_week_value"] += weight(model, toks)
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
        week_total = sum(a["plan_week_value"] for a in per_session.values())
        for agg in per_session.values():
            share = agg.pop("plan_week_value")
            if plan_week_since is not None and week_total > 0 and share > 0:
                agg["plan_week_share"] = round(share * 100 / week_total, 1)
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
        try:
            if self.index.load():
                refresh_commits(self.index)  # numbers from the cache right away
        except Exception:
            pass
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

    # Only names, folders and transcript ids are needed here: skip reading transcripts.
    everything = S.load_all_sessions(include_archived=True, read_transcripts=False)
    owners = {cli: s.id for s in everything for cli in s.cli_session_ids if cli}
    calls = index.totals(owners)["commit_calls"]
    index.commits = CommitIndex(index.clock).refresh(everything, calls)
    return index.commits
