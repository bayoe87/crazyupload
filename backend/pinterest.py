"""Import background template dari Pinterest: link pin & pencarian gambar web.

- Link pin  : scrape halaman pin → URL i.pinimg.com resolusi tertinggi.
- Galeri    : Bing Images (sering memuat pinimg.com/originals) karena hasil
              pencarian Pinterest dirender via JS dan tidak bisa di-scrape.
- Hasil di-cover-crop ke 1080x1920 PNG lalu didaftarkan sebagai frame_templates.
"""
import html as _html
import re
import urllib.parse
import urllib.request
from pathlib import Path

from config import DATA, FFMPEG, NO_WINDOW

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
TPL_DIR = DATA / "assets" / "templates"
_MAX_BYTES = 25 * 1024 * 1024

_PIN_IMG = re.compile(
    r"https://i\.pinimg\.com/(originals|736x|1200x|600x|474x|236x)/"
    r"([0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]+\.(?:jpg|jpeg|png|webp))", re.I)
_PIN_PAGE = re.compile(r"pinterest\.[^/]+/(?:[^\"'<>]*?/)?pin/(\d+)", re.I)
_MURL = re.compile(r'"murl"\s*:\s*"(https?://[^"]+?\.(?:jpg|jpeg|png|webp)[^"]*)"', re.I)
_PURL = re.compile(r'"purl"\s*:\s*"(https?://[^"]+?)"', re.I)


def _get(url: str, timeout: int = 25, max_bytes: int = _MAX_BYTES) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,image/avif,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise RuntimeError("Berkas terlalu besar")
    return data


def _pin_candidates(html_text: str) -> list[str]:
    """URL gambar pin, terbaik dulu (originals > 736x > dst)."""
    best = {}
    rank = {"originals": 0, "736x": 1, "1200x": 1, "600x": 2, "474x": 3, "236x": 4}
    for size, rest in _PIN_IMG.findall(html_text):
        key = rest.lower()
        url = f"https://i.pinimg.com/{size}/{rest}"
        if key not in best or rank.get(size.lower(), 9) < rank.get(best[key][0], 9):
            best[key] = (size.lower(), url)
    return [u for _s, u in sorted(best.values(), key=lambda t: rank.get(t[0], 9))]


def pin_image_url(pin_url: str) -> str:
    """Ambil URL gambar resolusi tertinggi dari halaman pin Pinterest."""
    m = _PIN_PAGE.search(pin_url or "")
    if not m:
        raise ValueError("Link bukan URL pin Pinterest yang valid "
                         "(contoh: https://id.pinterest.com/pin/123456789/)")
    canon = f"https://www.pinterest.com/pin/{m.group(1)}/"
    try:
        page = _get(canon, timeout=30).decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Gagal membuka halaman pin: {e}") from None
    cands = _pin_candidates(page)
    if not cands:
        raise RuntimeError("Gambar pin tidak ditemukan — pin mungkin dihapus atau privat.")
    return cands[0]


def search_images(query: str, limit: int = 24) -> list[dict]:
    """Cari gambar web (Bing Images — sering menyertakan pinimg.com/originals)."""
    q = (query or "").strip()
    if not q:
        raise ValueError("Kata kunci pencarian kosong")
    url = "https://www.bing.com/images/search?q=" + urllib.parse.quote(q) + "&form=HDRSC2&first=1"
    try:
        page = _html.unescape(_get(url, timeout=30).decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Pencarian gagal: {e}") from None
    seen, out = set(), []
    for m in _MURL.finditer(page):
        u = m.group(1).replace("&amp;", "&")
        if u in seen or not re.search(r"\.(jpe?g|png|webp)(\?|$)", u, re.I):
            continue
        seen.add(u)
        out.append({"image": u})
        if len(out) >= limit:
            break
    if not out:
        raise RuntimeError("Tidak ada hasil gambar untuk kata kunci itu.")
    return out


def _cover_1080x1920(src: Path, dst: Path):
    """Cover-crop gambar apa pun ke PNG 1080x1920."""
    proc = __import__("subprocess").run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
         "-vf", "scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                "crop=1080:1920",
         "-frames:v", "1", str(dst)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, creationflags=NO_WINDOW,
    )
    if proc.returncode != 0 or not dst.is_file():
        raise RuntimeError((proc.stderr or "").strip()[:200] or "Gagal memproses gambar")


def _register_png(png_path: Path, name: str) -> dict:
    """Daftarkan PNG 1080x1920 sebagai frame_templates row baru."""
    import uuid
    import db
    import time
    TPL_DIR.mkdir(parents=True, exist_ok=True)
    tid = uuid.uuid4().hex
    dst = TPL_DIR / f"{tid}.png"
    dst.write_bytes(png_path.read_bytes())
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    label = (name or "Template Pinterest")[:60]
    try:
        db.exec_("INSERT INTO frame_templates(id,name,file,builtin,created_at) VALUES(?,?,?,?,?)",
                 (tid, label, dst.name, 0, now))
    except Exception:
        dst.unlink(missing_ok=True)
        raise
    return {"id": tid, "name": label, "file": dst.name, "builtin": 0,
            "created_at": now, "updated_at": now}


def image_to_template(img_url: str, name: str | None = None,
                      work_dir: Path | None = None) -> dict:
    """Unduh URL gambar → cover-crop 1080x1920 → simpan sebagai template."""
    u = (img_url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        raise ValueError("URL gambar tidak valid")
    import os
    import tempfile
    fd, tmpname = tempfile.mkstemp(suffix=".img", prefix="pin_")
    os.close(fd)
    tmp = Path(tmpname)
    png = tmp.with_suffix(".png")
    try:
        tmp.write_bytes(_get(u))
        _cover_1080x1920(tmp, png)
        row = _register_png(png, name or "Template Pinterest")
    finally:
        tmp.unlink(missing_ok=True)
        png.unlink(missing_ok=True)
    return row


def pin_to_template(pin_url: str) -> dict:
    """Ambil gambar resolusi tertinggi dari pin lalu simpan sebagai template."""
    img = pin_image_url(pin_url)
    return image_to_template(img, name="Template Pinterest")
