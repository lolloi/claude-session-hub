# Claude Session Hub for Stream Deck

Your Claude Code sessions on Stream Deck keys:

- **Session** key: one session per key. Yellow = waiting for you, blue = working, green = done.
  Press it to open that session in the Claude app.
- **Waiting for you** key: how many sessions are waiting. Press it to open the Claude app's list of waiting sessions.

Read-only, like the hub page: a key press only opens a session, it never answers or stops one.
The plugin asks the hub for a small list of sessions (`/api/sessions`) every 5 seconds, and stops asking when none of its keys is on screen.

## Install

1. Install and start claude-session-hub 0.1.8 or newer on the same computer (it must stay on):
   `pip install -U claude-session-hub`, then `claude-session-hub --autostart`.
   (An older hub works too, but the plugin then asks for the full page data every 5 s, which costs more CPU.)
2. Download `io.github.lolloi.sessionhub.streamDeckPlugin` from the latest `streamdeck-v…` release
   (https://github.com/lolloi/claude-session-hub/releases?q=streamdeck) and double-click it.
   The Stream Deck app installs it. Nothing to configure.
3. In the Stream Deck app, find **Claude Session Hub** in the action list and drag
   **Session** onto as many keys as you like, and **Waiting for you** onto one key.

Session keys are filled in reading order (row by row): the session waiting longest goes on the first key,
then the other waiting ones, then working, then done. An empty key shows "—".

Sessions started with `claude` in a terminal cannot be opened by a link: pressing their key opens the hub page.

"Hub off" on the keys means the plugin cannot reach http://127.0.0.1:4777. Start claude-session-hub.
A hub on another port is not supported yet.

## Status

New and **not yet tried on a real Stream Deck**. Checked so far: the fake Stream Deck test below (key colours, order,
long titles, "Hub off", the links a press opens) with Node.js 20 on macOS, and the session link opening the right session
in the Claude app. If something looks wrong on a real one, please open an issue with a photo of the keys.

## Build

```bash
python3 streamdeck/tools/make_icons.py
python3 streamdeck/tools/pack.py
```

Test without a Stream Deck (needs Node.js 20 or newer):

```bash
python3 streamdeck/tools/fake_streamdeck.py node
```
