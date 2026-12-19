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


def _enabled_layers(raw: dict, key: str, cap: int) -> list[dict]:
    """Semua layer (strokes/shadows/inner_shadows) yang enable → list params.
    Diurut dari paling dominan; dibatasi cap supaya ASS tidak kebanyakan event.
    """
    out = []
    for it in raw.get(key) or []:
        if not it.get("enable"):
            continue
        sc = _content_style(it.get("content") or {})
        if not sc.get("color"):
            continue
        try:
            alpha = float(it.get("alpha") or 1.0)
        except (TypeError, ValueError):
            alpha = 1.0
        ent = {"color": sc["color"], "alpha": max(0.0, min(1.0, alpha))}
        if key == "strokes":
            try:
                ent["w"] = float(it.get("width") or 0)
            except (TypeError, ValueError):
                ent["w"] = 0.0
        else:
            try:
                ent["dist"] = float(it.get("distance") or 0)
            except (TypeError, ValueError):
                ent["dist"] = 0.0
            ent["angle"] = float(it.get("angle") or 0)
            try:
                ent["feather"] = float(it.get("feather") or 0)
            except (TypeError, ValueError):
                ent["feather"] = 0.0
        out.append(ent)
    if key == "strokes":
        out.sort(key=lambda e: -e["w"])
    else:
        out.sort(key=lambda e: -(e["alpha"] * max(e["dist"], 0.001)))
    return out[:cap]


def normalize_style(raw: dict) -> dict:
    """effectStyle.json → params untuk renderer ASS & kanvas.

    Selain key ringkas lama (fill/stroke/shadow — kompatibel preview lama),
    diekspor juga strokes[] & shadows[] multi-layer supaya efek glow/neon
    CapCut tidak hilang.
    """
    out = {}
    fill = _content_style((raw.get("fill") or {}).get("content") or {})
    if fill.get("color"):
        out["fill"] = fill["color"]
        if fill.get("color2") and fill["color2"] != fill["color"]:
            out["fill2"] = fill["color2"]
    strokes = _enabled_layers(raw, "strokes", 4)
    if strokes:
        out["strokes"] = strokes
        # key lama = stroke terluas
        out["stroke"] = strokes[0]["color"]
        out["stroke_w"] = strokes[0]["w"]
    shadows = _enabled_layers(raw, "shadows", 8)
    if shadows:
        out["shadows"] = shadows
        s0 = shadows[0]
        out["shadow"] = {"color": s0["color"], "dist": s0["dist"],
                         "angle": s0["angle"], "alpha": s0["alpha"]}
    inner = _enabled_layers(raw, "inner_shadows", 2)
    if inner:
        out["inner"] = inner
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
