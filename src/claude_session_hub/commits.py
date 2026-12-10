"""Which session made each commit that reached the main branch.

Git does not record which Claude session wrote a commit, and commits are often
rebased before they reach ``main`` (new hash, same subject). So:

1. every commit a session made is read from the reflog of the git worktree it
   works in (``.git/worktrees/<name>/logs/HEAD``, or ``.git/logs/HEAD`` for the
   main checkout). A worktree used by one session belongs to it; when several
   sessions share a checkout, the commit goes to the session that ran
   ``git commit`` there shortly before (from the transcripts);
2. the commits on ``main`` are matched to those by subject line.

Only ``git`` read commands are run; nothing is written. They run only when a git file
changed (a commit, a merge…) or every ``FULL_EVERY_S`` at most: on Windows starting a
program is slow, and the hub refreshes every 30 s.
"""

from __future__ import annotations

import os
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

DAYS = 14
MATCH_WINDOW_S = 20 * 60   # a commit up to 20 min after `git commit` was started (hooks, tests...)
REFLOG_KINDS = ("commit:", "commit (amend):", "commit (initial):")
FULL_EVERY_S = 10 * 60     # recount with git at least this often, even when no git file changed
REPO_TTL_S = 10 * 60       # how long "which repository is this folder in" is remembered


# On Windows the hub runs in the background with pythonw (no console), so every git call
# would flash a new console window: ask Windows not to create one.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def git(args: List[str], cwd: str, timeout: float = 10.0) -> Optional[str]:
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                             env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


_repo_cache: Dict[str, Tuple[float, Optional[Tuple[str, str]]]] = {}


def repo_of(folder: str) -> Optional[Tuple[str, str]]:
    """(main checkout path, common git dir) of the repository containing ``folder``.

    Remembered for ``REPO_TTL_S``: it is one git call per session folder otherwise.
    """
    if not folder or not os.path.isdir(folder):
        return None
    now = time.time()
    hit = _repo_cache.get(folder)
    if hit and now - hit[0] < REPO_TTL_S:
        return hit[1]
    found = _repo_of(folder)
    _repo_cache[folder] = (now, found)
    return found


def git_state(common: str) -> tuple:
    """Size and time of the files git changes on a commit, merge or new worktree: no git call."""
    paths = [os.path.join(common, "logs", "HEAD"), os.path.join(common, "packed-refs")]
    # every worktree's own reflog: .git/worktrees/<name>/logs/HEAD
    try:
        names = os.listdir(os.path.join(common, "worktrees"))
    except OSError:
        names = []
    paths.extend(os.path.join(common, "worktrees", n, "logs", "HEAD") for n in names)
    # branch reflogs (main moves on a merge or pull): .git/logs/refs/heads/**
    for dirpath, _dirs, files in os.walk(os.path.join(common, "logs", "refs", "heads")):
        paths.extend(os.path.join(dirpath, f) for f in files)
    out = []
    for path in sorted(paths):
        try:
            st = os.stat(path)
        except OSError:
            continue
        out.append((path, st.st_size, st.st_mtime_ns))
    return tuple(out)


def _repo_of(folder: str) -> Optional[Tuple[str, str]]:
    out = git(["rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"], folder)
    if not out:
        return None
    lines = out.strip().splitlines()
    if len(lines) < 2:
        return None
    common = lines[0]
    root = str(Path(common).parent) if Path(common).name == ".git" else lines[1]
    return root, common


def main_branch(root: str) -> Optional[str]:
    out = git(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], root)
    if out and out.strip():
        return out.strip().split("/", 1)[-1]
    for name in ("main", "master"):
        if git(["rev-parse", "--verify", "--quiet", f"refs/heads/{name}"], root) is not None:
            return name
    return None


def worktrees(root: str, common: str) -> Dict[str, str]:
    """worktree path -> its reflog file."""
    out = git(["worktree", "list", "--porcelain"], root) or ""
    result = {}
    for block in out.split("\n\n"):
        path = next((ln[9:] for ln in block.splitlines() if ln.startswith("worktree ")), None)
        if not path:
            continue
        if os.path.realpath(path) == os.path.realpath(root):
            result[path] = os.path.join(common, "logs", "HEAD")
        else:
            gitfile = os.path.join(path, ".git")
            try:
                gitdir = Path(gitfile).read_text(encoding="utf-8").split("gitdir:", 1)[1].strip()
            except (OSError, IndexError):
                gitdir = os.path.join(common, "worktrees", os.path.basename(path))
            result[path] = os.path.join(gitdir, "logs", "HEAD")
    return result


