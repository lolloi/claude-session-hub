# Claude Session Hub

A local dashboard for all your Claude Code sessions, in one page: the ones in the Claude desktop
app and the ones you start with `claude` in a terminal.

If you run several Claude Code sessions at once (one per task, one per role…),
it is easy to lose track: which one is still working, which one finished,
and **which one is waiting for your answer**. Claude Session Hub shows it at a glance
and can send you a notification when a session needs you.

- **Read-only.** It only reads files Claude already writes on your computer. It never writes to them.
- **Local.** The page is served on `127.0.0.1`. Nothing is sent anywhere.
- **Free and dependency-free.** Plain Python 3.9+, no packages to install, no API calls.
- **Writes only its own cache**, `~/.cache/claude-session-hub/usage-v1.json` (token counts per transcript, so the page has numbers as soon as it opens). Delete it any time; set `CLAUDE_SESSION_HUB_CACHE` to move it.

## Run it

```bash
git clone https://github.com/<you>/claude-session-hub
cd claude-session-hub
python3 -m pip install .
claude-session-hub
```

Or without installing: `PYTHONPATH=src python3 -m claude_session_hub`.

Options: `--port 4777`, `--no-open`, `--archived`, `--json` (print one snapshot and exit).

## What it reads

| Source | Where | Used for |
|---|---|---|
| Claude desktop app, Code sessions | `~/Library/Application Support/Claude/claude-code-sessions/` | title, model, folder, branch, summary of the last turn, "needs you" |
| Claude Code transcripts, end of each file | `~/.claude/projects/*/*.jsonl` (last 16 MB the first time, then only new lines) | is a turn still running, is a question waiting for you, background jobs |
| Claude Code transcripts of terminal sessions | `~/.claude/projects/*/*.jsonl` changed in the last 30 days | sessions started with `claude` in a terminal: name, folder, branch, state |
| Claude Code transcripts, whole files | `~/.claude/projects/**/*.jsonl` (re-read only when they change) | tokens per session and per day |
| Git history of each session's repository | reflogs of its worktrees and `git log <main branch>` (read-only git commands) | commits each session landed on the main branch |
| Plan usage seen by the desktop app | `~/Library/Application Support/Claude/plan-usage-history.json` | 5-hour and weekly plan limits |
| Shared notes of Code sessions | `~/Library/Application Support/Claude/side-session-notes/` | each session's handoff note |

**Handoff notes.** A session's note is the note-like Markdown file it wrote most often: any `.md`
in the desktop app's shared notes folder, or a file named like a note elsewhere (`HANDOFF.md`,
`NOTES.md`, `progress.md`…). Writes count whether made with Write/Edit or from the shell; reads
never count. The card shows the first lines as they are on disk now; click to read the whole note.

**Tokens.** Each answer is counted once, even when Claude Code writes it again into a resumed
or forked transcript; sub-agents count toward their parent session. Most tokens are usually
cache reads (Claude re-reading the conversation), which count much less toward plan limits than
new input or output. The "≈ $ at API prices" figure is what Claude Code itself computes for the
transcript; on a Pro or Max plan you do not pay it.

States:

- **Working**: a turn is running (the transcript moved in the last 10 minutes).
- **Running checks**: the turn is over, but a job it started in the background (tests, a build, a sub-agent) has not reported back yet, so the work is not finished.
- **Waiting for you**: the session asked you a question (a question card, or the question in the desktop app's "next step" box) and you have not answered yet, or the app marked it as blocked on you. This wins over every other state, even while tests keep running in the background.
- **Ready for review**: the session finished something for you to check.
- **Idle**: nothing pending.

Terminal sessions have no app summary, so a turn that ends with a question counts as waiting for
you, and a turn with no progress for a while says it may be waiting for your permission in the
terminal. Their name is the one you gave with `/rename`, else the conversation summary, else your
first message.

The desktop app's session files are not a documented format, so a future app update may change them.
If something looks wrong, please open an issue.

## Status

**Commits.** Git does not record which session wrote a commit, and commits are often rebased before
they reach `main` (new hash, same subject). The hub reads every commit a session made from the
reflog of the worktree it works in, then matches the commits on the main branch by subject. When
several sessions share one checkout, a commit goes to the session that ran `git commit` there just
before. Merge commits are not counted.

**Plan limits.** The desktop app saves the share of your plan used in the 5-hour and weekly
windows only now and then, so the page always says when the reading was taken. A 5-hour value read
more than 5 hours ago is not shown: that window has reset since. Nothing is fetched from the network.

Early. Ideas welcome.
