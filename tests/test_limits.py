"""Plan limit tests with a fake plan-usage-history.json."""

import json
import unittest
from pathlib import Path

from claude_session_hub.fsutil import TempDir
from claude_session_hub.limits import read_limits

NOW = 1_800_000_000.0


def sample(hours_ago, fh=None, sd=None, org="me", **extra):
    u = {}
    if fh is not None:
        u["fh"] = fh
    if sd is not None:
        u["sd"] = sd
    u.update(extra)
    return {"t": int((NOW - hours_ago * 3600) * 1000), "org": org, "u": u}


class LimitsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.path = Path(self.tmp.name) / "plan-usage-history.json"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, samples):
        self.path.write_text(json.dumps({"version": 2, "samples": samples}), encoding="utf-8")
        return read_limits(self.path, now=NOW)

    def test_latest_reading(self):
        lim = self.write([sample(30, 10, 20), sample(1, 40, 55), sample(0.5)])  # last one is empty: skipped
        self.assertEqual((lim["five_hours"], lim["week"]), (40, 55))
        self.assertFalse(lim["five_hours_reset"])
        self.assertEqual(len(lim["history"]), 2)

    def test_old_five_hour_value_is_not_shown(self):
        lim = self.write([sample(6, 100, 35)])
        self.assertIsNone(lim["five_hours"])
        self.assertTrue(lim["five_hours_reset"])
        self.assertEqual(lim["week"], 35)

    def test_other_account_ignored(self):
        lim = self.write([sample(3, 90, 90, org="other"), sample(1, 5, 6, org="me")])
        self.assertEqual(lim["week"], 6)
        self.assertEqual(len(lim["history"]), 1)

    def test_extra_usage(self):
        self.assertEqual(self.write([sample(1, 0, 100, xu=100)])["extra"], 100)

    def test_missing_or_broken_file(self):
        self.assertIsNone(read_limits(Path(self.tmp.name) / "nope.json", now=NOW))
        self.path.write_text("{", encoding="utf-8")
        self.assertIsNone(read_limits(self.path, now=NOW))


if __name__ == "__main__":
    unittest.main()
