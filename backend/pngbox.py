"""PNG RGBA minimal (stdlib) — rounded rectangle untuk kotak judul Template Frame."""
import struct
import zlib
from functools import lru_cache
from pathlib import Path


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _hex_rgb(color: str) -> tuple[int, int, int]:
    h = (color or "#FFFFFF").lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rounded_rect_rgba(w: int, h: int, radius: int, color: str, alpha: int = 250):
    """Baris RGBA (per baris) untuk rounded rect Solid; di luar = transparan."""
    r, g, b = _hex_rgb(color)
    radius = max(0, min(radius, w // 2, h // 2))
    r2 = radius * radius if radius else 0
    for y in range(h):
        # rentang x yang terisi pada baris y (perhitungkan sudut lengkung)
        xl, xr = 0, w
        if radius:
            if y < radius:
                dy = radius - y - 0.5
                dx = max(0.0, (r2 - dy * dy) ** 0.5)
                xl = int(radius - dx)
                xr = int(radius + dx + 1)
            elif y >= h - radius:
                dy = y - (h - radius - 0.5)
                dx = max(0.0, (r2 - dy * dy) ** 0.5)
                xl = int(w - radius - dx)
                xr = int(w - radius + dx + 1)
        row = bytearray(b"\x00\x00\x00\x00" * w)
        if xl < xr:
            px = bytes((r, g, b, alpha))
            row[xl * 4:xr * 4] = px * (xr - xl)
        yield bytes(row)


def rounded_rect_png(path, w: int, h: int, radius: int, color: str, alpha: int = 250):
    w = max(2, int(w) // 2 * 2)
    h = max(2, int(h) // 2 * 2)
    raw = b"".join(b"\x00" + row for row in rounded_rect_rgba(w, h, radius, color, alpha))
    png = (b"\x89PNG\r\n\x1a\n"
           + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
           + _chunk(b"IDAT", zlib.compress(raw, 6))
           + _chunk(b"IEND", b""))
    Path(path).write_bytes(png)
    return Path(path)


def box_metrics(title: str, width: int, font_size: int):
    """Estimasi jumlah baris & tinggi kotak judul (mirror rumus ASS wrap)."""
    pad_x = round(font_size * 1.0)
    pad_y = round(font_size * 0.75)
    line_h = round(font_size * 1.30)
    chars_per_line = max(8, int((width - 2 * pad_x) / max(1.0, font_size * 0.55)))
    n = max(1, -(-len(title) // chars_per_line))  # ceil
    box_h = n * line_h + 2 * pad_y
    return {"lines": n, "box_h": box_h, "line_h": line_h,
            "pad_x": pad_x, "pad_y": pad_y, "chars_per_line": chars_per_line}
