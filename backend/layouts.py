"""Layout override per template universal (editor visual /layout-editor).

Tersimpan di DATA/layouts.json: { "<nama file template>": {"elements": {...}} }
Koordinat dalam satuan desain 1080x1920; fs dalam px @tinggi 1920.
"""
import json
import threading

from config import DATA

_PATH = DATA / "layouts.json"
_lock = threading.Lock()

# elemen yang bisa diatur di editor (key -> default desain 1080x1920)
DEFAULTS = {
    "src_name":     {"x": 215, "y": 82,   "fs": 56,  "text": "SHORTS 7 COMEDY"},
    "title":        {"x": 540, "y": 310,  "fs": 160, "text": "JUDUL VIDEO DI SINI"},
    "title_box":    {"x": 95,  "y": 195,  "w": 890, "h": 230},
    "chan_youtube": {"x": 165, "y": 1345, "fs": 44,  "text": "namachannel"},
    "chan_facebook":{"x": 630, "y": 1345, "fs": 44,  "text": "namachannel"},
    "chan_instagram":{"x": 165, "y": 1485, "fs": 44, "text": "namachannel"},
    "chan_tiktok":  {"x": 630, "y": 1485, "fs": 44, "text": "namachannel"},
}


def _load() -> dict:
    try:
        return json.loads(_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save(data: dict) -> None:
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_PATH)


def get(template_name: str) -> dict:
    """Override elemen untuk satu template (kosong = pakai default render)."""
    with _lock:
        row = _load().get(template_name) or {}
    return row.get("elements") or {}


def all_layouts() -> dict:
    with _lock:
        return _load()


def save(template_name: str, elements: dict) -> dict:
    """Simpan override; kembalikan elemen yang tersimpan."""
    clean = {}
    for key, el in (elements or {}).items():
        if key not in DEFAULTS or not isinstance(el, dict):
            continue
        item = {}
        for f in ("x", "y", "fs", "w", "h"):
            try:
                v = float(el.get(f))
            except (TypeError, ValueError):
                continue
            if f in ("w", "h"):
                item[f] = max(10.0, min(1200.0, v))
            else:
                item[f] = max(0.0, min(1920.0 if f == "y" else 1080.0, v))
        if "text" in el:
            item["text"] = str(el["text"])[:80]
        if "color" in el:
            c = str(el["color"]).strip()
            if len(c) == 7 and c.startswith("#"):
                item["color"] = c.lower()
        if item:
            clean[key] = item
    with _lock:
        data = _load()
        if clean:
            data[template_name] = {"elements": clean}
        else:
            data.pop(template_name, None)
        _save(data)
    return clean
