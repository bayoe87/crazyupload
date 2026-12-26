"""Tahap render: satu pass ffmpeg = potong + crop/scale per format + caption ASS + encode.

M1: crop statis (tengah). Face tracking masuk di M2 dan akan mengganti posisi crop.
"""
import json
import math
import os
import re
from pathlib import Path

import brand
import pngbox
import tracking
from captions import ass_color, build_ass
from config import CUSTOM_FONTS, DATA, FFPROBE, FFMPEG, FONTS, NO_WINDOW, YUNET
from proc import replace_file

SIZES = {
    "916": {"540p": (540, 960), "720p": (720, 1280), "1080p": (1080, 1920), "2k": (1440, 2560), "4k": (2160, 3840)},
    "square": {"720p": (720, 720), "1080p": (1080, 1080), "2k": (1440, 1440), "4k": (2160, 2160)},
    "landscape": {"540p": (960, 540), "720p": (1280, 720), "1080p": (1920, 1080), "2k": (2560, 1440), "4k": (3840, 2160)},
}

# Preset kualitas encode per resolusi output: CRF makin kecil = makin tajam & file makin besar,
# maxrate/bufsize jadi plafon bitrate VBV supaya file tidak membengkak di adegan ramai.
QUALITY_PRESETS = {
    "540p":  {"crf": "26", "maxrate": "2M",  "bufsize": "4M"},   # Preview internal — cepat & kecil
    "720p":  {"crf": "23", "maxrate": "4M",  "bufsize": "8M"},   # Hemat Ukuran
    "1080p": {"crf": "23", "maxrate": "8M",  "bufsize": "16M"},  # Full HD (cepat, preset veryfast)
    "2k":    {"crf": "18", "maxrate": "16M", "bufsize": "32M"},  # Tinggi
    "4k":    {"crf": "16", "maxrate": "30M", "bufsize": "60M"},  # Maksimal
}
DEFAULT_QUALITY = {"crf": "19", "maxrate": None, "bufsize": None}


def quality_preset(resolution) -> dict:
    return QUALITY_PRESETS.get(resolution, DEFAULT_QUALITY)


def even(x):
    return int(round(x / 2)) * 2


def caption_style_for(fmt, style):
    """Sesuaikan style caption per format sebelum masuk build_ass.

    Template Frame: angkat batas bawah subtitle ±4% agar tidak bersentuhan
    dengan UI akun/caption pada area aman bawah. Format layar penuh: subtitle
    putih solid, outline tipis, bold, posisi sepertiga bawah (zona aman,
    tidak menutupi wajah) — hanya untuk preset bawaan. Style kustom dan gaya
    Captions Gen (Impact/Pill) mengikuti nilai aslinya.
    Dipakai bersama oleh render_clip dan endpoint metrik caption."""
    cap_style = style
    if fmt == "template916" and isinstance(style, dict):
        cap_style = {**style,
                     "position_y": max(0.45, float(style.get("position_y", 0.70)) - 0.04)}
    elif fmt in ("face916", "blurbg916", "gaming916", "landscape") and isinstance(style, dict):
        sid = style.get("id") or ""
        if sid in _VERBATIM_STYLE_IDS or sid.startswith("cu_") or not style.get("builtin", 1):
            return cap_style  # gaya CG, preset cu_* & style kustom: verbatim
        cap_style = {**style,
                     "color": "#FFFFFF", "outline_color": "#000000",
                     "outline_px": min(3, int(style.get("outline_px") or 3)),
                     "bold": 1,
                     "font_size": 56,
                     "position_y": 0.64}
    return cap_style


# Gaya bawaan bergaya CG & preset aksen — dirender verbatim di semua format
# (warna, outline tebal, posisi & animasi khasnya dipertahankan).
_VERBATIM_STYLE_IDS = {
    "builtin-impact", "builtin-pill",
    "builtin-neonpop", "builtin-api", "builtin-slidemasuk", "builtin-naikhalus",
    "builtin-ungupop", "builtin-karaokelive", "builtin-hollowglow",
    "builtin-comicstrip", "builtin-miringklasik",
    "builtin-hormozi", "builtin-glowputih", "builtin-comic",
    "builtin-neon", "builtin-boxminimal",
}


def out_size(fmt, resolution):
    # square = kanvas 9:16 sama seperti template; hanya video di tengah yang kotak
    key = "landscape" if fmt == "landscape" else "916"
    return SIZES[key].get(resolution, SIZES[key]["1080p"])


def ff_path(p: Path) -> str:
    """Escape path untuk argumen filter ffmpeg (C:\\x -> C\\:/x, apostrof di-escape)."""
    s = str(Path(p).resolve()).replace("\\", "/")
    return s.replace(":", "\\:").replace("'", "\\'")


def rel_filter_path(target: Path, base: Path) -> str:
    """Path relatif berslash maju untuk filter ffmpeg. Lain drive: pakai ff_path absolut."""
    try:
        rel = os.path.relpath(target, base).replace("\\", "/")
    except ValueError:
        return "'" + ff_path(target) + "'"
    if re.search(r"[\s'\\:,;\[\]=]", rel):
        return "'" + ff_path(target) + "'"
    return rel


def center_crop(src_w, src_h, ratio):
    """Kotak crop terbesar dengan rasio w/h tertentu, di tengah sumber."""
    if src_w / src_h > ratio:
        h = src_h
        w = even(h * ratio)
    else:
        w = src_w
        h = even(w / ratio)
    return w, h, even((src_w - w) / 2), even((src_h - h) / 2)


def _crop(box, W, H):
    w, h, x, y = box
    return f"crop={w}:{h}:{x}:{y},scale={W}:{H}:flags=lanczos,setsar=1"


