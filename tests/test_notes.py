"""Handoff note detection tests with fake files."""

import unittest
from pathlib import Path

from claude_session_hub.fsutil import TempDir
from claude_session_hub.notes import NoteFinder, preview, refs_from_tool_use


class RefsTests(unittest.TestCase):
    def test_write_and_edit(self):
        self.assertEqual(refs_from_tool_use("Write", {"file_path": "/a/handoff.md"}), ["/a/handoff.md"])
        self.assertEqual(refs_from_tool_use("Edit", {"file_path": "/a/x.py"}), [])

    def test_shell_writes_count(self):
        cmd = "python3 - <<'EOF'\nopen('/n/handoff_api.md','w').write(x)\nEOF"
        self.assertEqual(refs_from_tool_use("Bash", {"command": cmd}), ["/n/handoff_api.md"])
        self.assertEqual(refs_from_tool_use("Bash", {"command": 'cp "$N/notes_ui.md" "$N/notes_ui.old.md"'}),
                         ["notes_ui.md", "notes_ui.old.md"])

    def test_shell_reads_do_not_count(self):
        self.assertEqual(refs_from_tool_use("Bash", {"command": "sed -n 1,40p notes_ui.md"}), [])
        self.assertEqual(refs_from_tool_use("Bash", {"command": "grep x notes_ui.md 2>/dev/null"}), [])
        self.assertEqual(refs_from_tool_use("Read", {"file_path": "/a/handoff.md"}), [])


class FinderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.root = Path(self.tmp.name) / "side-session-notes"
        (self.root / "group").mkdir(parents=True)
        self.note = self.root / "group" / "handoff_ui.md"
        self.note.write_text("# Handoff from UI\n\n**State:** nothing running.\nNext: the `chart`.\n", encoding="utf-8")
        self.other = Path(self.tmp.name) / "repo" / "README.md"
        self.other.parent.mkdir()
        self.other.write_text("# Readme\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_most_written_note_wins(self):
        f = NoteFinder(self.root)
        old = self.root / "group" / "handoff_ui.old.md"
        old.write_text("old", encoding="utf-8")
        picked = f.pick(["handoff_ui.md", "handoff_ui.md", str(old)])
        self.assertEqual(picked, self.note)

    def test_files_outside_notes_need_a_note_name(self):
        f = NoteFinder(self.root)
        self.assertIsNone(f.pick([str(self.other)]))
        notes = Path(self.tmp.name) / "repo" / "NOTES.md"
        notes.write_text("x", encoding="utf-8")
        self.assertEqual(f.pick([str(notes)]), notes)

    def test_missing_files_are_skipped(self):
        self.assertIsNone(NoteFinder(self.root).pick(["gone.md", "/nowhere/handoff.md"]))

    def test_preview(self):
        p = preview(self.note)
        self.assertEqual(p["title"], "Handoff from UI")
        self.assertEqual(p["preview"], "State: nothing running. Next: the chart.")
        self.assertEqual(p["name"], "handoff_ui.md")


if __name__ == "__main__":
    unittest.main()
