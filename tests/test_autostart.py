import os
import plistlib
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from claude_session_hub import autostart
from claude_session_hub.fsutil import TempDir


class CommandTests(unittest.TestCase):
    def test_command_runs_the_module_without_opening_a_browser(self):
        cmd = autostart.command(4777, False, "/venv/bin/python")
        self.assertEqual(cmd, ["/venv/bin/python", "-m", "claude_session_hub", "--no-open", "--port", "4777"])
        self.assertIn("--archived", autostart.command(4778, True, "py"))

    def test_temporary_interpreters_are_refused(self):
        self.assertTrue(autostart.temporary_python("/Users/a/.cache/uv/archive-v0/abc/bin/python"))
        self.assertTrue(autostart.temporary_python(r"C:\Users\a\AppData\Local\Temp\x\python.exe"))
        self.assertFalse(autostart.temporary_python("/Users/a/.local/pipx/venvs/claude-session-hub/bin/python"))

    def test_environment_marks_the_service_and_keeps_path(self):
        env = autostart.environment()
        self.assertEqual(env[autostart.ENV_FLAG], "1")
        self.assertIn("PATH", env)


class FileTests(unittest.TestCase):
    cmd = ["/a b/python", "-m", "claude_session_hub", "--no-open", "--port", "4777"]
    env = {"PATH": "/usr/bin:/bin", autostart.ENV_FLAG: "1"}

    def test_plist_is_valid_and_restarts(self):
        data = plistlib.loads(autostart.plist_text(self.cmd, self.env, Path("/tmp/log & x")).encode())
        self.assertEqual(data["Label"], autostart.LABEL)
        self.assertEqual(data["ProgramArguments"], self.cmd)
        self.assertTrue(data["RunAtLoad"])
        self.assertTrue(data["KeepAlive"])
        self.assertEqual(data["EnvironmentVariables"], self.env)
        self.assertEqual(data["StandardOutPath"], str(Path("/tmp/log & x")))

    def test_systemd_unit_quotes_paths_with_spaces(self):
        text = autostart.unit_text(self.cmd, self.env)
        self.assertIn('ExecStart="/a b/python" "-m" "claude_session_hub"', text)
        self.assertIn("Restart=always", text)
        self.assertIn(f'Environment="{autostart.ENV_FLAG}=1"', text)

    def test_vbs_runs_hidden(self):
        text = autostart.vbs_text(['C:\\Py\\pythonw.exe', "-m", "claude_session_hub"], {"A": 'say "hi"'})
        self.assertIn(', 0, False', text)
        self.assertIn('env("A") = "say ""hi"""', text)


class InstallTests(unittest.TestCase):
    def test_refuses_a_temporary_python(self):
        with mock.patch.object(sys, "executable", "/home/a/.cache/uv/archive-v0/x/bin/python"), \
                mock.patch("sys.stderr"):
            self.assertEqual(autostart.install(4777, False), 1)

    @unittest.skipUnless(sys.platform == "darwin", "macOS LaunchAgent")
    def test_mac_install_and_remove(self):
        calls = []

        def fake(args, **kw):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with TempDir() as home, mock.patch.object(Path, "home", return_value=Path(home)), \
                mock.patch("subprocess.run", side_effect=fake), mock.patch("builtins.print"):
            self.assertFalse(autostart.installed())
            self.assertEqual(autostart.install(4777, False), 0)
            self.assertTrue(autostart.installed())
            self.assertTrue(any(c[:2] == ["launchctl", "bootstrap"] for c in calls))
            autostart.remove()
            self.assertFalse(autostart.installed())

    @unittest.skipUnless(sys.platform.startswith("linux"), "systemd user service")
    def test_linux_install_and_remove(self):
        def fake(args, **kw):
            return subprocess.CompletedProcess(args, 0, "", "")

        with TempDir() as home, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home, "XDG_STATE_HOME": home}), \
                mock.patch("subprocess.run", side_effect=fake), mock.patch("builtins.print"):
            self.assertEqual(autostart.install(4777, False), 0)
            self.assertTrue(autostart.unit_path().exists())
            autostart.remove()
            self.assertFalse(autostart.unit_path().exists())

    @unittest.skipUnless(os.name == "nt", "Windows Startup folder")
    def test_windows_install_and_remove(self):
        with TempDir() as appdata, mock.patch.dict(os.environ, {"APPDATA": appdata}), \
                mock.patch("subprocess.Popen"), mock.patch("builtins.print"):
            self.assertEqual(autostart.install(4777, False), 0)
            self.assertTrue(autostart.startup_script().exists())
            autostart.remove()
            self.assertFalse(autostart.startup_script().exists())


class BlockedFolderTests(unittest.TestCase):
    def test_nothing_reported_outside_the_service(self):
        with mock.patch.dict(os.environ, {autostart.ENV_FLAG: ""}):
            self.assertEqual(autostart.blocked_folders([str(Path.home() / "Desktop" / "x")]), [])

    @unittest.skipUnless(sys.platform == "darwin", "macOS privacy")
    def test_unreadable_desktop_is_reported_only_if_a_session_uses_it(self):
        desk = str(Path.home() / "Desktop")
        with mock.patch.dict(os.environ, {autostart.ENV_FLAG: "1"}), \
                mock.patch("os.listdir", side_effect=PermissionError):
            self.assertEqual(autostart.blocked_folders([desk + "/proj"]), [desk])
            self.assertEqual(autostart.blocked_folders(["/Users/x/code/proj"]), [])


if __name__ == "__main__":
    unittest.main()
