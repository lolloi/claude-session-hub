"""Tests with small fake data (no real sessions needed)."""

import json
import os
import time
import unittest
from pathlib import Path

from claude_session_hub.fsutil import TempDir
from claude_session_hub import sessions as S


def write_jsonl(path: Path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def assistant(stop, content=None, ts="2026-01-01T10:00:00Z"):
    return {"type": "assistant", "timestamp": ts,
            "message": {"role": "assistant", "stop_reason": stop, "content": content or [{"type": "text", "text": "ok"}]}}


def user(text, ts="2026-01-01T09:59:00Z"):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


class TurnStateTests(unittest.TestCase):
    def test_finished_turn_is_not_running(self):
        st = S.turn_state([user("hi"), assistant("end_turn")])
        self.assertFalse(st["running"])
        self.assertEqual(st["question"], "")

    def test_tool_use_means_running(self):
        st = S.turn_state([user("hi"), assistant("tool_use", [{"type": "tool_use", "name": "Bash", "input": {}}])])
        self.assertTrue(st["running"])

    def test_tool_result_means_running(self):
        st = S.turn_state([assistant("tool_use", [{"type": "tool_use", "name": "Bash"}]), user("result")])
        self.assertTrue(st["running"])

    def test_pending_question(self):
        ask = {"type": "tool_use", "name": "AskUserQuestion",
               "input": {"questions": [{"question": "Which folder?"}]}}
        st = S.turn_state([user("go"), assistant("tool_use", [ask])])
        self.assertFalse(st["running"])
        self.assertEqual(st["question"], "Which folder?")

    def test_interrupted_is_not_running(self):
        st = S.turn_state([assistant("tool_use", [{"type": "tool_use", "name": "Bash"}]),
                           user("[Request interrupted by user]")])
        self.assertFalse(st["running"])

    def test_sidechain_ignored(self):
        side = assistant("tool_use", [{"type": "tool_use", "name": "Bash"}])
        side["isSidechain"] = True
        st = S.turn_state([assistant("end_turn"), side])
        self.assertFalse(st["running"])


def bg_call(tid, desc="Run the test suite", ts="2026-01-01T10:00:00Z"):
    return assistant("tool_use", [{"type": "tool_use", "id": tid, "name": "Bash",
                                   "input": {"command": "pytest", "description": desc, "run_in_background": True}}], ts)


def tool_result(tid, text):
    return {"type": "user", "timestamp": "2026-01-01T10:00:01Z",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]}}


def notice(tid, task="b1"):
    return {"type": "queue-operation", "operation": "enqueue",
            "content": f"<task-notification> <task-id>{task}</task-id> <tool-use-id>{tid}</tool-use-id> done"}


class BackgroundJobTests(unittest.TestCase):
    def test_job_without_notice_is_pending(self):
        jobs = S.background_jobs([bg_call("t1"), tool_result("t1", "Command running in background with ID: b1."),
                                  assistant("end_turn")])
        self.assertEqual([j["what"] for j in jobs], ["Run the test suite"])

    def test_job_with_notice_is_done(self):
        recs = [bg_call("t1"), tool_result("t1", "Command running in background with ID: b1."),
                assistant("end_turn"), notice("t1")]
        self.assertEqual(S.background_jobs(recs), [])

    def test_job_stopped_with_taskstop_is_done(self):
        stop = assistant("tool_use", [{"type": "tool_use", "id": "t2", "name": "TaskStop", "input": {"task_id": "b1"}}])
        recs = [bg_call("t1"), tool_result("t1", "Command running in background with ID: b1."), stop]
        self.assertEqual(S.background_jobs(recs), [])

    def test_normal_tool_is_not_background(self):
        call = assistant("tool_use", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}])
        self.assertEqual(S.background_jobs([call, tool_result("t1", "a b c")]), [])

    def agent_launch(self):
        call = assistant("tool_use", [{"type": "tool_use", "id": "t1", "name": "Agent",
                                       "input": {"description": "Update the inventory"}}])
        text = ("Async agent launched successfully. (This tool result is internal metadata.)\n"
                "agentId: a9cd77e1 (internal ID)\nThe agent is working in the background.")
        return [call, tool_result("t1", text), assistant("end_turn")]

    def test_helper_agent_is_pending_until_it_reports(self):
        jobs = S.background_jobs(self.agent_launch())
        self.assertEqual([j["what"] for j in jobs], ["Helper: Update the inventory"])
        self.assertEqual(S.background_jobs(self.agent_launch() + [notice("t1", task="a9cd77e1")]), [])

    def test_words_printed_by_a_command_are_not_a_job(self):
        call = assistant("tool_use", [{"type": "tool_use", "id": "t1", "name": "Bash",
                                       "input": {"command": "cat tests.py", "description": "Read the tests"}}])
        out = "def test():\n    'Command running in background with ID: b1.'\n    'Async agent launched successfully. agentId: x'"
        self.assertEqual(S.background_jobs([call, tool_result("t1", out)]), [])

    def test_helper_agent_that_answered_in_the_turn_is_not_background(self):
        call = assistant("tool_use", [{"type": "tool_use", "id": "t1", "name": "Agent", "input": {"description": "Look"}}])
        self.assertEqual(S.background_jobs([call, tool_result("t1", "Found 3 files.")]), [])


