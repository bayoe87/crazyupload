"""Generator gambar template background 9:16 (1080x1920 PNG) murni stdlib.

Tidak butuh Pillow: PNG ditulis langsung via zlib+struct. Mendukung gradien
vertikal 2/3 warna, glow radial, grid, titik pola, dan blok warna — cukup untuk
tema Podcast Neon, Komedi, Breaking News, Dark Luxury, Pastel, dan Gaming Cyber.
"""
import math
import random
import struct
import zlib
from pathlib import Path

W, H = 1080, 1920


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_png(path, w: int, h: int, rows):
    raw = b"".join(b"\x00" + (bytes(r) if not isinstance(r, (bytes, bytearray)) else r) for r in rows)
    png = (b"\x89PNG\r\n\x1a\n"
           + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + _chunk(b"IDAT", zlib.compress(raw, 6))
           + _chunk(b"IEND", b""))
    Path(path).write_bytes(png)


def _solid(w, rgb):
    return bytearray(bytes(rgb) * w)


def _lerp(a, b, t):
    return tuple(max(0, min(255, round(a[i] + (b[i] - a[i]) * t))) for i in range(3))


def _vgrad(w, h, stops):
    """Gradien vertikal multi-stop. stops = [(pos 0..1, (r,g,b)), ...]."""
    rows = []
    for y in range(h):
        t = y / max(1, h - 1)
        for i in range(len(stops) - 1):
            p0, c0 = stops[i]
            p1, c1 = stops[i + 1]
            if p0 <= t <= p1 or i == len(stops) - 2:
                f = 0.0 if p1 == p0 else (t - p0) / (p1 - p0)
                rows.append(_solid(w, _lerp(c0, c1, max(0.0, min(1.0, f)))))
                break
    return rows


def _rect(rows, x0, y0, x1, y1, rgb, alpha=1.0):
    """Blok solid dengan alpha blend di atas rows (bytearray per baris)."""
    x0, x1 = max(0, int(x0)), min(W, int(x1))
    y0, y1 = max(0, int(y0)), min(H, int(y1))
    if x1 <= x0 or y1 <= y0:
        return
    inv = 1.0 - alpha
    for y in range(y0, y1):
        row = rows[y]
        for x in range(x0, x1):
            i = x * 3
            row[i] = round(row[i] * inv + rgb[0] * alpha)
            row[i + 1] = round(row[i + 1] * inv + rgb[1] * alpha)
            row[i + 2] = round(row[i + 2] * inv + rgb[2] * alpha)


def _circle(rows, cx, cy, r, rgb, alpha=0.35, power=2.0):
    """Glow radial: warna memudar dari pusat ke tepi (alpha * (1-d/r)^power)."""
    x0, x1 = max(0, int(cx - r)), min(W, int(cx + r) + 1)
    y0, y1 = max(0, int(cy - r)), min(H, int(cy + r) + 1)
    r2 = r * r
    for y in range(y0, y1):
        dy = y - cy
        row = rows[y]
        for x in range(x0, x1):
            dx = x - cx
            d2 = dx * dx + dy * dy
            if d2 >= r2:
                continue
            d = math.sqrt(d2) / r
            a = alpha * max(0.0, 1.0 - d) ** power
            if a <= 0.01:
                continue
            i = x * 3
            inv = 1.0 - a
            row[i] = round(row[i] * inv + rgb[0] * a)
            row[i + 1] = round(row[i + 1] * inv + rgb[1] * a)
            row[i + 2] = round(row[i + 2] * inv + rgb[2] * a)


def _hline(rows, y, thick, rgb, alpha=1.0):
    _rect(rows, 0, y, W, y + thick, rgb, alpha)


def _dots(rows, x0, y0, x1, y1, gap, rad, rgb, alpha=0.5):
    y = y0
    while y < y1:
        x = x0
        while x < x1:
            _circle(rows, x, y, rad, rgb, alpha, 1.0)
            x += gap
        y += gap


def _frame(rows, inset, thick, rgb, alpha=0.8):
    _rect(rows, inset, inset, W - inset, inset + thick, rgb, alpha)
    _rect(rows, inset, H - inset - thick, W - inset, H - inset, rgb, alpha)
    _rect(rows, inset, inset, inset + thick, H - inset, rgb, alpha)
    _rect(rows, W - inset - thick, inset, W - inset, H - inset, rgb, alpha)


# ---------------- tema bawaan ----------------

def _podcast(rng):
    rows = _vgrad(W, H, [(0.0, (22, 8, 46)), (0.55, (64, 12, 84)), (1.0, (30, 6, 40))])
    c1 = tuple(max(0, min(255, v + rng.randint(-30, 30))) for v in (0, 220, 255))
    c2 = tuple(max(0, min(255, v + rng.randint(-30, 30))) for v in (255, 60, 150))
    _circle(rows, rng.randint(120, 320), rng.randint(240, 460), rng.randint(360, 520), c1, 0.38)
    _circle(rows, rng.randint(760, 960), rng.randint(1450, 1700), rng.randint(340, 480), c2, 0.32)
    _frame(rows, 26, 4, c1, 0.55)
    return rows


