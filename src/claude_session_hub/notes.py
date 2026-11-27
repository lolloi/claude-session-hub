"""Find each session's handoff note: the Markdown file it keeps writing for whoever comes next.

A session's note is the note-like ``.md`` file it wrote most often (with Write/Edit,
or from the shell: redirects, cp, sed -i, Python...). Two kinds of files count:

* any ``.md`` inside the Claude desktop app's shared notes folder
  (``side-session-notes``), where Code sessions leave notes for each other;
* elsewhere, ``.md`` files whose name says they are notes
  (handoff, notes, progress, status, journal, next steps...).

Plain reads never count. The note shown is the file as it is now on disk.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Iterable, Optional

from . import sessions as S

NOTE_NAME = re.compile(r"(hand-?off|handover|passaggio|notes?|progress|status|journal|diary|next[-_ ]?steps|context|todo)",
                       re.I)
SHELL_WRITE = re.compile(
    r"(?<![0-9&])>(?!\s*/dev/null)(?!&)|\btee\b|\bcp\b|\bmv\b|sed -i|write_text|\.write\(|open\([^)]*['\"][wa]"
)
MD_NAME = re.compile(r"[\w.\-]+\.md\b")
MD_PATH = re.compile(r"(?<![\w$}.])(?:~/|/)[^\s'\"`;|&<>]*\.md\b")
PREVIEW_CHARS = 320
MAX_NOTE_BYTES = 512 * 1024


def side_notes_dir() -> Optional[Path]:
    desktop = S.desktop_sessions_dir()
    if not desktop:
        return None
    path = desktop.parent / "side-session-notes"
    return path if path.is_dir() else None


def refs_from_tool_use(name: str, inp: dict) -> list:
    """Note-file references a tool call writes to: absolute paths or bare file names."""
    if name in ("Write", "Edit", "MultiEdit"):
        fp = str(inp.get("file_path") or "")
        return [fp] if fp.endswith(".md") else []
    if name == "Bash":
        cmd = str(inp.get("command") or "")
        if ".md" not in cmd or not SHELL_WRITE.search(cmd):
            return []
        paths = set(MD_PATH.findall(cmd))
        names = {n for n in MD_NAME.findall(cmd) if not any(p.endswith("/" + n) for p in paths)}
        return sorted(paths) + sorted(names)
    return []


class NoteFinder:
    """Turns references into real files on disk."""

    def __init__(self, notes_root: Optional[Path] = None):
        self.root = notes_root if notes_root is not None else side_notes_dir()
        self.by_name: dict = {}
        if self.root and self.root.is_dir():
            for p in self.root.glob("**/*.md"):
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                old = self.by_name.get(p.name)
                if old is None or mtime > old[1]:
                    self.by_name[p.name] = (p, mtime)

    def in_notes_root(self, path: Path) -> bool:
        if not self.root:
            return False
        try:
            path.resolve().relative_to(self.root.resolve())
            return True
        except ValueError:
            return False

    def resolve(self, ref: str) -> Optional[Path]:
        if "/" in ref or "\\" in ref:  # a path (Windows ones use backslashes)
            path = Path(ref).expanduser()
            if not path.is_file():
                return None
            if self.in_notes_root(path) or NOTE_NAME.search(path.name):
                return path
            return None
        hit = self.by_name.get(ref)
        return hit[0] if hit else None

    def pick(self, refs: Iterable[str]) -> Optional[Path]:
        counts = Counter()
        for ref in refs:
            path = self.resolve(ref)
            if path:
                counts[str(path)] += 1
        if not counts:
            return None
        return Path(counts.most_common(1)[0][0])


def preview(path: Path) -> dict:
    """Name, modification time and the first lines of a note."""
    try:
        st = path.stat()
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(8192)
    except OSError:
        return {}
    lines = [ln.strip() for ln in head.splitlines() if ln.strip()]
    title = re.sub(r"\*{1,3}|`|__", "", lines[0].lstrip("# ")).strip() if lines else ""
    text = ""
    for ln in lines[1:]:
        text = (text + " " + re.sub(r"\*{1,3}|`|__", "", ln.lstrip("#>-* ")).strip()).strip()
        if len(text) >= PREVIEW_CHARS:
            break
    if len(text) > PREVIEW_CHARS:
        text = text[:PREVIEW_CHARS].rsplit(" ", 1)[0] + "…"
    return {"path": str(path), "name": path.name, "modified": st.st_mtime, "title": title, "preview": text,
            "size": st.st_size}


def read_note(path: Path) -> str:
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        text = fh.read(MAX_NOTE_BYTES)
    if path.stat().st_size > MAX_NOTE_BYTES:
        text += "\n\n… (note truncated)"
    return text
