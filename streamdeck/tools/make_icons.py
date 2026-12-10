"""Draws the plugin's PNG icons with the standard library only (run: python3 tools/make_icons.py)."""
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "io.github.lolloi.sessionhub.sdPlugin" / "imgs"


def png(path, size, draw):
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            row += bytes(draw((x + 0.5) / size, (y + 0.5) / size))
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    head = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def hexrgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def dots(colors, bg=None, white=False):
    """Three stacked rounded bars (a session list); colors top to bottom."""
    def draw(u, v):
        for i, col in enumerate(colors):
            top = 0.16 + i * 0.25
            if 0.14 <= u <= 0.86 and top <= v <= top + 0.18:
                r, g, b = (255, 255, 255) if white else hexrgb(col)
                return (r, g, b, 255)
        if bg:
            return (*hexrgb(bg), 255)
        return (0, 0, 0, 0)
    return draw


def big(color, bg):
    """A filled circle on a square: the 'waiting' key."""
    def draw(u, v):
        if (u - 0.5) ** 2 + (v - 0.5) ** 2 <= 0.3 ** 2:
            return (*hexrgb(color), 255)
        return (*hexrgb(bg), 255)
    return draw


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    trio = ["#f2b705", "#2f6fde", "#1f7a4d"]
    for name, size, draw in [
        ("plugin", 144, dots(trio, bg="#111111")),
        ("plugin@2x", 288, dots(trio, bg="#111111")),
        ("category", 28, dots(trio, white=True)),
        ("category@2x", 56, dots(trio, white=True)),
        ("session", 20, dots(trio, white=True)),
        ("session@2x", 40, dots(trio, white=True)),
        ("waiting", 20, dots(["#ffffff"] * 3, white=True)),
        ("waiting@2x", 40, dots(["#ffffff"] * 3, white=True)),
        ("session-key", 72, dots(trio, bg="#222222")),
        ("session-key@2x", 144, dots(trio, bg="#222222")),
        ("waiting-key", 72, big("#f2b705", "#222222")),
        ("waiting-key@2x", 144, big("#f2b705", "#222222")),
    ]:
        png(OUT / f"{name}.png", size, draw)


if __name__ == "__main__":
    main()
