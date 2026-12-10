# Contributing

Thanks for looking. Reports from real use are the most useful thing right now, especially on
**Linux and Windows**, where the hub is only tested by CI.

## Reporting a problem

Open an issue with what the page showed and what you expected. `claude-session-hub --json` prints
what the hub read; remove anything private before pasting it.

## Changing the code

- Python 3.9+, standard library only: no new dependencies, please.
- The hub is **read-only**: it must never write to Claude's files or run git commands that change
  anything.
- Run the tests before opening a pull request:

  ```bash
  PYTHONPATH=src python3 -m unittest discover -s tests
  ```

  Tests build small fake transcripts and git repositories; they must never read real user data.
- To see the page with made-up sessions: `PYTHONPATH=src python3 -m claude_session_hub --demo`.
- Small pull requests are easier to review. For a bigger change, open an issue first.

Claude's session files are not a documented format. If an update of Claude Code or of the desktop
app breaks something, an issue with the new shape of the file (with private parts removed) is
enough to start.
