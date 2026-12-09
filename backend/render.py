"""Tahap render: satu pass ffmpeg = potong + crop/scale per format + caption ASS + encode.

M1: crop statis (tengah). Face tracking masuk di M2 dan akan mengganti posisi crop.
"""
import json
import os
import re
from pathlib import Path

import brand
import pngbox
import tracking
from captions import ass_color, build_ass
from config import CUSTOM_FONTS, FFMPEG, FONTS

SIZES = {
    "916": {"720p": (720, 1280), "1080p": (1080, 1920), "2k": (1440, 2560), "4k": (2160, 3840)},
    "square": {"720p": (720, 720), "1080p": (1080, 1080), "2k": (1440, 1440), "4k": (2160, 2160)},
    "landscape": {"720p": (1280, 720), "1080p": (1920, 1080), "2k": (2560, 1440), "4k": (3840, 2160)},
}

# Preset kualitas encode per resolusi output: CRF makin kecil = makin tajam & file makin besar,
# maxrate/bufsize jadi plafon bitrate VBV supaya file tidak membengkak di adegan ramai.
QUALITY_PRESETS = {
    "720p":  {"crf": "23", "maxrate": "4M",  "bufsize": "8M"},   # Hemat Ukuran
    "1080p": {"crf": "20", "maxrate": "8M",  "bufsize": "16M"},  # Full HD (Rekomendasi)
    "2k":    {"crf": "18", "maxrate": "16M", "bufsize": "32M"},  # Tinggi
    "4k":    {"crf": "16", "maxrate": "30M", "bufsize": "60M"},  # Maksimal
}
DEFAULT_QUALITY = {"crf": "19", "maxrate": None, "bufsize": None}


def quality_preset(resolution) -> dict:
    return QUALITY_PRESETS.get(resolution, DEFAULT_QUALITY)


def even(x):
    return int(round(x / 2)) * 2


