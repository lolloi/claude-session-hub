"""Builds dist/io.github.lolloi.sessionhub.streamDeckPlugin (a zip of the .sdPlugin folder).

Double-clicking that file installs the plugin in the Stream Deck app.
"""
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
FOLDER = HERE / "io.github.lolloi.sessionhub.sdPlugin"
OUT = HERE / "dist" / "io.github.lolloi.sessionhub.streamDeckPlugin"


def main():
    OUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(FOLDER.rglob("*")):
            if path.is_file() and path.name != ".DS_Store":
                z.write(path, Path(FOLDER.name) / path.relative_to(FOLDER))
    print(OUT)


if __name__ == "__main__":
    main()
