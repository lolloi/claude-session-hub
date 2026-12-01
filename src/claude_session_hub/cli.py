"""Command line entry point: ``claude-session-hub``."""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser

from . import __version__, sessions
from .server import serve


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="claude-session-hub",
        description="A local dashboard for all your Claude Code sessions. Read-only, nothing leaves your computer.",
    )
    p.add_argument("--port", type=int, default=4777, help="port on 127.0.0.1 (default 4777)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    p.add_argument("--archived", action="store_true", help="also show archived sessions")
    p.add_argument("--json", action="store_true", help="print one snapshot as JSON and exit")
    p.add_argument("--demo", action="store_true", help="show made-up sessions instead of yours (to try it out)")
    p.add_argument("--autostart", action="store_true",
                   help="start it on its own at login and keep it running, without a terminal")
    p.add_argument("--no-autostart", action="store_true", help="undo --autostart")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)

    if args.autostart or args.no_autostart:
        from . import autostart

        return autostart.install(args.port, args.archived) if args.autostart else autostart.remove()

    demo_dir = None
    if args.demo:
        from .demo import prepare

        demo_dir = prepare()  # noqa: F841 (kept alive until the program ends)

    if args.json:
        from .usage import UsageIndex

        from .usage import refresh_commits

        index = UsageIndex()
        index.refresh()
        refresh_commits(index)
        text = json.dumps(sessions.snapshot(args.archived, index), ensure_ascii=False, indent=2) + "\n"
        # Bytes, so a Windows console in cp1252 does not fail on "·" or "→".
        sys.stdout.buffer.write(text.encode("utf-8"))
        sys.stdout.flush()
        return 0

    try:
        httpd = serve(args.port, args.archived)
    except OSError as exc:
        print(f"Cannot use port {args.port}: {exc}. Try --port 4778.", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Claude Session Hub on {url}  (Ctrl+C to stop)")
    from . import autostart

    if not args.demo and not autostart.running_as_service() and not autostart.installed():
        print("Tip: it stops when you close this terminal. To keep it on and start it at login:"
              "  claude-session-hub --autostart")
    if not args.no_open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
