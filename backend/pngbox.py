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


def _rr_xrange(w, h, r, y):
    """Rentang x terisi untuk rounded rect di baris y (0..h-1)."""
    xl, xr = 0, w
    if r:
        if y < r:
            dy = r - y - 0.5
            dx = max(0.0, (r * r - dy * dy) ** 0.5)
            xl = int(r - dx)
            xr = int(r + dx + 1)
        elif y >= h - r:
            dy = y - (h - r - 0.5)
            dx = max(0.0, (r * r - dy * dy) ** 0.5)
            xl = int(w - r - dx)
            xr = int(w - r + dx + 1)
    return xl, xr


def rounded_rect_border_png(path, w: int, h: int, radius: int,
                            fill: str, border: str, border_w: int = 2):
    """Rounded rect solid + border tepi dalam SATU shape (tanpa artefak sudut).

    Pixel di dalam rounded rect -> fill; di ring border_w tepi -> border;
    di luar -> transparan. Ukuran & radius dalam px output.
    """
    w = max(2, int(w))
    h = max(2, int(h))
    fr, fg, fb = _hex_rgb(fill)
    br, bg_, bb = _hex_rgb(border)
    bw = max(1, int(border_w))
    radius = max(bw, min(int(radius), w // 2, h // 2))
    iw, ih = w - 2 * bw, h - 2 * bw
    ir = max(1, radius - bw)
    rows = []
    for y in range(h):
        oxl, oxr = _rr_xrange(w, h, radius, y)
        iy = y - bw
        ixl = ixr = -1
        if 0 <= iy < ih:
            ixl, ixr = _rr_xrange(iw, ih, ir, iy)
        row = bytearray(b"\x00\x00\x00\x00" * w)
        for x in range(oxl, oxr):
            ix = x - bw
            inside = (iw > 0 and ih > 0 and 0 <= ix < iw and 0 <= iy < ih
                      and ixl <= ix < ixr)
            if inside:
                row[x * 4:x * 4 + 4] = bytes((fr, fg, fb, 255))
            else:
                row[x * 4:x * 4 + 4] = bytes((br, bg_, bb, 255))
        rows.append(b"\x00" + bytes(row))
    raw = b"".join(rows)
    png = (b"\x89PNG\r\n\x1a\n"
           + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
           + _chunk(b"IDAT", zlib.compress(raw, 6))
           + _chunk(b"IEND", b""))
    Path(path).write_bytes(png)
    return Path(path)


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


def _est_w(text: str, fs: int) -> float:
    """Estimasi lebar teks (em: kapital ~0.58, lain ~0.52) — mirror render._est_w."""
    caps = sum(1 for c in text if c.isupper() or not c.isalpha())
    return len(text) * fs * 0.52 + caps * fs * 0.06


def _wrap_est(txt: str, fs: int, max_w: float) -> list:
    """Pecah per kata selama estimasi lebar muat — tidak pernah potong kata."""
    words = (txt or "").split()
    lines, cur = [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if cur and _est_w(t, fs) > max_w:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines or [txt or ""]


def fit_title(title: str, width: int, font_size: int, max_lines: int = 3,
              min_size: int = 30, max_box_h: int = 10 ** 9) -> dict:
    """Ukuran font + baris judul yang muat: maks max_lines baris, tinggi kotak
    <= max_box_h, font tidak lebih kecil dari min_size (kalau tetap tidak
    muat -> baris dipotong di batas kata + elipsis)."""
    title = (title or "").strip()
    fs = max(int(font_size), int(min_size))
    while True:
        pad_x = round(fs * 1.0)
        pad_y = round(fs * 0.75)
        line_h = round(fs * 1.30)
        inner_w = max(40.0, width - 2 * pad_x)
        lines = _wrap_est(title, fs, inner_w)
        box_h = len(lines) * line_h + 2 * pad_y
        if (len(lines) <= max_lines and box_h <= max_box_h) or fs <= min_size:
            break
        fs = max(int(min_size), int(fs * 0.92))
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and _est_w(last + " …", fs) > inner_w:
            parts = last.rsplit(" ", 1)
            if len(parts) < 2:
                break
            last = parts[0]
        lines[-1] = (last + " …").strip()
        box_h = len(lines) * line_h + 2 * pad_y
    return {"tsize": fs, "lines": lines, "line_h": line_h, "box_h": box_h,
            "pad_x": pad_x, "pad_y": pad_y}
