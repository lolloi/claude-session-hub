"""Token counting tests with small fake transcripts."""

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from claude_session_hub.fsutil import TempDir
from claude_session_hub.usage import UsageIndex, owner_of, scan_file

NOW = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc).timestamp()


def iso(days_ago=0, hour=12):
    ts = NOW - days_ago * 86400
    d = datetime.fromtimestamp(ts, timezone.utc).replace(hour=hour)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def answer(mid, ts, out=10, cache_read=100):
    return {"type": "assistant", "timestamp": ts, "cwd": "/tmp/proj",
            "message": {"id": mid, "model": "claude-x", "role": "assistant",
                        "usage": {"input_tokens": 1, "output_tokens": out,
                                  "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": 0}}}


def write(path: Path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def index(self):
        idx = UsageIndex(self.root, clock=lambda: NOW)
        idx.refresh()
        return idx

    def test_same_answer_written_twice_counts_once(self):
        a = answer("m1", iso())
        write(self.root / "p" / "cli1.jsonl", [a, a])
        self.assertEqual(len(scan_file(self.root / "p" / "cli1.jsonl")["msgs"]), 1)

    def test_copied_into_other_transcript_counts_once(self):
        write(self.root / "p" / "cli1.jsonl", [answer("m1", iso())])
        write(self.root / "p" / "cli2.jsonl", [answer("m1", iso()), answer("m2", iso())])
        t = self.index().totals({"cli1": "S", "cli2": "S"})
        self.assertEqual(t["per_session"]["S"]["today"], 2 * 111)

    def test_subagents_belong_to_parent(self):
        write(self.root / "p" / "cli1.jsonl", [answer("m1", iso())])
        write(self.root / "p" / "cli1" / "subagents" / "agent-a.jsonl", [answer("m2", iso())])
        self.assertEqual(owner_of(self.root / "p" / "cli1" / "subagents" / "agent-a.jsonl", self.root), "cli1")
        t = self.index().totals({"cli1": "S"})
        self.assertEqual(t["per_session"]["S"]["today"], 222)

    def test_days_and_week(self):
        write(self.root / "p" / "cli1.jsonl", [answer("m1", iso(0)), answer("m2", iso(3)), answer("m3", iso(10))])
        t = self.index().totals({"cli1": "S"})
        s = t["per_session"]["S"]
        self.assertEqual(s["today"], 111)
        self.assertEqual(s["week"], 222)
        self.assertEqual(s["all"], 333)
        self.assertEqual(len(t["days"]), 14)
        self.assertEqual(t["days"][-1]["by_session"], {"S": 111})

    def test_unknown_transcript_gets_its_title(self):
        write(self.root / "p" / "zzz.jsonl", [{"type": "custom-title", "customTitle": "My CLI work"}, answer("m1", iso())])
        t = self.index().totals({})
        self.assertEqual(t["names"]["cli:zzz"], "My CLI work")

    def test_api_value_from_cost_state(self):
        write(self.root / "p" / "cli1.jsonl", [answer("m1", iso()), {"type": "cost-state", "totalCostUSD": 1.5}])
        t = self.index().totals({"cli1": "S"})
        self.assertAlmostEqual(t["per_session"]["S"]["api_value"], 1.5)

    def test_changed_file_is_rescanned(self):
        path = self.root / "p" / "cli1.jsonl"
        write(path, [answer("m1", iso())])
        idx = self.index()
        write(path, [answer("m1", iso()), answer("m2", iso())])
        idx.refresh()
        self.assertEqual(idx.totals({"cli1": "S"})["per_session"]["S"]["today"], 222)


class IncrementalAndCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.root = Path(self.tmp.name) / "projects"
        self.cache = Path(self.tmp.name) / "cache" / "usage.json"
        self.path = self.root / "p" / "cli1.jsonl"
        write(self.path, [answer("m1", iso())])

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_new_lines_are_read(self):
        first = scan_file(self.path)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(answer("m2", iso())) + "\n")
            fh.write('{"type": "assistant", "half a line')  # still being written
        second = scan_file(self.path, first)
        self.assertEqual([m[0] for m in second["msgs"]], ["m1", "m2"])
        self.assertLess(second["offset"], self.path.stat().st_size)

    def test_rewritten_file_is_read_again(self):
        first = scan_file(self.path)
        write(self.path, [answer("m9", iso())])
        self.path.write_text("", encoding="utf-8")
        write(self.path, [answer("m9", iso())])
        self.assertEqual([m[0] for m in scan_file(self.path, {**first, "offset": 10**9})["msgs"]], ["m9"])

    def test_cache_round_trip(self):
        idx = UsageIndex(self.root, clock=lambda: NOW, cache=self.cache)
        idx.refresh()
        self.assertTrue(self.cache.is_file())
        fresh = UsageIndex(self.root, clock=lambda: NOW, cache=self.cache)
        self.assertTrue(fresh.load())
        self.assertEqual(fresh.totals({"cli1": "S"})["per_session"]["S"]["today"], 111)
        # Nothing changed on disk: the next refresh reads nothing new.
        self.assertFalse(fresh.refresh())

    def test_cache_for_another_folder_is_ignored(self):
        UsageIndex(self.root, clock=lambda: NOW, cache=self.cache).refresh()
        other = UsageIndex(Path(self.tmp.name) / "elsewhere", clock=lambda: NOW, cache=self.cache)
        self.assertFalse(other.load())


