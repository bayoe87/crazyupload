#!/usr/bin/env python3
"""SubFX frame renderer — HTML/CSS overlay -> PNG sequence (alpha) -> FFmpeg.

Pemakaian:
  python render.py frames --preset pop_bold --words sample/words.json \
      --video sample/clip.mp4 --out out/pop_bold --fps 30
  python render.py compose --frames out/pop_bold/frames --video sample/clip.mp4 \
      --out out/pop_bold/final.mp4
  python render.py all    --preset pop_bold --words sample/words.json \
      --video sample/clip.mp4 --out out/pop_bold --fps 30

Prasyarat: `pip install playwright` (pakai Chrome channel, tanpa download
browser) dan ffmpeg/ffprobe di engine/bin atau PATH.
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RENDERER = ROOT / "renderer"
FFMPEG_CANDIDATES = [
    ROOT.parent / "engine" / "bin" / "ffmpeg.exe",
    ROOT.parent / "engine" / "bin" / "ffmpeg",
    shutil.which("ffmpeg"),
]
FFPROBE_CANDIDATES = [
    ROOT.parent / "engine" / "bin" / "ffprobe.exe",
    ROOT.parent / "engine" / "bin" / "ffprobe",
    shutil.which("ffprobe"),
]


def _first(cands):
    for c in cands:
        if c and Path(c).exists():
            return str(c)
    return None


def probe(video: Path):
    ffprobe = _first(FFPROBE_CANDIDATES)
    out = subprocess.check_output([
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json", str(video)], text=True)
    j = json.loads(out)
    st = j["streams"][0]
    return int(st["width"]), int(st["height"]), float(j["format"]["duration"])


def load_preset(preset_id: str) -> dict:
    p = ROOT / "presets" / f"{preset_id}.json"
    if not p.exists():
        ids = [x.stem for x in (ROOT / "presets").glob("*.json")]
        raise SystemExit(f"Preset '{preset_id}' tidak ada. Pilihan: {', '.join(ids)}")
    return json.loads(p.read_text(encoding="utf-8"))


def load_words(path: Path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    words = doc.get("words", doc if isinstance(doc, list) else [])
    return words, float(doc.get("duration") or 0)


def render_frames(args):
    from playwright.sync_api import sync_playwright

    preset = load_preset(args.preset)
    words, wdur = load_words(Path(args.words))
    w, h, vdur = probe(Path(args.video))
    dur = vdur or wdur or max((x["e"] for x in words), default=0)
    fps = args.fps
    n_frames = max(1, int(round(dur * fps)))

    out = Path(args.out)
    frames = out / "frames"
    frames.mkdir(parents=True, exist_ok=True)

    init = {
        "preset": preset, "words": words,
        "width": w, "height": h, "fps": fps,
    }
    print(f"[subfx] {w}x{h} @ {fps}fps, {n_frames} frame, dur={dur:.2f}s")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
        page.add_init_script(f"window.__SUBFX_INIT = {json.dumps(init)};")
        page.goto((RENDERER / "shell.html").as_uri())
        page.wait_for_function("window.__ready === true", timeout=15000)
        # pastikan font termuat
        page.evaluate("document.fonts.ready.then(() => true)")
        for i in range(n_frames):
            t = i / fps
            page.evaluate(f"window.__seek({t:.4f})")
            # captureScreenshot kadang gagal bila dipanggil terlalu cepat
            # setelah evaluate — retry dengan jeda kecil.
            shot = frames / f"f{i:05d}.png"
            for attempt in range(4):
                try:
                    page.screenshot(path=str(shot), omit_background=True, timeout=10000)
                    break
                except Exception:
                    if attempt == 3:
                        raise
                    page.wait_for_timeout(120)
            if i % 30 == 0:
                print(f"  frame {i}/{n_frames}")
        browser.close()
    print(f"[subfx] {n_frames} frame -> {frames}")
    return out, w, h, dur


def compose(args):
    ffmpeg = _first(FFMPEG_CANDIDATES)
    if not ffmpeg:
        raise SystemExit("ffmpeg tidak ditemukan (engine/bin atau PATH).")
    video = Path(args.video)
    frames = Path(args.frames)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    w, h, dur = probe(video)
    fps = args.fps
    fc = (f"[1:v]format=rgba,fps={fps},scale={w}:{h}[ov];"
          f"[0:v][ov]overlay=0:0:format=auto[v]")
    cmd = [
        ffmpeg, "-y", "-i", str(video),
        "-framerate", str(fps), "-start_number", "0",
        "-i", str(frames / "f%05d.png"),
        "-filter_complex", fc, "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-c:a", "copy", "-shortest",
        str(out),
    ]
    print("[subfx] ffmpeg:", " ".join(cmd[:8]), "...")
    subprocess.run(cmd, check=True)
    print(f"[subfx] output -> {out}")


def main():
    ap = argparse.ArgumentParser(description="SubFX subtitle renderer")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--preset", required=True)
        p.add_argument("--words", required=True)
        p.add_argument("--video", required=True)
        p.add_argument("--out", required=True)
        p.add_argument("--fps", type=int, default=30)

    p1 = sub.add_parser("frames"); common(p1)
    p2 = sub.add_parser("compose")
    p2.add_argument("--frames", required=True)
    p2.add_argument("--video", required=True)
    p2.add_argument("--out", required=True)
    p2.add_argument("--fps", type=int, default=30)
    p3 = sub.add_parser("all"); common(p3)
    args = ap.parse_args()

    if args.cmd == "frames":
        render_frames(args)
    elif args.cmd == "compose":
        compose(args)
    else:
        out, w, h, dur = render_frames(args)
        class A: pass
        a = A(); a.frames = str(out / "frames"); a.video = args.video
        a.out = str(out / "final.mp4"); a.fps = args.fps
        compose(a)


if __name__ == "__main__":
    main()
