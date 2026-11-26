"""The --demo world is built and read by the real code."""

import os
import unittest
from pathlib import Path

from claude_session_hub.fsutil import TempDir
from claude_session_hub import sessions as S
from claude_session_hub.demo import build
from claude_session_hub.usage import UsageIndex, refresh_commits


class DemoTests(unittest.TestCase):
    def test_demo_world(self):
        saved = dict(os.environ)
        with TempDir() as tmp:
            try:
                os.environ.update(build(Path(tmp)))
                sessions = {s.title: s for s in S.load_all_sessions()}
                index = UsageIndex()
                index.refresh()
                commits = refresh_commits(index)
            finally:
                os.environ.clear()
                os.environ.update(saved)
        self.assertEqual(sessions["Shop · Mobile app"].state, "waiting")
        self.assertEqual(sessions["Shop · Checkout API"].state, "working")
        self.assertEqual(sessions["Shop · Payments"].state, "background")
        self.assertEqual(sessions["Shop · Docs site"].state, "idle")  # app says review_ready: shown as Done
        self.assertEqual(sessions["Shop · Search"].state, "idle")
        self.assertEqual(sessions["Fix flaky login test"].source, "terminal")
        self.assertEqual(sessions["Fix flaky login test"].state, "waiting")
        self.assertEqual(sum(commits["today"].values()), 8)


if __name__ == "__main__":
    unittest.main()
