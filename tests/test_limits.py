"""Plan limit tests with a fake plan-usage-history.json."""

import json
import time
import unittest
from pathlib import Path

from claude_session_hub.fsutil import TempDir
from claude_session_hub.limits import WEEK, read_limits, week_start, week_tokens, weekly_reset_phase, _phase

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

    def test_old_reading_is_marked(self):
        lim = self.write([sample(7, 10, 35)])
        self.assertEqual(lim["week"], 35)
        self.assertTrue(lim["stale"])
        self.assertFalse(self.write([sample(1, 10, 35)])["stale"])

    def test_missing_or_broken_file(self):
        self.assertIsNone(read_limits(Path(self.tmp.name) / "nope.json", now=NOW))
        self.path.write_text("{", encoding="utf-8")
        self.assertIsNone(read_limits(self.path, now=NOW))



class WeekTokensTests(unittest.TestCase):
    """A made-up plan: the week starts on Wednesday at 03:00 and 100 % is 1,000,000 tokens."""

    def setUp(self):
        # A Wednesday 03:00 local time, a few weeks back.
        lt = time.localtime(NOW)
        base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 3, 0, 0, 0, 0, -1))
        self.reset = base - ((lt.tm_wday - 2) % 7) * 86400 - 3 * WEEK
        self.full = 1_000_000
        # 1,000 tokens every 10 minutes, all day long.
        self.events = [(self.reset - WEEK + i * 600, 1000) for i in range(int(5 * WEEK / 600))]
        self.readings = []
        for w in range(-1, 3):
            start = self.reset + w * WEEK
            # Readings every ~29 hours (not in step with the week), percent from the tokens so far.
            for k in range(1, 6):
                t = start + k * 29 * 3600 + 1234
                used = sum(n for ts, n in self.events if start < ts <= t)
                self.readings.append((t, min(100, round(used * 100 / self.full))))
        self.readings.sort()

    def test_reset_time_found_from_the_drops(self):
        phase = weekly_reset_phase(self.readings)
        # The gaps around the drops are wide; the found time sits inside all of them.
        for w in range(0, 3):
            start = self.reset + w * WEEK
            before = max(t for t, _ in self.readings if t < start)
            after = min(t for t, _ in self.readings if t > start)
            self.assertTrue((phase - _phase(before)) % WEEK <= after - before)

    def test_used_and_estimate(self):
        now = self.reset + 2 * WEEK + 3 * 86400
        got = week_tokens(self.readings, self.events, now)
        start = week_start(now, weekly_reset_phase(self.readings))
        expected = sum(n for ts, n in self.events if start < ts <= now)
        self.assertEqual(got["used"], expected)
        self.assertGreaterEqual(got["readings"], 3)
        self.assertAlmostEqual(got["full"], self.full, delta=self.full * 0.25)

    def test_reading_from_last_week_is_not_shown(self):
        tmp = TempDir()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "h.json"
        samples = [{"t": int(t * 1000), "org": "me", "u": {"fh": 0, "sd": pct}} for t, pct in self.readings]
        path.write_text(json.dumps({"version": 2, "samples": samples}), encoding="utf-8")
        last = self.readings[-1][0]
        after_reset = week_start(last, weekly_reset_phase(self.readings)) + WEEK + 3600
        lim = read_limits(path, now=after_reset)
        self.assertTrue(lim["week_reset"])
        self.assertIsNone(lim["week"])
        self.assertFalse(read_limits(path, now=last + 60)["week_reset"])

    def test_no_drop_no_answer(self):
        self.assertIsNone(week_tokens([(NOW - 3600, 10), (NOW, 20)], self.events, NOW))

    def test_read_limits_adds_week_tokens_only_with_events(self):
        tmp = TempDir()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "h.json"
        samples = [{"t": int(t * 1000), "org": "me", "u": {"fh": 0, "sd": pct}} for t, pct in self.readings]
        path.write_text(json.dumps({"version": 2, "samples": samples}), encoding="utf-8")
        now = self.readings[-1][0] + 60
        self.assertIsNone(read_limits(path, now=now)["week_tokens"])
        self.assertIsNotNone(read_limits(path, now=now, events=self.events)["week_tokens"])


if __name__ == "__main__":
    unittest.main()