def read_reflog(path: str, since: float) -> List[Tuple[float, str]]:
    """(unix time, subject) of the commits made in one worktree."""
    out = []
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except OSError:
        return out
    with fh:
        for line in fh:
            head, _, msg = line.rstrip("\n").partition("\t")
            kind = next((k for k in REFLOG_KINDS if msg.startswith(k)), None)
            if not kind:
                continue
            parts = head.split()
            try:
                ts = float(parts[-2])
            except (IndexError, ValueError):
                continue
            if ts >= since:
                out.append((ts, msg[len(kind):].strip()))
    return out


@lru_cache(maxsize=4096)
def _real(path: str) -> str:
    return os.path.realpath(path)


def inside(folder: str, path: str) -> bool:
    a, b = _real(folder), _real(path)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


class CommitIndex:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.result: dict = {"repos": [], "per_session": {}, "today": {}, "unmatched_today": 0}
        self._last_state = None
        self._last_full = 0.0

    def refresh(self, sessions: Iterable, commit_calls: Dict[str, List[Tuple[float, str]]]) -> dict:
        """``sessions``: objects with ``id`` and ``folder``.
        ``commit_calls``: session id -> [(unix time, cwd)] of ``git commit`` commands it ran."""
        now = self.clock()
        since = now - DAYS * 86400
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        sessions = [s for s in sessions if s.folder]
        repos: Dict[str, str] = {}
        for s in sessions:
            r = repo_of(s.folder)
            if r:
                repos[r[0]] = r[1]
        state = (today, tuple(sorted((s.id, s.folder) for s in sessions)),
                 tuple(sorted((k, len(v)) for k, v in commit_calls.items())),
                 tuple(git_state(c) for _, c in sorted(repos.items())))
        if state == self._last_state and now - self._last_full < FULL_EVERY_S:
            return self.result  # nothing changed in git: no need to start git again
        self._last_state, self._last_full = state, now

        per_session: Dict[str, dict] = {}
        today_counts: Dict[str, int] = {}
        unmatched_today = 0
        repo_names = []
        for root, common in repos.items():
            branch = main_branch(root)
            if not branch:
                continue
            repo_names.append({"path": root, "branch": branch})
            claims: Dict[str, List[Tuple[float, str]]] = {}
            wts = worktrees(root, common)
            home: Dict[str, List] = {}
            for s in sessions:
                best = max((w for w in wts if inside(s.folder, w)), key=len, default=None)
                if best:
                    home.setdefault(best, []).append(s)
            for wt, reflog in wts.items():
                for ts, subject in read_reflog(reflog, since):
                    owner = self._owner(ts, wt, home.get(wt, []), commit_calls)
                    if owner:
                        claims.setdefault(subject, []).append((ts, owner))
            log = git(["log", branch, "--no-merges", f"--since={int(since)}", "--format=%H%x1f%h%x1f%ct%x1f%s"], root)
            for line in (log or "").splitlines():
                try:
                    full, short, ct, subject = line.split("\x1f", 3)
                except ValueError:
                    continue
                ts = float(ct)
                owner = self._match(subject, ts, claims)
                day = time.strftime("%Y-%m-%d", time.localtime(ts))
                if not owner:
                    if day == today:
                        unmatched_today += 1
                    continue
                agg = per_session.setdefault(owner, {"today": 0, "week": 0, "recent": []})
                if day == today:
                    agg["today"] += 1
                    today_counts[owner] = today_counts.get(owner, 0) + 1
                if ts >= now - 7 * 86400:
                    agg["week"] += 1
                if len(agg["recent"]) < 3:
                    agg["recent"].append({"hash": short, "subject": subject, "time": ts, "repo": os.path.basename(root),
                                          "branch": branch})
        self.result = {"repos": repo_names, "per_session": per_session, "today": today_counts,
                       "unmatched_today": unmatched_today}
        return self.result

    @staticmethod
    def _owner(ts: float, wt: str, here: list, commit_calls: Dict[str, list]) -> Optional[str]:
        if len(here) == 1:
            return here[0].id
        best = None
        for s in here:
            for call_ts, cwd in commit_calls.get(s.id, []):
                if cwd and not inside(cwd, wt):
                    continue
                if call_ts - 5 <= ts <= call_ts + MATCH_WINDOW_S:
                    gap = ts - call_ts
                    if best is None or gap < best[0]:
                        best = (gap, s.id)
        return best[1] if best else None

    @staticmethod
    def _match(subject: str, ts: float, claims: Dict[str, list]) -> Optional[str]:
        options = claims.get(subject)
        if not options:
            return None
        before = [o for o in options if o[0] <= ts + 60]
        pick = max(before) if before else min(options)
        return pick[1]
