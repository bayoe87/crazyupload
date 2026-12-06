"""Template Frame 9:16 & preset branding channel — DB + DATA/assets (permanen)."""
import json
import re
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from config import DATA

ASSET = Path(__file__).resolve().parent
PKG_TEMPLATES = ASSET / "assets" / "templates"   # PNG bawaan yang di-commit
TPL_DIR = DATA / "assets" / "templates"          # PNG hasil upload/generate user

_ID = re.compile(r"^[0-9a-f]{32,40}$")
_BUILTIN_IDS = {
    "builtin-podcast": ("Podcast Neon", "podcast.png"),
    "builtin-comedy": ("Komedi Kuning-Oranye", "comedy.png"),
    "builtin-news": ("Breaking News Merah-Hitam", "news.png"),
    "builtin-luxury": ("Dark Luxury Hitam-Emas", "luxury.png"),
    "builtin-pastel": ("Estetik Pastel", "pastel.png"),
    "builtin-cyber": ("Gaming Cyber", "cyber.png"),
}
_BUILTIN_ORDER = ["builtin-podcast", "builtin-comedy", "builtin-news",
                  "builtin-luxury", "builtin-pastel", "builtin-cyber"]
_PREWARM_STARTED = False


def _rid() -> str:
    return uuid.uuid4().hex


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _template_row(tid: str) -> dict | None:
    if not isinstance(tid, str) or not _ID.match(tid):
        return None
    try:
        import db
        return db.one("SELECT * FROM frame_templates WHERE id=?", (tid,))
    except sqlite3.Error:
        return None


def _builtin_row(tid: str) -> dict | None:
    if tid not in _BUILTIN_IDS:
        return None
    name, fn = _BUILTIN_IDS[tid]
    return {"id": tid, "name": name, "file": fn, "builtin": 1,
            "created_at": "", "updated_at": ""}


def template_row(tid: str | None) -> dict | None:
    """Row template (bawaan maupun DB) atau None."""
    if not tid:
        return None
    b = _builtin_row(tid)
    if b:
        return b
    return _template_row(tid)


def template_path(tid: str | None) -> Path | None:
    """Path PNG template; bawaan dilayani langsung dari folder paket."""
    row = template_row(tid)
    if not row:
        return None
    if row.get("builtin"):
        p = PKG_TEMPLATES / row["file"]
        return p if p.is_file() else None
    p = TPL_DIR / row["file"]
    return p if p.is_file() else None


def list_templates() -> list[dict]:
    """Template bawaan (6) + buatan user, urut bawaan dulu."""
    out = [{**_builtin_row(t), "builtin": 1} for t in _BUILTIN_ORDER]
    try:
        import db
        rows = db.all_("SELECT * FROM frame_templates WHERE COALESCE(builtin,0)=0 ORDER BY created_at DESC")
    except sqlite3.Error:
        rows = []
    out.extend(rows)
    return out


def _to_png(src: Path, dst_no_ext: Path) -> Path:
    """Konversi gambar apa pun ke PNG via FFmpeg (maks 1600px lebar)."""
    from config import FFMPEG, NO_WINDOW
    dst = Path(str(dst_no_ext) + ".png")
    proc = __import__("subprocess").run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
         "-vf", "scale='min(1600,iw)':-2", str(dst)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, creationflags=NO_WINDOW,
    )
    if proc.returncode != 0 or not dst.is_file():
        raise RuntimeError((proc.stderr or "").strip()[:200] or "Gagal mengonversi gambar")
    return dst


def add_template(path: str, name: str | None = None) -> dict:
    """Simpan file gambar sebagai template baru (PNG di DATA/assets/templates)."""
    src = Path(path)
    if not src.is_file():
        raise FileNotFoundError("File gambar tidak ditemukan")
    if src.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        raise ValueError("Format harus PNG/JPG/WebP/BMP")
    TPL_DIR.mkdir(parents=True, exist_ok=True)
    tid = _rid()
    dst = _to_png(src, TPL_DIR / tid)
    label = (name or src.stem or "Template")[:60]
    row = {"id": tid, "name": label, "file": dst.name,
           "builtin": 0, "created_at": _now(), "updated_at": _now()}
    try:
        import db
        db.exec_("INSERT INTO frame_templates(id,name,file,builtin,created_at) VALUES(?,?,?,?,?)",
                 (tid, label, dst.name, 0, row["created_at"]))
    except sqlite3.Error as e:
        dst.unlink(missing_ok=True)
        raise RuntimeError(f"Gagal menyimpan template: {e}")
    return row


