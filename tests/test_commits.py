"""Commit attribution tests on a small throw-away git repository."""

import os
import subprocess
import time
import unittest
from dataclasses import dataclass
from pathlib import Path

from claude_session_hub.fsutil import TempDir
from claude_session_hub.commits import CommitIndex, read_reflog


@dataclass
class Sess:
    id: str
    folder: str


def run(*args, cwd, date=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    if date:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = date
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)


def commit(cwd, name, subject, date=None):
    Path(cwd, name).write_text(subject)
    run("add", name, cwd=cwd)
    run("commit", "-q", "-m", subject, cwd=cwd, date=date)


class CommitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.repo = os.path.realpath(os.path.join(self.tmp.name, "repo"))
        os.makedirs(self.repo)
        run("init", "-q", "-b", "main", cwd=self.repo)
        # Made two hours ago, so it is never close to a `git commit` call of the tests.
        commit(self.repo, "a.txt", "Initial work", date=f"{int(time.time()) - 7200} +0000")
        self.wt_a = os.path.join(self.repo, ".claude", "worktrees", "a")
        self.wt_b = os.path.join(self.repo, ".claude", "worktrees", "b")
        run("worktree", "add", "-q", "-b", "feat-a", self.wt_a, cwd=self.repo)
        run("worktree", "add", "-q", "-b", "feat-b", self.wt_b, cwd=self.repo)

    def tearDown(self):
        from claude_session_hub import commits

        commits._repo_cache.clear()
        self.tmp.cleanup()

    def test_git_runs_again_only_when_something_changed(self):
        from claude_session_hub import commits

        calls = []
        real = commits.git

        def counting(args, cwd, timeout=10.0):
            calls.append(args[0])
            return real(args, cwd, timeout)

        commits.git = counting
        try:
            sessions = [Sess("A", self.wt_a), Sess("B", self.wt_b)]
            index = CommitIndex()
            index.refresh(sessions, {})
            self.assertTrue(calls)
            calls.clear()
            index.refresh(sessions, {})
            self.assertEqual(calls, [], "nothing changed: git must not run")
            commit(self.wt_a, "z.txt", "Add the legend")
            run("merge", "-q", "--ff-only", "feat-a", cwd=self.repo)
            res = index.refresh(sessions, {})
            self.assertIn("log", calls, "a commit and a merge changed git files: recount")
            self.assertEqual(res["per_session"]["A"]["today"], 1)
        finally:
            commits.git = real
            commits._repo_cache.clear()

    def test_git_opens_no_console_window_on_windows(self):
        import subprocess as sp

        from claude_session_hub import commits

        seen = {}
        real = sp.run

        def fake(*args, **kwargs):
            seen.update(kwargs)
            return real(*args, **{k: v for k, v in kwargs.items() if k != "creationflags"})

        commits.subprocess.run = fake
        try:
            commits.git(["--version"], self.repo)
        finally:
            commits.subprocess.run = real
        self.assertEqual(seen.get("creationflags"), getattr(sp, "CREATE_NO_WINDOW", 0))

    def test_rebased_commits_are_matched_by_subject(self):
        commit(self.wt_a, "x.txt", "Add the chart")
        commit(self.wt_b, "y.txt", "Fix the note dialog")
        # B lands first; A is rebased (new hash, same subject) and lands after.
        run("merge", "-q", "--ff-only", "feat-b", cwd=self.repo)
        run("rebase", "-q", "main", cwd=self.wt_a)
        run("merge", "-q", "--ff-only", "feat-a", cwd=self.repo)
        sessions = [Sess("A", self.wt_a), Sess("B", self.wt_b)]
        res = CommitIndex().refresh(sessions, {})
        self.assertEqual(res["per_session"]["A"]["today"], 1)
        self.assertEqual(res["per_session"]["A"]["recent"][0]["subject"], "Add the chart")
        self.assertEqual(res["per_session"]["B"]["today"], 1)
        self.assertEqual(res["repos"][0]["branch"], "main")

    def test_commits_not_on_main_do_not_count(self):
        commit(self.wt_a, "x.txt", "Still on the branch")
        res = CommitIndex().refresh([Sess("A", self.wt_a)], {})
        self.assertNotIn("A", res["per_session"])

    def test_shared_checkout_uses_commit_times(self):
        # Two sessions work in the main checkout: the one that ran `git commit` just before wins.
        now = time.time()
        commit(self.repo, "z.txt", "Shared checkout change")
        sessions = [Sess("A", self.repo), Sess("B", self.repo)]
        calls = {"A": [(now - 3600, self.repo)], "B": [(now - 2, self.repo)]}
        res = CommitIndex().refresh(sessions, calls)
        self.assertEqual(res["per_session"]["B"]["today"], 1)
        self.assertNotIn("A", res["per_session"])

    def test_unmatched_commit_is_counted_apart(self):
        commit(self.repo, "z.txt", "Made by hand")
        res = CommitIndex().refresh([Sess("A", self.wt_a)], {})
        self.assertGreaterEqual(res["unmatched_today"], 1)
        self.assertNotIn("A", res["per_session"])

    def test_reflog_reads_only_commits(self):
        commit(self.wt_a, "x.txt", "One")
        run("checkout", "-q", "-b", "other", cwd=self.wt_a)
        reflog = os.path.join(self.repo, ".git", "worktrees", "a", "logs", "HEAD")
        self.assertEqual([s for _, s in read_reflog(reflog, 0)], ["One"])


if __name__ == "__main__":
    unittest.main()