def out_size(fmt, resolution):
    key = "square" if fmt == "square" else "landscape" if fmt == "landscape" else "916"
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
    if seg["kind"] in ("dual", "gaming"):
        top = seg.get("top", H // 2 // 2 * 2)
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
        return f"[0:v]{_layout_filter(segs[0], W, H, 'q0')}[base]"
    n = len(segs)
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


def format_layout(fmt, src_w, src_h, W, H, gaming_split=0.40, analysis=None, gaming_crop=None, framing=None):
    """Koordinat crop (w,h,x,y) dan tinggi panel dalam piksel output untuk editor dan FFmpeg."""
    opts = framing or {}
    mode = opts.get("mode", "auto")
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
        if analysis and analysis.get("shots"):
            # Face 9:16: saklar "2 Layar Terbagi" (format_options.split_screen) menentukan
            # boleh/tidaknya shot 2 wajah dipecah jadi 2 panel atas-bawah.
            segs = tracking.layout_segments(
                analysis, W / H, src_w, src_h,
                allow_dual=(fmt == "face916" and opts.get("split_screen", True)))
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
        return [_gaming_layout(seg, src_w, src_h, W, H, gaming_split, gc) for seg in ranges]
    raise ValueError(f"format tidak dikenal: {fmt}")


def _gaming_layout(seg, sw, sh, W, H, split, gc):
    top_h = even(H * split)
    bot_h = H - top_h
    manual = gc.get("mode") == "manual"
    fc = seg["facecam"]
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


def video_graph(fmt, src_w, src_h, W, H, gaming_split=0.40, analysis=None, gaming_crop=None, framing=None):
    segs = format_layout(fmt, src_w, src_h, W, H, gaming_split, analysis, gaming_crop, framing)
    if segs[0]["kind"] == "template":
        # video 16:9 utuh, lebarnya = lebar output; latar & branding ditambah di overlay_graph
        return f"[0:v]scale={W}:-2:flags=lanczos,setsar=1[base]", None
    if segs[0]["kind"] not in ("fit", "blur"):
        pos = [(s["s"], s["e"], s["top"] / H if s["kind"] == "gaming"
                else 0.5 if s["kind"] == "dual" else None) for s in segs]
        return segments_graph(segs, W, H), pos
    fit = f"scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos"
    shot = segs[0]
    y = shot.get("y", 0.5)
    if shot["kind"] == "fit":
        return f"[0:v]{_fit_filter(W, H, y, shot['color'])}[base]", None
    if shot["kind"] == "blur":
        radius = min(shot["blur"], min(W, H) // 4)
        dim = shot["dim"]
        return (f"[0:v]split=2[bg][fg];"
                f"[bg]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur={radius}:2,drawbox=0:0:iw:ih:color=black@{dim}:t=fill[bgb];"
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
    title = (opts.get("title") or clip.get("hook_title") or "").strip()
    tsize = title_size_px or round(min(76, max(44, vh * 0.115)))
    bm = pngbox.box_metrics(title, W, tsize) if title else None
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
            "box_top": box_top, "src_y": src_y, "title": title}


def _uni_brand_items(opts, clip, W, H, sx, sy, box):
    """Item teks ASS untuk Template Universal: nama channel sumber di kanan ikon
    YouTube atas, judul di kotak putih, dan nama channel kreator di samping
    ikon medsos bawah — semua pada koordinat tetap desain 1080×1920."""
    items = []
    chan = (clip.get("source_channel") or "").strip()
    if chan:
        # kanan ikon YouTube atas: X=215, Y=82, font 32px@1920
        items.append({"text": chan, "x": int(215 * sx), "y": int(82 * sy), "an": 7,
                      "style": "BrandSm",
                      "tags": f"\\fnPoppins ExtraBold\\fs{max(16, int(32 * sy))}"})
    if box:
        tcolor = str(opts.get("title_color") or opts.get("color") or "#111111")
        tfont = str(opts.get("title_font") or opts.get("font") or "Poppins ExtraBold").strip()[:60]
        try:
            usz = int(opts.get("title_size") or opts.get("size") or 0)
        except (TypeError, ValueError):
            usz = 0
        tsize = (max(20, min(260, int(round(usz * sy)))) if usz
                 else max(28, int(round(box["box_h"] * 0.36))))
        # auto-fit: perkecil font agar teks tidak keluar kotak putih (±2 baris)
        bw_box = box.get("box_w") or W
        while tsize > 20:
            est = len(box["title"]) * tsize * 0.52
            lines = max(1, -(-est // max(1, bw_box * 0.9)))
            if est / max(1, lines) <= bw_box * 0.9 and lines * tsize * 1.15 <= box["box_h"]:
                break
            tsize = int(tsize * 0.9)
        fx = opts.get("fx")
        if fx == "viral":
            fx = "normal"  # kotak judul putih — baris putih/kuning tidak terbaca
        base = {"text": box["title"], "x": W // 2,
                "y": box["box_top"] + box["box_h"] // 2, "an": 5,
                "style": "BrandTitle",
                "tags": f"\\fn{tfont}\\1c{ass_color(tcolor)}&\\bord0\\shad0\\fs{tsize}"}
        items += _fx_title_items(base, fx, min(sx, sy), max_w=(box.get("box_w") or W) * 0.9)
    chans = opts.get("channels") or {}
    if isinstance(chans, dict):
        # baris1 Y=1345, baris2 Y=1485; kolom kiri X=165, kanan X=630; font 28px
        for key, (dx, dy) in {"youtube": (165, 1345), "facebook": (630, 1345),
                              "instagram": (165, 1485), "tiktok": (630, 1485)}.items():
            t = str(chans.get(key) or "").strip()
            if t:
                items.append({"text": t, "x": int(dx * sx), "y": int(dy * sy), "an": 7,
                              "style": "BrandSm",
                              "tags": f"\\fs{max(16, int(28 * sy))}"})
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


def _wrap_text(text: str, fs: int, max_w: float) -> list[str]:
    """Pecah teks menjadi baris agar muat dalam max_w piksel (estimasi 0.52em/karakter)."""
    words = (text or "").split()
    lines, cur = [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if cur and len(t) * fs * 0.52 > max_w:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines or [text or ""]


_FX_VALID = {"normal", "viral", "tilt", "extrude", "neon", "double"}


def _fx_title_items(item: dict, fx: str | None, s: float, max_w: float | None = None) -> list[dict]:
    """Variasi bentuk font judul (6 preset) → list item ASS (bisa multi-layer).

    s = min(sx, sy) untuk ukuran stroke/shadow yang proporsional ke output.
    item = {"text","x","y","an","style","tags"} dasar; y = pusat vertikal (an5).
    """
    fx = fx if fx in _FX_VALID else "normal"
    if fx == "normal":
        return [item]
    txt = item.get("text") or ""
    tags = item.get("tags") or ""
    m = re.search(r"\\fs(\d+)", tags)
    fs = int(m.group(1)) if m else 60
    x, y, an, style = item.get("x", 0), item.get("y", 0), item.get("an", 5), item.get("style", "BrandTitle")
    if fx == "viral":
        # baris kapital selang-seling putih & kuning, outline hitam tebal
        lines = _wrap_text(txt.upper(), fs, max_w or 1e9)
        step = fs * 1.18
        top = y - (len(lines) - 1) * step / 2
        out = []
        for i, ln in enumerate(lines):
            col = "&H00FFFFFF" if i % 2 == 0 else "&H0015CCFA"  # putih / #FACC15
            out.append({"text": ln, "x": x, "y": int(top + i * step), "an": an, "style": style,
                        "tags": f"{tags}&\\bord{max(4, int(9 * s))}&\\shad0&\\1c{col}&"})
        return out
    if fx == "tilt":
        # stiker miring -5° + drop shadow tegas
        return [{**item, "tags": f"{tags}&\\frz-5&\\shad{max(4, int(9 * s))}"}]
    if fx == "extrude":
        # timbul keras: lapisan teks hitam pekat bertingkat di belakang
        step = max(2, int(4 * s))
        out = []
        for d in range(1, 5):
            out.append({"text": txt, "x": x + d * step, "y": y + d * step, "an": an,
                        "style": style,
                        "tags": f"{tags}&\\bord0&\\shad0&\\1c&H000000&"})
        out.append(item)
        return out
    if fx == "neon":
        # glow neon: outline tebal blur + warna neon kontras di belakang fill terang
        return [{**item, "tags": f"{tags}&\\bord{max(6, int(14 * s))}&\\be2&\\shad0"
                               f"&\\3c{_ass_hex6('#00E5FF')}&\\1c&H00FFFFFF&"}]
    if fx == "double":
        # outline ganda: lapisan luar kuning tebal di belakang, utama hitam pekat
        outer = max(8, int(18 * s))
        under = {"text": txt, "x": x, "y": y, "an": an, "style": style,
                 "tags": f"{tags}&\\bord{outer}&\\shad0&\\3c{_ass_hex6('#FACC15')}&\\1c{_ass_hex6('#FACC15')}&"}
        return [under, item]
    return [item]


def _viral_brand_items(opts, clip, W, H):
    """Item ASS overlay gaya viral: kredit 'Watch Full Video' + channel sumber
    (kiri atas), judul hook besar tengah, badge+nama 4 channel kreator (bawah)."""
    sx, sy = W / 1080.0, H / 1920.0
    s = min(sx, sy)
    items = []
    chan = (clip.get("source_channel") or "").strip()
    if chan:
        r = max(8, int(round(30 * s)))
        cx, cy = int(80 * sx), int(76 * sy)
        items.append({"text": _ass_circle(r), "x": cx, "y": cy, "an": 5, "style": "BrandSm",
                      "tags": "\\p1\\bord0\\shad0\\1c&H000000FF&"})
        items.append({"text": "YT", "x": cx, "y": cy, "an": 5, "style": "BrandSm",
                      "tags": f"\\fnPoppins ExtraBold\\fs{max(10, int(24 * s))}&\\bord0\\shad0\\1c&H00FFFFFF&"})
        bord = max(1, int(2 * sy))
        items.append({"text": "Watch Full Video", "x": int(125 * sx), "y": int(56 * sy), "an": 7,
                      "style": "BrandSm",
                      "tags": f"\\fnPoppins ExtraBold\\fs{max(12, int(24 * sy))}&\\bord{bord}&\\shad0\\1c&H00FFFFFF&\\i1"})
        items.append({"text": chan.upper(), "x": int(125 * sx), "y": int(100 * sy), "an": 7,
                      "style": "BrandSm",
                      "tags": f"\\fnPoppins ExtraBold\\fs{max(14, int(30 * sy))}&\\bord{bord}&\\shad0\\1c&H00FFFFFF&"})
    hook = (clip.get("hook_title") or "").strip()
    if hook:
        tcolor = str(opts.get("title_color") or opts.get("color") or "#FFFFFF")
        if tcolor.lower() == "#111111":
            tcolor = "#FFFFFF"
        tfont = str(opts.get("title_font") or opts.get("font") or "Poppins ExtraBold").strip()[:60]
        try:
            usz = int(opts.get("title_size") or opts.get("size") or 0)
        except (TypeError, ValueError):
            usz = 0
        tsize = max(40, min(260, int(round((usz or 96) * sy))))
        bw = 960 * sx
        while tsize > 40 and len(hook) * tsize * 0.55 > bw * 1.6:
            tsize = int(tsize * 0.9)
        base = {"text": hook.upper(), "x": W // 2, "y": int(915 * sy), "an": 5,
                "style": "BrandTitle",
                "tags": f"\\fn{tfont}\\1c{ass_color(tcolor)}&\\bord{max(4, int(10 * sy))}"
                        f"&\\shad{max(3, int(6 * sy))}&\\fs{tsize}"}
        items += _fx_title_items(base, opts.get("fx"), s, max_w=960 * sx)
    chans = opts.get("channels") or {}
    if isinstance(chans, dict):
        bord = max(1, int(2 * sy))
        for key, letter, bgr, dx, dy in _VF_SOC:
            t = str(chans.get(key) or "").strip()
            if not t:
                continue
            r = max(8, int(round(26 * s)))
            bx, by = int((dx + 26) * sx), int((dy + 26) * sy)
            items.append({"text": _ass_circle(r), "x": bx, "y": by, "an": 5, "style": "BrandSm",
                          "tags": f"\\p1\\bord0\\shad0\\1c{_ass_hex6('#' + bgr)}&"})
            items.append({"text": letter, "x": bx, "y": by, "an": 5, "style": "BrandSm",
                          "tags": f"\\fnPoppins ExtraBold\\fs{max(10, int(22 * s))}&\\bord0\\shad0\\1c&H00FFFFFF&"})
            items.append({"text": t, "x": int((dx + 64) * sx), "y": by, "an": 4, "style": "BrandSm",
                          "tags": f"\\fnPoppins ExtraBold\\fs{max(12, int(26 * sy))}&\\bord{bord}"
                                 f"&\\shad0\\1c&H00FFFFFF&"})
    return items or None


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


def _brand_items(opts, preset, clip, lay, W, H):
    """Item teks ASS untuk Template Frame: Source (tepat di atas kotak judul),
    judul (dalam kotak), nama channel samar (pojok kiri atas DI DALAM video)."""
    items = []
    chan = (clip.get("source_channel") or "").strip()
    raw_src = ((opts.get("source") or "").strip()
               or ((preset or {}).get("source_text") or "").strip()
               or (f"Source : {chan}" if chan else ""))
    src_txt = _src_text(raw_src)
    if src_txt:
        items.append({"text": src_txt, "x": W // 2, "y": lay["src_y"], "an": 8, "style": "BrandSm"})
    name = ((preset or {}).get("channel_name") or "").strip()
    if name:
        items.append({"text": name, "x": int(W * 0.045), "y": int(lay["vy"] + H * 0.024),
                      "an": 7, "style": "BrandGhost"})
    if lay["title"]:
        # Prioritas key editor (title_*) lalu key title_style Buat klip (font/size/color)
        tcolor = (str(opts.get("title_color") or opts.get("color") or "")
                  or _contrast_color(str(opts.get("box_color") or "#FFFFFF")))
        tfont = str(opts.get("title_font") or opts.get("font") or "Poppins ExtraBold").strip()[:60]
        tags = f"\\fn{tfont}\\1c{ass_color(tcolor)}&\\bord0\\shad0&\\fs{lay['tsize']}"
        items.append({"text": lay["title"], "x": W // 2,
                      "y": lay["box_top"] + lay["box_h"] // 2, "an": 5,
                      "style": "BrandTitle", "tags": tags})
    return items or None


def overlay_graph(graph, wm_idx, clip, words, W, H, work, style, watermark, cap_pos, segs,
                  preview=False, src_w=0, src_h=0):
    import json

    fmt = clip["format"]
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
        # Square: video 1:1 di (110,470) 860×860.
        sx, sy = W / 1080.0, H / 1920.0
        if fmt == "square":
            dx, dy, dw, dh = 110, 470, 860, 860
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
                lsize = float(_fmt_opts.get("logo_size") or 0.12)
            except (TypeError, ValueError):
                lsize = 0.12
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
        utitle = (str(_fmt_opts.get("title") or "").strip() or clip.get("hook_title") or "").strip()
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
        brand_ass = _uni_brand_items(_fmt_opts, clip, W, H, sx, sy, ubox)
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
        brand_ass = _brand_items(opts, preset, clip, lay, W, H)
        graph += ";" + ";".join(parts)
        base_label = top
        wm_idx = idx
    elif fmt in ("face916", "blurbg916", "landscape"):
        # Overlay gaya viral: kredit sumber kiri atas, logo channel kanan atas,
        # judul hook besar tengah, badge+nama channel kreator di bawah — tanpa template.
        logo = str(_fmt_opts.get("creator_logo") or "").strip()
        if logo and Path(logo).is_file():
            try:
                lsize = float(_fmt_opts.get("logo_size") or 0.12)
            except (TypeError, ValueError):
                lsize = 0.12
            lw = max(2, even(round(W * max(0.05, min(1.0, lsize)) * (480.0 / 1080.0))))
            lpad = max(2, int(round(48 * (W / 1080.0))))
            tpad = max(2, int(round(40 * (H / 1920.0))))
            extra_inputs += ["-loop", "1", "-i", str(logo)]
            graph += (f";[{wm_idx}:v]scale={lw}:-2:flags=lanczos,format=rgba[vlg];"
                      f"[{base_label}][vlg]overlay=W-w-{lpad}:{tpad}:format=auto[vln]")
            base_label = "vln"
            wm_idx += 1
        brand_ass = _viral_brand_items(_fmt_opts, clip, W, H)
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
    title = clip.get("hook_title") if clip.get("title_overlay") else None
    try:
        topt = (json.loads(clip.get("format_options") or "{}").get(fmt) or {})
    except Exception:  # noqa: BLE001
        topt = {}
    if subs or title or wm_text or brand_ass:
        # judul: Gaming di atas panel facecam, format lain 10% dari atas
        title_y = 0.06 if fmt == "gaming916" else 0.10
        # Template Frame: angkat batas bawah subtitle ±4% agar tidak
        # bersentuhan dengan UI akun/caption pada area aman bawah.
        cap_style = style
        if fmt == "template916" and isinstance(style, dict):
            cap_style = {**style,
                         "position_y": max(0.45, float(style.get("position_y", 0.70)) - 0.04)}
        ass = work / ("captions.ass" if preview else f"clip_{clip['id']}.ass")
        ass.write_text(
            build_ass(words, start, end, W, H, style=cap_style,
                      overrides=json.loads(clip.get("caption_overrides") or "{}"), positions=cap_pos,
                      subtitles=subs, title=title, title_y=title_y,
                      watermark_text=wm_text, watermark_pos=wm.get("position", "tr"),
                      watermark_opacity=float(wm.get("opacity", 0.85)),
                      segments=segs, brand=brand_ass,
                      title_font=topt.get("font"), title_size=topt.get("size"),
                      title_color=topt.get("color")),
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


def render_clip(src: Path, src_w, src_h, clip: dict, words, out_path: Path, work: Path, job, style=None,
                analysis=None, watermark=None, on_progress=None, source_dur=None):
    """watermark: {"mode": "off|text|image", "text", "image" (path), "position", "opacity", "size"}"""
    import json

    fmt = clip["format"]
    W, H = out_size(fmt, clip["resolution"])
    gc = json.loads(clip.get("gaming_crop") or "{}")
    segs = clip_segments(clip, source_dur)
    multi = len(segs) >= 2
    framing = json.loads(clip.get("format_options") or "{}").get(fmt)
    graph, cap_pos = video_graph(fmt, src_w, src_h, W, H, clip.get("gaming_split", 0.40), analysis, gc, framing)
    # FFmpeg autorotates each input. Materialize square pixels before any pixel-based crop.
    graph = graph.replace("[0:v]", f"[0:v]scale={src_w}:{src_h},setsar=1,", 1)
    dur = sum(max(0.0, e - s) for s, e in segs)

    if multi:
        input_args = []
        pre = []
        n = len(segs)
        durs = []
        for k, (ss, se) in enumerate(segs):
            d = max(0.2, se - ss)
            durs.append(d)
            input_args.extend(["-ss", f"{ss:.3f}", "-t", f"{d:.3f}", "-i", src])
            pre.append(f"[{k}:v]setpts=PTS-STARTPTS[sv{k}]")
            af = ["asetpts=PTS-STARTPTS"]
            if d > 0.08:
                if k > 0:
                    af.append("afade=t=in:st=0:d=0.02")
                if k < n - 1:
                    af.append(f"afade=t=out:st={max(0.0, d - 0.02):.3f}:d=0.02")
            pre.append(f"[{k}:a:0]{','.join(af)}[sa{k}]")
        # Transisi halus antar segmen (hook 5 dtk -> video utama, kompilasi):
        # xfade fade 0.4 dtk untuk video + acrossfade untuk audio.
        xd = min(0.4, min(durs) * 0.45) if durs else 0.0
        if xd > 0.08:
            chain = []
            off = durs[0] - xd
            for k in range(1, n):
                prev = "sv0" if k == 1 else f"xv{k - 1}"
                chain.append(f"[{prev}][sv{k}]xfade=transition=fade:duration={xd:.2f}:offset={off:.3f}[xv{k}]")
                off += durs[k] - xd
            achain = []
            for k in range(1, n):
                aprev = "sa0" if k == 1 else f"xa{k - 1}"
                achain.append(f"[{aprev}][sa{k}]acrossfade=d={xd:.2f}:c1=tri:c2=tri[xa{k}]")
            tail = (";" + ";".join(chain + achain)
                    + f";[xv{n - 1}]null[rawv];[xa{n - 1}]anull[aout];")
        else:
            tail = ("".join(f"[sv{k}][sa{k}]" for k in range(n))
                    + f"concat=n={n}:v=1:a=1[rawv][aout];")
        prefix = ";".join(pre) + ";" + tail
        graph = prefix + graph.replace("[0:v]", "[rawv]", 1)
        audio_map = "[aout]"
        wm_idx = n
    else:
        ss, se = segs[0]
        input_args = ["-ss", f"{ss:.3f}", "-t", f"{max(0.2, se - ss):.3f}", "-i", src]
        audio_map = "0:a:0"
        wm_idx = 1

    graph, extra_inputs = overlay_graph(graph, wm_idx, clip, words, W, H, work, style, watermark, cap_pos, segs,
                                        src_w=src_w, src_h=src_h)

    tmp = out_path.with_name(out_path.stem + ".part.mp4")
    try:
        _encode(job, input_args, dur, graph, audio_map, tmp, work, extra_inputs, on_progress,
                resolution=clip.get("resolution"))
    except BaseException:
        tmp.unlink(missing_ok=True)  # batal / gagal: jangan tinggalkan file setengah jadi
        raise
    os.replace(tmp, out_path)

    thumb = work / f"thumb_{clip['id']}.jpg"
    job.run([FFMPEG, "-hide_banner", "-y", "-ss", f"{min(1.5, dur / 2):.2f}", "-i", out_path,
             "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", thumb])
    return thumb


def render_preview(src, src_w, src_h, clip, words, timestamp, work, job, style, analysis, watermark, source_dur):
    """Render satu frame pada timestamp output dengan ASS dan watermark ekspor."""
    import json

    W, H = out_size(clip["format"], clip["resolution"])
    fmt = clip["format"]
    gc = json.loads(clip.get("gaming_crop") or "{}")
    split = clip.get("gaming_split", 0.40)
    segs = clip_segments(clip, source_dur)
    remaining = timestamp = max(0.0, min(timestamp, sum(e - s for s, e in segs) - 0.05))
    source_time = segs[0][0]
    for ss, se in segs:
        if remaining < se - ss:
            source_time = ss + remaining
            break
        remaining -= se - ss

    framing = json.loads(clip.get("format_options") or "{}").get(fmt)
    graph, cap_pos = video_graph(fmt, src_w, src_h, W, H, split, analysis, gc, framing)
    shots = format_layout(fmt, src_w, src_h, W, H, split, analysis, gc, framing)
    if len(shots) > 1:
        shot = next((s for s in shots if timestamp < s["e"]), shots[-1])
        graph = segments_graph([shot], W, H)
    source = f"scale={src_w}:{src_h},setsar=1,setpts=PTS-STARTPTS+{timestamp:.6f}/TB"
    graph = graph.replace("[0:v]", f"[0:v]{source},", 1)
    graph, extra = overlay_graph(graph, 1, clip, words, W, H, work, style, watermark, cap_pos, segs,
                                 preview=True, src_w=src_w, src_h=src_h)
    out = work / "preview.jpg"
    job.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{source_time:.6f}", "-i", src, *extra,
             "-filter_complex", graph, "-map", "[v]", "-frames:v", "1", "-q:v", "2", out],
            cwd=work, timeout=25)
    return out.read_bytes()


def _encode(job, input_args, dur, graph, audio_map, tmp, work, extra_inputs=(), on_progress=None,
            resolution="1080p"):
    q = quality_preset(resolution)
    vargs = ["-c:v", "libx264", "-preset", "veryfast", "-crf", q["crf"]]
    if q["maxrate"]:
        vargs += ["-maxrate", q["maxrate"], "-bufsize", q["bufsize"]]
    vargs += ["-pix_fmt", "yuv420p"]
    job.run([
        FFMPEG, "-hide_banner", "-nostats", "-progress", "pipe:1", "-y", *input_args, *extra_inputs,
        "-filter_complex", graph, "-map", "[v]", "-map", audio_map, "-shortest",
        *vargs,
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", tmp,
    ], cwd=work, on_progress=on_progress, total_s=dur)
