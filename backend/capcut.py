"""Import template teks CapCut PC ke aplikasi.

Sumber: %LOCALAPPDATA%/CapCut/User Data/Cache/effect/<id>/<hash>/
- effectStyle.json  → definisi gaya (fill/gradient, stroke, shadow)
- cover_icon.png    → preview gaya
Font: *.ttf/*.otf di seluruh cache effect + AITextTemplate → custom_fonts/capcut/
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import config

CAPCUT_CACHE = (Path(os.environ.get("LOCALAPPDATA", ""))
                / "CapCut" / "User Data" / "Cache")
STYLE_DIR = config.DATA / "capcut_styles"
FONT_DIR = config.CUSTOM_FONTS / "capcut"
FONT_EXT = {".ttf", ".otf"}

# nama resource yang diketahui dari draft pengguna (effect_id → resource_name)
KNOWN_NAMES = {
    "224196661": "Thick Outline Pop (CapCut)",
}


def _col(c):
    """[r,g,b] float 0-1 → '#RRGGBB'."""
    if not c or len(c) < 3:
        return None
    return "#{:02X}{:02X}{:02X}".format(*[max(0, min(255, round(float(x) * 255))) for x in c[:3]])


def _content_style(content: dict) -> dict:
    """content.{solid|gradient} → warna representatif."""
    if not isinstance(content, dict):
        return {}
    solid = content.get("solid") or {}
    grad = content.get("gradient") or {}
    gcols = grad.get("color") or []
    col = _col(solid.get("color")) or (_col(gcols[0]) if gcols else None)
    col2 = _col(gcols[-1]) if len(gcols) > 1 else None
    return {"color": col, "color2": col2}


def normalize_style(raw: dict) -> dict:
    """effectStyle.json → params ringkas untuk renderer ASS & kanvas."""
    out = {}
    fill = _content_style((raw.get("fill") or {}).get("content") or {})
    if fill.get("color"):
        out["fill"] = fill["color"]
        if fill.get("color2") and fill["color2"] != fill["color"]:
            out["fill2"] = fill["color2"]
    for st in raw.get("strokes") or []:
        if not st.get("enable"):
            continue
        sc = _content_style(st.get("content") or {})
        if sc.get("color"):
            out["stroke"] = sc["color"]
            try:
                out["stroke_w"] = float(st.get("width") or 0)
            except (TypeError, ValueError):
                out["stroke_w"] = 0.0
            break
    # shadow terkuat (alpha × distance)
    best, bs = None, -1.0
    for sh in raw.get("shadows") or []:
        if not sh.get("enable"):
            continue
        try:
            d = float(sh.get("distance") or 0)
        except (TypeError, ValueError):
            d = 0.0
        a = float(sh.get("alpha") or 0)
        score = a * max(d, 0.001)
        if score <= bs:
            continue
        sc = _content_style(sh.get("content") or {})
        if not sc.get("color"):
            continue
        best, bs = {
            "color": sc["color"],
            "dist": d,
            "angle": float(sh.get("angle") or 0),
            "alpha": a,
        }, score
    if best:
        out["shadow"] = best
    return out


def scan_and_import() -> dict:
    """Salin gaya + font CapCut ke DATA. Idempoten — aman dipanggil ulang."""
    imported, fonts = 0, 0
    if CAPCUT_CACHE.is_dir():
        # 1) gaya teks: folder berisi effectStyle.json (+ cover_icon.png opsional)
        for es in CAPCUT_CACHE.glob("effect/*/*/effectStyle.json"):
            d = es.parent
            eid = d.parent.name  # id effect (mis. 224196661)
            try:
                raw = json.loads(es.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            params = normalize_style(raw)
            if not params:
                continue
            dst = STYLE_DIR / eid
            dst.mkdir(parents=True, exist_ok=True)
            cover = d / "cover_icon.png"
            has_cover = cover.is_file()
            if has_cover:
                shutil.copy2(cover, dst / "cover.png")
            (dst / "style.json").write_text(
                json.dumps({"id": eid, "params": params,
                            "name": KNOWN_NAMES.get(eid, f"CapCut {eid}")},
                           ensure_ascii=False, indent=1),
                encoding="utf-8")
            imported += 1
        # 2) font: semua ttf/otf di cache effect + AITextTemplate
        FONT_DIR.mkdir(parents=True, exist_ok=True)
        seen = set()
        for base in (CAPCUT_CACHE / "effect", CAPCUT_CACHE / "AITextTemplate"):
            if not base.is_dir():
                continue
            for p in base.rglob("*"):
                if p.suffix.lower() in FONT_EXT and p.is_file():
                    dst = FONT_DIR / p.name
                    if dst.name.lower() in seen:
                        continue
                    seen.add(dst.name.lower())
                    try:
                        shutil.copy2(p, dst)
                        fonts += 1
                    except OSError:
                        pass
    return {"styles": imported, "fonts": fonts}


def list_styles() -> list[dict]:
    """Katalog gaya CapCut untuk frontend & renderer."""
    out = []
    if not STYLE_DIR.is_dir():
        return out
    for d in sorted(STYLE_DIR.iterdir()):
        sj = d / "style.json"
        if not sj.is_file():
            continue
        try:
            meta = json.loads(sj.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        item = {"id": meta.get("id") or d.name,
                "name": meta.get("name") or f"CapCut {d.name}",
                "params": meta.get("params") or {}}
        if (d / "cover.png").is_file():
            item["cover"] = f"/api/capcut/cover/{item['id']}"
        out.append(item)
    return out


def style_params(sid: str) -> dict | None:
    """Params gaya untuk id tertentu (dipakai renderer via format_options)."""
    sj = STYLE_DIR / str(sid) / "style.json"
    if not sj.is_file():
        return None
    try:
        return (json.loads(sj.read_text(encoding="utf-8")).get("params") or {}) or None
    except (OSError, ValueError):
        return None
