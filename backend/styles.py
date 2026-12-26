"""Preset gaya caption. 6 bawaan (desain sendiri, font OFL yang dibundel) + preset buatan user."""
import re
from pathlib import Path

import db
from config import CUSTOM_FONTS, FONTS

DEFAULT_ID = "builtin-sinema"

# font_size diukur pada tinggi output 1920 px
# 4 preset gaya subtitle bersih ala film (default: Sinema).
# 16 preset lama tetap ada di DB & kode (bisa dipakai sesi lama),
# tapi disembunyikan dari daftar pilihan.
BUILTIN = [
    {"id": "builtin-sinema", "name": "Sinema", "font_family": "Poppins SemiBold", "font_size": 84,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 2,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.64, "template": ""},
    {"id": "builtin-sorotkata", "name": "Sorot Kata", "font_family": "Poppins SemiBold", "font_size": 84,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 2,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.64, "template": ""},
    {"id": "builtin-kotak", "name": "Kotak Hitam", "font_family": "Poppins SemiBold", "font_size": 80,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 6,
     "bold": 0, "uppercase": 0, "box": 1, "words_per_line": 4, "position_y": 0.64, "template": ""},
    {"id": "builtin-tebalkontras", "name": "Tebal Kontras", "font_family": "Poppins ExtraBold", "font_size": 80,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 9,
     "bold": 1, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.64, "template": ""},
    {"id": "builtin-piramide", "name": "Piramide Tebal", "font_family": "Poppins ExtraBold", "font_size": 108,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 4,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 2, "position_y": 0.70, "template": ""},
    {"id": "builtin-rounded", "name": "Tebal Rounded", "font_family": "Poppins ExtraBold", "font_size": 92,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 5,
     "bold": 1, "uppercase": 0, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": ""},
    {"id": "builtin-stikerpop", "name": "Stiker Pop", "font_family": "Poppins ExtraBold", "font_size": 104,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 9,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 2, "position_y": 0.70, "template": ""},
    {"id": "builtin-klasik", "name": "Klasik Bersih", "font_family": "Poppins SemiBold", "font_size": 80,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 2,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": ""},
    {"id": "builtin-kuning", "name": "Kuning Emas", "font_family": "Poppins ExtraBold", "font_size": 100,
     "color": "#FFD500", "highlight_color": "#FFFFFF", "outline_color": "#000000", "outline_px": 6,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": ""},
    {"id": "builtin-duabaris", "name": "Dua Baris Kapital", "font_family": "Poppins ExtraBold", "font_size": 88,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 4,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 2, "position_y": 0.70, "template": ""},
    {"id": "builtin-narasi", "name": "Narasi Rapi", "font_family": "Poppins SemiBold", "font_size": 74,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 2,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.70, "template": ""},
    {"id": "builtin-miring", "name": "Miring Ramping", "font_family": "Poppins SemiBold", "font_size": 80,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 2,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "thin"},
    {"id": "builtin-sorot", "name": "Sorot Kuning", "font_family": "Poppins SemiBold", "font_size": 80,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 3,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.70, "template": ""},
    {"id": "builtin-miringtebal", "name": "Miring Tebal", "font_family": "Poppins ExtraBold", "font_size": 96,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 5,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 2, "position_y": 0.70, "template": "thin"},
    {"id": "builtin-stikerhitam", "name": "Stiker Hitam", "font_family": "Poppins ExtraBold", "font_size": 92,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 16,
     "bold": 1, "uppercase": 1, "box": 1, "words_per_line": 2, "position_y": 0.70, "template": "box"},
    {"id": "builtin-hollow", "name": "Hollow Outline", "font_family": "Poppins ExtraBold", "font_size": 100,
     "color": "#FFFFFF", "highlight_color": "#FFFFFF", "outline_color": "#FFFFFF", "outline_px": 3,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "hollow"},
    {"id": "builtin-miringoutline", "name": "Miring Outline", "font_family": "Poppins ExtraBold", "font_size": 92,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 8,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 2, "position_y": 0.70, "template": "thin"},
    {"id": "builtin-sentence", "name": "Sentence Outline", "font_family": "Poppins SemiBold", "font_size": 82,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 2,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.70, "template": ""},
    {"id": "builtin-poster", "name": "Poster Bertingkat", "font_family": "Poppins ExtraBold", "font_size": 118,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 6,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 2, "position_y": 0.68, "template": ""},
    {"id": "builtin-kapsul", "name": "Kapsul Putih", "font_family": "Poppins ExtraBold", "font_size": 84,
     "color": "#000000", "highlight_color": "#E50914", "outline_color": "#FFFFFF", "outline_px": 14,
     "bold": 1, "uppercase": 1, "box": 1, "words_per_line": 3, "position_y": 0.70, "template": "box"},
    # Gaya dari Captions Gen (styles/impact.json & styles/pill.json)
    {"id": "builtin-impact", "name": "Impact", "font_family": "Archivo Black", "font_size": 100,
     "color": "#FFFFFF", "highlight_color": "#00E676", "outline_color": "#000000", "outline_px": 8,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 4, "position_y": 0.74, "template": "pop"},
    {"id": "builtin-pill", "name": "Pill", "font_family": "Inter", "font_size": 88,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#7C4DFF", "outline_px": 12,
     "bold": 1, "uppercase": 0, "box": 1, "words_per_line": 4, "position_y": 0.76, "template": ""},
    # 9 preset tambahan — tiap gaya pakai template animasi & aksen berbeda
    {"id": "builtin-neonpop", "name": "Neon Pop", "font_family": "Anton", "font_size": 96,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#FF2D95", "outline_px": 6,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.72, "template": "pop"},
    {"id": "builtin-api", "name": "Api & Bara", "font_family": "Bebas Neue", "font_size": 108,
     "color": "#FFD500", "highlight_color": "#FFFFFF", "outline_color": "#000000", "outline_px": 8,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "bounce"},
    {"id": "builtin-slidemasuk", "name": "Slide Masuk", "font_family": "Poppins ExtraBold", "font_size": 88,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 5,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.68, "template": "slide"},
    {"id": "builtin-naikhalus", "name": "Naik Halus", "font_family": "Poppins SemiBold", "font_size": 80,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 3,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.70, "template": "rise"},
    {"id": "builtin-ungupop", "name": "Ungu Pop", "font_family": "Poppins ExtraBold", "font_size": 92,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#7C4DFF", "outline_px": 6,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "expand"},
    {"id": "builtin-karaokelive", "name": "Karaoke Live", "font_family": "Poppins SemiBold", "font_size": 84,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 3,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.66, "template": "karaoke"},
    {"id": "builtin-hollowglow", "name": "Hollow Glow", "font_family": "Poppins ExtraBold", "font_size": 100,
     "color": "#FFD500", "highlight_color": "#FFFFFF", "outline_color": "#FFD500", "outline_px": 4,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "hollow"},
    {"id": "builtin-comicstrip", "name": "Comic Strip", "font_family": "Poppins ExtraBold", "font_size": 90,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 7,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "comic"},
    {"id": "builtin-miringklasik", "name": "Miring Klasik", "font_family": "Poppins SemiBold", "font_size": 84,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 3,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.70, "template": "thin"},
    # Preset gaya CapCut — glow & box memakai field opsional glow_*/allow_box
    {"id": "builtin-hormozi", "name": "Hormozi Kuning", "font_family": "Montserrat ExtraBold", "font_size": 100,
     "color": "#FFE600", "highlight_color": "#FFFFFF", "outline_color": "#000000", "outline_px": 9,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.72, "template": "pop"},
    {"id": "builtin-glowputih", "name": "Putih Glow", "font_family": "Poppins ExtraBold", "font_size": 90,
     "color": "#FFFFFF", "highlight_color": "#9FC8FF", "outline_color": "#0A1A33", "outline_px": 3,
     "bold": 1, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.68, "template": "",
     "glow_color": "#7FB8FF", "glow_px": 14},
    {"id": "builtin-comic", "name": "Comic Bounce", "font_family": "Bangers", "font_size": 104,
     "color": "#FFB300", "highlight_color": "#FFFFFF", "outline_color": "#000000", "outline_px": 8,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "comic"},
    {"id": "builtin-neon", "name": "Neon Cyan", "font_family": "Poppins ExtraBold", "font_size": 98,
     "color": "#FFFFFF", "highlight_color": "#00F2FF", "outline_color": "#000000", "outline_px": 2,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "",
     "glow_color": "#00F2FF", "glow_px": 16},
    {"id": "builtin-boxminimal", "name": "Box Minimal", "font_family": "Poppins SemiBold", "font_size": 76,
     "color": "#FFFFFF", "highlight_color": "#FFD500", "outline_color": "#000000", "outline_px": 10,
     "bold": 0, "uppercase": 0, "box": 1, "allow_box": 1, "words_per_line": 4, "position_y": 0.74,
     "template": "berita"},
    # ===== Preset "CRAZY UPLOAD (Baru)" — gaya modern ala CapCut =====
    # ID berawalan cu_ agar dipisah ke tab baru di popup Gaya Subtitle.
    # Tetap builtin=1: tidak bisa dihapus user, aman dari FOREIGN KEY.
    {"id": "cu_hormozi_gold", "name": "Hormozi Gold", "font_family": "Montserrat ExtraBold", "font_size": 102,
     "color": "#FFD500", "highlight_color": "#FFFFFF", "outline_color": "#000000", "outline_px": 10,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.72, "template": "pop"},
    {"id": "cu_viral_green", "name": "Viral Green", "font_family": "Anton", "font_size": 100,
     "color": "#FFFFFF", "highlight_color": "#3DFF6E", "outline_color": "#000000", "outline_px": 9,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.72, "template": "bounce"},
    {"id": "cu_clean_white", "name": "Clean White", "font_family": "Poppins SemiBold", "font_size": 78,
     "color": "#FFFFFF", "highlight_color": "#FDE68A", "outline_color": "#000000", "outline_px": 2,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.70, "template": "fade"},
    {"id": "cu_yellow_box", "name": "Yellow Box", "font_family": "Poppins ExtraBold", "font_size": 84,
     "color": "#111827", "highlight_color": "#DC2626", "outline_color": "#FFD500", "outline_px": 12,
     "bold": 1, "uppercase": 1, "box": 1, "allow_box": 1, "words_per_line": 3, "position_y": 0.72,
     "template": ""},
    {"id": "cu_neon_red", "name": "Neon Red", "font_family": "Poppins ExtraBold", "font_size": 96,
     "color": "#FFFFFF", "highlight_color": "#FFB020", "outline_color": "#3B0A0A", "outline_px": 3,
     "bold": 1, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.72, "template": "pop",
     "glow_color": "#FF3B1F", "glow_px": 16},
    {"id": "cu_minimal_pill", "name": "Minimal Pill", "font_family": "Poppins SemiBold", "font_size": 80,
     "color": "#FFFFFF", "highlight_color": "#FACC15", "outline_color": "#000000", "outline_px": 12,
     "bold": 0, "uppercase": 0, "box": 1, "allow_box": 1, "words_per_line": 4, "position_y": 0.74,
     "template": "berita"},
]

FIELDS = ["name", "font_family", "font_size", "color", "highlight_color", "outline_color", "outline_px",
          "bold", "uppercase", "box", "words_per_line", "position_y", "template",
          "letter_spacing", "strip_punct", "emphasis_words", "emphasis_color",
          "glow_color", "glow_px", "allow_box", "chunk_mode"]

# Default untuk field baru — preset lama di BUILTIN tidak menuliskannya.
_FIELD_DEFAULTS = {"letter_spacing": 0, "strip_punct": 0,
                   "emphasis_words": "", "emphasis_color": "#FFD500",
                   "glow_color": "", "glow_px": 0, "allow_box": 0,
                   "chunk_mode": "auto"}

# 16 preset lama: tetap di database & kode (sesi lama tidak rusak),
# disembunyikan dari daftar pilihan.
HIDDEN_BUILTIN_IDS = {
    "builtin-piramide", "builtin-rounded", "builtin-stikerpop", "builtin-klasik",
    "builtin-kuning", "builtin-duabaris", "builtin-narasi", "builtin-miring",
    "builtin-sorot", "builtin-miringtebal", "builtin-stikerhitam", "builtin-hollow",
    "builtin-miringoutline", "builtin-sentence", "builtin-poster", "builtin-kapsul",
}

# Efek visual template subtitle (kolom caption_styles.template)
TEMPLATES = {"", "bounce", "box", "karaoke", "berita", "comic", "thin", "hollow",
             "fade", "rise", "pop", "slide", "expand"}

FONT_FILES = {
    "Poppins ExtraBold": "Poppins-ExtraBold.ttf",
    "Poppins SemiBold": "Poppins-SemiBold.ttf",
    "Anton": "Anton-Regular.ttf",
    "Bebas Neue": "BebasNeue-Regular.ttf",
    "Archivo Black": "ArchivoBlack-Regular.ttf",
    "Inter": "Inter-ExtraBold.ttf",
    "Montserrat ExtraBold": "Montserrat-ExtraBold.ttf",
    "Bangers": "Bangers-Regular.ttf",
    "TikTok Sans": "TikTokSans-Black.ttf",
    "Montserrat Black": "Montserrat-Black.ttf",
    "Poppins Black": "Poppins-Black.ttf",
}


def seed():
    """Pasang/perbarui preset bawaan. Preset bawaan lama yang tidak ada di
    daftar dihapus; preset kustom user tetap dipertahankan."""
    for st in BUILTIN:
        cols = ["id", *FIELDS, "builtin", "created_at", "updated_at"]
        vals = [st["id"], *[st.get(f, _FIELD_DEFAULTS.get(f)) for f in FIELDS], 1, db.now(), db.now()]
        db.exec_(
            f"INSERT INTO caption_styles({', '.join(cols)}) VALUES({', '.join('?' * len(cols))}) "
            "ON CONFLICT(id) DO UPDATE SET " + ", ".join(f"{f}=excluded.{f}" for f in FIELDS),
            vals,
        )
    keep = ", ".join("?" * len(BUILTIN))
    # Hanya preset bawaan yang tidak lagi ada di daftar yang dihapus.
    # Style kustom user (builtin=0) WAJIB dipertahankan — dipakai override
    # font/ukuran/warna/posisi subtitle dan preset buatan user.
    db.exec_(f"DELETE FROM caption_styles WHERE builtin=1 AND id NOT IN ({keep})",
             [st["id"] for st in BUILTIN])
    # Migrasi: gaya default yang menunjuk preset lama yang disembunyikan -> Sinema
    hidden = ", ".join("?" * len(HIDDEN_BUILTIN_IDS))
    db.exec_(
        f"UPDATE settings SET value='\"builtin-sinema\"', updated_at=? "
        f"WHERE key='caption_style_id' AND value IN ({hidden})",
        [db.now(), *HIDDEN_BUILTIN_IDS])


def get(style_id):
    s = db.one("SELECT * FROM caption_styles WHERE id=?", (style_id or DEFAULT_ID,))
    return s or db.one("SELECT * FROM caption_styles WHERE id=?", (DEFAULT_ID,))


def all_():
    """Daftar gaya untuk UI: 4 preset sinema dulu (urutan BUILTIN),
    preset bawaan lama & preset user menyusul. Preset lama yang disembunyikan
    tidak ikut ditampilkan."""
    rows = db.all_("SELECT * FROM caption_styles")
    rank = {s["id"]: i for i, s in enumerate(BUILTIN)}

    def key(r):
        if r.get("builtin"):
            return (0, rank.get(r["id"], 99))
        return (1, r.get("created_at") or "")

    return sorted((r for r in rows if r["id"] not in HIDDEN_BUILTIN_IDS), key=key)


# ---------- Font kustom (custom_fonts/) ----------

FONT_EXT = {".ttf", ".otf"}
_family_cache = {}


def _read_name_table(data: bytes):
    """Ekstrak nama font dari tabel 'name' sfnt/OTF (stdlib saja, tanpa fontTools)."""
    try:
        if len(data) < 12:
            return None
        num = int.from_bytes(data[4:6], "big")
        off = length = 0
        for i in range(num):
            rec = 12 + i * 16
            if data[rec:rec + 4] == b"name":
                off = int.from_bytes(data[rec + 8:rec + 12], "big")
                length = int.from_bytes(data[rec + 12:rec + 16], "big")
                break
        if not off or off + 6 > len(data):
            return None
        count = int.from_bytes(data[off + 2:off + 4], "big")
        strings = off + int.from_bytes(data[off + 4:off + 6], "big")
        want = [(3, 1, 0x409, 16), (3, 1, 0x409, 1), (1, 0, 0, 16), (1, 0, 0, 1)]
        found = {}
        for i in range(count):
            r = off + 6 + i * 12
            if r + 12 > len(data):
                break
            pid, eid, lid, nid = (int.from_bytes(data[r + j:r + j + 2], "big") for j in (0, 2, 4, 6))
            ln, so = (int.from_bytes(data[r + j:r + j + 2], "big") for j in (8, 10))
            raw = data[strings + so:strings + so + ln]
            for rank, key in enumerate(want):
                if (pid, eid, lid, nid) == key and rank not in found:
                    try:
                        text = raw.decode("utf-16-be" if pid == 3 else "mac_roman").strip("\x00 ")
                    except (UnicodeDecodeError, LookupError):
                        text = raw.decode("utf-16-be" if pid == 3 else "latin-1", "ignore").strip("\x00 ")
                    if text:
                        found[rank] = text
        for rank in range(len(want)):
            if rank in found:
                return found[rank]
        # fallback: namaID 1/16 platform apa pun
        for i in range(count):
            r = off + 6 + i * 12
            if r + 12 > len(data):
                break
            nid = int.from_bytes(data[r + 6:r + 8], "big")
            if nid not in (1, 16):
                continue
            ln, so = (int.from_bytes(data[r + j:r + j + 2], "big") for j in (8, 10))
            pid = int.from_bytes(data[r:r + 2], "big")
            raw = data[strings + so:strings + so + ln]
            try:
                text = raw.decode("utf-16-be" if pid in (0, 3) else "latin-1", "ignore").strip("\x00 ")
            except Exception:  # noqa: BLE001
                continue
            if text:
                return text
    except Exception:  # noqa: BLE001
        return None
    return None


def font_family_name(path) -> str | None:
    """Nama keluarga font (nameID 16/1) untuk ASS/libass & preview browser."""
    p = Path(path)
    if p.suffix.lower() not in FONT_EXT or not p.is_file():
        return None
    key = (str(p), p.stat().st_mtime_ns, p.stat().st_size)
    if key in _family_cache:
        return _family_cache[key]
    try:
        name = _read_name_table(p.read_bytes())
    except OSError:
        name = None
    name = re.sub(r"\s+", " ", name).strip()[:80] if name else None
    _family_cache[key] = name
    return name


def custom_fonts() -> list[dict]:
    """Semua font di custom_fonts/ (termasuk subfolder) → [{family, file}].

    family diambil dari name table internal font (nameID 16/1), fallback stem.
    file = path relatif posix terhadap CUSTOM_FONTS (dipakai endpoint serve).
    """
    out = []
    if CUSTOM_FONTS.is_dir():
        for p in sorted(CUSTOM_FONTS.rglob("*")):
            if p.suffix.lower() in FONT_EXT and p.is_file():
                fam = font_family_name(p) or p.stem
                rel = p.relative_to(CUSTOM_FONTS).as_posix()
                out.append({"family": fam, "file": rel})
    return out


def all_font_families() -> list[str]:
    return list(FONT_FILES) + [f["family"] for f in custom_fonts()]


def font_family_known(name: str) -> bool:
    return name in FONT_FILES or any(f["family"] == name for f in custom_fonts())


def _pick_font_file(cands: list[str]) -> str:
    """Pilih file perwakilan family: utamakan weight Regular agar preview
    browser/Pillow menampilkan bentuk huruf yang benar (bukan Black/dll)."""
    for c in cands:
        if "regular" in Path(c).name.lower():
            return c
    return cands[0]


def font_file_map() -> dict:
    """family -> path file untuk FontFace preview browser (/fonts/... atau /fonts/custom/...)."""
    out = {fam: f"/fonts/{fn}" for fam, fn in FONT_FILES.items()}
    by_fam: dict[str, list[str]] = {}
    for f in custom_fonts():
        by_fam.setdefault(f["family"], []).append(f["file"])
    out.update({fam: f"/fonts/custom/{_pick_font_file(c)}" for fam, c in by_fam.items()})
    return out


def font_fs_path(family: str):
    """Path file font untuk renderer Python (mis. Pillow ImageFont.truetype)."""
    if family in FONT_FILES:
        p = FONTS / FONT_FILES[family]
        return p if p.is_file() else None
    cands = [f["file"] for f in custom_fonts() if f["family"] == family]
    if cands:
        p = CUSTOM_FONTS / _pick_font_file(cands)
        return p if p.is_file() else None
    return None


def import_font(src, max_bytes=30 * 1024 * 1024) -> dict:
    """Salin file .ttf/.otf ke custom_fonts/ (timpa bila nama file sama). Kembalikan info font."""
    src = Path(src)
    if src.suffix.lower() not in FONT_EXT or not src.is_file():
        raise ValueError("File font harus berekstensi .ttf atau .otf")
    if src.stat().st_size > max_bytes:
        raise ValueError("File font terlalu besar (maks 30 MB)")
    fam = font_family_name(src)
    if not fam:
        raise ValueError("File bukan font TTF/OTF yang valid")
    CUSTOM_FONTS.mkdir(parents=True, exist_ok=True)
    dest = CUSTOM_FONTS / src.name
    if dest.resolve() != src.resolve():
        import shutil
        shutil.copyfile(src, dest)
    return {"family": fam, "file": dest.name}