def generate_template(seed: int | None = None) -> dict:
    """Buat variasi template baru (tema acak + aksen acak) lalu simpan permanen."""
    import random
    import template_art
    TPL_DIR.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    key = rng.choice(template_art.BUILTIN_ORDER) if seed is None else template_art.BUILTIN_ORDER[seed % len(template_art.BUILTIN_ORDER)]
    theme_name = template_art.THEMES[key][0]
    tid = _rid()
    tmp = TPL_DIR / f".{tid}.tmp.png"
    p = template_art.render(key, seed=seed, path=tmp)
    final = TPL_DIR / f"{tid}.png"
    Path(p).replace(final)
    label = f"{theme_name} #{tid[:4].upper()}"
    row = {"id": tid, "name": label, "file": final.name,
           "builtin": 0, "created_at": _now(), "updated_at": _now()}
    try:
        import db
        db.exec_("INSERT INTO frame_templates(id,name,file,builtin,created_at) VALUES(?,?,?,?,?)",
                 (tid, label, final.name, 0, row["created_at"]))
    except sqlite3.Error as e:
        final.unlink(missing_ok=True)
        raise RuntimeError(f"Gagal menyimpan template: {e}")
    return row


def delete_template(tid: str) -> bool:
    row = _template_row(tid)
    if not row:
        return False  # bawaan tidak bisa dihapus
    try:
        import db
        db.exec_("DELETE FROM frame_templates WHERE id=?", (tid,))
    except sqlite3.Error:
        return False
    (TPL_DIR / row["file"]).unlink(missing_ok=True)
    return True


# ---------------- preset channel ----------------

def preset_row(pid: str | None) -> dict | None:
    if not pid or not _ID.match(pid):
        return None
    try:
        import db
        return db.one("SELECT * FROM channel_presets WHERE id=?", (pid,))
    except sqlite3.Error:
        return None


def preset_full(pid: str | None) -> dict:
    """Preset channel (row polos; logo sudah dihapus dari sistem)."""
    return preset_row(pid) or {}


def list_presets() -> list[dict]:
    try:
        import db
        return db.all_("SELECT * FROM channel_presets ORDER BY updated_at DESC")
    except sqlite3.Error:
        return []


def save_preset(pid: str | None, name: str, channel_name: str, source_text: str) -> dict:
    name = (name or "").strip()[:60]
    channel_name = (channel_name or "").strip()[:60]
    source_text = (source_text or "").strip()[:80]
    if pid and preset_row(pid):
        try:
            import db
            db.update("channel_presets", pid, {
                "name": name or channel_name or "Preset",
                "channel_name": channel_name,
                "source_text": source_text,
                "updated_at": _now(),
            })
            return preset_row(pid)
        except sqlite3.Error as e:
            raise RuntimeError(f"Gagal menyimpan preset: {e}")
    pid = pid if (pid and _ID.match(pid)) else _rid()
    now = _now()
    try:
        import db
        db.exec_("INSERT INTO channel_presets(id,name,channel_name,source_text,created_at,updated_at) "
                 "VALUES(?,?,?,?,?,?)",
                 (pid, name or channel_name or "Preset", channel_name, source_text, now, now))
    except sqlite3.Error as e:
        raise RuntimeError(f"Gagal menyimpan preset: {e}")
    return preset_row(pid)


def delete_preset(pid: str) -> bool:
    row = preset_row(pid)
    if not row:
        return False
    try:
        import db
        db.exec_("DELETE FROM channel_presets WHERE id=?", (pid,))
    except sqlite3.Error:
        return False
    return True


def prewarm():
    """Pastikan folder aset & tabel siap; tidak membuat gambar (bawaan = file paket)."""
    TPL_DIR.mkdir(parents=True, exist_ok=True)