if __name__ == "__main__":
    unittest.main()


def priced(mid, ts, model, out=0, inp=0, cache_read=0):
    return {"type": "assistant", "timestamp": ts, "cwd": "/tmp/proj",
            "message": {"id": mid, "model": model, "role": "assistant",
                        "usage": {"input_tokens": inp, "output_tokens": out,
                                  "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": 0}}}


class PlanWeekShareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def totals(self, since):
        idx = UsageIndex(self.root, clock=lambda: NOW)
        idx.refresh()
        return idx.totals({"a": "A", "b": "B"}, plan_week_since=since)

    def test_share_weighs_tokens_by_price(self):
        # Same output tokens, but Opus 5.5 costs twice Sonnet 5.5: 2/3 and 1/3.
        write(self.root / "p" / "a.jsonl", [priced("m1", iso(1), "claude-opus-5-5", out=1000)])
        write(self.root / "p" / "b.jsonl", [priced("m2", iso(1), "claude-sonnet-5-5", out=1000)])
        t = self.totals(NOW - 3 * 86400)
        self.assertAlmostEqual(t["per_session"]["A"]["plan_week_share"], 66.7)
        self.assertAlmostEqual(t["per_session"]["B"]["plan_week_share"], 33.3)

    def test_cache_reads_count_little(self):
        # 1000 output tokens outweigh 20,000 cache re-reads on the same model.
        write(self.root / "p" / "a.jsonl", [priced("m1", iso(1), "claude-opus-5-5", out=1000)])
        write(self.root / "p" / "b.jsonl", [priced("m2", iso(1), "claude-opus-5-5", cache_read=20000)])
        t = self.totals(NOW - 3 * 86400)
        self.assertGreater(t["per_session"]["A"]["plan_week_share"], 80)

    def test_only_since_the_week_began(self):
        write(self.root / "p" / "a.jsonl", [priced("m1", iso(5), "claude-opus-5-5", out=1000)])
        write(self.root / "p" / "b.jsonl", [priced("m2", iso(1), "claude-opus-5-5", out=1000)])
        t = self.totals(NOW - 3 * 86400)
        self.assertNotIn("plan_week_share", t["per_session"]["A"])
        self.assertEqual(t["per_session"]["B"]["plan_week_share"], 100.0)

    def test_no_share_without_a_week_start(self):
        write(self.root / "p" / "a.jsonl", [priced("m1", iso(1), "claude-opus-5-5", out=1000)])
        t = self.totals(None)
        self.assertNotIn("plan_week_share", t["per_session"]["A"])

    def test_unknown_model_counts_as_opus_and_synthetic_as_nothing(self):
        write(self.root / "p" / "a.jsonl", [priced("m1", iso(1), "claude-new-thing", out=1000)])
        write(self.root / "p" / "b.jsonl", [priced("m2", iso(1), "<synthetic>", out=1000)])
        t = self.totals(NOW - 3 * 86400)
        self.assertEqual(t["per_session"]["A"]["plan_week_share"], 100.0)
        self.assertNotIn("plan_week_share", t["per_session"]["B"])
