"""Sessions started with `claude` in a terminal (no desktop app records)."""

import json
import os
import time
import unittest
from pathlib import Path

from claude_session_hub.fsutil import TempDir
from claude_session_hub import sessions as S


def iso(seconds_ago=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


def rec(kind, text=None, stop=None, content=None, ago=0, **extra):
    r = {"type": kind, "timestamp": iso(ago), "cwd": "/work/api", "gitBranch": "main", "entrypoint": "cli"}
    if kind == "user":
        r["message"] = {"role": "user", "content": text}
    else:
        r["message"] = {"role": "assistant", "model": "claude-sonnet-5-5", "stop_reason": stop,
                        "content": content or [{"type": "text", "text": text}]}
    r.update(extra)
    return r


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.projects = Path(self.tmp.name) / "projects"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, records, folder="-work-api"):
        path = self.projects / folder / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        return path

    def load(self, **kw):
        return {s.id: s for s in S.load_terminal_sessions(self.projects, **kw)}

    def test_finished_turn_with_question_waits_for_you(self):
        self.write("t1", [rec("user", "Add a /health endpoint", ago=60),
                          rec("assistant", "I added /health with a test. Should I also add it to the README?",
                              stop="end_turn", ago=50)])
        s = self.load()["cli:t1"]
        self.assertEqual(s.source, "terminal")
        self.assertEqual(s.title, "Add a /health endpoint")
        self.assertEqual(s.state, "waiting")
        self.assertEqual(s.needs, "Should I also add it to the README?")
        self.assertEqual((s.folder, s.branch, s.model), ("/work/api", "main", "claude-sonnet-5-5"))

    def test_finished_turn_without_question_is_idle(self):
        self.write("t2", [rec("user", "Fix the typo", ago=60), rec("assistant", "Fixed it.", stop="end_turn", ago=50)])
        self.assertEqual(self.load()["cli:t2"].state, "idle")

    def test_running_turn(self):
        tool = [{"type": "tool_use", "id": "x", "name": "Bash", "input": {"command": "pytest"}}]
        self.write("t3", [rec("user", "Run the tests"), rec("assistant", stop="tool_use", content=tool)])
        self.assertEqual(self.load()["cli:t3"].state, "working")

    def test_custom_title_wins(self):
        self.write("t4", [{"type": "custom-title", "customTitle": "API work"}, rec("user", "hello", ago=5),
                          rec("assistant", "Hi.", stop="end_turn")])
        self.assertEqual(self.load()["cli:t4"].title, "API work")

    def with_desktop_dir(self, exists):
        path = Path(self.tmp.name) / "Claude" / "claude-code-sessions"
        if exists:
            path.mkdir(parents=True, exist_ok=True)
        old = os.environ.get("CLAUDE_SESSION_HUB_DESKTOP_DIR")
        os.environ["CLAUDE_SESSION_HUB_DESKTOP_DIR"] = str(path)
        self.addCleanup(lambda: os.environ.pop("CLAUDE_SESSION_HUB_DESKTOP_DIR") if old is None
                        else os.environ.__setitem__("CLAUDE_SESSION_HUB_DESKTOP_DIR", old))

    def test_desktop_transcripts_and_known_ones_are_skipped(self):
        # With the desktop app present, its transcripts without an app record were deleted there.
        self.with_desktop_dir(exists=True)
        self.write("d1", [rec("user", "x", entrypoint="claude-desktop"),
                          rec("assistant", "y", stop="end_turn", entrypoint="claude-desktop")])
        self.write("k1", [rec("user", "x"), rec("assistant", "y", stop="end_turn")])
        got = self.load(exclude={"k1"})
        self.assertNotIn("cli:d1", got)
        self.assertNotIn("cli:k1", got)

    def test_desktop_transcripts_shown_when_app_records_are_not_found(self):
        # Another OS or app layout: better to show them than to hide every desktop session.
        self.with_desktop_dir(exists=False)
        self.write("d2", [rec("user", "x", entrypoint="claude-desktop"),
                          rec("assistant", "y", stop="end_turn", entrypoint="claude-desktop")])
        self.assertEqual(self.load()["cli:d2"].source, "desktop")

    def test_old_transcripts_are_skipped(self):
        path = self.write("old", [rec("user", "x"), rec("assistant", "y", stop="end_turn")])
        old = time.time() - 40 * 86400
        os.utime(path, (old, old))
        self.assertNotIn("cli:old", self.load())

    def test_no_desktop_app_at_all(self):
        # Without the desktop app the hub still lists terminal sessions.
        self.write("t5", [rec("user", "hello"), rec("assistant", "Hi.", stop="end_turn")])
        old_env = dict(os.environ)
        try:
            os.environ["CLAUDE_SESSION_HUB_DESKTOP_DIR"] = str(Path(self.tmp.name) / "no-app")
            os.environ["CLAUDE_SESSION_HUB_PROJECTS_DIR"] = str(self.projects)
            ids = [s.id for s in S.load_all_sessions()]
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        self.assertEqual(ids, ["cli:t5"])


    def live_entry(self, session_id, pid):
        folder = Path(self.tmp.name) / "sessions"
        folder.mkdir(exist_ok=True)
        (folder / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": session_id, "status": "idle"}),
                                            encoding="utf-8")

    def asking(self, name):
        self.write(name, [rec("user", "Check the folder", ago=60),
                          rec("assistant", "Checked. Should I create ciao.txt?", stop="end_turn", ago=50)])

    def test_open_terminal_session_still_waits(self):
        self.asking("open1")
        self.live_entry("open1", os.getpid())  # this test's own process: surely running
        self.assertEqual(self.load()["cli:open1"].state, "waiting")

    def test_closed_terminal_session_is_done(self):
        # Its file is still there, but the process is gone: nobody can answer it any more.
        self.asking("closed1")
        self.live_entry("closed1", 2 ** 22 + 12345)  # above any real process number
        s = self.load()["cli:closed1"]
        self.assertEqual((s.state, s.needs), ("idle", ""))
        self.assertEqual(s.left_question, "Should I create ciao.txt?")

    def test_closed_without_a_file_is_done_too(self):
        self.asking("closed2")
        self.live_entry("someone-else", os.getpid())
        self.assertEqual(self.load()["cli:closed2"].state, "idle")

    def test_without_the_folder_nothing_changes(self):
        # Older Claude Code: no running-session files, so the transcript alone decides.
        self.asking("old1")
        self.assertEqual(self.load()["cli:old1"].state, "waiting")


if __name__ == "__main__":
    unittest.main()