def _layout_filter(seg, W, H, tag):
    """Filter untuk satu segmen."""
    if seg["kind"] == "fit-gameplay":
        return _fit_filter(W, H)
    if seg["kind"] == "multi":
        # podcast banyak orang: rows = jumlah panel per baris, row_frac = tinggi
        # relatif tiap baris (mis. [3,2] @ [0.4,0.6] = 3 atas + 2 bawah)
        boxes = seg["boxes"]
        rows = seg.get("rows") or [len(boxes)]
        fr = seg.get("row_frac") or [1.0 / len(rows)] * len(rows)
        hs, acc = [], 0
        for i, f in enumerate(fr):
            hh = (H - acc) if i == len(fr) - 1 else max(2, int(round(H * f / 2) * 2))
            hs.append(hh)
            acc += hh
        parts = [f"split={len(boxes)}" + "".join(f"[{tag}m{i}]" for i in range(len(boxes)))]
        i, row_labels = 0, []
        for r, (k, hh) in enumerate(zip(rows, hs)):
            cw = max(2, (W // k) // 2 * 2)
            labs = []
            for _ in range(k):
                parts.append(f"[{tag}m{i}]{_crop(boxes[i], cw, hh)}[{tag}p{i}]")
                labs.append(f"[{tag}p{i}]")
                i += 1
            if k == 1:
                row_labels.append(labs[0])
            else:
                rl = f"{tag}r{r}"
                parts.append("".join(labs) + f"hstack=inputs={k},scale={W}:{hh}[{rl}]")
                row_labels.append(f"[{rl}]")
        parts.append("".join(row_labels) + f"vstack=inputs={len(rows)}")
        return ";".join(parts)
    if seg["kind"] in ("dual", "gaming"):
        top = seg.get("top", H // 2 // 2 * 2)
        if seg.get("ext_box") is not None:
            # panel facecam dari video eksternal (pad [N:v]); panel lain dari stream utama
            pad = seg.get("ext_pad") or "[1:v]"
            src_box = seg["boxes"][0]
            def _panel(box, ph):
                return _crop(box, W, ph) if box else _fit_filter(W, ph)
            if seg.get("ext_pos") == "bottom":
                ct = _panel(src_box, top)               # gameplay di atas
                cb = _crop(seg["ext_box"], W, H - top)  # video ext di bawah
                return (f"{ct}[{tag}ta];{pad}setpts=PTS-STARTPTS,{cb}[{tag}tb];"
                        f"[{tag}ta][{tag}tb]vstack=inputs=2")
            cb = _panel(src_box, H - top)               # gameplay di bawah
            ct = _crop(seg["ext_box"], W, top)         # video ext di atas
            return (f"{cb}[{tag}tb];{pad}setpts=PTS-STARTPTS,{ct}[{tag}ta];"
                    f"[{tag}ta][{tag}tb]vstack=inputs=2")
        filters = [
            _crop(box, W, height) if box else _fit_filter(W, height)
            for box, height in zip(seg["boxes"], (top, H - top))
        ]
        return (f"split=2[{tag}a][{tag}b];[{tag}a]{filters[0]}[{tag}ta];"
                f"[{tag}b]{filters[1]}[{tag}tb];[{tag}ta][{tag}tb]vstack=inputs=2")
    return _crop(seg["boxes"][0], W, H)


def _fit_filter(w, h, y=0.5, color="#000000"):
    return (f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)*{y}:color={color},setsar=1")


def segments_graph(segs, W, H):
    """Gabungkan segmen berlayout beda dalam satu filter_complex -> [base]."""
    if len(segs) == 1:
        if segs[0].get("ext_box") is not None:
            segs[0]["ext_pad"] = "[1:v]"
        return f"[0:v]{_layout_filter(segs[0], W, H, 'q0')}[base]"
    n = len(segs)
    for k, sg in enumerate(segs):
        if sg.get("ext_box") is not None:
            sg["ext_pad"] = f"[{n + k}:v]"   # input video eksternal ke-k (setelah n input sumber)
    parts = [f"[0:v]split={n}" + "".join(f"[i{k}]" for k in range(n))]
    for k, sg in enumerate(segs):
        end = "" if k == n - 1 else f":end={sg['e']:.4f}"
        parts.append(f"[i{k}]trim=start={sg['s']:.4f}{end},setpts=PTS-STARTPTS,{_layout_filter(sg, W, H, f'q{k}')}[s{k}]")
    parts.append("".join(f"[s{k}]" for k in range(n)) + f"concat=n={n}:v=1:a=0,setsar=1[base]")
    return ";".join(parts)


def gameplay_avoid_facecam(bx, bw, fc, src_w, max_shift=0.12):
    """Geser crop gameplay (bawah) supaya kotak facecam tidak ikut terpotong di pinggirnya.

    Hanya bergeser kalau cukup kecil (<= 12% lebar sumber); kalau facecam ada di tengah, biarkan.
    """
    if not fc:
        return bx
    if fc.get("rect"):
        x0, x1 = fc["rect"][0] * src_w, fc["rect"][2] * src_w
    else:  # tepi kotak tidak ketemu: perkirakan lebar webcam sekitar 3x lebar wajah
        x0, x1 = (fc["cx"] - fc["w"] * 1.5) * src_w, (fc["cx"] + fc["w"] * 1.5) * src_w
    left, right = bx, bx + bw
    if x1 <= left or x0 >= right:
        return bx  # tidak beririsan
    limit = src_w * max_shift
    if (x0 + x1) / 2 > (left + right) / 2:   # facecam di sisi kanan crop: geser ke kiri
        shift = right - x0
        nb = bx - shift
    else:                                     # facecam di sisi kiri crop: geser ke kanan
        shift = x1 - left
        nb = bx + shift
    if shift > limit or nb < 0 or nb + bw > src_w:
        return bx
    return even(nb)


def _manual_crop_box(rect, ratio, src_w, src_h):
    """Ubah kotak manual ternormalisasi [x,y,w,h] (0..1) jadi piksel (w,h,x,y) berasio tepat."""
    rx = max(0.0, min(1.0, float(rect[0]))) * src_w
    ry = max(0.0, min(1.0, float(rect[1]))) * src_h
    rw = max(0.05, min(1.0, float(rect[2]))) * src_w
    rh = max(0.05, min(1.0, float(rect[3]))) * src_h
    rw = min(rw, src_w - rx)
    rh = min(rh, src_h - ry)
    cx, cy = rx + rw / 2, ry + rh / 2
    if rw / max(rh, 1.0) > ratio:
        h = rh
        w = h * ratio
    else:
        w = rw
        h = w / ratio
    return tracking._fit(w, h, cx - w / 2, cy - h / 2, src_w, src_h)


def manual_fill(sw, sh, ratio, opts):
    w, h, _, _ = center_crop(sw, sh, ratio)
    zoom = opts.get("zoom", 1)
    w, h = max(2, w / zoom), max(2, h / zoom)
    return tracking._fit(w, h, (sw - w) * opts.get("x", 0.5), (sh - h) * opts.get("y", 0.5), sw, sh)


def format_layout(fmt, src_w, src_h, W, H, gaming_split=0.50, analysis=None, gaming_crop=None, framing=None, ext=None):
    """Koordinat crop (w,h,x,y) dan tinggi panel dalam piksel output untuk editor dan FFmpeg."""
    opts = framing or {}
    mode = opts.get("mode", "auto")
    if fmt == "original":
        # Potongan mentah: frame penuh resolusi sumber, tanpa crop/overlay.
        return [{"s": 0.0, "e": 0.0, "kind": "single", "boxes": [(src_w, src_h, 0, 0)]}]
    if fmt == "template916":
        # Template Frame: latar = gambar template, video 16:9 fit-lebar di area
        # atas yang aman; judul/sumber/branding dirender di overlay_graph.
        return [{"s": 0.0, "e": 0.0, "kind": "template", "y": opts.get("y", 0.28),
                 "template_id": opts.get("template_id"), "preset_id": opts.get("preset_id")}]
    if fmt == "blurbg916" or mode == "fit" or (fmt == "landscape" and mode == "auto"):
        kind = "blur" if (opts.get("background") or ("blur" if fmt == "blurbg916" else "black")) == "blur" else "fit"
        color = opts.get("color")
        if opts.get("background") != "solid" or not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            color = "#000000"
        return [{"s": 0.0, "e": 0.0, "kind": kind, "y": opts.get("y", 0.5), "color": color,
                 "blur": opts.get("blur", 24), "dim": opts.get("dim", 0.08)}]
    if fmt != "gaming916" and mode == "fill":
        box = manual_fill(src_w, src_h, W / H, opts)
        return [{"s": 0.0, "e": 0.0, "kind": "single", "boxes": [box]}]
    if fmt in ("face916", "square"):
        # square + template universal: base video dibuat persegi di-center wajah
        # (video_graph memakai LW=LH), jadi anchor wajah di tengah kotak.
        _uni_sq = fmt == "square" and bool((framing or {}).get("uni_template"))
        if analysis and analysis.get("shots"):
            # Face 9:16: saklar "2 Layar Terbagi" (format_options.split_screen) menentukan
            # boleh/tidaknya shot 2 wajah dipecah jadi 2 panel atas-bawah.
            _ppl = opts.get("people")
            people = _ppl if str(_ppl).lower() == "auto" else int(_ppl or 2)
            segs = tracking.layout_segments(
                analysis, W / H, src_w, src_h,
                allow_dual=(fmt == "face916" and opts.get("split_screen", True)),
                people=people if fmt == "face916" else 2,
                face_anchor=0.5 if _uni_sq else 0.38,
                tight=_uni_sq)
        else:
            w, h, x, y = center_crop(src_w, src_h, W / H)
            segs = [{"s": 0.0, "e": 0.0, "kind": "single", "boxes": [(w, h, x, y)]}]
        if fmt == "face916" and analysis and opts.get("shots"):
            overrides = {(round(item["s"], 4), round(item["e"], 4)): item for item in opts["shots"]}
            for shot in segs:
                chosen = overrides.get((round(shot["s"], 4), round(shot["e"], 4)))
                if chosen:
                    shot.update(kind="single", boxes=[manual_fill(src_w, src_h, W / H, chosen)])
        return segs
    if fmt == "gaming916":
        gc = gaming_crop or {}
        manual = gc.get("mode") == "manual"
        ranges = (analysis or {}).get("facecams") if not manual else None
        if not ranges:
            ranges = [{"s": 0.0, "e": 0.0, "facecam": (analysis or {}).get("facecam")}]
        return [_gaming_layout(seg, src_w, src_h, W, H, gaming_split, gc, ext) for seg in ranges]
    raise ValueError(f"format tidak dikenal: {fmt}")


def _ext_probe(path):
    """Probe ringan video eksternal (tanpa syarat audio) -> dict w/h/fps/dur."""
    import subprocess
    p = subprocess.run(
        [str(FFPROBE), "-v", "error",
         "-show_entries", "stream=codec_type,width,height,r_frame_rate:format=duration",
         "-of", "json", str(path)],
        capture_output=True, creationflags=NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError("Video facecam tidak bisa dibaca")
    info = json.loads(p.stdout or "{}")
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("width")), None)
    if not v:
        raise RuntimeError("Video facecam tidak punya stream video")
    num, den = (v.get("r_frame_rate") or "30/1").split("/")
    try:
        dur = float((info.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    return {"w": int(v["width"]), "h": int(v["height"]),
            "fps": float(num) / float(den or 1), "dur": dur,
            "has_audio": any(s.get("codec_type") == "audio" for s in streams)}


_IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


def _ext_image_fc(path, w, h):
    """Deteksi wajah di gambar statis -> fc ternormalisasi (cx,cy,w,h); None bila tak ada."""
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None
        ih, iw = img.shape[:2]
        det = cv2.FaceDetectorYN.create(str(YUNET), "", (iw, ih), tracking.MIN_SCORE, 0.3, 50)
        _, faces = det.detect(img)
        if faces is None or len(faces) == 0:
            return None
        f = max(faces, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
        x, y, bw, bh = f
        return {"cx": (x + bw / 2) / iw, "cy": (y + bh / 2) / ih, "w": bw / iw, "h": bh / ih}
    except Exception:  # noqa: BLE001
        return None


def _ext_facecam(path, need_s, job):
    """Video/gambar facecam gaming eksternal: probe + analisis wajah (di-cache per file).
    Return {"path","w","h","dur","fc","kind","has_audio"} — fc=None -> crop tengah."""
    import hashlib
    import subprocess  # noqa: F401  (dipakai _ext_probe)
    p = Path(path)
    st = p.stat()
    key = hashlib.md5(f"{p}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:16]
    cdir = DATA / "fc_ext"
    cfile = cdir / f"{key}.json"
    meta = None
    if cfile.is_file():
        try:
            meta = json.loads(cfile.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            meta = None
    if meta is not None and "has_audio" not in meta:
        # cache lama (sebelum ada pelacakan audio): probe ulang info audio saja
        try:
            meta["has_audio"] = bool(_ext_probe(p).get("has_audio"))
            meta.setdefault("kind", "video")
            try:
                cfile.write_text(json.dumps(meta), encoding="utf-8")
            except OSError:
                pass
        except Exception:  # noqa: BLE001
            meta["has_audio"] = False
    if meta is None:
        is_img = p.suffix.lower() in _IMG_EXT
        pr = _ext_probe(p)
        if is_img:
            meta = {**pr, "kind": "image", "dur": max(1.0, need_s),
                    "fc": _ext_image_fc(p, pr["w"], pr["h"])}
        else:
            # analisis wajah: agregat track wajah dominan di seluruh video terpakai
            res = tracking.analyze(str(p), 0.0, min(max(1.0, pr["dur"] or need_s), need_s, 90.0),
                                   pr["w"], pr["h"], job, pr["fps"] or 30.0)
            best = None
            for sh in (res.get("shots") or []):
                for tr in (sh.get("tracks") or []):
                    score = float(tr.get("presence") or 0) * float(tr.get("w") or 0)
                    if best is None or score > best[0]:
                        best = (score, tr)
            fc = None
            if best:
                tr = best[1]
                fc = {"cx": tr["cx"], "cy": tr["cy"], "w": tr["w"], "h": tr["h"]}
            meta = {**pr, "kind": "video", "fc": fc}
        try:
            cdir.mkdir(parents=True, exist_ok=True)
            cfile.write_text(json.dumps(meta), encoding="utf-8")
        except OSError:
            pass
    return {"path": str(p), "w": meta["w"], "h": meta["h"], "dur": meta.get("dur") or 0.0,
            "fc": meta.get("fc"), "kind": meta.get("kind") or "video",
            "has_audio": bool(meta.get("has_audio"))}


def _gaming_layout(seg, sw, sh, W, H, split, gc, ext=None):
    top_h = even(H * split)
    bot_h = H - top_h
    manual = gc.get("mode") == "manual"
    fc = seg["facecam"]
    if ext is not None:
        # Panel facecam diganti video eksternal: crop di ruang piksel video tsb,
        # mengikuti wajah (facecam_box) atau tengah bila tak ada wajah.
        # Panel gameplay tetap dari video sumber.
        if gc.get("gameplay_fit"):
            bottom = None
        elif manual and gc.get("gameplay"):
            bottom = _manual_crop_box(gc["gameplay"], W / bot_h, sw, sh)
        else:
            w, h, x, y = center_crop(sw, sh, W / bot_h)
            bottom = (w, h, gameplay_avoid_facecam(x, w, None, sw), y)
        fc_e = ext.get("fc")
        if fc_e:
            ebox = tracking.facecam_box(fc_e, W / top_h, ext["w"], ext["h"])
        else:
            w0, h0, x0, y0 = center_crop(ext["w"], ext["h"], W / top_h)
            ebox = tracking._fit(w0, h0, x0, y0, ext["w"], ext["h"])
        if gc.get("swap"):
            return {**seg, "kind": "gaming", "top": bot_h, "boxes": [bottom],
                    "ext_box": ebox, "ext_pos": "bottom"}
        return {**seg, "kind": "gaming", "top": top_h, "boxes": [bottom],
                "ext_box": ebox, "ext_pos": "top"}
    if not manual and not fc and gc.get("no_facecam") == "fit":
        return {**seg, "kind": "fit-gameplay"}
    if manual and gc.get("facecam"):
        top = _manual_crop_box(gc["facecam"], W / top_h, sw, sh)
    elif fc:
        top = tracking.facecam_box(fc, W / top_h, sw, sh)
    else:
        w, h, _, _ = center_crop(sw, sh, W / top_h)
        w, h = max(2, even(w / 2)), max(2, even(h / 2))
        top = (w, h, even((sw - w) / 2), 0)

    if gc.get("gameplay_fit"):
        bottom = None
    elif manual and gc.get("gameplay"):
        bottom = _manual_crop_box(gc["gameplay"], W / bot_h, sw, sh)
    else:
        w, h, x, y = center_crop(sw, sh, W / bot_h)
        bottom = (w, h, gameplay_avoid_facecam(x, w, fc, sw), y)
    if gc.get("swap"):
        top, bottom, top_h = bottom, top, bot_h
    return {**seg, "kind": "gaming", "top": top_h, "boxes": [top, bottom]}


def video_graph(fmt, src_w, src_h, W, H, gaming_split=0.50, analysis=None, gaming_crop=None, framing=None, ext=None):
    # square + template universal: base = video persegi (LW=LH) di-center wajah;
    # jendela overlay menampilkan seluruh base, kanvas output tetap 9:16.
    _sq_base = fmt == "square" and bool((framing or {}).get("uni_template"))
    LW, LH = (min(W, H), min(W, H)) if _sq_base else (W, H)
    segs = format_layout(fmt, src_w, src_h, LW, LH, gaming_split, analysis, gaming_crop, framing, ext)
    if segs[0]["kind"] == "template":
        # video 16:9 utuh, lebarnya = lebar output; latar & branding ditambah di overlay_graph
        return f"[0:v]scale={W}:-2:flags=lanczos,setsar=1[base]", None
    if segs[0]["kind"] not in ("fit", "blur"):
        pos = [(s["s"], s["e"], s["top"] / LH if s["kind"] == "gaming"
                else 0.58 if s["kind"] == "dual" else None) for s in segs]
        return segments_graph(segs, LW, LH), pos
    fit = f"scale={LW}:{LH}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos"
    shot = segs[0]
    y = shot.get("y", 0.5)
    if shot["kind"] == "fit":
        return f"[0:v]{_fit_filter(LW, LH, y, shot['color'])}[base]", None
    if shot["kind"] == "blur":
        radius = min(shot["blur"], min(LW, LH) // 4)
        dim = shot["dim"]
        return (f"[0:v]split=2[bg][fg];"
                f"[bg]scale={LW}:{LH}:force_original_aspect_ratio=increase,crop={LW}:{LH},boxblur={radius}:2,drawbox=0:0:iw:ih:color=black@{dim}:t=fill[bgb];"
                f"[fg]{fit}[fgs];[bgb][fgs]overlay=(W-w)/2:(H-h)*{y},setsar=1[base]"), None




def parse_clip_segments(clip: dict) -> list[dict]:
    """Parse kolom clips.segments (JSON/list) menjadi daftar [{"s": float, "e": float, "note": str}, ...]."""
    import json
    raw = clip.get("segments")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raw = []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        try:
            if isinstance(item, dict):
                s, e = float(item["s"]), float(item["e"])
                note = str(item.get("note") or "")[:80].strip()
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                s, e = float(item[0]), float(item[1])
                note = ""
            else:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if s >= 0 and e - s >= 0.4:
            out.append({"s": round(s, 3), "e": round(e, 3), "note": note})
    return out


def clip_segments(clip: dict, source_dur: float | None = None) -> list[tuple[float, float]]:
    """Kembalikan daftar segmen sumber [(s, e), ...] untuk klip.

    - Kompilasi (segments tidak kosong): daftar potongan [(s1, e1), (s2, e2), ...].
      Jika hook_clip_on juga aktif (>=2 segmen), tambahkan teaser 5 dtk dari peak_s di awal bila belum di awal.
    - Normal: [(start_s, end_s)]
    - Hook 5 dtk di depan (hook_clip_on=1):
      [(h_start, h_end), (m_start, m_end)]
      = 5 detik momen viral/heatmap di awal, lalu sisa durasinya adalah momen tepat sebelum kejadian itu.
    """
    custom = parse_clip_segments(clip)
    if custom:
        max_e = max(x["e"] for x in custom)
        src_dur = float(source_dur) if source_dur and source_dur > 0 else max_e
        segs = []
        for x in custom:
            s = max(0.0, min(x["s"], src_dur))
            e = max(0.0, min(x["e"], src_dur))
            if e - s >= 0.4:
                segs.append((round(s, 3), round(e, 3)))
        if segs:
            if clip.get("hook_clip_on") and len(segs) >= 2:
                peak = clip.get("peak_s")
                if peak is not None:
                    pk = float(peak)
                    # jika peak berada di segmen selain segmen pertama, taruh teaser 5 dtk di depan
                    first_s, first_e = segs[0]
                    if not (first_s <= pk < first_e):
                        h_s = max(0.0, min(pk, max(0.0, src_dur - 2.5)))
                        h_e = min(src_dur, h_s + 5.0)
                        for ss, se in segs:
                            if ss <= pk < se:
                                h_e = min(se, h_s + 5.0)
                                break
                        if h_e - h_s >= 1.5:
                            segs = [(round(h_s, 3), round(h_e, 3)), *segs]
            return segs

    start, end = float(clip["start_s"]), float(clip["end_s"])
    total = max(3.0, end - start)
    if not clip.get("hook_clip_on") or total < 10.0:
        return [(start, end)]
    src_dur = float(source_dur) if source_dur and source_dur > end else end
    hook_dur = min(5.0, max(2.5, total * 0.25))
    main_dur = max(3.0, total - hook_dur)
    peak = clip.get("peak_s")
    if peak is None:
        peak = start + total * 0.65
    h_start = max(0.0, min(float(peak), max(0.0, src_dur - hook_dur)))
    h_end = min(src_dur, h_start + hook_dur)
    # bagian kedua = momen sebelum kejadian viral (mis. 25 dtk sebelum momen 5 dtk untuk klip 30 dtk)
    if h_start >= 3.0:
        m_end = h_start
        m_start = max(0.0, m_end - main_dur)
        if m_end - m_start < 3.0:
            m_start, m_end = start, min(src_dur, start + main_dur)
    else:
        m_start = start
        m_end = min(src_dur, start + main_dur)
    return [(round(h_start, 3), round(h_end, 3)), (round(m_start, 3), round(m_end, 3))]


def _stage_fonts(work: Path):
    """Salin font bawaan + custom_fonts/ ke work/fonts agar libass menemukan semua family.

    fontsdir libass hanya menerima satu direktori, jadi keduanya disatukan di folder kerja.
    """
    import shutil

    dst = work / "fonts"
    try:
        dst.mkdir(exist_ok=True)
        n = 0
        for p in list(FONTS.glob("*.ttf")) + list(FONTS.glob("*.otf")):
            shutil.copy2(p, dst / p.name)
            n += 1
        # custom_fonts bisa bersubfolder — pertahankan struktur agar nama file
        # yang sama di folder berbeda tidak saling timpa (fontconfig rekursif)
        for p in CUSTOM_FONTS.rglob("*"):
            if p.suffix.lower() in (".ttf", ".otf") and p.is_file():
                rel = p.relative_to(CUSTOM_FONTS)
                target = dst / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, target)
                n += 1
        return "fonts" if n else None
    except OSError:
        return None


def _tpl_video_h(src_w, src_h, W, H):
    """Perkiraan tinggi video hasil scale=W:-2 (dipakai untuk layout Template Frame)."""
    if not src_w or not src_h:
        return H // 2
    return min(H, even(W * src_h / src_w))


def _tpl_layout(opts, clip, W, H, src_w, src_h, title_size_px=None):
    """Posisi video & kotak judul Template Frame (area aman) dalam ruang W×H.

    Susunan otomatis: teks Source tepat di atas kotak judul (±17–19%), kotak
    putih judul di zona atas, video 16:9 di bawahnya (area bawah & kanan kosong
    untuk UI sosmed). Blok default digeser ±3–4% ke atas; kotak judul yang
    tinggi tetap mendorong video ke bawahsecukupnya.
    """
    try:
        y = float(opts.get("y", 0.235))
    except (TypeError, ValueError):
        y = 0.235
    y = max(0.0, min(1.0, y))
    vh = _tpl_video_h(src_w, src_h, W, H)
    title = ("" if opts.get("title_off")
             else (opts.get("title") or clip.get("hook_title") or "")).strip()
    tsize = title_size_px or round(min(162, max(44, vh * 0.30)))
    fit = (pngbox.fit_title(title, W, tsize, max_lines=3,
                            min_size=max(30, round(H * 0.02)),
                            max_box_h=round(H * 0.34)) if title else None)
    if fit:
        tsize = fit["tsize"]
    bm = fit
    box_h = bm["box_h"] if bm else 0
    gap = round(H * 0.03)
    # zona header: kotak judul mulai ±19% (ada judul) / ±12% (tanpa judul)
    top_zone = round(H * (0.19 if box_h else 0.12))
    vy = int(round((H - vh) * y))
    vy = max(top_zone + box_h + gap, min(vy, H - vh))
    box_top = vy - gap - box_h
    # teks Source rata tengah tepat di atas kotak judul
    src_y = max(round(H * 0.10), box_top - 52)
    return {"vh": vh, "vy": vy, "tsize": tsize, "box_h": box_h,
            "box_top": box_top, "src_y": src_y, "title": title,
            "title_lines": (fit or {}).get("lines"),
            "title_lh": (fit or {}).get("line_h")}


def _uni_brand_items(opts, clip, W, H, sx, sy, box, bg=None, vbottom=None):
    """Item teks ASS untuk Template Universal: nama channel sumber di kanan ikon
    YouTube atas, judul di kotak putih, dan nama channel kreator di samping
    ikon medsos bawah — semua pada koordinat tetap desain 1080×1920.
    bg = path gambar template untuk sampling kecerahan latar teks."""
    items = []
    grid = _luma_grid(bg) if bg else None
    s = min(sx, sy)
    fy = H / 1920.0
    fcol, _msz = _brand_opts(opts)
    chan = _clean_chan(clip.get("source_channel"))
    if chan:
        # nama sumber center, tepat di atas kotak judul putih (font ~64px)
        fs = min(_src_fs(opts, chan.upper(), 800, 1920, fy), int(round(64 * fy)))
        items.append({"text": chan.upper(), "x": W // 2, "y": int(140 * sy), "an": 5,
                      "style": "BrandSm",
                      "tags": (f"\\fnPoppins ExtraBold\\fs{fs}"
                               + _chan_tags(None, s, force="#FFD500"))})
    if box:
        tcolor = str(opts.get("title_color") or opts.get("color") or "#111111")
        tfont = str(opts.get("title_font") or opts.get("font") or "Poppins ExtraBold").strip()[:60]
        try:
            usz = int(opts.get("title_size") or opts.get("size") or 0)
        except (TypeError, ValueError):
            usz = 0
        tsize = (max(20, min(260, int(round(usz * sy)))) if usz
                 else min(162, int(round(box["box_h"] * 0.72))))
        # auto-fit: perkecil font hingga baris terlebar muat dengan margin
        # aman (60px kiri-kanan @1080) dan tinggi kotak tidak terlampaui
        bw_box = box.get("box_w") or W
        max_tw = max(40, bw_box - int(120 * s))
        while tsize > 20:
            tl = _title_lines(box["title"], tsize, max_tw)
            widest = max(_est_w(l, tsize) for l in tl)
            if widest <= max_tw and len(tl) * tsize * 1.15 <= box["box_h"]:
                break
            tsize = int(tsize * 0.9)
        fx = opts.get("fx")
        cs = opts.get("capcut")
        base = {"text": box["title"], "x": W // 2,
                "y": box["box_top"] + box["box_h"] // 2, "an": 5,
                "style": "BrandTitle",
                "tags": f"\\fn{tfont}\\1c{ass_color(tcolor)}&\\bord0\\shad0\\fs{tsize}"}
        if isinstance(cs, dict) and cs:
            titems = _capcut_title_item(base, cs)
        else:
            titems = _fx_title_items(base, fx, min(sx, sy), max_w=(box.get("box_w") or W) * 0.9,
                                     light_bg=True)
        items += _apply_title_anim(titems, opts.get("title_anim"))
    # semua nama channel: putih semibold di dalam kartu gelap
    # (kartu + logo = overlay PNG, lihat _chan_card_filters di overlay_graph)
    for cd in _chan_cards(opts, W, H, 1080, 1920, mode="uni", vbottom=vbottom):
        t = cd["name"]
        bx, by, bw, bh = cd["drect"]
        luma = (_region_luma(grid, 1080, 1920, bx + 8, by + 8, bw - 16, bh - 16)
                if grid else None)
        fs = min(_src_fs(opts, t, bw - 105, 1920, fy), cd["fs_max"])
        tx, ty = cd["text"]
        items.append({"text": t, "x": tx, "y": ty, "an": 4, "style": "BrandSm",
                      "tags": (f"\\fnPoppins ExtraBold\\fs{fs}"
                               + _chan_tags(luma, s, force="#FFFFFF"))})
    return items or None


# ---------- overlay viral (Face 9:16 / Blur BG / Landscape) ----------

# grid 2 kolom × 2 baris pada area aman bawah kanvas desain 1080×1920
_VF_SOC = [("youtube", "YT", "FF0000", 48, 1660), ("facebook", "f", "1877F2", 470, 1660),
           ("instagram", "Ig", "C13584", 48, 1730), ("tiktok", "Tt", "010101", 470, 1730)]


def _ass_circle(r: float) -> str:
    """Path drawing lingkaran ASS (pusat 0,0) untuk badge ikon platform."""
    k = r * 0.5523
    return (f"m 0 {-r:.1f} b {k:.1f} {-r:.1f} {r:.1f} {-k:.1f} {r:.1f} 0 "
            f"b {r:.1f} {k:.1f} {k:.1f} {r:.1f} 0 {r:.1f} "
            f"b {-k:.1f} {r:.1f} {-r:.1f} {k:.1f} {-r:.1f} 0 "
            f"b {-r:.1f} {-k:.1f} {-k:.1f} {-r:.1f} 0 {-r:.1f}")


def _ass_hex6(h: str) -> str:
    """'#RRGGBB' -> '&H00BBGGRR&' (format warna ASS)."""
    h = (h or "#FFFFFF").lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def _badge_style(badge: str, ltr: str, s: float):
    """(nama_style, baris_Style) untuk badge lingkaran \\p1.

    Override warna inline diabaikan libass pada drawing vektor, jadi warna
    harus dibake ke definisi style (PrimaryColour=badge, OutlineColour=huruf).
    """
    name = "BB" + re.sub(r"[^0-9A-Fa-f]", "", badge + ltr).upper()[:12]
    outline = max(1, int(round(2 * s)))
    line = (f"Style: {name},Poppins SemiBold,36,{ass_color(badge)},{ass_color(badge)},"
            f"{ass_color(ltr)},&H00000000,0,0,0,0,100,100,0,0,1,{outline},0,5,60,60,0,1\n")
    return name, line


def _wrap_text(text: str, fs: int, max_w: float) -> list[str]:
    """Pecah teks menjadi baris agar muat dalam max_w piksel (estimasi 0.52em/karakter).
    Kata yang lebih panjang dari max_w dipecah per karakter agar tidak pernah
    meluber keluar frame."""
    words = (text or "").split()
    cpl = max(4, int(max_w / max(1.0, fs * 0.52)))
    lines, cur = [], ""
    for w in words:
        if len(w) > cpl:  # kata raksasa -> potong per ~cpl karakter
            for i in range(0, len(w), cpl):
                part = w[i:i + cpl]
                t = f"{cur} {part}".strip()
                if cur and len(t) * fs * 0.52 > max_w:
                    lines.append(cur)
                    cur = part
                else:
                    cur = t
            continue
        t = f"{cur} {w}".strip()
        if cur and len(t) * fs * 0.52 > max_w:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines or [text or ""]


_FX_VALID = {"normal", "box", "lines_tb", "hollow", "brackets", "corner", "dash",
             "yellow_box", "tiltbox", "brackets_bold", "search", "left_bracket",
             "subbar", "twotone", "lowerthird", "corners", "block_lines",
             "vblock", "hotred", "komedi", "cleanshadow", "splitaccent", "newsticker",
             "hormozi", "tiktokpink", "cyberneon", "darkpill", "goldpill",
             "vkom1", "vkom2", "vpop"}

# aksen tetap gaya CapCut untuk bingkai blok
_ACC_YELLOW = "&H0015CCFA"   # #FACC15 (ASS BGR)
_ACC_RED = "&H001419E5"      # #E51914-ish merah
_ACC_WHITE = "&H00FFFFFF"
_ACC_BLACK = "&H00000000"
_ACC_PINK = "&H00552CFE"      # #FE2C55 TikTok pink (ASS BGR)


def _est_w(text: str, fs: int) -> float:
    """Estimasi lebar teks (em: kapital ~0.58, lain ~0.52)."""
    caps = sum(1 for c in text if c.isupper() or not c.isalpha())
    return len(text) * fs * 0.52 + caps * fs * 0.06


def _rect_item(x, y, w, h, color, tags_extra=""):
    """Item ASS drawing: persegi/empat persegi panjang terisi, terpusat di (x,y)."""
    hw, hh = w / 2.0, h / 2.0
    d = (f"m {-hw:.1f} {-hh:.1f} l {hw:.1f} {-hh:.1f} l {hw:.1f} {hh:.1f} "
         f"l {-hw:.1f} {hh:.1f}")
    return {"text": d, "x": int(x), "y": int(y), "an": 5, "style": "BrandSm",
            "tags": f"\\p1\\bord0\\shad0&{tags_extra}&\\1c{color}&"}


def _rr_item(x, y, w, h, r, color, tags_extra=""):
    """Item ASS drawing: persegi panjang membulat (pill) via bezier, pusat (x,y)."""
    hw, hh = w / 2.0, h / 2.0
    r = min(r, hw, hh)
    k = 0.5523 * r
    d = (f"m {-hw + r:.1f} {-hh:.1f} l {hw - r:.1f} {-hh:.1f} "
         f"b {hw - r + k:.1f} {-hh:.1f} {hw:.1f} {-hh + r - k:.1f} {hw:.1f} {-hh + r:.1f} "
         f"l {hw:.1f} {hh - r:.1f} "
         f"b {hw:.1f} {hh - r + k:.1f} {hw - r + k:.1f} {hh:.1f} {hw - r:.1f} {hh:.1f} "
         f"l {-hw + r:.1f} {hh:.1f} "
         f"b {-hw + r - k:.1f} {hh:.1f} {-hw:.1f} {hh - r + k:.1f} {-hw:.1f} {hh - r:.1f} "
         f"l {-hw:.1f} {-hh + r:.1f} "
         f"b {-hw:.1f} {-hh + r - k:.1f} {-hw + r - k:.1f} {-hh:.1f} {-hw + r:.1f} {-hh:.1f}")
    return {"text": d, "x": int(x), "y": int(y), "an": 5, "style": "BrandSm",
            "tags": f"\\p1\\bord0\\shad0&{tags_extra}&\\1c{color}&"}


def _poly_item(points, color, x, y, an=5):
    """Item ASS drawing: poligon terisi dari daftar titik (relatif pusat x,y)."""
    d = "m " + " l ".join(f"{px:.1f} {py:.1f}" for px, py in points)
    return {"text": d, "x": int(x), "y": int(y), "an": an, "style": "BrandSm",
            "tags": f"\\p1\\bord0\\shad0&\\1c{color}&"}


def _title_lines(txt: str, fs: int, max_w: float) -> list[str]:
    return _wrap_text(txt, fs, max_w)


def _split_two(txt: str) -> tuple[str, str]:
    """Bagi kata menjadi dua grup seimbang untuk gaya 2-baris."""
    words = (txt or "").split()
    if len(words) <= 1:
        return txt or "", ""
    half = (len(words) + 1) // 2
    return " ".join(words[:half]), " ".join(words[half:])


# Animasi judul (in-animation) — tag ASS \t/\move/\fad per item.
# x,y = posisi center item (an5) dalam piksel output.
def _title_anim_tags(anim, x, y):
    a = str(anim or "normal").lower()
    x, y = int(x), int(y)
    if a == "fade":
        return "\\fad(400,0)"
    if a == "pop":
        return ("\\fad(60,0)\\t(0,400,\\fscx0\\fscy0)\\t(400,620,\\fscx118\\fscy118)"
                "\\t(620,800,\\fscx97\\fscy97)\\t(800,980,\\fscx100\\fscy100)")
    if a == "bounce":
        return (f"\\fad(80,0)\\move({x},{y + 140},{x},{y - 34},0,320)"
                f"\\move({x},{y - 34},{x},{y},320,560)")
    if a == "naik":
        return f"\\fad(120,0)\\move({x},{y + 110},{x},{y},0,450)"
    if a == "kiri":
        return f"\\fad(120,0)\\move({x + 120},{y},{x},{y},0,450)"
    if a == "kanan":
        return f"\\fad(120,0)\\move({x - 120},{y},{x},{y},0,450)"
    if a == "putar":
        return ("\\fad(80,0)\\t(0,550,\\fscx0\\fscy0\\frz-540)"
                "\\t(550,720,\\fscx105\\fscy105\\frz-360)"
                "\\t(720,900,\\fscx100\\fscy100\\frz0)")
    if a == "zoom":
        return ("\\fad(60,0)\\t(0,480,\\fscx0\\fscy0)\\t(480,760,\\fscx108\\fscy108)"
                "\\t(760,920,\\fscx100\\fscy100)")
    return ""


def _apply_title_anim(items: list, anim) -> list:
    """Tempelkan tag animasi ke tiap item judul (masing pakai x,y sendiri)."""
    if not items or str(anim or "normal").lower() == "normal":
        return items
    for it in items:
        t = _title_anim_tags(anim, it.get("x", 0), it.get("y", 0))
        if t:
            it["tags"] = (it.get("tags") or "") + "&" + t
    return items


def _capcut_title_item(item: dict, cs: dict) -> list[dict]:
    """Item judul bergaya CapCut (effectStyle.json) → list layer ASS:

    1. shadow layers — tekst solid warna shadow digeser per layer (glow/neon
       bertumpuk seperti di CapCut; ASS cuma punya 1 shadow native)
    2. stroke rings — tiap stroke = layer teks transparan ber-outline
       (outline majemuk CapCut → ring konsentris)
    3. fill utama — paling atas

    Urutan list = urutan gambar (bawah → atas). cs = params capcut.list_styles.
    """
    tags = item.get("tags") or ""
    mf = re.search(r"\\fn([^&]+)", tags)
    ms = re.search(r"\\fs(\d+)", tags)
    fs = int(ms.group(1)) if ms else 60
    font = (cs.get("font") or (mf.group(1).strip() if mf else "")).strip()[:60]
    base_tags = (f"\\fn{font}" if font else "") + f"&\\fs{fs}"
    x0, y0 = item.get("x", 0), item.get("y", 0)
    an, style, text = item.get("an", 5), item.get("style", "BrandTitle"), item.get("text")
    items = []

    def _mk(x, y, t):
        return {"text": text, "x": x, "y": y, "an": an, "style": style, "tags": t}

    def _ah(alpha):
        try:
            a = float(alpha if alpha is not None else 1.0)
        except (TypeError, ValueError):
            a = 1.0
        return f"{round((1.0 - max(0.0, min(1.0, a))) * 255):02X}"

    # 1) shadow layers (paling bawah)
    shadows = cs.get("shadows") or ([cs["shadow"]] if cs.get("shadow") else [])
    for sh in shadows[:6]:
        color = sh.get("color")
        try:
            dist = float(sh.get("dist") or 0)
        except (TypeError, ValueError):
            dist = 0.0
        if not color or dist <= 0:
            continue
        px = max(1, int(round(fs * dist * 0.04)))
        ang = math.radians(float(sh.get("angle") or 0))
        dx = int(round(px * math.sin(ang)))
        dy = int(round(-px * math.cos(ang)))
        bl = ""
        try:
            fe = float(sh.get("feather") or 0)
        except (TypeError, ValueError):
            fe = 0.0
        if fe > 0:
            bl = f"&\\blur{max(0.5, min(8.0, fe * fs * 0.5)):.1f}"
        items.append(_mk(x0 + dx, y0 + dy,
                         base_tags + f"&\\1c{ass_color(color)}&\\1a&H{_ah(sh.get('alpha'))}&"
                         f"\\bord0&\\shad0{bl}"))

    # 2) stroke rings — terluas di bawah, tersempit di atas (params baru & lama)
    strokes = cs.get("strokes")
    if not strokes and cs.get("stroke") and float(cs.get("stroke_w") or 0) > 0:
        strokes = [{"color": cs["stroke"], "w": float(cs["stroke_w"]), "alpha": 1.0}]
    for st in strokes or []:
        try:
            w = float(st.get("w") or 0)
        except (TypeError, ValueError):
            w = 0.0
        if w <= 0 or not st.get("color"):
            continue
        bord = max(1, min(int(fs * 0.4), int(round(fs * w * 0.5))))
        items.append(_mk(x0, y0,
                         base_tags + f"&\\1a&HFF&\\3a&H{_ah(st.get('alpha'))}&"
                         f"\\3c{ass_color(st['color'])}&\\bord{bord}&\\shad0"))

    # 3) fill utama — paling atas
    items.append(_mk(x0, y0,
                     base_tags + f"\\1c{ass_color(cs.get('fill') or '#FFFFFF')}&\\bord0&\\shad0"))
    return items


def _fx_title_items(item: dict, fx: str | None, s: float, max_w: float | None = None,
                    light_bg: bool = False) -> list[dict]:
    """16 template bingkai tipografi judul → list item ASS (teks + drawing vektor).

    item = {"text","x","y","an","style","tags"} dasar; y = pusat vertikal (an5).
    s = min(sx, sy) untuk ketebalan bingkai proporsional ke output.
    light_bg = True saat judul berada di atas kotak putih (dekorasi jadi gelap).
    """
    fx = fx if fx in _FX_VALID else "normal"
    txt = item.get("text") or ""
    tags = item.get("tags") or ""
    m = re.search(r"\\fs(\d+)", tags)
    fs = int(m.group(1)) if m else 60
    x, y, an, style = item.get("x", 0), item.get("y", 0), item.get("an", 5), item.get("style", "BrandTitle")
    mw = max_w or 960.0
    pad = max(10, int(18 * s))
    lw = max(2, int(round(2.5 * s)))          # garis tipis ~2-3px@1080
    lw_b = max(4, int(round(6 * s)))          # garis tebal
    tcol_m = re.search(r"\\1c(&H[0-9A-Fa-f]+&)", tags)
    tcol = tcol_m.group(1) if tcol_m else "&H00FFFFFF"
    lh = fs * 1.05
    # warna dekorasi garis/bracket: putih di atas video gelap, hitam di kotak putih
    WCOL = "&H00111111" if light_bg else _ACC_WHITE
    solid = lambda t, xx, yy, tg: {"text": t, "x": xx, "y": yy, "an": an,
                                   "style": style, "tags": f"{tags}{tg}"}
    # hollow: fill transparan, hanya outline
    hollow = lambda t, xx, yy, bd: {"text": t, "x": xx, "y": yy, "an": an,
                                    "style": style,
                                    "tags": f"{tags}&\\1a&HFF&\\bord{bd}&\\shad0&\\3c{WCOL}&"}
    if fx == "normal":
        # aksen otomatis: 1-2 kata terakhir kuning — judul tidak datar
        words = txt.split()
        if len(words) >= 2:
            n = 2 if len(words) >= 4 else 1
            pre = " ".join(words[:-n])
            acc = " ".join(words[-n:])
            wp = _est_w(pre, fs)
            wa = _est_w(acc, fs)
            ws = _est_w(" ", fs)
            items = []
            if pre:
                items.append({**item, "text": pre,
                              "x": int(round(x - (ws + wa) / 2))})
            items.append({**item, "text": acc,
                          "x": int(round(x + (wp + (ws if pre else 0.0)) / 2)),
                          "tags": f"{tags}&\\1c{_ACC_YELLOW}&"})
            return items
        return [item]

    if fx == "vblock":
        # Viral Block Kuning: blok kuning miring -2°, teks hitam ekstra tebal
        up = txt.upper()
        lines = _title_lines(up, fs, mw - 2 * pad)
        w = max(_est_w(l, fs) for l in lines) + 2 * pad * 1.2
        h = len(lines) * lh + int(fs * 0.34)
        items = [_rect_item(x, y, w, h, _ACC_YELLOW, "&\\frz-2")]
        cy = y - (len(lines) - 1) * lh / 2
        for l in lines:
            items.append({**solid(l, x, int(cy), "&\\frz-2&\\1c" + _ACC_BLACK + "&\\bord0&\\shad0&")})
            cy += lh
        return items

    if fx == "hotred":
        # Hook Merah Panas: putih tebal + shadow gelap + 1-2 kata terakhir di blok merah
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        h = len(lines) * lh
        top = y - h / 2
        cy = top + lh / 2
        items = []
        dxy = int(fs * 0.06)
        for l in lines:
            items.append(solid(l, x, int(cy + dxy), "&\\1c" + _ACC_BLACK + "&\\1a&H90&\\bord0&\\shad0&"))
            items.append(solid(l, x, int(cy), "&\\b1&"))
            cy += lh
        # blok merah di belakang 1-2 kata terakhir baris terakhir
        last = lines[-1] if lines else ""
        lw_ = [w_ for w_ in last.split(" ") if w_]
        if len(lw_) >= 2:
            n = 2 if len(lw_) >= 4 else 1
            acc = " ".join(lw_[-n:])
            wa = _est_w(acc, fs)
            wl = _est_w(last, fs)
            ax = x + wl / 2 - wa / 2 - int(fs * 0.1)
            ay = top + (len(lines) - 1) * lh + lh / 2
            items.append(_rect_item(ax, ay, wa + int(fs * 0.5), int(fs * 1.18), _ACC_RED))
            items.append(solid(acc, ax, ay, "&\\b1&\\1c" + _ACC_WHITE + "&"))
        return items

    if fx == "komedi":
        # Komedi Bold: italic, outline hitam tebal, gradasi putih→kuning ke bawah
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        h = len(lines) * lh
        top = y - h / 2
        bw = max(6, int(9 * s))
        cy = top + lh / 2
        items = []
        for i, l in enumerate(lines):
            col = "&H0000E6FF" if i == len(lines) - 1 and len(lines) > 1 else _ACC_WHITE
            items.append(solid(l, x, int(cy), f"&\\i1&\\bord{bw}&\\shad0&\\1c{col}&"))
            cy += lh
        return items

    if fx == "cleanshadow":
        # Clean Shadow: putih sangat tebal tanpa kotak + bayangan lembut gelap
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        h = len(lines) * lh
        top = y - h / 2
        cy = top + lh / 2
        blur = max(2, int(6 * s))
        items = []
        for l in lines:
            items.append(solid(l, x, int(cy + int(fs * 0.05)),
                              f"&\\1c{_ACC_BLACK}&\\1a&H90&\\bord0&\\shad0&\\blur{blur}&"))
            items.append(solid(l, x, int(cy), "&\\b1&\\bord2&\\shad0&"))
            cy += lh
        return items

    if fx == "splitaccent":
        # Split Accent: baris1 kecil putih dlm kapsul hitam, baris2 besar kuning stroke hitam
        t1, t2 = _split_two(txt)
        fs_s = int(fs * 0.52)
        l1 = _title_lines(t1.upper(), fs_s, mw - 2 * pad)
        l2 = _title_lines(t2.upper(), fs, mw - pad)
        w1 = max(_est_w(l, fs_s) for l in l1) + 2 * pad
        h1 = len(l1) * fs_s * 1.15 + int(fs * 0.26)
        h2 = len(l2) * lh
        gapb = int(fs * 0.3)
        tot = h1 + gapb + h2
        cy1 = y - tot / 2 + h1 / 2
        cy2 = y + tot / 2 - h2 / 2
        items = [_rect_item(x, cy1, w1, h1, _ACC_BLACK)]
        cy = cy1 - (len(l1) - 1) * fs_s * 1.15 / 2
        for l in l1:
            items.append(solid(l, x, int(cy), f"&\\fs{fs_s}&\\1c{_ACC_WHITE}&\\bord0&\\shad0&"))
            cy += int(fs_s * 1.15)
        cy = cy2 - (len(l2) - 1) * lh / 2
        bw = max(5, int(9 * s))
        for l in l2:
            items.append(solid(l, x, int(cy), f"&\\1c&H0000E6FF&\\bord{bw}&\\shad0&"))
            cy += lh
        return items

    if fx == "newsticker":
        # News Ticker: strip gelap semi-transparan + aksen vertikal merah/kuning kiri
        up = txt.upper()
        lines = _title_lines(up, fs, mw - int(fs * 1.2))
        h = len(lines) * lh
        strip_h = h + int(fs * 0.4)
        strip_w = mw + int(pad * 3.4)
        sx = x + int(fs * 0.34)
        items = [
            _rect_item(x, y, strip_w, strip_h, "&H80000000"),
            _rect_item(x - strip_w / 2 + int(fs * 0.34), y - strip_h / 4, int(fs * 0.2), strip_h / 2, _ACC_RED),
            _rect_item(x - strip_w / 2 + int(fs * 0.34), y + strip_h / 4, int(fs * 0.2), strip_h / 2, _ACC_YELLOW),
        ]
        cy = y - (len(lines) - 1) * lh / 2
        for l in lines:
            items.append(solid(l, sx, int(cy), "&\\b1&\\bord0&\\shad0&"))
            cy += lh
        return items

    if fx == "hormozi":
        # Hormozi Hijau: putih bold + 1-2 kata terakhir di blok hijau SupoClip
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        h = len(lines) * lh
        top = y - h / 2
        cy = top + lh / 2
        items = []
        for l in lines:
            items.append(solid(l, x, int(cy), "&\\bord2&\\shad0&"))
            cy += lh
        last = lines[-1] if lines else ""
        lw_ = [w_ for w_ in last.split(" ") if w_]
        if len(lw_) >= 2:
            n = 2 if len(lw_) >= 4 else 1
            acc = " ".join(lw_[-n:])
            wa = _est_w(acc, fs)
            wl = _est_w(last, fs)
            ax = x + wl / 2 - wa / 2 - int(fs * 0.12)
            ay = top + (len(lines) - 1) * lh + lh / 2
            items.append(_rr_item(ax, ay, wa + int(fs * 0.6), int(fs * 1.24), int(fs * 0.5), "&H0049BF00"))
            items.append(solid(acc, ax, ay, "&\\bord0&\\shad0&\\1c" + _ACC_BLACK + "&"))
        return items

    if fx == "tiktokpink":
        # TikTok Pink: putih bold + kata kunci pink #FE2C55
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        h = len(lines) * lh
        top = y - h / 2
        cy = top + lh / 2
        items = []
        bw = max(4, int(6 * s))
        for l in lines:
            items.append(solid(l, x, int(cy), f"&\\bord{bw}&\\shad0&"))
            cy += lh
        last = lines[-1] if lines else ""
        lw_ = [w_ for w_ in last.split(" ") if w_]
        if len(lw_) >= 2:
            n = 2 if len(lw_) >= 4 else 1
            acc = " ".join(lw_[-n:])
            wa = _est_w(acc, fs)
            wl = _est_w(last, fs)
            ax = x + wl / 2 - wa / 2
            ay = top + (len(lines) - 1) * lh + lh / 2
            items.append(solid(acc, ax, ay, f"&\\1c{_ACC_PINK}&\\bord{bw}&\\shad0&"))
        return items

    if fx == "cyberneon":
        # Cyber Neon: cyan #00E5FF + glow magenta #FF2DFF
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        h = len(lines) * lh
        top = y - h / 2
        cy = top + lh / 2
        glow = max(2, int(8 * s))
        items = []
        for l in lines:
            items.append(solid(l, x, int(cy), f"&\\1c&H00FF2DFF&\\1a&H90&\\bord0&\\shad0&\\blur{glow}&"))
            items.append(solid(l, x, int(cy), "&\\1c&H00FFE500&\\bord2&\\shad0&"))
            cy += lh
        return items

    if fx in ("darkpill", "goldpill"):
        # Dark/Gold Pill: teks di dalam kapsul gelap semi-transparan
        up = txt.upper()
        lines = _title_lines(up, fs, mw - int(fs * 1.2))
        h = len(lines) * lh
        bw = max(_est_w(l, fs) for l in lines) + int(fs * 1.2)
        bh = h + int(fs * 0.4)
        col = "&H00FFFFFF" if fx == "darkpill" else "&H0000B8FF"
        bg = "&H52000000" if fx == "darkpill" else "&H2E141418"
        items = [_rr_item(x, y, bw, bh, bh * 0.5, bg)]
        cy = y - (len(lines) - 1) * lh / 2
        for l in lines:
            items.append(solid(l, x, int(cy), f"&\\bord0&\\shad0&\\1c{col}&"))
            cy += lh
        return items

    if fx in ("vkom1", "vkom2", "vpop"):
        # Viral 3-baris: 1-2 kata hook (1.35x) + 2 baris sisa seimbang, lh ~0.95
        words = txt.split()
        n1 = 2 if len(words) >= 6 else 1
        rest = words[n1:]
        n2 = (len(rest) + 1) // 2
        g = [" ".join(words[:n1]), " ".join(rest[:n2]), " ".join(rest[n2:])]
        if fx == "vkom1":
            cols = ["&H002B2BFF", _ACC_WHITE, "&H0000E6FF"]
            szs = [int(fs * 1.35), fs, fs]
        elif fx == "vkom2":
            cols = ["&H002B2BFF", "&H0000E6FF", _ACC_WHITE]
            szs = [int(fs * 1.35), fs, fs]
        else:
            cols = ["&H0000E6FF", _ACC_WHITE, "&H002B2BFF"]
            szs = [int(fs * 1.35), fs, int(fs * 1.1)]
        bw = max(8, int(11 * s))
        adv = [int(z * 0.95) for z in szs]
        yy = y - sum(adv) / 2
        items = []
        for i, t in enumerate(g):
            cy_i = int(yy + adv[i] / 2)
            yy += adv[i]
            if not t:
                continue
            tg = f"&\\fs{szs[i]}&\\bord{bw}&\\shad0&\\1c{cols[i]}&"
            if fx == "vkom1" and i == 0:
                items.append(solid(t, x, int(cy_i + szs[i] * 0.07),
                                  "&\\bord0&\\shad0&\\1c&H00000000&\\1a&H80&"))
                tg += "&\\i1&"
            items.append(solid(t, x, cy_i, tg))
        return items

    if fx == "box":
        # kotak garis tipis mengelilingi teks kapital
        up = txt.upper()
        lines = _title_lines(up, fs, mw - 2 * pad)
        w = max(_est_w(l, fs) for l in lines) + 2 * pad
        h = len(lines) * lh + 2 * pad * 0.6
        cy = y - (len(lines) - 1) * lh / 2
        top = y - h / 2
        items = [_rect_item(x, top + lw / 2, w, lw, WCOL),
                 _rect_item(x, top + h - lw / 2, w, lw, WCOL),
                 _rect_item(x - w / 2 + lw / 2, y, lw, h, WCOL),
                 _rect_item(x + w / 2 - lw / 2, y, lw, h, WCOL)]
        for i, l in enumerate(lines):
            items.append(solid(l, x, int(cy + i * lh), ""))
        return items

    if fx == "lines_tb":
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        w = max(_est_w(l, fs) for l in lines)
        h = len(lines) * lh
        top = y - h / 2
        items = [_rect_item(x, top - int(10 * s), w + int(60 * s), lw, tcol),
                 _rect_item(x, top + h + int(10 * s), w + int(60 * s), lw, tcol)]
        for i, l in enumerate(lines):
            items.append(solid(l, x, int(top + lh / 2 + i * lh), ""))
        return items

    if fx == "hollow":
        # baris atas hollow stroke-only, baris bawah solid
        top_txt, bot_txt = _split_two(txt)
        fs2 = int(fs * 0.92)
        lines_t = _title_lines(top_txt.upper(), fs2, mw)
        lines_b = _title_lines(bot_txt.upper(), fs, mw)
        n = len(lines_t) + len(lines_b)
        top = y - n * lh / 2 + lh / 2
        items = []
        cy = top
        for l in lines_t:
            items.append(hollow(l, x, int(cy), max(6, int(8 * s))))
            cy += lh
        cy += lh * 0.15
        for l in lines_b:
            items.append(solid(l, x, int(cy), ""))
            cy += lh
        return items

    if fx == "brackets":
        # kurung siku tipis [ ] di ujung kiri-kanan
        up = txt.upper()
        lines = _title_lines(up, fs, mw - int(80 * s))
        w = max(_est_w(l, fs) for l in lines)
        h = len(lines) * lh
        top = y - h / 2
        bw, bh = max(6, int(10 * s)), h + int(24 * s)
        gap = int(14 * s)
        items = []
        for side in (-1, 1):
            bx = x + side * (w / 2 + gap + bw / 2)
            items += [_rect_item(bx, y, bw, bh, WCOL),
                      _rect_item(bx - side * (bw / 2 + bw / 2), top - 0, bw * 2.2, lw_b, WCOL),
                      _rect_item(bx - side * (bw / 2 + bw / 2), top + bh, bw * 2.2, lw_b, WCOL)]
        cy = top + lh / 2
        for l in lines:
            items.append(solid(l, x, int(cy), ""))
            cy += lh
        return items

    if fx == "corner":
        # garis siku L di pojok kiri-atas dan kanan-bawah
        up = txt.upper()
        lines = _title_lines(up, fs, mw - int(60 * s))
        w = max(_est_w(l, fs) for l in lines)
        h = len(lines) * lh
        arm = int(34 * s)
        c = WCOL
        items = [
            _rect_item(x - w / 2 - arm / 2, y - h / 2 - arm / 2, arm, lw_b, c),
            _rect_item(x - w / 2 - arm / 2, y - h / 2 - arm / 2, lw_b, arm, c),
            _rect_item(x + w / 2 + arm / 2, y + h / 2 + arm / 2, arm, lw_b, c),
            _rect_item(x + w / 2 + arm / 2, y + h / 2 + arm / 2, lw_b, arm, c),
        ]
        cy = y - (len(lines) - 1) * lh / 2
        for l in lines:
            items.append(solid(l, x, int(cy), ""))
            cy += lh
        return items

    if fx == "dash":
        # garis pendek terpusat tepat di atas dan bawah
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        w = max(_est_w(l, fs) for l in lines)
        dl = int(90 * s)
        top = y - len(lines) * lh / 2
        items = [_rect_item(x, top - int(12 * s), dl, lw_b, tcol),
                 _rect_item(x, top + len(lines) * lh + int(12 * s), dl, lw_b, tcol)]
        cy = top + lh / 2
        for l in lines:
            items.append(solid(l, x, int(cy), ""))
            cy += lh
        return items

    if fx == "yellow_box":
        # baris1 blok kuning teks hitam, baris2 kotak garis kuning teks kuning
        t1, t2 = _split_two(txt)
        l1 = _title_lines(t1.upper(), fs, mw - 2 * pad)
        l2 = _title_lines(t2.upper(), int(fs * 0.92), mw - 2 * pad)
        w1 = max(_est_w(l, fs) for l in l1) + 2 * pad
        w2 = max(_est_w(l, int(fs * 0.92)) for l in l2) + 2 * int(pad * 0.8)
        b1h = len(l1) * lh + int(16 * s)
        b2h = len(l2) * lh + int(16 * s)
        gapb = int(14 * s)
        total = b1h + gapb + b2h
        y1 = y - total / 2 + b1h / 2
        y2 = y + total / 2 - b2h / 2
        items = [_rect_item(x, y1, w1, b1h, _ACC_YELLOW)]
        # baris2: kotak garis kuning saja (4 garis tipis)
        t = max(3, int(4 * s))
        items += [_rect_item(x, y2 - b2h / 2 + t / 2, w2, t, _ACC_YELLOW),
                  _rect_item(x, y2 + b2h / 2 - t / 2, w2, t, _ACC_YELLOW),
                  _rect_item(x - w2 / 2 + t / 2, y2, t, b2h, _ACC_YELLOW),
                  _rect_item(x + w2 / 2 - t / 2, y2, t, b2h, _ACC_YELLOW)]
        cy = y1 - (len(l1) - 1) * lh / 2
        for l in l1:
            items.append({"text": l, "x": x, "y": int(cy), "an": 5, "style": style,
                          "tags": f"{tags}&\\1c{_ACC_BLACK}&\\bord0&\\shad0&"})
            cy += lh
        cy = y2 - (len(l2) - 1) * lh * 0.92 / 2
        fs2 = int(fs * 0.92)
        for l in l2:
            items.append({"text": l, "x": x, "y": int(cy), "an": 5, "style": style,
                          "tags": f"{tags}&\\fs{fs2}&\\1c{_ACC_YELLOW}&\\bord{max(2,int(3*s))}&\\shad0&"})
            cy += int(lh * 0.92)
        return items

    if fx == "tiltbox":
        # kotak tipis + teks miring -5°
        up = txt.upper()
        lines = _title_lines(up, fs, mw - 2 * pad)
        w = max(_est_w(l, fs) for l in lines) + 2 * pad
        h = len(lines) * lh + 2 * pad * 0.6
        top = y - h / 2
        items = [_rect_item(x, top + lw / 2, w, lw, WCOL),
                 _rect_item(x, top + h - lw / 2, w, lw, WCOL),
                 _rect_item(x - w / 2 + lw / 2, y, lw, h, WCOL),
                 _rect_item(x + w / 2 - lw / 2, y, lw, h, WCOL)]
        cy = y - (len(lines) - 1) * lh / 2
        for l in lines:
            items.append({**solid(l, x, int(cy), "&\\frz-5")})
            cy += lh
        return items

    if fx in ("brackets_bold", "left_bracket"):
        # kurung siku tebal [ ] (atau hanya sisi kiri)
        up = txt.upper()
        lines = _title_lines(up, fs, mw - int(90 * s))
        w = max(_est_w(l, fs) for l in lines)
        h = len(lines) * lh
        bw, bh = max(8, int(14 * s)), h + int(30 * s)
        gap = int(18 * s)
        items = []
        sides = (-1,) if fx == "left_bracket" else (-1, 1)
        for side in sides:
            bx = x + side * (w / 2 + gap + bw / 2)
            # kurung siku tebal: vertikal + 2 horizontal tebal
            items += [_rect_item(bx, y, bw, bh, WCOL),
                      _rect_item(bx - side * (bw / 2 + bw), y - bh / 2 + bw / 2,
                                 bw * 2.4, bw, WCOL),
                      _rect_item(bx - side * (bw / 2 + bw), y + bh / 2 - bw / 2,
                                 bw * 2.4, bw, WCOL)]
        cy = y - (len(lines) - 1) * lh / 2
        for l in lines:
            items.append(solid(l, x, int(cy), ""))
            cy += lh
        return items

    if fx == "search":
        # search bar merah: pil merah + kaca pembesar + teks kapital putih + cap putih
        up = txt.upper()
        lines = _title_lines(up, fs, mw - int(140 * s))
        w = max(_est_w(l, fs) for l in lines)
        h = len(lines) * lh
        ph = h + int(36 * s)
        pw = w + int(170 * s)
        items = [_rect_item(x, y, pw, ph, _ACC_RED)]
        # kaca pembesar: ring putih + gagang diagonal
        mr = ph * 0.34
        mx = x - pw / 2 + mr + int(14 * s)
        my = y
        ring = []
        for i in range(10):
            a = 2 * math.pi * i / 10
            ring.append((mr * math.cos(a), mr * math.sin(a)))
        # ring = lingkaran putih diisi, lalu lubang merah lebih kecil di atasnya
        items.append(_poly_item(ring, _ACC_WHITE, mx, my))
        rr = mr - max(3, int(5 * s))
        items.append(_poly_item(ring, _ACC_RED, mx, my))
        # gagang: segiempat tipis miring 45° keluar kanan-bawah
        gl = mr * 1.5
        gx0, gy0 = mr * 0.72, mr * 0.72
        tkw = max(4, int(7 * s))
        c_, s_ = math.cos(math.radians(45)), math.sin(math.radians(45))
        ux, uy = c_, s_
        nx, ny = -uy, ux
        p1 = (gx0 + ux * gl + nx * tkw / 2, gy0 + uy * gl + ny * tkw / 2)
        p2 = (gx0 + ux * gl - nx * tkw / 2, gy0 + uy * gl - ny * tkw / 2)
        p3 = (gx0 - nx * tkw / 2, gy0 - ny * tkw / 2)
        p4 = (gx0 + nx * tkw / 2, gy0 + ny * tkw / 2)
        items.append(_poly_item([p1, p2, p3, p4], _ACC_WHITE, mx, my))
        # cap putih di kedua ujung pil
        ch = ph * 0.7
        items += [_rect_item(x - pw / 2 + int(8 * s), y, int(10 * s), ch, _ACC_WHITE),
                  _rect_item(x + pw / 2 - int(8 * s), y, int(10 * s), ch, _ACC_WHITE)]
        cy = y - (len(lines) - 1) * lh / 2
        tx = x + mr + int(10 * s)
        for l in lines:
            items.append(solid(l, int(tx), int(cy), ""))
            cy += lh
        return items

    if fx == "subbar":
        # judul besar + pita blok putih kecil di bawah
        up = txt.upper()
        lines = _title_lines(up, fs, mw)
        w = max(_est_w(l, fs) for l in lines)
        bw = int(min(w * 0.55, 320 * s))
        bh = max(8, int(14 * s))
        gapb = int(16 * s)
        top = y - (len(lines) * lh + gapb + bh) / 2
        items = []
        cy = top + lh / 2
        for l in lines:
            items.append(solid(l, x, int(cy), ""))
            cy += lh
        items.append(_rect_item(x, cy + gapb / 2, bw, bh, WCOL))
        return items

    if fx == "twotone":
        # italic tebal 2 nada: baris atas terang, bawah redup
        t1, t2 = _split_two(txt)
        l1 = _title_lines(t1.upper(), fs, mw)
        l2 = _title_lines(t2.upper(), int(fs * 0.9), mw)
        n = len(l1) + len(l2) + (1 if l2 else 0)
        top = y - n * lh / 2 + lh / 2
        items = []
        cy = top
        for l in l1:
            items.append(solid(l, x, int(cy), "&\\i1"))
            cy += lh
        if l2:
            cy += lh * 0.2
        for l in l2:
            items.append({"text": l, "x": x, "y": int(cy), "an": an, "style": style,
                          "tags": f"{tags}&\\fs{int(fs*0.9)}&\\i1&\\1c&H00808080&"})
            cy += int(lh * 0.9)
        return items

    if fx == "lowerthird":
        # baris1 blok merah teks putih + baris2 blok putih teks hitam
        t1, t2 = _split_two(txt)
        l1 = _title_lines(t1.upper(), fs, mw - 2 * pad)
        l2 = _title_lines(t2.upper(), int(fs * 0.88), mw - 2 * pad)
        w1 = max(_est_w(l, fs) for l in l1) + 2 * pad
        w2 = max(_est_w(l, int(fs * 0.88)) for l in l2) + 2 * int(pad * 0.8)
        b1h = len(l1) * lh + int(18 * s)
        b2h = len(l2) * lh + int(14 * s)
        gapb = int(10 * s)
        total = b1h + gapb + b2h
        y1 = y - total / 2 + b1h / 2
        y2 = y + total / 2 - b2h / 2
        items = [_rect_item(x, y1, w1, b1h, _ACC_RED),
                 _rect_item(x, y2, w2, b2h, _ACC_WHITE)]
        cy = y1 - (len(l1) - 1) * lh / 2
        for l in l1:
            items.append({"text": l, "x": x, "y": int(cy), "an": 5, "style": style,
                          "tags": f"{tags}&\\1c{_ACC_WHITE}&\\bord0&\\shad0&"})
            cy += lh
        cy = y2 - (len(l2) - 1) * lh * 0.88 / 2
        for l in l2:
            items.append({"text": l, "x": x, "y": int(cy), "an": 5, "style": style,
                          "tags": f"{tags}&\\fs{int(fs*0.88)}&\\1c{_ACC_BLACK}&\\bord0&\\shad0&"})
            cy += int(lh * 0.88)
        return items

    if fx == "corners":
        # italic + garis siku di keempat sudut
        up = txt.upper()
        lines = _title_lines(up, fs, mw - int(80 * s))
        w = max(_est_w(l, fs) for l in lines)
        h = len(lines) * lh
        arm = int(26 * s)
        items = []
        for sx_ in (-1, 1):
            for sy_ in (-1, 1):
                cx = x + sx_ * (w / 2 + arm / 2 + int(10 * s))
                cyy = y + sy_ * (h / 2 + arm / 2 + int(10 * s))
                # L: dua garis; horizontal mengarah ke dalam, vertikal ke dalam
                items.append(_rect_item(cx - sx_ * arm / 2, cyy, arm, lw_b, WCOL))
                items.append(_rect_item(cx, cyy - sy_ * arm / 2, lw_b, arm, WCOL))
        cy = y - (len(lines) - 1) * lh / 2
        for l in lines:
            items.append(solid(l, x, int(cy), "&\\i1"))
            cy += lh
        return items

    if fx == "block_lines":
        # blok warna solid mengapit teks + garis horizontal tipis atas/bawah
        up = txt.upper()
        lines = _title_lines(up, fs, mw - 2 * pad)
        w = max(_est_w(l, fs) for l in lines) + 2 * pad
        h = len(lines) * lh + int(20 * s)
        ly = int(16 * s)
        top = y - h / 2
        items = [_rect_item(x, top - ly - lw / 2, w + int(80 * s), lw, tcol),
                 _rect_item(x, top + h + ly + lw / 2, w + int(80 * s), lw, tcol),
                 _rect_item(x, y, w, h, _ACC_RED)]
        cy = y - (len(lines) - 1) * lh / 2
        for l in lines:
            items.append({"text": l, "x": x, "y": int(cy), "an": 5, "style": style,
                          "tags": f"{tags}&\\1c{_ACC_WHITE}&\\bord0&\\shad0&"})
            cy += lh
        return items

    return [item]


def _viral_brand_items(opts, clip, W, H, mode="std", bg=None):
    """Item ASS overlay gaya viral: kredit 'Watch Full Video' + channel sumber
    (kiri atas), judul hook, badge+nama 4 channel kreator.
    mode: std (Face 9:16), blur (Blur BG), land (Landscape 1920x1080),
    gaming (split facecam/gameplay - judul di garis perbatasan).
    bg = (path, ss) frame referensi untuk sampling kecerahan latar teks."""
    land = mode == "land"
    dw, dh = (1920, 1080) if land else (1080, 1920)
    sx, sy = W / dw, H / dh
    fy = H / 1920.0                      # ukuran font/glyph: slider dirancang utk tinggi 1920
    s = min(sx, sy, fy)
    grid = _luma_grid(bg[0], bg[1]) if bg else None
    fcol, _msz = _brand_opts(opts)
    items = []
    chan = _clean_chan(clip.get("source_channel"))
    if chan:
        # posisi blok kredit per mode (koordinat desain)
        if land:
            ccx, ccy = 78, 66            # left:48 top:36 (ikon 60px)
        elif mode == "blur":
            ccx, ccy = 78, 78            # left:48 top:48
        else:
            ccx, ccy = 80, 76
        ty1, ty2 = (52, 98) if land else ((62, 104) if mode == "blur"
                                        else ((1430, 1490) if mode == "std" else (56, 100)))
        # Landscape & Gaming: blok kredit di kiri atas (sesuai mockup); lainnya center
        left_credit = mode in ("land", "gaming")
        tx = int(48 * sx) if left_credit else W // 2
        an_c = 7 if left_credit else 8
        # sampling kecerahan area di belakang teks kredit (desain dw x dh)
        luma_c = (_region_luma(grid, dw, dh, tx / sx + 4, ty1 - 16, 620, 34) if grid else None)
        luma_n = (_region_luma(grid, dw, dh, tx / sx + 4, ty2 - 22, 700, 48) if grid else None)
        items.append({"text": "Watch Full Video", "x": tx, "y": int(ty1 * sy), "an": an_c,
                      "style": "BrandSm",
                      "tags": (f"\\fnPoppins ExtraBold\\fs{max(12, int(36 * fy))}&"
                               + _chan_tags(luma_c, fy, force=fcol or "#FFFF00") + "\\i1")})
        fs_n = _src_fs(opts, chan.upper(), 700, dh, fy)
        if mode == "std":
            fs_n = min(fs_n, int(round(44 * fy)))  # sama dgn ukuran nama platform
        elif mode == "gaming":
            fs_n = min(fs_n, int(round(40 * fy)))  # nama channel sumber lebih kecil
        items.append({"text": chan.upper(), "x": tx, "y": int(ty2 * sy), "an": an_c,
                      "style": "BrandSm",
                      "tags": f"\\fnPoppins ExtraBold\\fs{fs_n}&"
                              + _chan_tags(luma_n, fy, force=fcol or "#FFFF00")})
    hook = ("" if opts.get("title_off")
            else (clip.get("hook_title") or "")).strip()
    if hook:
        # judul viral: warna putih; font default per mode, bisa dioverride title_font
        tcolor = "#FFFFFF"
        tfont = str(opts.get("title_font") or "").strip()[:60]
        if not tfont:
            tfont = "Montserrat ExtraBold" if mode == "blur" else "Anton"
        try:
            usz = int(opts.get("title_size") or opts.get("size") or 0)
        except (TypeError, ValueError):
            usz = 0
        tsize = max(40, min(260, int(round((usz or 162) * fy))))
        # posisi & lebar judul per mode (koordinat desain)
        if land:
            ty, bw_d = 0.10 * dh, 1500            # paling atas tengah
        elif mode == "blur":
            ty, bw_d = 405, 940                   # area blur atas 210-600
        elif mode == "gaming":
            ty, bw_d = 0.10 * dh, 960             # paling atas tengah
        else:
            ty, bw_d = 140, 960                   # tengah atas, posisi bekas kredit (face916)
        bw = bw_d * sx
        max_tw = max(40, bw - int(120 * s))
        while tsize > 40:
            tl = _title_lines(hook.upper(), tsize, max_tw)
            widest = max(_est_w(l, tsize) for l in tl)
            if widest <= max_tw and len(tl) <= 4:
                break
            tsize = int(tsize * 0.9)
        base = {"text": hook.upper(), "x": W // 2, "y": int(ty * sy), "an": 5,
                "style": "BrandTitle",
                "tags": f"\\fn{tfont}\\1c{ass_color(tcolor)}&\\bord{max(3, int(6 * fy))}"
                        f"&\\shad{max(2, int(3 * fy))}&\\fs{tsize}"}
        cs = opts.get("capcut")
        if isinstance(cs, dict) and cs:
            titems = _capcut_title_item(base, cs)
        else:
            titems = _fx_title_items(base, opts.get("fx"), s, max_w=bw)
        items += _apply_title_anim(titems, opts.get("title_anim"))
    # semua nama channel: putih solid di atas strip gelap tipis (BorderStyle 3)
    # agar tetap terbaca di atas background terang; kartu + logo = overlay PNG
    strip_def = ("Style: BrandStrip,Poppins ExtraBold,40,&H00FFFFFF,&H00FFFFFF,"
                 "&H80000000,&H80000000,-1,0,0,0,100,100,0,0,3,0,1,4,0,0,0,1\n")
    _ms = min(sx, sy)
    xbp, ybp = max(4, int(round(10 * _ms))), max(2, int(round(5 * _ms)))
    for cd in _chan_cards(opts, W, H, dw, dh, mode="viral", vmode=mode):
        t = cd["name"]
        bx, by, bw, bh = cd["drect"]
        luma = (_region_luma(grid, dw, dh, bx + 8, by + 8, bw - 16, bh - 16)
                if grid else None)
        fs_t = min(_src_fs(opts, t, bw - 105, dh, fy), cd["fs_max"])
        tx, ty = cd["text"]
        items.append({"text": t, "x": tx, "y": ty, "an": 4, "style": "BrandStrip",
                      "style_def": strip_def,
                      "tags": f"\\fnPoppins ExtraBold\\fs{fs_t}&"
                              + _chan_tags(luma, fy, force="#FFFFFF")
                              + f"\\xbord{xbp}\\ybord{ybp}"})
    return items or None



def _clean_chan(t) -> str:
    """Nama channel sumber: buang spasi + tanda kurung di ujung."""
    return re.sub(r"^[\s(\[{<]+|[\s)\]}>]+$", "", str(t or "").strip())


def _src_text(raw: str) -> str:
    """Normalisasi teks sumber selalu 'Source : X' (anti dobel prefix)."""
    t = re.sub(r"(?i)^\s*(source|sumber)\s*:\s*", "", (raw or "").strip()).strip()
    return f"Source : {t}" if t else ""


def _contrast_color(box_color: str) -> str:
    """Warna font otomatis kontras terhadap warna kotak judul (luminance)."""
    h = (box_color or "#FFFFFF").lstrip("#")
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except (ValueError, IndexError):
        return "#111111"
    luma = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return "#111111" if luma > 0.6 else "#FFFFFF"


# ---------- deteksi kecerahan latar untuk teks channel (kontras otomatis) ----------

_LUMA_CACHE: dict = {}
_LUMA_GW, _LUMA_GH = 64, 114


def _luma_grid(path, ss=None):
    """Downscale 1 frame gambar/video ke grid gray 64x114 via ffmpeg.

    Return (bytes, gw, gh) atau None bila gagal. Di-cache per (path, ss).
    """
    key = (str(path), ss)
    if key in _LUMA_CACHE:
        return _LUMA_CACHE[key]
    grid = None
    try:
        p = Path(path)
        if p.is_file():
            import subprocess
            cmd = [FFMPEG, "-v", "error"]
            if ss is not None:
                cmd += ["-ss", f"{float(ss):.2f}"]
            cmd += ["-i", str(p), "-frames:v", "1",
                    "-vf", f"scale={_LUMA_GW}:{_LUMA_GH}",
                    "-f", "rawvideo", "-pix_fmt", "gray", "-"]
            r = subprocess.run(cmd, capture_output=True, timeout=30)
            if len(r.stdout) >= _LUMA_GW * _LUMA_GH:
                grid = (r.stdout, _LUMA_GW, _LUMA_GH)
    except Exception:  # noqa: BLE001
        grid = None
    _LUMA_CACHE[key] = grid
    return grid


def _region_luma(grid, dw, dh, x, y, w, h):
    """Luma rata-rata 0..255 pada region (koordinat desain dw x dh) dari grid."""
    if not grid:
        return None
    data, gw, gh = grid
    x0 = max(0, int((x / dw) * gw))
    x1 = min(gw, int(((x + w) / dw) * gw) + 1)
    y0 = max(0, int((y / dh) * gh))
    y1 = min(gh, int(((y + h) / dh) * gh) + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    tot, n = 0, 0
    for yy in range(y0, y1):
        row = yy * gw
        for xx in range(x0, x1):
            tot += data[row + xx]
            n += 1
    return (tot / n) if n else None


def _hex_luma(h: str) -> float:
    """Luminance 0..1 dari '#RRGGBB'."""
    h = (h or "#FFFFFF").lstrip("#")
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except (ValueError, IndexError):
        return 1.0
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0


def _rel_luma(h: str) -> float:
    """Relative luminance WCAG 0..1 dari '#RRGGBB'."""
    h = (h or "#FFFFFF").lstrip("#")
    try:
        r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except (ValueError, IndexError):
        return 1.0

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _chan_tags(luma, s, base="", force=None):
    """Override ASS untuk teks nama channel: bold + stroke + bayangan.

    force = warna manual '#RRGGBB' (outline tetap otomatis kontras).
    Otomatis: pilih putih/kuning/hitam dengan rasio kontras WCAG tertinggi.
    """
    bord = max(1, int(round(2 * s)))
    shad = max(1, int(round(1 * s)))
    if force:
        txt = force
    elif luma is None:
        txt = "#FFFFFF"
    else:
        lv = min(1.0, max(0.0, luma / 255.0))
        bg = lv / 12.92 if lv <= 0.03928 else ((lv + 0.055) / 1.055) ** 2.4
        cands = ("#FFFFFF", "#FFFF00", "#111111")

        def _cr(c: str) -> float:
            lc = _rel_luma(c)
            return (max(lc, bg) + 0.05) / (min(lc, bg) + 0.05)

        txt = max(cands, key=_cr)
    outl = "#FFFFFF" if _rel_luma(txt) < 0.5 else "#000000"
    return (base + f"\\b1\\bord{bord}\\shad{shad}"
            f"\\1c{ass_color(txt)}&\\3c{ass_color(outl)}&"
            f"\\1a&H00&\\2a&H00&\\3a&H00&")


def _src_fs(opts, text, avail_w, dh, fy):
    """Ukuran font nama channel sumber: tetap ~48px @tinggi 1920
    (brand_size manual menimpa), tetap di-fit ke lebar area."""
    _c, m = _brand_opts(opts)
    if m > 0:
        return max(10, int(round(m * fy)))
    norm = 1920.0 / max(1.0, dh)
    fit = (avail_w * norm) / max(1, len(text or "x")) / 0.55
    return max(10, int(round(min(80.0, fit) * fy)))


def _brand_opts(opts):
    """Opsi manual elemen brand: (brand_color ''|#hex, brand_size 0|px@1920)."""
    col = str((opts or {}).get("brand_color") or "").strip()
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", col):
        col = ""
    try:
        m = float((opts or {}).get("brand_size") or 0)
    except (TypeError, ValueError):
        m = 0.0
    return col, (m if 8 <= m <= 160 else 0.0)


def _brand_fs(opts, text, avail_w, dh, fy, base_fs):
    """Ukuran font nama channel: muat lebar area, min ~3% tinggi video.

    avail_w/dh = satuan desain; fy = H/1920 (px@1920 -> px output).
    brand_size manual (px @ tinggi 1920) menimpa mode otomatis.
    """
    _col, m = _brand_opts(opts)
    if m > 0:
        return max(10, int(round(m * fy)))
    norm = 1920.0 / max(1.0, dh)
    fit = (avail_w * norm) / max(1, len(text or "x")) / 0.55
    hi = max(base_fs * 1.8, 0.03 * 1920.0)
    return max(10, int(round(min(hi, fit) * fy)))


def _brand_items(opts, preset, clip, lay, W, H, bg_tpl=None, bg_vid=None):
    """Item teks ASS untuk Template Frame: Source (tepat di atas kotak judul),
    judul (dalam kotak), nama channel samar (pojok kiri atas DI DALAM video)."""
    items = []
    s = H / 1920.0
    fy = H / 1920.0
    fcol, _msz = _brand_opts(opts)
    # sampling kecerahan: teks Source di atas kotak → latar template;
    # nama channel samar → di dalam area video (frame sumber).
    grid_tpl = _luma_grid(bg_tpl) if bg_tpl else None
    grid_vid = _luma_grid(bg_vid[0], bg_vid[1]) if bg_vid else None
    chan = _clean_chan(clip.get("source_channel"))
    raw_src = ((opts.get("source") or "").strip()
               or ((preset or {}).get("source_text") or "").strip()
               or (f"Source : {chan}" if chan else ""))
    src_txt = _src_text(raw_src)
    if src_txt:
        luma = (_region_luma(grid_tpl, W, H, W * 0.2, lay["src_y"] - 30, W * 0.6, 60)
                if grid_tpl else None)
        fs = _src_fs(opts, src_txt, W * 0.6, H, fy)
        items.append({"text": src_txt, "x": W // 2, "y": lay["src_y"], "an": 8,
                      "style": "BrandSm",
                      "tags": f"\\fs{fs}" + _chan_tags(luma, s, force=fcol or "#FFFF00")})
    name = ((preset or {}).get("channel_name") or "").strip()
    if name:
        gx, gy = W * 0.045, lay["vy"] + H * 0.024
        luma = None
        if grid_vid:
            vh = max(1.0, float(lay.get("vh") or H))
            fx = min(0.98, max(0.02, gx / W))
            fy0 = min(0.98, max(0.02, (gy - lay["vy"]) / vh))
            luma = _region_luma(grid_vid, 1.0, 1.0, fx - 0.25, fy0 - 0.04, 0.5, 0.08)
        fs = _brand_fs(opts, name, W * 0.5, H, fy, 42)
        items.append({"text": name, "x": int(gx), "y": int(gy),
                      "an": 7, "style": "BrandGhost",
                      "tags": f"\\fs{fs}" + _chan_tags(luma, s, force=fcol or None)})
    if lay["title"]:
        # Prioritas key editor (title_*) lalu key title_style Buat klip (font/size/color)
        tcolor = (str(opts.get("title_color") or opts.get("color") or "")
                  or _contrast_color(str(opts.get("box_color") or "#FFFFFF")))
        tfont = str(opts.get("title_font") or opts.get("font") or "Poppins ExtraBold").strip()[:60]
        tags = f"\\fn{tfont}\\1c{ass_color(tcolor)}&\\bord0\\shad0&\\fs{lay['tsize']}"
        # satu Dialogue per baris — libass tidak auto-wrap untuk \an5+\pos,
        # sehingga baris dipecah eksplisit sesuai fit_title (mirror preview)
        tlines = lay.get("title_lines") or [lay["title"]]
        tlh = int(lay.get("title_lh") or round(lay["tsize"] * 1.30))
        tcy = lay["box_top"] + lay["box_h"] // 2
        ty0 = tcy - (len(tlines) - 1) * tlh / 2
        for i, ln in enumerate(tlines):
            items.append({"text": ln, "x": W // 2, "y": int(ty0 + i * tlh),
                          "an": 5, "style": "BrandTitle", "tags": tags})
    return items or None


_PLAT_DIR = Path(__file__).resolve().parent / "assets" / "plat"
_PLAT_KEYS = ("youtube", "facebook", "instagram", "tiktok")


def _chan_cards(opts, W, H, dw, dh, mode="uni", vmode="std", vbottom=None):
    """Spec kartu channel per platform (kotak + logo + teks) dalam px output.

    mode='uni' -> template universal/square (dw=1080, dh=1920).
    mode='viral' -> vmode std/blur/gaming/land.
    Hanya channel terisi & tidak off & punya file logo PNG.
    """
    chans = opts.get("channels") or {}
    off = set(opts.get("channels_off") or [])
    if not isinstance(chans, dict):
        return []
    sx, sy = W / dw, H / dh
    fy = H / 1920.0
    # slot desain (1080x1920). mode='uni': grid 2x2 tepat di bawah tepi
    # bawah video (vbottom = dy+dh, default 1168 untuk template916),
    # baris pertama +30px, gap vertikal 20 / horizontal 30, ikon ~52px,
    # teks mulai +88 dari tepi sel (20+52+16).
    acct_fs = 40
    if mode == "uni":
        vb = float(vbottom if vbottom is not None else 1168)
        y1 = vb + 30
        slots = [("youtube", 65, y1, 475, 80), ("facebook", 570, y1, 475, 80),
                 ("instagram", 65, y1 + 100, 475, 80), ("tiktok", 570, y1 + 100, 475, 80)]
        txt_dx, logo_sz, txt_pad, acct_fs = 88, 62, 20, 44
    elif vmode == "land":
        slots = [(k, 164 + i * 404, 870, 380, 64) for i, k in enumerate(_PLAT_KEYS)]
        txt_dx, logo_sz, txt_pad = 70, 48, 18
    elif vmode == "blur":
        slots = [("youtube", 65, 1290, 475, 80), ("facebook", 570, 1290, 475, 80),
                 ("instagram", 65, 1390, 475, 80), ("tiktok", 570, 1390, 475, 80)]
        txt_dx, logo_sz, txt_pad, acct_fs = 88, 62, 20, 44
    else:  # std & gaming
        slots = [("youtube", 65, 1600, 475, 80), ("facebook", 570, 1600, 475, 80),
                 ("instagram", 65, 1700, 475, 80), ("tiktok", 570, 1700, 475, 80)]
        txt_dx, logo_sz, txt_pad, acct_fs = 88, 62, 20, 44
    out = []
    for key, bx, by, bw, bh in slots:
        if key in off or not str(chans.get(key) or "").strip():
            continue
        if not (_PLAT_DIR / f"{key}.png").is_file():
            continue
        cx, cy = bx + bw / 2, by + bh / 2
        out.append({
            "key": key,
            "name": str(chans.get(key)).strip(),
            "card": (int(round(bx * sx)), int(round(by * sy)),
                     int(round(bw * sx)), int(round(bh * sy))),
            # logo = pojok kiri-atas hasil overlay (di dalam kartu)
            "logo": (int(round((bx + txt_pad) * sx)),
                     int(round((cy - logo_sz / 2) * sy)),
                     max(8, int(round(logo_sz * min(sx, sy))))),
            "text": (int(round((bx + txt_dx) * sx)), int(round(cy * sy))),
            "fs_max": int(round(acct_fs * fy)),
            "drect": (bx, by, bw, bh),
        })
    return out


def _chan_card_filters(cards, cur, idx, extra_inputs, work):
    """Filter overlay logo platform PNG per channel (tanpa kartu/background).

    Return (list_filter, label_baru, idx_baru). cards dari _chan_cards.
    """
    if not cards:
        return [], cur, idx
    flts = []
    for cd in cards:
        lp = _PLAT_DIR / f"{cd['key']}.png"
        lx, ly, lsz = cd["logo"]
        extra_inputs += ["-loop", "1", "-i", str(lp)]
        flts.append(f"[{idx}:v]scale={lsz}:{lsz}:flags=lanczos,format=rgba[clg{idx}]")
        flts.append(f"[{cur}][clg{idx}]overlay={lx}:{ly}:format=auto[clo{idx}]")
        cur = f"clo{idx}"
        idx += 1
    return flts, cur, idx


def _artist_events(clip, fmt, W, H, src_w, src_h, analysis, gc, framing, ext, dur, sub_y=0.7):
    """Label nama artis untuk face916 — dipetakan per-shot ke panel orangnya.

    framing["artist_names"] = [{name, t, crop}] — t = detik timeline output,
    crop = [x,y,w,h] ternormalisasi sumber (dipakai untuk tahu box kiri/kanan
    pada shot 'dual'). Tanpa analisis wajah, semua nama ditumpuk di bawah.
    sub_y = posisi vertikal subtitle (0..1) — label artis digeser menjauh
    agar tidak bertumpuk dengan subtitle.
    """
    if fmt != "face916":
        return []
    try:
        raw = (framing or {}).get("artist_names") or []
    except Exception:  # noqa: BLE001
        return []
    items, seen = [], set()
    for a in raw[:10]:
        if not isinstance(a, dict):
            continue
        nm = str(a.get("name") or "").strip()[:40]
        if not nm or nm.lower() in seen:
            continue
        seen.add(nm.lower())
        try:
            t = max(0.0, float(a.get("t") or 0))
        except (TypeError, ValueError):
            t = 0.0
        crop = a.get("crop")
        items.append({"name": nm, "t": t,
                      "crop": crop if isinstance(crop, (list, tuple)) and len(crop) == 4 else None})
    if not items:
        return []

    def _ay(frac):
        """Posisi vertikal label (0..1) yang dijaga tidak bertabrakan subtitle."""
        y = float(frac)
        if abs(y - sub_y) < 0.11:
            y = sub_y + (0.14 if y >= sub_y else -0.14)
        return min(0.965, max(0.05, y))

    def _stack(fracs):
        """Geser SELURUH tumpukan label (0..1) menjauh dari zona subtitle,
        menjaga jarak antar baris — untuk fallback multi-nama."""
        lo, hi = min(fracs), max(fracs)
        if hi + 0.035 >= sub_y - 0.11 and lo - 0.035 <= sub_y + 0.11:
            if sum(fracs) / len(fracs) >= sub_y:
                d = (sub_y + 0.145) - lo
                if hi + d > 0.965:
                    d = (sub_y - 0.145) - hi
            else:
                d = (sub_y - 0.145) - hi
                if lo + d < 0.05:
                    d = (sub_y + 0.145) - lo
            fracs = [f + d for f in fracs]
        return [min(0.965, max(0.05, f)) for f in fracs]

    lay = None
    if analysis:
        try:
            lay = format_layout(fmt, src_w, src_h, W, H, clip.get("gaming_split", 0.50),
                                analysis, gc, framing, ext)
        except Exception:  # noqa: BLE001
            lay = None
    if not lay:
        # tanpa analisis: semua nama bertumpuk di area bawah sepanjang video
        names = [it["name"] for it in items[:3]]
        n = len(names)
        fr = _stack([0.90 - (n - 1 - i) * 0.055 for i in range(n)])
        return [{"s": 0.0, "e": max(0.5, float(dur)), "text": nm,
                 "x": W // 2, "y": int(H * fr[i]), "an": 5}
                for i, nm in enumerate(names)]
    groups, order = {}, []
    for it in items:
        seg_i = next((i for i, sg in enumerate(lay) if sg["s"] <= it["t"] < sg["e"]),
                     len(lay) - 1)
        sg = lay[seg_i]
        kind = sg.get("kind")
        region = None
        if kind == "dual" and len(sg.get("boxes") or []) >= 2 and it["crop"]:
            try:
                cx = (float(it["crop"][0]) + float(it["crop"][2]) / 2) * src_w
                cy = (float(it["crop"][1]) + float(it["crop"][3]) / 2) * src_h
            except (TypeError, ValueError, IndexError, ZeroDivisionError):
                cx = cy = -1
            if cx >= 0:
                for bi, box in enumerate(sg["boxes"][:2]):
                    bw, bh, bx, by = box
                    if bx <= cx <= bx + bw and by <= cy <= by + bh:
                        region = "top" if bi == 0 else "bottom"
                        break
            region = region or "top"
        elif kind == "single":
            region = "single"
        else:
            continue  # multi/dll: posisi per-panel belum didukung
        key = (seg_i, region)
        if key not in groups:
            groups[key] = []
            order.append(key)
        if it["name"] not in groups[key]:
            groups[key].append(it["name"])
    events = []
    for seg_i, region in order:
        sg = lay[seg_i]
        s = max(0.0, float(sg["s"]))
        e = max(s + 0.2, float(sg["e"]))
        names = groups[(seg_i, region)]
        if region == "top":
            for nm in names:
                events.append({"s": s, "e": e, "text": nm, "x": W // 2, "y": int(H * _ay(0.47)), "an": 5})
        elif region == "bottom":
            for nm in names:
                events.append({"s": s, "e": e, "text": nm, "x": W // 2, "y": int(H * _ay(0.93)), "an": 5})
        else:
            n = len(names)
            for i, nm in enumerate(names):
                fx = 0.5 if n == 1 else 0.32 + 0.36 * i / max(1, n - 1)
                events.append({"s": s, "e": e, "text": nm,
                               "x": int(W * fx), "y": int(H * _ay(0.90)), "an": 5})
    return events


def overlay_graph(graph, wm_idx, clip, words, W, H, work, style, watermark, cap_pos, segs,
                  preview=False, src_w=0, src_h=0, src_path=None, artist_events=None):
    import json

    fmt = clip["format"]
    # timestamp sumber referensi untuk sampling kecerahan latar teks channel
    try:
        _ss_hint = (float(segs[0][0]) + float(segs[0][1])) / 2.0 if segs else 0.0
    except Exception:  # noqa: BLE001
        _ss_hint = 0.0
    _bg_vid = (str(src_path), _ss_hint) if src_path else None
    start, end = float(clip["start_s"]), float(clip["end_s"])
    wm = watermark or {}
    extra_inputs = []
    base_label = "base"
    brand_ass = None
    _fmt_opts = {}
    try:
        _fmt_opts = json.loads(clip.get("format_options") or "{}").get(fmt) or {}
    except Exception:  # noqa: BLE001
        _fmt_opts = {}
    uni_tpl = (brand.universal_path(str(_fmt_opts.get("uni_template") or ""))
               if fmt in ("template916", "square") else None)
    if uni_tpl:
        # ===== Template Universal: frame 9:16 (atau square) =====
        # Kanvas desain 1080×1920 dipetakan per-sumbu ke output.
        # Template Frame: video 16:9 di (0,560) 1080×608.
        # Square: video 1:1 di (236,560) 608×608 — kanvas & elemen lain sama.
        sx, sy = W / 1080.0, H / 1920.0
        if fmt == "square":
            dx, dy, dw, dh = 236, 560, 608, 608
        else:
            dx, dy, dw, dh = 0, 560, 1080, 608
        vw = max(2, even(round(dw * sx)))
        vh = max(2, even(round(dh * sy)))
        vx = int(round(dx * sx))
        vy = int(round(dy * sy))
        idx = wm_idx
        parts = []
        extra_inputs += ["-loop", "1", "-framerate", "30", "-i", str(uni_tpl)]
        parts.append(f"[{idx}:v]scale={W}:{H},setsar=1,fps=30[ubg]")
        idx += 1
        parts.append(f"[base]scale={vw}:{vh}:force_original_aspect_ratio=increase,"
                     f"crop={vw}:{vh},setsar=1[vw]")
        parts.append(f"[ubg][vw]overlay={vx}:{vy}:format=auto[ucmp]")
        cur = "ucmp"
        # logo kreator: lebar = % lebar kanvas (default 12%), pojok kiri atas video (2%,2%)
        logo = str(_fmt_opts.get("creator_logo") or "").strip()
        if logo and Path(logo).is_file():
            try:
                lsize = float(_fmt_opts.get("logo_size") or 0.60)
            except (TypeError, ValueError):
                lsize = 0.60
            # slider % → px kanvas 1080: 100% = 480px → lw = W * lsize * (480/1080)
            lw = max(2, even(round(W * max(0.05, min(1.0, lsize)) * (480.0 / 1080.0))))
            extra_inputs += ["-loop", "1", "-i", str(logo)]
            parts.append(f"[{idx}:v]scale={lw}:-2:flags=lanczos,format=rgba[ulo]")
            # margin 24px desain di dalam bingkai video (tanpa background)
            lpad = max(2, int(round(vw * 24 / dw)))
            tpad = max(2, int(round(vh * 24 / dh)))
            parts.append(f"[{cur}][ulo]overlay={vx + lpad}:{vy + tpad}:format=auto[ucmp2]")
            cur = "ucmp2"
            idx += 1
        # kotak judul putih X=95–985, Y=195–425 (pusat 310) + teks hook di tengahnya
        utitle = ("" if _fmt_opts.get("title_off")
                  else (str(_fmt_opts.get("title") or "").strip()
                        or clip.get("hook_title") or "")).strip()
        ubox = None
        if utitle:
            bw2 = even(round(890 * sx))
            bh2 = max(2, even(round(230 * sy)))
            bx2 = int(round(95 * sx))
            by2 = int(round(195 * sy))
            bxp = work / f"unibox_{clip['id']}.png"
            pngbox.rounded_rect_png(bxp, bw2, bh2, max(8, round(bh2 * 0.16)), "#FFFFFF", 255)
            extra_inputs += ["-loop", "1", "-framerate", "30", "-i", str(bxp)]
            parts.append(f"[{idx}:v]format=rgba[ubx]")
            parts.append(f"[{cur}][ubx]overlay={bx2}:{by2}:format=auto[ucmp3]")
            cur = "ucmp3"
            idx += 1
            ubox = {"box_top": by2, "box_h": bh2, "box_w": bw2, "title": utitle}
        brand_ass = _uni_brand_items(_fmt_opts, clip, W, H, sx, sy, ubox,
                                     bg=str(uni_tpl), vbottom=dy + dh)
        # logo platform (PNG) per channel — tanpa kartu/background
        _flts, cur, idx = _chan_card_filters(
            _chan_cards(_fmt_opts, W, H, 1080, 1920, mode="uni", vbottom=dy + dh),
            cur, idx, extra_inputs, work)
        parts += _flts
        graph += ";" + ";".join(parts)
        base_label = cur
        wm_idx = idx
    elif fmt == "template916":
        # Template Frame: latar template (atau gelap), video fit-lebar di area
        # atas yang aman, kotak putih judul + teks Source di header frame, dan
        # nama channel samar di dalam video — identik dengan live preview.
        opts = json.loads(clip.get("format_options") or "{}").get("template916") or {}
        tpl = brand.template_path(opts.get("template_id"))
        preset = brand.preset_full(opts.get("preset_id"))
        # Gaya judul dari Buat klip (title_style: font/size/color)
        # maupun editor Template Frame (title_font/title_size/title_color).
        try:
            _usz = int(opts.get("title_size") or opts.get("size") or 0)
        except (TypeError, ValueError):
            _usz = 0
        _tsize = max(24, min(200, round(_usz * (H / 1920.0)))) if _usz else None
        lay = _tpl_layout(opts, clip, W, H, src_w, src_h, title_size_px=_tsize)
        idx = wm_idx
        parts = []
        if tpl:
            extra_inputs += ["-loop", "1", "-framerate", "30", "-i", str(tpl)]
            parts.append(f"[{idx}:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
                         f"crop={W}:{H},setsar=1,fps=30[tbg]")
            idx += 1
        else:
            total = sum(max(0.0, e - s) for s, e in segs) + 2.0
            parts.append(f"color=c=0x0B0F17:s={W}x{H}:r=30:d={total:.1f},"
                         f"format=yuv420p,setsar=1,fps=30[tbg]")
        parts.append(f"[tbg][base]overlay=(W-w)/2:{lay['vy']}:eof_action=repeat[cmp]")
        top = "cmp"
        if lay["title"]:
            bx = work / f"tplbox_{clip['id']}.png"
            pngbox.rounded_rect_png(bx, W, lay["box_h"], round(lay["tsize"] * 0.42),
                                    str(opts.get("box_color") or "#FFFFFF"), 250)
            extra_inputs += ["-loop", "1", "-framerate", "30", "-i", str(bx)]
            parts.append(f"[{idx}:v]format=rgba[bxx]")
            parts.append(f"[cmp][bxx]overlay=0:{lay['box_top']}:format=auto[cmpb]")
            top = "cmpb"
            idx += 1
        brand_ass = _brand_items(opts, preset, clip, lay, W, H,
                                 bg_tpl=(str(tpl) if tpl else None), bg_vid=_bg_vid)
        graph += ";" + ";".join(parts)
        base_label = top
        wm_idx = idx
    elif fmt in ("face916", "blurbg916", "landscape", "gaming916"):
        # Overlay gaya viral: kredit sumber kiri atas, logo channel kanan atas,
        # judul hook, badge+nama channel kreator — tanpa template.
        vmode = ("blur" if fmt == "blurbg916" else "land" if fmt == "landscape"
                 else "gaming" if fmt == "gaming916" else "std")
        logo = str(_fmt_opts.get("creator_logo") or "").strip()
        if logo and Path(logo).is_file():
            try:
                lsize = float(_fmt_opts.get("logo_size") or 0.60)
            except (TypeError, ValueError):
                lsize = 0.60
            lw = max(2, even(round(W * max(0.05, min(1.0, lsize)) * (720.0 / 1080.0))))
            lpad = max(2, int(round(48 * (W / (1920 if vmode == "land" else 1080.0)))))
            tpad = max(2, int(round((44 if vmode == "blur" else 36 if vmode == "land" else 40)
                                    * (H / (1080 if vmode == "land" else 1920.0)))))
            extra_inputs += ["-loop", "1", "-i", str(logo)]
            _lox = lpad if vmode == "std" else f"W-w-{lpad}"
            graph += (f";[{wm_idx}:v]scale={lw}:-2:flags=lanczos,format=rgba[vlg];"
                      f"[{base_label}][vlg]overlay={_lox}:{tpad}:format=auto[vln]")
            base_label = "vln"
            wm_idx += 1
        brand_ass = _viral_brand_items(_fmt_opts, clip, W, H, mode=vmode, bg=_bg_vid)
        # kartu + logo platform (PNG) per channel
        _dw, _dh = (1920, 1080) if vmode == "land" else (1080, 1920)
        _flts, base_label, wm_idx = _chan_card_filters(
            _chan_cards(_fmt_opts, W, H, _dw, _dh, mode="viral", vmode=vmode),
            base_label, wm_idx, extra_inputs, work)
        if _flts:
            graph += ";" + ";".join(_flts)
    if wm.get("mode") == "image" and wm.get("image") and Path(wm["image"]).exists():
        ww = even(W * float(wm.get("size", 0.18)))
        op = max(0.05, min(1.0, float(wm.get("opacity", 0.85))))
        # tinggi logo belum diketahui sebelum scale: pakai overlay dengan ekspresi ukuran (w/h = ukuran logo)
        m = round(W * 0.03)
        pos = wm.get("position", "tr")
        ox = f"{m}" if pos in ("tl", "bl") else f"W-w-{m}"
        oy = f"{m}" if pos in ("tl", "tr") else f"H-h-{m}"
        graph += (f";[{wm_idx}:v]scale={ww}:-2:flags=lanczos,format=rgba,colorchannelmixer=aa={op:.2f}[wm];"
                  f"[{base_label}][wm]overlay={ox}:{oy}:format=auto[basew]")
        base_label = "basew"
        extra_inputs += ["-loop", "1", "-i", str(wm["image"])]
    wm_text = wm.get("text", "").strip() if wm.get("mode") == "text" else ""

    subs = bool(clip.get("subtitle_on", 1))
    try:
        topt = (json.loads(clip.get("format_options") or "{}").get(fmt) or {})
    except Exception:  # noqa: BLE001
        topt = {}
    title = (clip.get("hook_title")
             if clip.get("title_overlay") and not topt.get("title_off") else None)
    if subs or title or wm_text or brand_ass or artist_events:
        # judul: Gaming di atas panel facecam, format lain 10% dari atas
        title_y = 0.06 if fmt == "gaming916" else 0.10
        # Template Frame: angkat batas bawah subtitle ±4% agar tidak
        # bersentuhan dengan UI akun/caption pada area aman bawah.
        cap_style = caption_style_for(fmt, style)
        ass = work / ("captions.ass" if preview else f"clip_{clip['id']}.ass")
        ass.write_text(
            build_ass(words, start, end, W, H, style=cap_style,
                      overrides=json.loads(clip.get("caption_overrides") or "{}"), positions=cap_pos,
                      subtitles=subs, title=title, title_y=title_y,
                      watermark_text=wm_text, watermark_pos=wm.get("position", "tr"),
                      watermark_opacity=float(wm.get("opacity", 0.85)),
                      segments=segs, brand=brand_ass,
                      title_font=topt.get("font"), title_size=topt.get("size"),
                      title_color=topt.get("color"), artist_events=artist_events),
            encoding="utf-8",
        )
        # ffmpeg dijalankan dengan cwd=work, jadi ASS & fontsdir dirujuk relatif:
        # tidak ada titik dua / apostrof / spasi dari path user di dalam filtergraph.
        staged = _stage_fonts(work)
        if staged:
            fontsdir = f":fontsdir={staged}"
        elif FONTS.exists():
            fontsdir = f":fontsdir={rel_filter_path(FONTS, work)}"
        else:
            fontsdir = ""
        graph += f";[{base_label}]ass={ass.name}{fontsdir}[v]"
    else:
        graph += f";[{base_label}]null[v]"

    return graph, extra_inputs


def _render_original(src: Path, segs: list, out_path: Path, work: Path, job,
                     on_progress=None) -> Path:
    """Format 'original': potongan mentah per momen — re-encode ringan tanpa
    filter/overlay apa pun (tanpa judul, subtitle, branding di dalam video)."""
    tmp = out_path.with_name(out_path.stem + ".part.mp4")
    try:
        if len(segs) == 1:
            ss, se = segs[0]
            args = [FFMPEG, "-hide_banner", "-y",
                    "-ss", f"{ss:.3f}", "-t", f"{max(0.2, se - ss):.3f}", "-i", str(src),
                    "-map", "0:v:0", "-map", "0:a:0?",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                    "-movflags", "+faststart", str(tmp)]
            job.run(args, cwd=work)
        else:
            # multi-segmen: render tiap potongan lalu concat demuxer (stream copy)
            parts = []
            for k, (ss, se) in enumerate(segs):
                p = work / f"orig_{k}.mp4"
                job.run([FFMPEG, "-hide_banner", "-y",
                         "-ss", f"{ss:.3f}", "-t", f"{max(0.2, se - ss):.3f}", "-i", str(src),
                         "-map", "0:v:0", "-map", "0:a:0?",
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                         "-movflags", "+faststart", str(p)], cwd=work)
                parts.append(p)
            lst = work / "orig_concat.txt"
            lst.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
            job.run([FFMPEG, "-hide_banner", "-y", "-f", "concat", "-safe", "0",
                     "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(tmp)],
                    cwd=work)
            for p in parts:
                p.unlink(missing_ok=True)
            lst.unlink(missing_ok=True)
        if not tmp.exists() or tmp.stat().st_size < 1024:
            raise RuntimeError("potongan original gagal dirender")
        replace_file(tmp, out_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def render_clip(src: Path, src_w, src_h, clip: dict, words, out_path: Path, work: Path, job, style=None,
                analysis=None, watermark=None, on_progress=None, source_dur=None):
    """watermark: {"mode": "off|text|image", "text", "image" (path), "position", "opacity", "size"}"""
    import json

    fmt = clip["format"]
    if fmt == "original":
        segs0 = clip_segments(clip, source_dur)
        _render_original(src, segs0, out_path, work, job, on_progress)
        # thumbnail sederhana dari hasil potongan
        tj = work / f"thumb_{clip['id']}.jpg"
        dur0 = sum(max(0.0, e - s) for s, e in segs0)
        job.run([FFMPEG, "-hide_banner", "-y", "-ss", f"{min(1.5, dur0 / 2):.2f}", "-i", out_path,
                 "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", tj])
        return tj
    W, H = (even(src_w), even(src_h)) if fmt == "original" else out_size(fmt, clip["resolution"])
    gc = json.loads(clip.get("gaming_crop") or "{}")
    segs = clip_segments(clip, source_dur)
    multi = len(segs) >= 2
    framing = json.loads(clip.get("format_options") or "{}").get(fmt)
    dur = sum(max(0.0, e - s) for s, e in segs)
    # Gaming + media facecam eksternal: probe & analisis wajah (cached)
    ext = None
    if fmt == "gaming916" and framing:
        _ev = str(framing.get("facecam_video") or framing.get("facecam_image") or "").strip()
        if _ev and Path(_ev).is_file():
            ext = _ext_facecam(_ev, dur, job)
    graph, cap_pos = video_graph(fmt, src_w, src_h, W, H, clip.get("gaming_split", 0.50), analysis, gc, framing, ext)
    # FFmpeg autorotates each input. Materialize square pixels before any pixel-based crop.
    graph = graph.replace("[0:v]", f"[0:v]scale={src_w}:{src_h},setsar=1,", 1)

    if multi:
        input_args = []
        pre = []
        n = len(segs)
        durs = []
        acc = 0.0
        for k, (ss, se) in enumerate(segs):
            d = max(0.2, se - ss)
            durs.append(d)
            input_args.extend(["-ss", f"{ss:.3f}", "-t", f"{d:.3f}", "-i", src])
            acc += d
        if ext is not None:
            # input media ext SETELAH semua input sumber: index n+k untuk segmen k
            acc = 0.0
            _ed = max(0.1, ext.get("dur") or dur)
            for k, (ss, se) in enumerate(segs):
                d = max(0.2, se - ss)
                es = (acc / max(dur, 0.1) * _ed) % _ed
                if ext.get("kind") == "image":
                    input_args.extend(["-loop", "1", "-framerate", "30", "-t", f"{d:.3f}", "-i", ext["path"]])
                else:
                    input_args.extend(["-stream_loop", "-1", "-ss", f"{es:.3f}", "-t", f"{d:.3f}", "-i", ext["path"]])
                acc += d
        for k, (ss, se) in enumerate(segs):
            d = max(0.2, se - ss)
            pre.append(f"[{k}:v]setpts=PTS-STARTPTS[sv{k}]")
            af = ["asetpts=PTS-STARTPTS"]
            if d > 0.08:
                if k > 0:
                    af.append("afade=t=in:st=0:d=0.02")
                if k < n - 1:
                    af.append(f"afade=t=out:st={max(0.0, d - 0.02):.3f}:d=0.02")
            pre.append(f"[{k}:a:0]{','.join(af)}[sa{k}]")
        # Opsi suara dari media facecam (atas): audio diambil dari input ext n+k
        ext_audio = bool(ext is not None and ext.get("has_audio")
                         and (framing or {}).get("audio_top"))
        if ext_audio:
            for k, (ss, se) in enumerate(segs):
                d = max(0.2, se - ss)
                af = ["asetpts=PTS-STARTPTS"]
                if d > 0.08:
                    if k > 0:
                        af.append("afade=t=in:st=0:d=0.02")
                    if k < n - 1:
                        af.append(f"afade=t=out:st={max(0.0, d - 0.02):.3f}:d=0.02")
                pre.append(f"[{n + k}:a:0]{','.join(af)}[sea{k}]")
        # Transisi halus antar segmen (hook 5 dtk -> video utama, kompilasi):
        # xfade fade 0.4 dtk untuk video + acrossfade untuk audio.
        xd = min(0.4, min(durs) * 0.45) if durs else 0.0
        alab = (lambda k: f"sea{k}") if ext_audio else (lambda k: f"sa{k}")
        if xd > 0.08:
            chain = []
            off = durs[0] - xd
            for k in range(1, n):
                prev = "sv0" if k == 1 else f"xv{k - 1}"
                chain.append(f"[{prev}][sv{k}]xfade=transition=fade:duration={xd:.2f}:offset={off:.3f}[xv{k}]")
                off += durs[k] - xd
            achain = []
            for k in range(1, n):
                aprev = alab(0) if k == 1 else f"xa{k - 1}"
                achain.append(f"[{aprev}][{alab(k)}]acrossfade=d={xd:.2f}:c1=tri:c2=tri[xa{k}]")
            tail = (";" + ";".join(chain + achain)
                    + f";[xv{n - 1}]null[rawv];[xa{n - 1}]anull[aout];")
        else:
            tail = ("".join(f"[sv{k}][{alab(k)}]" for k in range(n))
                    + f"concat=n={n}:v=1:a=1[rawv][aout];")
        prefix = ";".join(pre) + ";" + tail
        graph = prefix + graph.replace("[0:v]", "[rawv]", 1)
        audio_map = "[aout]"
        wm_idx = n + (n if ext is not None else 0)
    else:
        ss, se = segs[0]
        d = max(0.2, se - ss)
        input_args = ["-ss", f"{ss:.3f}", "-t", f"{d:.3f}", "-i", src]
        if ext is not None:
            if ext.get("kind") == "image":
                input_args += ["-loop", "1", "-framerate", "30", "-t", f"{d:.3f}", "-i", ext["path"]]
            else:
                _ed = max(0.1, ext.get("dur") or dur)
                input_args += ["-stream_loop", "-1", "-t", f"{d:.3f}", "-i", ext["path"]]
        audio_top = bool(ext is not None and ext.get("has_audio")
                         and (framing or {}).get("audio_top"))
        audio_map = "1:a:0?" if audio_top else "0:a:0"
        wm_idx = 2 if ext is not None else 1

    # Nama artis tidak dibakar ke video — hanya tampil di thumbnail kanvas.
    graph, extra_inputs = overlay_graph(graph, wm_idx, clip, words, W, H, work, style, watermark, cap_pos, segs,
                                        src_w=src_w, src_h=src_h, src_path=src)

    tmp = out_path.with_name(out_path.stem + ".part.mp4")
    try:
        _encode(job, input_args, dur, graph, audio_map, tmp, work, extra_inputs, on_progress,
                resolution=clip.get("resolution"))
    except BaseException:
        tmp.unlink(missing_ok=True)  # batal / gagal: jangan tinggalkan file setengah jadi
        raise
    replace_file(tmp, out_path)

    thumb = work / f"thumb_{clip['id']}.jpg"
    job.run([FFMPEG, "-hide_banner", "-y", "-ss", f"{min(1.5, dur / 2):.2f}", "-i", out_path,
             "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", thumb])
    return thumb


def render_preview(src, src_w, src_h, clip, words, timestamp, work, job, style, analysis, watermark, source_dur):
    """Render satu frame pada timestamp output dengan ASS dan watermark ekspor."""
    import json

    fmt = clip["format"]
    W, H = (even(src_w), even(src_h)) if fmt == "original" else out_size(fmt, clip["resolution"])
    gc = json.loads(clip.get("gaming_crop") or "{}")
    split = clip.get("gaming_split", 0.50)
    segs = clip_segments(clip, source_dur)
    remaining = timestamp = max(0.0, min(timestamp, sum(e - s for s, e in segs) - 0.05))
    source_time = segs[0][0]
    for ss, se in segs:
        if remaining < se - ss:
            source_time = ss + remaining
            break
        remaining -= se - ss

    framing = json.loads(clip.get("format_options") or "{}").get(fmt)
    _tot = sum(max(0.0, e - s) for s, e in segs)
    ext = None
    if fmt == "gaming916" and framing:
        _ev = str(framing.get("facecam_video") or framing.get("facecam_image") or "").strip()
        if _ev and Path(_ev).is_file():
            ext = _ext_facecam(_ev, _tot, job)
    graph, cap_pos = video_graph(fmt, src_w, src_h, W, H, split, analysis, gc, framing, ext)
    shots = format_layout(fmt, src_w, src_h, W, H, split, analysis, gc, framing, ext)
    if len(shots) > 1:
        shot = next((s for s in shots if timestamp < s["e"]), shots[-1])
        graph = segments_graph([shot], W, H)
    source = f"scale={src_w}:{src_h},setsar=1,setpts=PTS-STARTPTS+{timestamp:.6f}/TB"
    graph = graph.replace("[0:v]", f"[0:v]{source},", 1)
    ext_args = []
    if ext is not None:
        if ext.get("kind") == "image":
            ext_args = ["-loop", "1", "-framerate", "30", "-i", ext["path"]]
        else:
            _ed = max(0.1, ext.get("dur") or _tot)
            _es = (timestamp / max(_tot, 0.1) * _ed) % _ed
            ext_args = ["-ss", f"{_es:.3f}", "-i", ext["path"]]
    graph, extra = overlay_graph(graph, 2 if ext is not None else 1, clip, words, W, H, work, style, watermark, cap_pos, segs,
                                 preview=True, src_w=src_w, src_h=src_h, src_path=src)
    out = work / "preview.jpg"
    job.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{source_time:.6f}", "-i", src,
             *ext_args, *extra,
             "-filter_complex", graph, "-map", "[v]", "-frames:v", "1", "-q:v", "2", out],
            cwd=work, timeout=25)
    return out.read_bytes()


def _encode(job, input_args, dur, graph, audio_map, tmp, work, extra_inputs=(), on_progress=None,
            resolution="1080p"):
    q = quality_preset(resolution)
    preset = "superfast" if resolution == "540p" else "veryfast"  # 540p = preview internal
    vargs = ["-c:v", "libx264", "-preset", preset, "-crf", q["crf"]]
    if q["maxrate"]:
        vargs += ["-maxrate", q["maxrate"], "-bufsize", q["bufsize"]]
    vargs += ["-pix_fmt", "yuv420p", "-threads", "0"]
    job.run([
        FFMPEG, "-hide_banner", "-nostats", "-progress", "pipe:1", "-y", *input_args, *extra_inputs,
        "-filter_complex", graph, "-map", "[v]", "-map", audio_map, "-shortest",
        *vargs,
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", tmp,
    ], cwd=work, on_progress=on_progress, total_s=dur)
