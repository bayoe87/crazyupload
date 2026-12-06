"""Preset gaya caption. 6 bawaan (desain sendiri, font OFL yang dibundel) + preset buatan user."""
import re
from pathlib import Path

import db
from config import CUSTOM_FONTS, FONTS

DEFAULT_ID = "builtin-tegas-kuning"

# font_size diukur pada tinggi output 1920 px
BUILTIN = [
    {"id": "builtin-hormozi", "name": "Hormozi Bounce", "font_family": "Poppins ExtraBold", "font_size": 96,
     "color": "#FFFFFF", "highlight_color": "#FFD400", "outline_color": "#000000", "outline_px": 7,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "bounce"},
    {"id": "builtin-capcut-box", "name": "CapCut Box Highlight", "font_family": "Poppins ExtraBold",
     "font_size": 88,
     "color": "#1F2430", "highlight_color": "#FF3B5C", "outline_color": "#FFD400", "outline_px": 12,
     "bold": 0, "uppercase": 1, "box": 1, "words_per_line": 3, "position_y": 0.70, "template": "box"},
    {"id": "builtin-karaoke", "name": "Karaoke Gradasi", "font_family": "Poppins SemiBold", "font_size": 84,
     "color": "#FFFFFF", "highlight_color": "#4DD8FF", "outline_color": "#000000", "outline_px": 5,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "karaoke"},
    {"id": "builtin-berita", "name": "Berita / Dokumenter", "font_family": "Poppins SemiBold", "font_size": 78,
     "color": "#FFFFFF", "highlight_color": "#FFD400", "outline_color": "#000000", "outline_px": 10,
     "bold": 0, "uppercase": 0, "box": 1, "words_per_line": 3, "position_y": 0.70, "template": "berita"},
    {"id": "builtin-komik", "name": "Komik / Lucu", "font_family": "Anton", "font_size": 120,
     "color": "#FFFFFF", "highlight_color": "#FFE600", "outline_color": "#000000", "outline_px": 8,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 2, "position_y": 0.68, "template": "comic"},
    {"id": "builtin-estetik", "name": "Estetik Tipis", "font_family": "Poppins SemiBold", "font_size": 70,
     "color": "#F2F2F7", "highlight_color": "#FFFFFF", "outline_color": "#000000", "outline_px": 2,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": "thin"},
    {"id": "builtin-tegas-kuning", "name": "Tegas Kuning", "font_family": "Poppins ExtraBold", "font_size": 92,
     "color": "#FFFFFF", "highlight_color": "#FFD400", "outline_color": "#000000", "outline_px": 6,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.70, "template": ""},
    {"id": "builtin-putih-bersih", "name": "Putih Bersih", "font_family": "Poppins SemiBold", "font_size": 78,
     "color": "#FFFFFF", "highlight_color": "#FFFFFF", "outline_color": "#000000", "outline_px": 4,
     "bold": 0, "uppercase": 0, "box": 0, "words_per_line": 4, "position_y": 0.72, "template": ""},
    {"id": "builtin-kotak-hitam", "name": "Kotak Hitam", "font_family": "Poppins ExtraBold", "font_size": 80,
     "color": "#FFFFFF", "highlight_color": "#FFD400", "outline_color": "#000000", "outline_px": 14,
     "bold": 0, "uppercase": 1, "box": 1, "words_per_line": 3, "position_y": 0.70, "template": ""},
    {"id": "builtin-anton-hijau", "name": "Anton Hijau", "font_family": "Anton", "font_size": 120,
     "color": "#FFFFFF", "highlight_color": "#3DFF8A", "outline_color": "#000000", "outline_px": 6,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 2, "position_y": 0.68, "template": ""},
    {"id": "builtin-bebas-merah", "name": "Bebas Merah", "font_family": "Bebas Neue", "font_size": 140,
     "color": "#FFFFFF", "highlight_color": "#FF4040", "outline_color": "#000000", "outline_px": 6,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 3, "position_y": 0.68, "template": ""},
    {"id": "builtin-satu-kata", "name": "Satu Kata", "font_family": "Archivo Black", "font_size": 128,
     "color": "#FFFFFF", "highlight_color": "#FFD400", "outline_color": "#000000", "outline_px": 7,
     "bold": 0, "uppercase": 1, "box": 0, "words_per_line": 1, "position_y": 0.66, "template": ""},
]

FIELDS = ["name", "font_family", "font_size", "color", "highlight_color", "outline_color", "outline_px",
          "bold", "uppercase", "box", "words_per_line", "position_y", "template"]

# Efek visual template subtitle (kolom caption_styles.template)
TEMPLATES = {"", "bounce", "box", "karaoke", "berita", "comic", "thin"}

FONT_FILES = {
    "Poppins ExtraBold": "Poppins-ExtraBold.ttf",
    "Poppins SemiBold": "Poppins-SemiBold.ttf",
    "Anton": "Anton-Regular.ttf",
    "Bebas Neue": "BebasNeue-Regular.ttf",
    "Archivo Black": "ArchivoBlack-Regular.ttf",
}


def seed():
    """Pasang/perbarui preset bawaan. Preset buatan user tidak disentuh."""
    for st in BUILTIN:
        cols = ["id", *FIELDS, "builtin", "created_at", "updated_at"]
        vals = [st["id"], *[st[f] for f in FIELDS], 1, db.now(), db.now()]
        db.exec_(
            f"INSERT INTO caption_styles({', '.join(cols)}) VALUES({', '.join('?' * len(cols))}) "
            "ON CONFLICT(id) DO UPDATE SET " + ", ".join(f"{f}=excluded.{f}" for f in FIELDS),
            vals,
        )


def get(style_id):
    s = db.one("SELECT * FROM caption_styles WHERE id=?", (style_id or DEFAULT_ID,))
    return s or db.one("SELECT * FROM caption_styles WHERE id=?", (DEFAULT_ID,))


def all_():
    return db.all_("SELECT * FROM caption_styles ORDER BY builtin DESC, created_at")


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
