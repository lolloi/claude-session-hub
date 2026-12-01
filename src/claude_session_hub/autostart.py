"""Keep the page running without a terminal: start it at login and restart it if it stops.

``claude-session-hub --autostart`` registers it with the system's own service manager:
a LaunchAgent on macOS, a systemd user service on Linux, a hidden script in the
Startup folder on Windows. ``--no-autostart`` removes it again. Nothing else on the
computer is changed.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

import claude_session_hub

LABEL = "io.github.lolloi.claude-session-hub"
ENV_FLAG = "CLAUDE_SESSION_HUB_AUTOSTART"  # set in the service, so the page can tell it runs on its own


# ---------- what to run ----------

def package_root() -> Path:
    """The folder that holds the ``claude_session_hub`` package (for PYTHONPATH from a clone)."""
    return Path(claude_session_hub.__file__).resolve().parent.parent


def installed_as_package() -> bool:
    parts = package_root().parts
    return "site-packages" in parts or "dist-packages" in parts


def temporary_python(executable: str) -> bool:
    """True for interpreters that disappear later (uvx, pipx run): a service must not point at them."""
    p = executable.replace("\\", "/").lower()
    return any(bit in p for bit in ("/uv/archive-", "/.cache/uv/", "/pipx/.cache/", "/pipx/cache/", "/tmp/", "/temp/"))


def command(port: int, archived: bool, executable: Optional[str] = None) -> List[str]:
    exe = executable or sys.executable
    cmd = [exe, "-m", "claude_session_hub", "--no-open", "--port", str(port)]
    if archived:
        cmd.append("--archived")
    return cmd


def environment() -> dict:
    env = {ENV_FLAG: "1", "PATH": os.environ.get("PATH", "")}  # git must be found as in the terminal
    if not installed_as_package():
        env["PYTHONPATH"] = str(package_root())
    return env


def log_file() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "claude-session-hub.log"
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_STATE_HOME")
    return Path(base or Path.home() / ".local" / "state") / "claude-session-hub" / "log.txt"


# ---------- macOS: LaunchAgent ----------

def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def plist_text(cmd: List[str], env: dict, log: Path) -> str:
    from xml.sax.saxutils import escape

    args = "\n".join(f"    <string>{escape(a)}</string>" for a in cmd)
    envs = "\n".join(f"    <key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in env.items())
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{args}
  </array>
  <key>EnvironmentVariables</key>
  <dict>
{envs}
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>{escape(str(log))}</string>
  <key>StandardErrorPath</key><string>{escape(str(log))}</string>
</dict>
</plist>
"""


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def _mac_install(cmd: List[str], env: dict) -> str:
    path, log = plist_path(), log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{domain}/{LABEL}")  # an older copy, if any
    path.write_text(plist_text(cmd, env, log), encoding="utf-8")
    r = _launchctl("bootstrap", domain, str(path))
    if r.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap failed: {(r.stderr or r.stdout).strip()}")
    return f"LaunchAgent {path}"


def _mac_remove() -> bool:
    path = plist_path()
    _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if path.exists():
        path.unlink()
        return True
    return False


# ---------- Linux: systemd user service ----------

def unit_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user" / "claude-session-hub.service"


def unit_text(cmd: List[str], env: dict) -> str:
    def q(s: str) -> str:  # systemd quoting: double quotes, escape \ and "
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

    envs = "\n".join(f"Environment={q(f'{k}={v}')}" for k, v in env.items())
    return f"""[Unit]
Description=Claude Session Hub (local dashboard of Claude Code sessions)
StartLimitIntervalSec=0

[Service]
ExecStart={' '.join(q(a) for a in cmd)}
{envs}
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
"""


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def _linux_install(cmd: List[str], env: dict) -> str:
    path = unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(unit_text(cmd, env), encoding="utf-8")
    try:
        _systemctl("daemon-reload")
        r = _systemctl("enable", "--now", "claude-session-hub.service")
    except FileNotFoundError:
        path.unlink()
        raise RuntimeError("systemctl not found: this Linux has no systemd user services. Run it in a terminal instead.")
    if r.returncode != 0:
        raise RuntimeError(f"systemctl --user enable failed: {(r.stderr or r.stdout).strip()}")
    return f"systemd user service {path}"


