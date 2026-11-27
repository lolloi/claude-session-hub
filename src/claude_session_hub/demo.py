"""`claude-session-hub --demo`: the page with made-up sessions, for trying it out and for screenshots.

It writes a small fake world in a temporary folder (desktop app records,
transcripts, handoff notes, a git repository with worktrees, plan usage) and
points the hub at it, so the real reading code runs on it. Nothing of yours
is read.
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import time
import uuid
from pathlib import Path

ORG, ACCOUNT = "demo-org", "demo-account"


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def _git(args, cwd, when=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "Demo", "GIT_AUTHOR_EMAIL": "demo@example.com",
           "GIT_COMMITTER_NAME": "Demo", "GIT_COMMITTER_EMAIL": "demo@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{int(when)} +0000"
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)


# name, model, state, what it said / asks, commits today (subject list), note, terminal?
SESSIONS = [
    {"title": "Shop · Mobile app", "model": "claude-opus-5-5", "state": "ask",
     "said": "I rebuilt the onboarding in three screens and the tests pass. Ship the new onboarding like this?",
     "commits": ["Onboarding: three screens instead of one long form", "Onboarding: skip button on every step"],
     "note": "# Handoff: Mobile app\n\n**Now:** onboarding v2 built on its branch, preview sent.\n"
             "Next: ship after approval, then the settings page."},
    {"title": "Shop · Checkout API", "model": "claude-opus-5-5", "state": "working",
     "prompt": "add idempotency keys to POST /orders",
     "commits": ["Orders: reject a repeated idempotency key with 409", "Orders: store idempotency keys for 24 h",
                 "Checkout: clearer error when the card is declined"],
     "note": "# Handoff: Checkout API\n\n**Now:** idempotency keys for /orders, half done.\n"
             "Watch out: the payments mock needs the new header too."},
    {"title": "Shop · Payments", "model": "claude-sonnet-5-5", "state": "background",
     "said": "The refund flow is done. The full test suite is running; if it is green I merge to main.",
     "job": "Run the full test suite",
     "commits": ["Refunds: partial refunds from the order page"],
     "note": "# Handoff: Payments\n\n**Now:** partial refunds done, suite running before merge.\n"
             "Next: webhook retries."},
    {"title": "Shop · Docs site", "model": "claude-sonnet-5-5", "state": "review",
     "said": "The API reference now comes from the OpenAPI file. It is on its branch, merged after the next release.",
     "summary": "API reference generated from OpenAPI; preview ready",
     "commits": [], "note": "# Handoff: Docs\n\n**Now:** generated reference on its branch, waiting for review."},
    {"title": "Shop · Search", "model": "claude-opus-5-5", "state": "idle",
     "said": "Search now ranks in-stock products first. Nothing else is pending.",
     "commits": ["Search: in-stock products first", "Search: typo tolerance for brand names"],
     "note": "# Handoff: Search\n\n**Now:** nothing in progress. Ranking change merged."},
    {"title": "Fix flaky login test", "model": "claude-sonnet-5-5", "state": "terminal-ask", "terminal": True,
     "said": "The test failed because of a timezone. Should I fix it in the test or in the date helper?",
     "commits": [], "note": None},
    {"title": "Old prototype", "model": "claude-sonnet-5-5", "state": "idle", "days_ago": 21,
     "said": "The prototype is archived in its branch.", "commits": [], "note": None},
]


def build(root: Path) -> dict:
    """Create the fake world under ``root``; returns the env vars that point the hub at it."""
    now = time.time()
    rnd = random.Random(7)
    app = root / "Claude"
    desktop = app / "claude-code-sessions" / ORG / ACCOUNT
    notes = app / "side-session-notes" / "local_demo-group"
    projects = root / "claude" / "projects"
    repo = root / "shopfront"
    for p in (desktop, notes, projects, repo):
        p.mkdir(parents=True, exist_ok=True)

    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    _git(["init", "-q", "-b", "main"], repo)
    (repo / "README.md").write_text("# Shopfront\n", encoding="utf-8")
    _git(["add", "README.md"], repo)
    _git(["commit", "-q", "-m", "Start Shopfront"], repo, now - 30 * 86400)

    token_events = []
    for i, spec in enumerate(SESSIONS):
        slug = spec["title"].split("·")[-1].strip().lower().replace(" ", "-")
        wt = repo / ".claude" / "worktrees" / slug
        _git(["worktree", "add", "-q", "-b", f"work/{slug}", str(wt)], repo)
        days_ago = spec.get("days_ago", 0)
        end = now - days_ago * 86400 - (60 if spec["state"] == "working" else 300 + i * 400)
        cli = str(uuid.UUID(int=rnd.getrandbits(128)))
        sid = "local_" + str(uuid.UUID(int=rnd.getrandbits(128)))
        # Claude Code names a project folder after its path, every other character turned into "-".
        folder_key = re.sub(r"[^A-Za-z0-9]", "-", str(wt))
        tpath = projects / folder_key / f"{cli}.jsonl"
        tpath.parent.mkdir(parents=True, exist_ok=True)
        entry = "cli" if spec.get("terminal") else "claude-desktop"
        recs = []

        def add(kind, ts, message=None, **extra):
            r = {"type": kind, "timestamp": _iso(ts), "cwd": str(wt), "gitBranch": f"work/{slug}",
                 "entrypoint": entry, "sessionId": cli, "isSidechain": False}
            if message is not None:
                r["message"] = message
            r.update(extra)
            recs.append(r)

        # Token history: a few answers per active day over two weeks.
        n = 0
        for d in range(13, -1, -1):
            if days_ago and d < days_ago:
                continue
            if rnd.random() < 0.3 and d != 0:
                continue
            for _ in range(rnd.randint(2, 5)):
                n += 1
                ts = now - d * 86400 - rnd.randint(3600, 8 * 3600)
                if d == 0 and ts < midnight:  # just after midnight: keep today's answers on today
                    ts = midnight + (now - midnight) * rnd.uniform(0.05, 0.6)
                if ts > end:
                    ts = end - rnd.randint(60, 3000)
                usage = {"input_tokens": rnd.randint(50, 900),
                         "output_tokens": rnd.randint(2_000, 40_000),
                         "cache_read_input_tokens": rnd.randint(2_000_000, 14_000_000),
                         "cache_creation_input_tokens": rnd.randint(50_000, 600_000)}
                token_events.append((ts, sum(usage.values())))
                add("assistant", ts, {"id": f"msg_{cli[:8]}_{n}", "role": "assistant", "model": spec["model"],
                                      "stop_reason": "end_turn", "content": [{"type": "text", "text": "Working on it."}],
                                      "usage": usage})
        recs.sort(key=lambda r: r["timestamp"])
        add("custom-title", end - 2000, customTitle=spec["title"])

        # The handoff note, written with the Write tool so the hub finds it.
        if spec.get("note"):
            note_path = notes / f"handoff_{slug}.md"
            note_path.write_text(spec["note"] + "\n", encoding="utf-8")
            os.utime(note_path, (end - 120, end - 120))
            add("assistant", end - 130, {"id": f"msg_{cli[:8]}_note", "role": "assistant", "model": spec["model"],
                                         "stop_reason": "tool_use",
                                         "content": [{"type": "tool_use", "id": f"tu_note_{i}", "name": "Write",
                                                      "input": {"file_path": str(note_path), "content": "…"}}]})

        # Commits made in the worktree, landed on main the same day.
        for k, subject in enumerate(spec["commits"]):
            when = end - 3600 + k * 600
            if when < midnight:  # just after midnight: keep "today's" commits on today
                when = midnight + (now - midnight) * (0.1 + 0.05 * k + 0.01 * i)
            (wt / f"change_{slug}_{k}.txt").write_text(subject + "\n", encoding="utf-8")
            _git(["add", "."], wt)
            _git(["commit", "-q", "-m", subject], wt, when)
        if spec["commits"]:
            _git(["rebase", "-q", "main"], wt)
            _git(["merge", "-q", "--ff-only", f"work/{slug}"], repo)

        human = {"kind": "human"}
        state = spec["state"]
        if state == "working":
            add("user", end - 30, {"role": "user", "content": spec["prompt"]}, origin=human)
            add("last-prompt", end - 30, lastPrompt=spec["prompt"])
            add("assistant", end, {"id": f"msg_{cli[:8]}_run", "role": "assistant", "model": spec["model"],
                                   "stop_reason": "tool_use",
                                   "content": [{"type": "tool_use", "id": "tu_run", "name": "Edit",
                                                "input": {"file_path": str(wt / "orders.py")}}]})
        else:
            add("user", end - 200, {"role": "user", "content": "go on"}, origin=human)
            if state == "background":
                add("assistant", end - 100, {"id": f"msg_{cli[:8]}_bg", "role": "assistant", "model": spec["model"],
                                             "stop_reason": "tool_use",
                                             "content": [{"type": "tool_use", "id": "tu_bg", "name": "Bash",
                                                          "input": {"command": "pytest", "description": spec["job"],
                                                                    "run_in_background": True}}]})
                add("user", end - 99, {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "tu_bg",
                     "content": "Command running in background with ID: bdemo1."}]})
            if state == "ask":
                add("assistant", end - 20, {"id": f"msg_{cli[:8]}_ask", "role": "assistant", "model": spec["model"],
                                            "stop_reason": "tool_use",
                                            "content": [{"type": "tool_use", "id": "tu_ask", "name": "mcp__ccd_turn__wrap_up",
                                                         "input": {"recap": "Onboarding preview ready.",
                                                                   "ask": "Ship the new onboarding like this?"}}]})
                add("user", end - 19, {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "tu_ask", "content": "Shown."}]})
            add("assistant", end, {"id": f"msg_{cli[:8]}_end", "role": "assistant", "model": spec["model"],
                                   "stop_reason": "end_turn", "content": [{"type": "text", "text": spec["said"]}]})
        with tpath.open("w", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")
        os.utime(tpath, (end, end))

        if not spec.get("terminal"):
            last_uuid = f"a-{i}"
            summary = {"status_category": {"review": "review_ready"}.get(state, "completed"),
                       "status_detail": spec.get("summary", spec.get("said", "")[:80]), "needs_action": ""}
            data = {"sessionId": sid, "cliSessionId": cli, "title": spec["title"], "model": spec["model"],
                    "cwd": str(wt), "branch": f"work/{slug}", "isArchived": False,
                    "lastActivityAt": int(end * 1000), "postTurnSummary": summary,
                    "postTurnSummaryFor": last_uuid, "lastAssistantUuid": last_uuid}
            (desktop / f"{sid}.json").write_text(json.dumps(data), encoding="utf-8")

    # Plan usage readings over two weeks, the last one 20 minutes ago. The weekly
    # percent follows the demo's own tokens, so the page's estimate adds up.
    week_len = 7 * 86400
    reset = now - 4 * 86400 - 5 * 3600  # this week started four days ago

    def week_used(t):
        start = reset - week_len * ((reset - t) // week_len + 1) if t < reset else reset
        return sum(n for ts, n in token_events if start < ts <= t)

    full = max(1, week_used(now)) / 0.46  # about 46 % used now
    samples = []
    for h in list(range(14 * 24, 0, -9)) + [1200 / 3600]:
        t = now - h * 3600
        pct = min(100, round(week_used(t) * 100 / full))
        fh = 42 if h < 1 else rnd.randint(0, 70)
        samples.append({"t": int(t * 1000), "org": ACCOUNT, "u": {"fh": fh, "sd": pct}})
    (app / "plan-usage-history.json").write_text(json.dumps({"version": 2, "samples": samples}), encoding="utf-8")

    return {
        "CLAUDE_SESSION_HUB_DESKTOP_DIR": str(app / "claude-code-sessions"),
        "CLAUDE_SESSION_HUB_PROJECTS_DIR": str(projects),
        "CLAUDE_SESSION_HUB_CACHE": str(root / "cache" / "usage.json"),
    }


def prepare():
    """Build the demo world in a temporary folder and point this process at it."""
    import atexit

    from .fsutil import TempDir

    tmp = TempDir(prefix="claude-session-hub-demo-")
    atexit.register(tmp.cleanup)
    os.environ.update(build(Path(tmp.name)))
    return tmp
