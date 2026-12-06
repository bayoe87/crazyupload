"""Aset Template Frame 9:16: background template & preset branding channel.

File gambar disimpan permanen di DATA/assets/{templates,logos} dan metadata di SQLite,
sehingga tetap ada setelah aplikasi ditutup dan bisa dipakai ulang lintas klip.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import db
from config import DATA, FFMPEG, FFPROBE, NO_WINDOW

TPL_DIR = DATA / "assets" / "templates"
LOGO_DIR = DATA / "assets" / "logos"
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
_ID = re.compile(r"^[0-9a-fA-F-]{32,40}$")


def _dirs():
    TPL_DIR.mkdir(parents=True, exist_ok=True)
    LOGO_DIR.mkdir(parents=True, exist_ok=True)


def _run(cmd, timeout=30):
    return subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)


def _image_size(path: Path):
    """(w, h) piksel gambar/video via ffprobe; None bila gagal."""
    try:
        p = _run([str(FFPROBE), "-v", "error", "-select_streams", "v:0",
                  "-show_entries", "stream=width,height", "-of", "json", str(path)])
        if p.returncode != 0:
            return None
        s = json.loads(p.stdout)["streams"][0]
        return int(s["width"]), int(s["height"])
    except Exception:  # noqa: BLE001
        return None


def _to_png(src: Path, dest: Path, max_w: int) -> bool:
    """Konversi gambar apa pun yang didukung ffmpeg menjadi PNG (max lebar max_w)."""
    p = _run([str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
              "-frames:v", "1", "-vf", f"scale='min({max_w},iw)':-2", str(dest)])
    return p.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


# ---------- background template ----------

def list_templates():
    return db.all_("SELECT * FROM frame_templates ORDER BY created_at DESC")


def template_row(tid):
    if not _ID.match(str(tid or "")):
        return None
    return db.one("SELECT * FROM frame_templates WHERE id=?", (tid,))


def template_path(tid):
    row = template_row(tid)
    if not row:
        return None
    p = TPL_DIR / row["file"]
    return p if p.is_file() else None


def add_template(src, name=""):
    src = Path(src)
    if src.suffix.lower() not in IMG_EXT or not src.is_file():
        raise ValueError("File template harus gambar PNG/JPG/WEBP")
    if not _image_size(src):
        raise ValueError("Gambar template tidak bisa dibaca")
    _dirs()
    tid = db.new_id()
    dest = TPL_DIR / f"{tid}.png"
    if not _to_png(src, dest, 1600):
        raise ValueError("Gambar template gagal dikonversi")
    label = (name or src.stem).strip()[:60] or "Template"
    db.exec_("INSERT INTO frame_templates(id,name,file,created_at) VALUES(?,?,?,?)",
             (tid, label, dest.name, db.now()))
    return template_row(tid)


def delete_template(tid):
    row = template_row(tid)
    if not row:
        return False
    db.exec_("DELETE FROM frame_templates WHERE id=?", (tid,))
    (TPL_DIR / row["file"]).unlink(missing_ok=True)
    return True


# ---------- preset branding channel ----------

def list_presets():
    return db.all_("SELECT * FROM channel_presets ORDER BY created_at DESC")


def preset_row(pid):
    if not _ID.match(str(pid or "")):
        return None
    return db.one("SELECT * FROM channel_presets WHERE id=?", (pid,))


def preset_full(pid):
    """Row preset + path logo PNG yang sudah di-resolve (untuk render)."""
    row = preset_row(pid)
    if not row:
        return None
    logo = LOGO_DIR / row["logo_file"] if row.get("logo_file") else None
    if logo and not logo.is_file():
        logo = None
    return {**row, "logo": logo}


def _save_logo(pid: str, src) -> tuple[str, int, int]:
    src = Path(src)
    if src.suffix.lower() not in IMG_EXT or not src.is_file():
        raise ValueError("File logo harus gambar PNG/JPG/WEBP")
    _dirs()
    out = LOGO_DIR / f"{pid}.png"
    if not _to_png(src, out, 800):
        raise ValueError("Logo gagal dikonversi")
    size = _image_size(out) or (1, 1)
    return out.name, size[0], size[1]


def _clear_logo(pid: str):
    (LOGO_DIR / f"{pid}.png").unlink(missing_ok=True)


def save_preset(pid, name="", channel_name="", source_text="", logo_path=None, clear_logo=False):
    """Buat (pid=None) atau perbarui preset. logo_path: path file baru; clear_logo: hapus logo."""
    name = (name or "").strip()[:60]
    channel_name = (channel_name or "").strip()[:60]
    source_text = (source_text or "").strip()[:80]
    if pid:
        row = preset_row(pid)
        if not row:
            raise ValueError("Preset tidak ditemukan")
        if not name:
            name = row["name"]
        fields = {"name": name, "channel_name": channel_name, "source_text": source_text}
        if clear_logo:
            _clear_logo(pid)
            fields.update(logo_file=None, logo_w=None, logo_h=None)
        elif logo_path:
            fname, w, h = _save_logo(pid, logo_path)
            fields.update(logo_file=fname, logo_w=w, logo_h=h)
        cols = ", ".join(f"{k}=?" for k in fields)
        db.exec_(f"UPDATE channel_presets SET {cols}, updated_at=? WHERE id=?",
                 (*fields.values(), db.now(), pid))
        return preset_row(pid)
    if not name:
        n = db.one("SELECT COUNT(*) AS c FROM channel_presets")["c"] + 1
        name = f"Preset {n}"
    pid = db.new_id()
    logo_file = logo_w = logo_h = None
    if logo_path:
        logo_file, logo_w, logo_h = _save_logo(pid, logo_path)
    db.exec_("INSERT INTO channel_presets(id,name,channel_name,source_text,logo_file,logo_w,logo_h,"
             "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
             (pid, name, channel_name, source_text, logo_file, logo_w, logo_h, db.now(), db.now()))
    return preset_row(pid)


def delete_preset(pid):
    row = preset_row(pid)
    if not row:
        return False
    db.exec_("DELETE FROM channel_presets WHERE id=?", (pid,))
    if row.get("logo_file"):
        (LOGO_DIR / row["logo_file"]).unlink(missing_ok=True)
    return True