def _linux_remove() -> bool:
    path = unit_path()
    try:
        _systemctl("disable", "--now", "claude-session-hub.service")
    except FileNotFoundError:
        pass
    if path.exists():
        path.unlink()
        try:
            _systemctl("daemon-reload")
        except FileNotFoundError:
            pass
        return True
    return False


# ---------- Windows: hidden script in the Startup folder ----------

def startup_script() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "claude-session-hub.vbs"


def windowless(executable: str) -> str:
    """pythonw.exe next to python.exe, so no console window opens."""
    p = Path(executable)
    w = p.with_name("pythonw.exe")
    return str(w) if p.name.lower() == "python.exe" and w.exists() else executable


def vbs_text(cmd: List[str], env: dict) -> str:
    def vq(s: str) -> str:  # a VBScript string literal
        return '"' + s.replace('"', '""') + '"'

    line = subprocess.list2cmdline(cmd)
    sets = "\n".join(f"env({vq(k)}) = {vq(v)}" for k, v in env.items())
    return f"""' Starts Claude Session Hub at login, without a window. Remove with: claude-session-hub --no-autostart
Set sh = CreateObject("WScript.Shell")
Set env = sh.Environment("Process")
{sets}
sh.Run {vq(line)}, 0, False
"""


def _windows_install(cmd: List[str], env: dict) -> str:
    cmd = [windowless(cmd[0])] + cmd[1:]
    path = startup_script()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(vbs_text(cmd, env), encoding="utf-8")
    subprocess.Popen(["wscript.exe", str(path)], close_fds=True)  # start it now too
    return f"startup script {path}"


def _windows_remove() -> bool:
    path = startup_script()
    if path.exists():
        path.unlink()
        return True
    return False


# ---------- public ----------

def installed() -> bool:
    if sys.platform == "darwin":
        return plist_path().exists()
    if os.name == "nt":
        return startup_script().exists()
    return unit_path().exists()


def running_as_service() -> bool:
    return os.environ.get(ENV_FLAG) == "1"


def install(port: int, archived: bool) -> int:
    exe = sys.executable
    if temporary_python(exe):
        print("This copy runs from a temporary folder (uvx or pipx run), so it cannot start on its own later.\n"
              "Install it first:  pipx install claude-session-hub  then run  claude-session-hub --autostart",
              file=sys.stderr)
        return 1
    cmd, env = command(port, archived, exe), environment()
    try:
        if sys.platform == "darwin":
            where = _mac_install(cmd, env)
        elif os.name == "nt":
            where = _windows_install(cmd, env)
        else:
            where = _linux_install(cmd, env)
    except (OSError, RuntimeError) as exc:
        print(f"Could not set up autostart: {exc}", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{port}/"
    print(f"Done. Claude Session Hub now starts on its own at login and stays on at {url}")
    print(f"  ({where})")
    if os.name != "nt":
        print("  If it stops, it is started again within 30 seconds.")
        print("  If a copy is already running in a terminal, this one takes over when you close it.")
    print("To undo:  claude-session-hub --no-autostart")
    if sys.platform == "darwin":
        print("Note: if some of your projects are in Desktop, Documents or Downloads, macOS may not let a\n"
              "background program read them. The page will say so, with how to allow it.")
    return 0


def remove() -> int:
    if sys.platform == "darwin":
        had = _mac_remove()
    elif os.name == "nt":
        had = _windows_remove()
    else:
        had = _linux_remove()
    if had:
        print("Autostart removed. Claude Session Hub no longer starts on its own.")
        if os.name == "nt":
            print("If it is running now, it stops at the next restart (or end pythonw.exe in Task Manager).")
    else:
        print("Autostart was not set up; nothing to remove.")
    return 0


# ---------- macOS privacy: folders a background program may not read ----------

PROTECTED = ("Desktop", "Documents", "Downloads")


def blocked_folders(folders) -> List[str]:
    """Protected folders (Desktop, Documents, Downloads) that hold sessions but cannot be read.

    Only on macOS, and only when running as a service: in a terminal the
    terminal's own permission applies, and macOS asks.
    """
    if sys.platform != "darwin" or not running_as_service():
        return []
    home = Path.home()
    out = []
    for name in PROTECTED:
        top = home / name
        used = any(str(f).startswith(str(top) + os.sep) or str(f) == str(top) for f in folders if f)
        if not used:
            continue
        try:
            os.listdir(top)
        except PermissionError:
            out.append(str(top))
        except OSError:
            pass
    return out