class OwnWordsTests(unittest.TestCase):
    def test_first_and_last_sentence(self):
        msg = ("I checked the first part of the parser: it is on **main** and the tests pass. "
               "I noted it in the roadmap. The second part waits for your go in the Backend window.\n\n"
               "Sources:\n- [Page](https://example.com)")
        first, last = S.first_and_last_sentence(msg)
        self.assertEqual(first, "I checked the first part of the parser: it is on main and the tests pass.")
        self.assertEqual(last, "The second part waits for your go in the Backend window.")

    def test_single_sentence_has_no_last(self):
        self.assertEqual(S.first_and_last_sentence("Done."), ("Done.", ""))

    def test_last_message_of_finished_turn(self):
        recs = [user("go"), assistant("tool_use", [{"type": "text", "text": "Now I write the code."},
                                                   {"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]),
                tool_result("t", "ok"), assistant("end_turn", [{"type": "text", "text": "Done. Anything else?"}])]
        self.assertEqual(S.last_message(recs), "Done. Anything else?")

    def test_points_to_other_session(self):
        a = S.Session(id="a", title="Shop Planning", needs="The second part waits for your go in the Backend window.")
        b = S.Session(id="b", title="Shop Backend")
        c = S.Session(id="c", title="Shop Tests", needs="Answer here.")
        d = S.Session(id="d", title="Shop Design")
        S.link_sessions([a, b, c, d])
        self.assertEqual(a.points_to, "Shop Backend")
        self.assertEqual(c.points_to, "")


class DesktopSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        root = Path(self.tmp.name)
        self.desktop = root / "claude-code-sessions"
        self.projects = root / "projects"

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, sid, title, transcript=None, **extra):
        data = {"sessionId": sid, "cliSessionId": f"cli-{sid}", "title": title,
                "model": "claude-opus-5-5", "cwd": "/tmp/x", "lastActivityAt": 1_000_000,
                "lastAssistantUuid": "a1", "postTurnSummaryFor": "a1"}
        data.update(extra)
        path = self.desktop / "org" / "acct" / f"{sid}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        if transcript is not None:
            write_jsonl(self.projects / "-tmp-x" / f"cli-{sid}.jsonl", transcript)

    def load(self, **kw):
        return {s.title: s for s in S.load_desktop_sessions(self.desktop, self.projects, **kw)}

    def test_states(self):
        self.add("local_1", "Blocked", [assistant("end_turn", [{"type": "text", "text": "Done. Which name should I use?"}])],
                 postTurnSummary={"status_category": "blocked", "needs_action": "Pick a name"})
        self.add("local_5", "Later", [assistant("end_turn", [{"type": "text", "text": "Send me the screenshot when they reply."}])],
                 postTurnSummary={"status_category": "blocked", "needs_action": "send the screenshot"})
        self.add("local_2", "Review", [assistant("end_turn")],
                 postTurnSummary={"status_category": "review_ready", "status_detail": "PR ready"})
        self.add("local_3", "Running", [user("go"), assistant("tool_use", [{"type": "tool_use", "name": "Edit"}])])
        self.add("local_4", "Done", [assistant("end_turn")],
                 postTurnSummary={"status_category": "completed", "status_detail": "fixed the bug"})
        got = self.load()
        self.assertEqual(got["Blocked"].state, "waiting")
        self.assertEqual(got["Blocked"].needs, "Which name should I use?")
        # "Blocked" with nothing asked: the next move is yours, but no alarm.
        self.assertEqual((got["Later"].state, got["Later"].next_step), ("idle", "send the screenshot"))
        self.assertEqual(got["Review"].state, "idle")  # "review_ready" from the app is just Done
        self.assertEqual(got["Running"].state, "working")
        self.assertEqual(got["Done"].state, "idle")
        self.assertEqual(got["Done"].doing, "fixed the bug")

    def test_suite_in_background_is_not_review(self):
        # The turn ended and the app says "ready for review", but the tests it
        # started are still running: the work is not finished.
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.add("local_1", "Checking",
                 [bg_call("t1", ts=now_iso), tool_result("t1", "Command running in background with ID: b1."),
                  assistant("end_turn", ts=now_iso)],
                 postTurnSummary={"status_category": "review_ready", "status_detail": "suite running"})
        s = self.load()["Checking"]
        self.assertEqual(s.state, "background")
        self.assertEqual(s.background[0]["what"], "Run the test suite")

    def test_question_in_next_step_box_beats_background_suite(self):
        # The session asked "Build it like this?" and keeps running tests:
        # it is waiting for you, not just running checks.
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        wrap = {"type": "tool_use", "id": "w1", "name": "mcp__ccd_turn__wrap_up",
                "input": {"recap": "Preview ready.", "ask": "Build it like this?"}}
        self.add("local_1", "Asking",
                 [bg_call("t1", ts=now_iso), tool_result("t1", "Command running in background with ID: b1."),
                  assistant("tool_use", [wrap], now_iso), tool_result("w1", "shown"), assistant("end_turn", ts=now_iso)],
                 postTurnSummary={"status_category": "review_ready", "status_detail": "waiting on suite"})
        s = self.load()["Asking"]
        self.assertEqual(s.state, "waiting")
        self.assertEqual(s.needs, "Build it like this?")
        self.assertEqual(len(s.background), 1)

    def test_answered_question_is_not_waiting(self):
        wrap = {"type": "tool_use", "id": "w1", "name": "mcp__ccd_turn__wrap_up", "input": {"ask": "Go?"}}
        answer = user("Yes, go")
        answer["origin"] = {"kind": "human"}
        notice_msg = user("<task-notification>done</task-notification>")
        notice_msg["origin"] = {"kind": "task-notification"}
        self.add("local_1", "Answered",
                 [assistant("tool_use", [wrap]), tool_result("w1", "shown"), assistant("end_turn"), answer,
                  assistant("end_turn")])
        self.add("local_2", "Notice only",
                 [assistant("tool_use", [wrap]), tool_result("w1", "shown"), assistant("end_turn"), notice_msg,
                  assistant("end_turn")])
        got = self.load()
        self.assertEqual(got["Answered"].state, "idle")
        self.assertEqual(got["Notice only"].state, "waiting")

    def test_job_started_before_megabytes_of_images_is_still_seen(self):
        # Reading screenshots puts megabytes in the transcript after the suite started.
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        big = tool_result("r1", "x" * (3 * 1024 * 1024))
        self.add("local_1", "Images",
                 [bg_call("t1", ts=now_iso), tool_result("t1", "Command running in background with ID: b1."),
                  big, big, assistant("end_turn", ts=now_iso)],
                 postTurnSummary={"status_category": "review_ready", "status_detail": "waiting on suite"})
        self.assertEqual(self.load()["Images"].state, "background")

    def test_appended_lines_are_read_incrementally(self):
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.add("local_1", "Growing", [bg_call("t1", ts=now_iso),
                                        tool_result("t1", "Command running in background with ID: b1."),
                                        assistant("end_turn", ts=now_iso)])
        self.assertEqual(self.load()["Growing"].state, "background")
        path = self.projects / "-tmp-x" / "cli-local_1.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(notice("t1")) + "\n")
        self.assertEqual(self.load()["Growing"].state, "idle")

    def test_very_old_background_job_is_ignored(self):
        self.add("local_1", "Server",
                 [bg_call("t1", ts="2020-01-01T10:00:00Z"), assistant("end_turn")],
                 postTurnSummary={"status_category": "completed", "status_detail": "server started"})
        self.assertEqual(self.load()["Server"].state, "idle")

    def test_stale_summary_is_ignored(self):
        # The summary belongs to an older turn: it must not raise an alarm.
        self.add("local_1", "Old", [assistant("end_turn")], postTurnSummaryFor="older",
                 postTurnSummary={"status_category": "blocked", "needs_action": "old question"})
        self.assertEqual(self.load()["Old"].state, "idle")

    def test_old_running_transcript_is_idle(self):
        self.add("local_1", "Crashed", [assistant("tool_use", [{"type": "tool_use", "name": "Bash"}])])
        path = self.projects / "-tmp-x" / "cli-local_1.jsonl"
        old = time.time() - 3600
        os.utime(path, (old, old))
        self.assertEqual(self.load()["Crashed"].state, "idle")

    def test_archived_hidden_by_default(self):
        self.add("local_1", "Gone", isArchived=True)
        self.assertNotIn("Gone", self.load())
        self.assertIn("Gone", self.load(include_archived=True))

    def test_same_session_in_two_folders_counted_once(self):
        self.add("local_1", "Twin")
        other = self.desktop / "org2" / "acct" / "local_1.json"
        other.parent.mkdir(parents=True)
        other.write_text((self.desktop / "org" / "acct" / "local_1.json").read_text())
        self.assertEqual(len(S.load_desktop_sessions(self.desktop, self.projects)), 1)

    def test_waiting_sorted_first(self):
        self.add("local_1", "Idle", lastActivityAt=9_000_000)
        self.add("local_2", "Blocked", [assistant("end_turn", [{"type": "text", "text": "Is x right?"}])],
                 postTurnSummary={"status_category": "blocked", "needs_action": "x"})
        order = [s.title for s in S.load_desktop_sessions(self.desktop, self.projects)]
        self.assertEqual(order[0], "Blocked")

    def test_missing_folder(self):
        self.assertEqual(S.load_desktop_sessions(Path(self.tmp.name) / "nope", self.projects), [])


if __name__ == "__main__":
    unittest.main()
