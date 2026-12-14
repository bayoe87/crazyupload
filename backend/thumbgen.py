"""Thumbnail otomatis: pilih frame terbaik (wajah besar, tajam, tidak gelap)
lalu susun komposisi seperti editor manual — wajah atas + blok judul + wajah
bawah (9:16), atau gambar + strip judul untuk format lain."""
import json
import subprocess
from pathlib import Path

import cv2
import numpy as np

from config import FFMPEG, FONTS, YUNET
from render import clip_segments

try:
    from proc import NO_WINDOW
except Exception:  # noqa: BLE001
    NO_WINDOW = 0

OUT_W, OUT_H = 1080, 1920
NO_WINDOW_FLAG = getattr(subprocess, "CREATE_NO_WINDOW", 0) if hasattr(subprocess, "CREATE_NO_WINDOW") else 0


def _grab_frame(src: Path, t: float, width=960):
    """Satu frame JPEG -> cv2 image (BGR) atau None."""
    try:
        p = subprocess.run(
            [FFMPEG, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(src),
             "-frames:v", "1", "-vf", f"scale={width}:-2", "-f", "image2pipe",
             "-vcodec", "mjpeg", "-q:v", "4", "-"],
            capture_output=True, timeout=30, creationflags=NO_WINDOW_FLAG)
        if p.returncode != 0 or not p.stdout:
            return None
        return cv2.imdecode(np.frombuffer(p.stdout, np.uint8), cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        return None


_det = None


def _faces(img):
    """Daftar wajah (area_ratio, crop_rect ternormalisasi) via YuNet."""
    global _det
    if img is None:
        return []
    try:
        if _det is None or _det.getWidth() != img.shape[1]:
            _det = cv2.FaceDetectorYN.create(str(YUNET), "", (img.shape[1], img.shape[0]), 0.6, 0.3, 5000)
        else:
            _det.setInputSize((img.shape[1], img.shape[0]))
        _, faces = _det.detect(img)
    except Exception:  # noqa: BLE001
        return []
    if faces is None:
        return []
    H, W = img.shape[:2]
    out = []
    for f in faces:
        try:
            x, y, w, h = (float(v) for v in f[:4])
            conf = float(f[14]) if len(f) > 14 else 0.8
        except (TypeError, ValueError, IndexError):
            continue
        if w <= 0 or h <= 0:
            continue
        cx, cy = (x + w / 2) / W, (y + h / 2) / H
        nw, nh = w / W, h / H
        bw = min(0.92, nw * 3.0)
        bh = min(0.96, nh * 4.2)
        bx = min(max(0.0, cx - bw / 2), max(0.0, 1.0 - bw))
        by = min(max(0.0, cy - bh * 0.60), max(0.0, 1.0 - bh))
        out.append({"area": nw * nh, "crop": [bx, by, bw, bh], "conf": conf})
    return out


def _metrics(img):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    bright = float(gray.mean())
    return sharp, bright


def _clip_times(segs, n):
    """n waktu sampling tersebar di seluruh segmen klip (detik sumber)."""
    total = sum(max(0.0, e - s) for s, e in segs)
    if total <= 0:
        return []
    times = []
    acc = 0.0
    for i in range(n):
        at = total * (0.04 + i * (0.92 / max(1, n - 1)))
        acc_t, src_t = 0.0, segs[0][0]
        for ss, se in segs:
            d = max(0.0, se - ss)
            if at <= acc_t + d or (ss, se) == segs[-1]:
                src_t = ss + max(0.0, min(at - acc_t, d))
                break
            acc_t += d
        times.append(round(src_t, 3))
    return times


def pick_best_frames(src: Path, clip: dict, source_dur, n_cand=10, n_pick=3):
    """Kandidat frame terbaik: wajah besar+jelas, tajam, tidak gelap.
    Return list {t, img, score, crop} terurut skor desc (min 2 dtk antar waktu)."""
    segs = clip_segments(clip, source_dur)
    if not segs:
        return []
    cands = []
    for t in _clip_times(segs, n_cand):
        img = _grab_frame(src, t)
        if img is None:
            continue
        sharp, bright = _metrics(img)
        fs = _faces(img)
        best_f = max(fs, key=lambda f: f["area"] * f["conf"]) if fs else None
        # skor mentah: tajam*0.5 + wajah*0.35 + kecerahan*0.15 (gelap dihukum)
        bright_score = min(1.0, max(0.0, (bright - 35) / 90))
        score = sharp * 0.5 + (best_f["area"] * 400 if best_f else 0.0) + bright_score * 60
        cands.append({"t": t, "img": img, "score": score,
                      "crop": best_f["crop"] if best_f else None,
                      "face_area": best_f["area"] if best_f else 0.0})
    cands.sort(key=lambda c: -c["score"])
    picked, last_t = [], -1e9
    min_gap = max(2.0, sum(e - s for s, e in segs) * 0.06)
    for c in cands:
        if abs(c["t"] - last_t) < min_gap and picked:
            continue
        picked.append(c)
        last_t = c["t"]
        if len(picked) >= n_pick:
            break
    return picked


def _cover(img, w, h):
    s = max(w / img.shape[1], h / img.shape[0])
    return cv2.resize(img, (int(img.shape[1] * s), int(img.shape[0] * s)),
                      interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)


def _cover_crop(img, crop, w, h):
    """Crop region ternormalisasi lalu cover-fit ke w x h."""
    H, W = img.shape[:2]
    if crop:
        bx, by, bw, bh = crop
        x0, y0 = int(bx * W), int(by * H)
        x1, y1 = int((bx + bw) * W), int((by + bh) * H)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(W, x1), min(H, y1)
        if x1 - x0 > 8 and y1 - y0 > 8:
            img = img[y0:y1, x0:x1]
    return _cover(img, w, h)


def _wrap_title(title, max_w_px, size_px):
    """Pecah judul jadi baris <= max_w_px (estimasi 0.52em/karakter)."""
    words = (title or "").split()
    if not words:
        return []
    cpl = max(4, int(max_w_px / (size_px * 0.52)))
    lines, cur = [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if cur and len(t) > cpl:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines[:4]


def _stamp_title(img, lines, size, band_cy, W, H, out_jpg, box=False):
    """Tempel baris judul (Poppins ExtraBold) via filter ass libass.

    ASS & font ditaruh di folder temp tanpa spasi; ffmpeg cwd=folder itu
    supaya tidak ada path berdspasi di dalam filtergraph."""
    import shutil
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="klt_"))
    try:
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return False
        (work / "base.png").write_bytes(buf.tobytes())
        fdir = work / "fonts"
        fdir.mkdir()
        shutil.copy2(FONTS / "Poppins-ExtraBold.ttf", fdir / "Poppins-ExtraBold.ttf")
        outline = max(2, size // 14)
        shadow = max(2, size // 12)
        border_style = 3 if box else 1
        back = "&H96000000" if box else "&H80000000"
        ass = [
            "[Script Info]", "ScriptType: v4.00+", "WrapStyle: 0",
            "ScaledBorderAndShadow: yes", f"PlayResX: {W}", f"PlayResY: {H}", "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: T,Poppins ExtraBold,{size},&H00FFFFFF,&H00FFFFFF,&H00111111,{back},"
            f"-1,0,0,0,100,100,0,0,{border_style},{outline},{shadow},5,0,0,0,1",
            "", "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
        lh = size * 1.22
        y0 = band_cy - lh * (len(lines) - 1) / 2
        for i, ln in enumerate(lines):
            y = int(y0 + i * lh)
            txt = ln.replace("{", "(").replace("}", ")")
            ass.append(f"Dialogue: 0,0:00:00.00,0:00:02.00,T,,0,0,0,,{{\\an5\\pos({W // 2},{y})}}{txt}")
        (work / "title.ass").write_text("\n".join(ass), encoding="utf-8")
        p = subprocess.run(
            [FFMPEG, "-hide_banner", "-y", "-i", "base.png",
             "-vf", "ass=title.ass:fontsdir=fonts", "-frames:v", "1",
             "-update", "1", "-q:v", "3", str(out_jpg)],
            cwd=str(work), capture_output=True, timeout=60, creationflags=NO_WINDOW_FLAG)
        if p.returncode != 0:
            print("[thumbgen] stamp gagal:", p.stderr.decode("utf-8", "replace")[-400:])
        return p.returncode == 0 and Path(out_jpg).is_file()
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            shutil.rmtree(work, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass


def compose_variant(cand, cand2, title, ratio="916", noface=False):
    """Susun 1 thumbnail dari kandidat frame.
    Return (img BGR, spec_judul) — spec=(lines,size,band_cy,W,H,box) atau None."""
    spec = None
    if noface:
        # tanpa wajah: frame terbaik full-bleed + judul di tengah dengan kotak
        W, H = (1080, 1080) if ratio == "square" else ((1920, 1080) if ratio == "land" else (OUT_W, OUT_H))
        img = _cover(cand["img"], W, H)
        size = int(min(W, H) * 0.075)
        lines = _wrap_title(title.upper(), W * 0.86, size)
        if lines:
            spec = (lines, size, H // 2, W, H, True)
    elif ratio == "916":
        W, H = OUT_W, OUT_H
        top_h = int(H * 0.38)
        mid_h = int(H * 0.24)
        bot_y = top_h + mid_h
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = (11, 15, 23)  # #0B0F17 BGR
        t1 = _cover_crop(cand["img"], cand.get("crop"), W, top_h)
        img[0:top_h, 0:W] = cv2.resize(t1, (W, top_h))
        img[top_h:bot_y, :] = (15, 19, 25)  # #0F1319
        src2 = cand2["img"] if cand2 else cand["img"]
        crop2 = (cand2 or cand).get("crop")
        t2 = _cover_crop(src2, crop2, W, H - bot_y)
        img[bot_y:H, 0:W] = cv2.resize(t2, (W, H - bot_y))
        size = int(mid_h * 0.30)
        lines = _wrap_title(title.upper(), W * 0.9, size)
        if lines:
            spec = (lines, size, top_h + mid_h // 2, W, H, False)
    else:
        if ratio == "square":
            W = H = 1080
        else:
            W, H = 1920, 1080
        img = _cover(cand["img"], W, H)
        strip_h = int(H * (0.24 if ratio != "square" else 0.28))
        y0 = H - strip_h
        overlay = np.zeros((strip_h, W, 3), np.uint8)
        overlay[:] = (11, 15, 23)
        fade = np.linspace(0, 1, 30)[:, None, None]
        img[y0:y0 + 30] = (img[y0:y0 + 30].astype(np.float32) * (1 - fade * 0.55)
                           + overlay[:30].astype(np.float32) * (fade * 0.55)).astype(np.uint8)
        img[y0 + 30:] = overlay[30:]
        size = int(strip_h * 0.40)
        lines = _wrap_title(title.upper(), W * 0.9, size)
        if lines:
            spec = (lines, size, y0 + strip_h // 2, W, H, False)
    return img, spec


def auto_thumbnail(clip: dict, src: Path, out_dir: Path, source_dur=None, job=None):
    """Buat 3 varian thumbnail otomatis untuk klip; simpan ke out_dir.
    Return {"best": Path, "alts": [Path,...]} atau None."""
    if not src or not Path(src).is_file():
        return None
    cands = pick_best_frames(Path(src), clip, source_dur, n_cand=10, n_pick=3)
    if not cands:
        return None
    title = (clip.get("hook_title") or "").strip()
    fmt = clip.get("format") or "face916"
    ratio = "land" if fmt == "landscape" else "916"  # square = kanvas 9:16 + video kotak
    cid = str(clip.get("id") or "clip")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    noface = not any(c.get("face_area", 0) > 0 for c in cands)
    paths = []
    for i, c in enumerate(cands):
        c2 = cands[(i + 1) % len(cands)]
        img, spec = compose_variant(c, c2, title, ratio, noface=noface)
        p = out_dir / f"auto_thumb_{cid}_{i}.jpg"
        if spec:
            lines, size, cy, W, H, box = spec
            if not _stamp_title(img, lines, size, cy, W, H, p, box=box):
                continue
        else:
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
            if not ok:
                continue
            p.write_bytes(buf.tobytes())
        paths.append((c["score"], p))
    if not paths:
        return None
    paths.sort(key=lambda x: -x[0])
    best = paths[0][1]
    alts = [p for _s, p in paths[1:3]]
    # best disalin ke nama tetap supaya mudah dirujuk
    fixed = out_dir / f"auto_best_{cid}.jpg"
    fixed.write_bytes(best.read_bytes())
    return {"best": fixed, "alts": alts, "all": [p for _s, p in paths]}
