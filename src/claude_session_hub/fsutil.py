"""Small file-system helpers that also behave on Windows."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile


def force_rmtree(path: str) -> None:
    """Delete a folder even when it holds read-only files (git objects on Windows)."""

    def retry(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except OSError:
            pass

    shutil.rmtree(path, onerror=retry)


class TempDir:
    """Like tempfile.TemporaryDirectory, but its cleanup survives read-only files."""

    def __init__(self, prefix: str = "tmp"):
        self.name = tempfile.mkdtemp(prefix=prefix)

    def cleanup(self) -> None:
        if os.path.isdir(self.name):
            force_rmtree(self.name)

    def __enter__(self) -> str:
        return self.name

    def __exit__(self, *exc) -> None:
        self.cleanup()
