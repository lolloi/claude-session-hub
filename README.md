# Claude Session Hub

A local dashboard for all your Claude Code sessions, in one page.

If you run several Claude Code sessions at once (one per task, one per role…),
it is easy to lose track: which one is still working, which one finished,
and **which one is waiting for your answer**. Claude Session Hub shows it at a glance
and can send you a notification when a session needs you.

- **Read-only.** It only reads files Claude already writes on your computer. It never writes to them.
- **Local.** The page is served on `127.0.0.1`. Nothing is sent anywhere.
- **Free and dependency-free.** Plain Python 3.9+, no packages to install, no API calls.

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
| Claude Code transcripts, end of each file | `~/.claude/projects/*/*.jsonl` (last 1 MB) | is a turn still running, is a question waiting for you, background jobs |
| Claude Code transcripts, whole files | `~/.claude/projects/**/*.jsonl` (re-read only when they change) | tokens per session and per day |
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

The desktop app's session files are not a documented format, so a future app update may change them.
If something looks wrong, please open an issue.

## Status

Early. Coming next:
commits each session landed on `main`, plan limits.
