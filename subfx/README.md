# SubFX — Subtitle & Title Rendering Engine (clean-room prototype)

Renderer subtitle gaya CapCut: HTML/CSS + animasi per-kata, di-render
frame-per-frame lewat Playwright (Chrome) menjadi PNG transparan (RGBA),
lalu dikomposit ke video via FFmpeg `overlay`. Bukan drawtext/ASS.

Preview dan export memakai **file yang sama** (`renderer/subfx.js` +
`presets/*.json`), jadi hasil preview == hasil video.

## Struktur

```
subfx/
  presets/           # 6 template JSON (font, warna, easing, anim kind)
    pop_bold.json  pill_highlight.json  neon_pulse.json
    gradient_punch.json  minimal_clean.json  comic_bounce.json
  renderer/
    subfx.js         # core: grouping kata->cue, easing bezier, renderAt(t)
    shell.html       # halaman export (window.__seek(t), transparan)
  preview.html       # live CSS preview (buka via http.server)
  fonts/             # TTF custom (Bebas, Anton, Bungee, Black Ops, dll)
  sample/
    clip.mp4         # video uji 1080x1920 4 detik
    words.json       # contoh word timestamps [{w,s,e}]
  render.py          # CLI: frames | compose | all
  out/               # hasil render (gitignored)
```

## Menjalankan

```bash
pip install playwright          # sekali; pakai Chrome channel, tanpa
                                # download browser chromium

# 1) Preview live di browser
cd subfx && python -m http.server 8777
#    buka http://localhost:8777/preview.html

# 2) Export video
python render.py all --preset pop_bold \
    --words sample/words.json --video sample/clip.mp4 \
    --out out/pop_bold --fps 30
# hasil: out/pop_bold/final.mp4
```

## Format words.json

```json
{ "duration": 4.03,
  "words": [ { "w": "kamu", "s": 0.60, "e": 0.85 }, ... ] }
```

`s`/`e` = detik mulai/selesai kata (absolut terhadap video).
Sumber: output transkrip Whisper/Groq yang sudah punya word timestamps.

## Format preset JSON

Lihat `presets/pop_bold.json`. Field utama:

| Field | Arti |
|---|---|
| `font` | nama file di `fonts/` |
| `font_size`, `font_weight`, `letter_spacing` | tipografi |
| `max_words`, `max_chars` | grouping kata per cue |
| `anchor.x/.y` | posisi (0-1 relatif frame) |
| `color` / `active_color` | warna kata biasa / aktif |
| `outline_*`, `shadow`, `background` | stroke, drop shadow, latar pill |
| `anim.kind` | `pop` `pill` `neon` `gradient` `minimal` `comic` |
| `anim.ease` | `spring` `out` `inout` `back` `linear` (cubic-bezier) |
| `anim.enter/exit` | durasi animasi detik |

## Cara kerja render

1. `render.py frames` membuka `renderer/shell.html` di Chrome headless
   (viewport = resolusi video), meng-inject preset+words.
2. Untuk tiap frame `t = i/fps`: `window.__seek(t)` → `renderAt(t)`
   menghitung style tiap kata secara deterministik (easing bezier
   diimplementasi JS), lalu `page.screenshot(omit_background=True)`
   → PNG RGBA transparan.
3. `render.py compose` menjalankan FFmpeg:
   `-framerate 30 -i f%05d.png` + `overlay=0:0:format=auto` di atas video
   asli, audio di-copy.

## Catatan prototype

- Frame dirender sequential via screenshot — ~120 frame/4 detik ≈ puluhan
  detik. Untuk produksi bisa naikkan ke capture via CDP screencast atau
  render segment per cue.
- `Content-Range`/retry screenshot dll sudah dihandle di `render.py`.
- Preset baru = tambah file JSON + (opsional) `anim.kind` baru di
  `subfx.js` → langsung muncul di preview & export.