def _comedy(rng):
    rows = _vgrad(W, H, [(0.0, (255, 205, 60)), (1.0, (255, 110, 20))])
    dk = tuple(max(0, min(255, v + rng.randint(-25, 25))) for v in (200, 90, 10))
    lt = tuple(max(0, min(255, v + rng.randint(-25, 25))) for v in (255, 240, 180))
    _dots(rows, 40, H // 2, W - 40, H - 120, 56, 9, dk, 0.5)
    _hline(rows, 0, 120, (30, 20, 10), 0.92)
    _hline(rows, 120, 14, lt, 0.95)
    _hline(rows, H - 150, 14, lt, 0.95)
    _hline(rows, H - 136, 120, (30, 20, 10), 0.92)
    return rows


def _news(rng):
    rows = _vgrad(W, H, [(0.0, (10, 6, 8)), (1.0, (58, 8, 12))])
    red = tuple(max(0, min(255, v + rng.randint(-20, 20))) for v in (215, 32, 44))
    _rect(rows, 0, 640, W, 800, red, 0.96)
    _hline(rows, 800, 10, (240, 240, 240), 0.9)
    _rect(rows, 0, 0, 200, 200, red, 0.9)
    _rect(rows, W - 200, 0, W, 200, red, 0.9)
    _rect(rows, 0, H - 200, 200, H, red, 0.9)
    _rect(rows, W - 200, H - 200, W, H, red, 0.9)
    _circle(rows, W // 2, 300, 300, (255, 255, 255), 0.05)
    return rows


def _luxury(rng):
    gold = tuple(max(0, min(255, v + rng.randint(-18, 18))) for v in (212, 175, 55))
    rows = _vgrad(W, H, [(0.0, (6, 5, 4)), (0.6, (24, 17, 8)), (1.0, (10, 8, 5))])
    _circle(rows, W // 2, 420, 260, gold, 0.16, 1.6)
    _frame(rows, 34, 3, gold, 0.65)
    _frame(rows, 52, 1, gold, 0.3)
    _hline(rows, 1180, 2, gold, 0.4)
    _hline(rows, 1220, 2, gold, 0.4)
    return rows


def _pastel(rng):
    rows = _vgrad(W, H, [(0.0, (255, 190, 220)), (0.5, (222, 190, 255)), (1.0, (175, 240, 215))])
    for cx, cy, r, a in ((rng.randint(150, 350), rng.randint(300, 600), rng.randint(280, 420), 0.4),
                         (rng.randint(700, 950), rng.randint(1200, 1500), rng.randint(300, 460), 0.35),
                         (rng.randint(400, 700), rng.randint(800, 1100), rng.randint(200, 320), 0.3)):
        _circle(rows, cx, cy, r, (255, 255, 255), a, 1.8)
    return rows


def _cyber(rng):
    rows = _vgrad(W, H, [(0.0, (4, 8, 22)), (1.0, (10, 22, 56))])
    cyan = tuple(max(0, min(255, v + rng.randint(-20, 20))) for v in (0, 235, 255))
    mag = tuple(max(0, min(255, v + rng.randint(-20, 20))) for v in (255, 60, 200))
    gap = 96
    for x in range(0, W, gap):
        _rect(rows, x, 0, x + 2, H, cyan, 0.16)
    for y in range(0, H, gap):
        _hline(rows, y, 2, cyan, 0.16)
    _circle(rows, rng.randint(150, 300), H - rng.randint(250, 450), rng.randint(320, 460), cyan, 0.3)
    _circle(rows, W - rng.randint(150, 320), rng.randint(250, 450), rng.randint(280, 420), mag, 0.26)
    _frame(rows, 20, 3, cyan, 0.5)
    return rows


THEMES = {
    "podcast": ("Podcast Neon", _podcast),
    "comedy": ("Komedi Kuning-Oranye", _comedy),
    "news": ("Breaking News Merah-Hitam", _news),
    "luxury": ("Dark Luxury Hitam-Emas", _luxury),
    "pastel": ("Estetik Pastel", _pastel),
    "cyber": ("Gaming Cyber", _cyber),
}
BUILTIN_ORDER = ["podcast", "comedy", "news", "luxury", "pastel", "cyber"]


def render(key: str, seed: int | None = None, path=None):
    """Render satu tema ke PNG. key: tema atau None (acak). Kembalikan path file."""
    rng = random.Random(seed if seed is not None else random.randrange(1 << 30))
    if key is None or key not in THEMES:
        key = rng.choice(BUILTIN_ORDER)
    name, fn = THEMES[key]
    rows = fn(rng)
    if path is None:
        import tempfile
        path = Path(tempfile.mktemp(suffix=".png", prefix=f"tpl_{key}_"))
    write_png(path, W, H, rows)
    return path
