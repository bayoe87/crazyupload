"""Template Frame 9:16 & preset branding channel — DB + DATA/assets (permanen).

Template latar berasal dari dua sumber:
- Koleksi bawaan: PNG/JPG di backend/assets/templates/ (manifest.json) — read-only.
- Template user: upload/generate manual di DATA/assets/templates + tabel frame_templates.
"""
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

from config import DATA

ASSET = Path(__file__).resolve().parent
PKG_TEMPLATES = ASSET / "assets" / "templates"   # koleksi bawaan (manifest.json)
TPL_DIR = DATA / "assets" / "templates"          # PNG/JPG hasil upload user

_ID = re.compile(r"^[0-9a-f]{32,40}$")
_COLL_ID = re.compile(r"^coll-\d{2,3}$")


def _rid() -> str:
    return uuid.uuid4().hex


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _collection() -> list[dict]:
    """Template bawaan dari paket (manifest.json). Di-cache per proses."""
    mf = PKG_TEMPLATES / "manifest.json"
    if not mf.is_file():
        return []
    try:
        rows = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    out = []
    for r in rows:
        f = PKG_TEMPLATES / str(r.get("file") or "")
        if f.is_file() and _COLL_ID.match(str(r.get("id") or "")):
            out.append({"id": r["id"], "name": str(r.get("name") or r["id"])[:60],
                        "file": r["file"], "builtin": 1,
                        "created_at": "", "updated_at": ""})
    return out


def _template_row(tid: str) -> dict | None:
    if not isinstance(tid, str) or not _ID.match(tid):
        return None
    try:
        import db
        return db.one("SELECT * FROM frame_templates WHERE id=?", (tid,))
    except sqlite3.Error:
        return None


def template_row(tid: str | None) -> dict | None:
    """Row template (koleksi bawaan maupun DB) atau None."""
    if not tid:
        return None
    for r in _collection():
        if r["id"] == tid:
            return r
    return _template_row(tid)


def template_path(tid: str | None) -> Path | None:
    """Path file template; koleksi dilayani langsung dari folder paket."""
    row = template_row(tid)
    if not row:
        return None
    base = PKG_TEMPLATES if row.get("builtin") else TPL_DIR
    p = base / row["file"]
    return p if p.is_file() else None


def list_templates() -> list[dict]:
    """Koleksi bawaan dulu, lalu template buatan user."""
    out = _collection()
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


def delete_template(tid: str) -> bool:
    row = _template_row(tid)  # koleksi bawaan tidak punya row DB → tidak bisa dihapus
    if not row:
        return False
    try:
        import db
        db.exec_("DELETE FROM frame_templates WHERE id=?", (tid,))
    except sqlite3.Error:
        return False
    (TPL_DIR / row["file"]).unlink(missing_ok=True)
    return True


# ---------------- template universal 9:16 (E:\Template Universal) ----------------

_UNI_CANDIDATES = [
    Path(os.environ.get("KLIPKU_UNIVERSAL_DIR", "")) if os.environ.get("KLIPKU_UNIVERSAL_DIR") else None,
    Path(r"E:\Template Universal"),
    ASSET / "assets" / "universal",
]
_UNI_EXT = {".png", ".jpg", ".jpeg", ".webp"}


def _universal_dir() -> Path:
    for c in _UNI_CANDIDATES:
        if c and c.is_dir():
            return c
    return _UNI_CANDIDATES[-1]


UNIVERSAL = _universal_dir()


def universal_list() -> list[dict]:
    """Template Universal (frame 9:16 dengan ikon medsos) dari folder template."""
    out = []
    d = _universal_dir()
    if d.is_dir():
        for p in sorted(d.iterdir(), key=lambda x: x.name.lower()):
            if p.suffix.lower() in _UNI_EXT and p.is_file():
                try:
                    mt = p.stat().st_mtime
                except OSError:
                    mt = 0.0
                out.append({"id": p.name, "name": p.stem[:60], "mtime": mt})
    return out


def universal_add(path: str, name: str | None = None) -> dict:
    """Simpan gambar upload sebagai template universal baru (PNG) di folder template."""
    src = Path(path)
    if not src.is_file():
        raise FileNotFoundError("File gambar tidak ditemukan")
    if src.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        raise ValueError("Format harus PNG/JPG/WebP/BMP")
    d = _universal_dir()
    d.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", (name or src.stem or "template")).strip()[:60] or "template"
    cand = d / f"{stem}.png"
    n = 1
    while cand.exists():
        cand = d / f"{stem}-{n}.png"
        n += 1
    dst = _to_png(src, cand.with_suffix(""))
    return {"id": dst.name, "name": dst.stem[:60]}


def universal_delete(name: str | None) -> bool:
    """Hapus file template universal. Return True bila terhapus."""
    p = universal_path(name)
    if not p:
        return False
    try:
        p.unlink()
        return True
    except OSError:
        return False


def universal_path(name: str | None) -> Path | None:
    """Resolve file template universal dengan guard traversal."""
    if not name or not isinstance(name, str):
        return None
    n = name.strip()
    if not n or "/" in n or "\\" in n or ".." in n:
        return None
    d = _universal_dir()
    p = (d / n).resolve()
    try:
        if d.resolve() not in p.parents or not p.is_file():
            return None
    except OSError:
        return None
    return p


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
