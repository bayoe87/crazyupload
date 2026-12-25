"""Caption word-by-word sebagai file ASS (satu sumber untuk render).

Kata dikelompokkan per 1-3 kata. Kata yang sedang diucapkan diberi warna highlight.
"""
import json
import re
import string
import subprocess
from pathlib import Path

import numpy as np

from config import CUSTOM_FONTS, DATA, FFMPEG, FONTS, NO_WINDOW

DEFAULT_STYLE = {
    "font_family": "Arial",
    "font_size": 82,           # pada tinggi 1920; diskalakan ke resolusi output
    "color": "#FFFFFF",
    "highlight_color": "#FFD500",
    "outline_color": "#000000",
    "outline_px": 6,
    "bold": 1,
    "uppercase": 1,
    "words_per_line": 4,
    "position_y": 0.64,
    "template": "",   # '' | 'bounce' | 'box' | 'karaoke' | 'berita' | 'comic' | 'thin' | 'hollow' | 'fade' | 'rise' | 'pop'
    "letter_spacing": 0,      # px spasi huruf (diukur pada tinggi 1920)
    "strip_punct": 0,         # 1 = buang tanda baca dari teks subtitle
    "emphasis_words": "",     # kata yang selalu pakai emphasis_color (pisahkan koma)
    "emphasis_color": "#FFD500",
    "chunk_mode": "auto",     # auto | word (1 kata) | chunk (2-3 kata) | sentence (1 kalimat)
}


def chunk_limits(st, max_chars):
    """(max_words, max_chars) efektif dari chunk_mode.

    auto     = ikut words_per_line preset (3-6 kata, perilaku lama)
    word     = tepat 1 kata per baris
    chunk    = maksimal 3 kata per baris (highlight karaoke tetap per kata)
    sentence = 1 kalimat per baris — panjang, hanya putus di tanda baca/jeda
    """
    mode = str((st or {}).get("chunk_mode") or "auto").lower()
    if mode == "word":
        return 1, max_chars
    if mode == "chunk":
        return 3, max_chars
    if mode == "sentence":
        return 12, min(160, max(64, max_chars * 3))
    return max(3, min(6, int((st or {}).get("words_per_line") or 4))), max_chars


def ass_color(hex_):
    h = hex_.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def ass_time(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{(cs // 6000) % 60:02d}:{(cs // 100) % 60:02d}.{cs % 100:02d}"


def clean(text):
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def group_words(words, max_words, max_chars=64):
    """Kelompokkan kata: maks max_words kata DAN maks ~max_chars karakter
    (≈2 baris × 32 huruf) per grup — subtitle tidak pernah menumpuk panjang."""
    groups, cur = [], []
    cur_len = 0
    for i, w in enumerate(words):
        add = len(w["t"]) + (1 if cur else 0)
        cur.append(w)
        cur_len += add
        nxt = words[i + 1] if i + 1 < len(words) else None
        brk = (
            len(cur) >= max_words
            or cur_len > max_chars
            or re.search(r"[.,?!…;:]$", w["t"])
            or (nxt is not None and nxt["s"] - w["e"] > 0.5)
            or nxt is None
        )
        if brk:
            groups.append(cur)
            cur = []
            cur_len = 0
    return groups



# ---------- Pengukuran lebar glyph asli (untuk pemecahan baris & shrink) ----------
# Lebar font diskalakan linear terhadap fontsize, jadi tiap font cukup diukur
# sekali pada fontsize referensi (100) lalu diskalakan — tidak perlu render ulang.

_REF_SIZE = 100
_CHARSET = string.ascii_letters + string.digits + " .,!?;:'\"-()…°@#$%&*+=/\\|<>[]{}~`^"
_FONT_FILE_CACHE = {}
_FONT_W_CACHE = {}


def _resolve_font_file(family):
    """family -> path file .ttf/.otf (font bawaan atau custom_fonts)."""
    if family in _FONT_FILE_CACHE:
        return _FONT_FILE_CACHE[family]
    want = {family.strip().lower(), family.strip().lower().replace(" ", "-"),
            family.strip().lower().replace("-", " ")}
    found = None
    for d in (FONTS, CUSTOM_FONTS):
        if not d.is_dir():
            continue
        for p in d.rglob("*"):
            if p.suffix.lower() not in (".ttf", ".otf"):
                continue
            stem = p.stem.strip().lower()
            if stem in want or stem.replace("-", " ") in want or stem.replace(" ", "-") in want:
                found = p
                break
        if found:
            break
    _FONT_FILE_CACHE[family] = found
    return found


def _measure_char_widths(font_path):
    """Ukur advance lebar tiap karakter via ffmpeg drawtext -> frame mentah.

    Hasil: dict char -> lebar px pada fontsize _REF_SIZE. Di-cache ke disk
    (font jarang berubah; mtime file jadi cache-key)."""
    try:
        mtime = font_path.stat().st_mtime
    except OSError:
        return None
    cache_dir = DATA / "font_metrics"
    cache_file = cache_dir / f"{font_path.stem}_{int(mtime)}.json"
    if font_path.stem in _FONT_W_CACHE:
        return _FONT_W_CACHE[font_path.stem]
    if cache_file.is_file():
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            _FONT_W_CACHE[font_path.stem] = data
            return data
        except (OSError, ValueError):
            pass
    chars = [c for c in dict.fromkeys(_CHARSET) if c != " "]
    texts = [c * 5 for c in chars] + ["A A", "AA"]
    W, H, N = 1600, 220, len(texts)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        txt_dir = cache_dir / "txt"
        txt_dir.mkdir(exist_ok=True)
        # Tulis tiap varian teks ke file — drawtext textfile= menghindari semua
        # masalah escaping karakter khusus di filtergraph.
        paths = []
        for i, t in enumerate(texts):
            p = txt_dir / f"{font_path.stem}_{i}.txt"
            p.write_text(t, encoding="utf-8")
            paths.append(str(p).replace("\\", "/").replace(":", "\\:"))
        ff = str(font_path).replace("\\", "/").replace(":", "\\:")
        vf = ",".join(
            f"drawtext=fontfile='{ff}':textfile='{paths[i]}':fontsize={_REF_SIZE}:"
            f"fontcolor=white:x=60:y=30:enable='eq(n,{i})'"
            for i in range(N))
        r = subprocess.run(
            [str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"color=black:s={W}x{H}:d={N}",
             "-vf", vf, "-vsync", "0", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, timeout=120,
            creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        buf = r.stdout
        if len(buf) < W * H * N * 0.5:
            return None
        arr = np.frombuffer(buf[: W * H * N], dtype=np.uint8).reshape(N, H, W)
        widths = {}
        for i, c in enumerate(chars):
            m = arr[i] > 100
            cols = np.where(m.any(axis=0))[0]
            if cols.size:
                widths[c] = float(cols[-1] - cols[0] + 1) / 5.0 * 1.06  # koreksi side-bearing
        # spasi: selisih span "A A" vs "AA" ≈ advance spasi
        def _span(idx):
            m = arr[idx] > 100
            cols = np.where(m.any(axis=0))[0]
            return float(cols[-1] - cols[0] + 1) if cols.size else 0.0
        sp = max(1.0, (_span(len(chars)) - _span(len(chars) + 1)) or 0.0)
        widths[" "] = sp if sp > 1 else widths.get("A", _REF_SIZE * 0.3) * 0.33
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(widths), encoding="utf-8")
        except OSError:
            pass
        _FONT_W_CACHE[font_path.stem] = widths
        return widths
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _char_widths(family):
    """Lebar karakter font_family (px @ _REF_SIZE) atau None bila tak terukur."""
    p = _resolve_font_file(family or "")
    if not p:
        return None
    return _measure_char_widths(p)


def _text_px(text, cw, size):
    """Estimasi lebar teks px pada fontsize `size` memakai lebar glyph asli."""
    if cw is None:
        return len(text) * size * 0.55
    scale = size / _REF_SIZE
    total = 0.0
    for ch in text:
        total += cw.get(ch, cw.get(ch.upper(), cw.get("A", _REF_SIZE * 0.55)))
    return total * scale


def _cap_breaks_px(texts, cw, size, limit, max_lines):
    """Pecah kata menjadi baris berdasarkan LEBAR PIXEL asli (bukan tebakan
    jumlah karakter). Baris terakhir boleh meluap — ditangani auto-shrink.
    Return (breaks:set, lebar_maks_px)."""
    space_px = _text_px(" ", cw, size)
    breaks = set()
    widths = []
    cur = 0.0
    lines = 1
    for i, t in enumerate(texts):
        w = _text_px(t, cw, size)
        need = w + (space_px if cur > 0 else 0.0)
        if cur > 0 and cur + need > limit and lines < max_lines:
            breaks.add(i)
            widths.append(cur)
            lines += 1
            cur = w
        else:
            cur += need
    widths.append(cur)
    return breaks, (max(widths) if widths else 0.0)


def build_ass(words, clip_start, clip_end, width, height, style=None, overrides=None, positions=None,
              subtitles=True, title=None, title_y=0.10, watermark_text="", watermark_pos="tr",
              watermark_opacity=0.85, segments=None, brand=None,
              title_font=None, title_size=None, title_color=None, artist_events=None):
    """words: transkrip penuh [{t,s,e}]. Kembalikan teks file ASS untuk satu klip.

    positions: [(s, e, y)] posisi vertikal caption (0..1) per rentang waktu klip.
    y=None berarti posisi bawaan gaya. e=0 di segmen terakhir = sampai akhir.
    title: judul hook yang tampil di 3 detik pertama (None = tidak ada).
    segments: daftar segmen sumber [(src_s, src_e), ...] untuk mode Hook 5 detik di depan.
    """
    st = {**DEFAULT_STYLE, **(style or {})}
    # Kotak latar subtitle nonaktif global — hanya preset dengan allow_box=1
    # (mis. Box Minimal) yang boleh memakai BorderStyle 3.
    if not st.get("allow_box"):
        st["box"] = 0
    overrides = overrides or {}
    scale = height / 1920
    if width > height:  # landscape: caption relatif ke tinggi lebih kecil
        scale = height / 1080 * 0.75
    size = max(18, round(st["font_size"] * scale))
    outline = max(1, round(st["outline_px"] * scale))

    def y_at(t):
        yy = None
        for k, (ps, pe, py) in enumerate(positions or []):
            last = k == len(positions) - 1
            if ps <= t and (t < pe or last or pe <= ps):
                yy = py
                break
        return round(height * (yy if yy is not None else st["position_y"]))
    base, hi = ass_color(st["color"]), ass_color(st["highlight_color"])
    emph_col = ass_color(st.get("emphasis_color") or "#FFD500")
    tpl = st.get("template") or ""
    italic = -1 if tpl == "thin" else 0
    # Hollow Outline: fill transparan (alpha FF) → hanya garis tepi yang tampak
    hollow = tpl == "hollow"
    if hollow:
        base = base.replace("&H00", "&HFF", 1)

    segs = list(segments) if segments else [(clip_start, clip_end)]
    total_dur = sum(max(0.0, e - s) for s, e in segs)

    # Spasi huruf (letter_spacing diukur pada tinggi desain 1920)
    lsp = max(0, min(60, round((st.get("letter_spacing") or 0) * scale)))

    # Glow opsional (preset CapCut-style): BackColour = warna glow alpha 50%
    # + \shad besar dengan offset 0 → halo seragam di sekitar glyph.
    _glow_hex = str(st.get("glow_color") or "").strip().lstrip("#")
    _glow_px = max(0, min(40, int(st.get("glow_px") or 0)))
    _has_glow = len(_glow_hex) == 6 and _glow_px > 0
    _shad_eff = (max(1, round(_glow_px * scale)) if _has_glow
                 else max(1, outline // 2))
    if st.get("box"):
        # BorderStyle 3 = kotak solid; libass memakai OutlineColour sebagai warna kotak.
        # Template 'berita': kotak hitam semi-transparan (alpha CC) khas dokumenter.
        # BorderStyle 3: OutlineColour = warna kotak. Alpha 00 = solid.
        # Template 'berita' (Minimal Pill dkk): hitam pekat solid — alpha
        # CC/40 masih tembus pandang di video.
        box_col = "&H00000000" if tpl == "berita" else ass_color(st["outline_color"])
        cap_style = (f"Style: Cap,{st['font_family']},{size},{base},{base},{box_col},"
                     f"&H00000000,{-1 if st['bold'] else 0},{italic},0,0,100,100,{lsp},0,3,{outline},0,5,40,40,0,1\n")
    else:
        if _has_glow:
            back = f"&H80{_glow_hex[4:6]}{_glow_hex[2:4]}{_glow_hex[0:2]}".upper()
        else:
            back = "&H80000000"
        cap_style = (f"Style: Cap,{st['font_family']},{size},{base},{base},{ass_color(st['outline_color'])},"
                     f"{back},{-1 if st['bold'] else 0},{italic},0,0,100,100,{lsp},0,1,{outline},{_shad_eff},"
                     "5,40,40,0,1\n")
    tsize = max(16, round((title_size or 76) * scale))
    tcol = ass_color(title_color) if title_color else "&H00FFFFFF"
    title_style = (f"Style: Title,{title_font or 'Poppins ExtraBold'},{tsize},{tcol},{tcol},&H00FFFFFF,&H00000000,"
                   f"0,0,0,0,100,100,0,0,3,{max(2, round(16 * scale))},0,5,60,60,0,1\n")

    a = f"{round((1 - max(0.05, min(1.0, watermark_opacity))) * 255):02X}"
    wm_style = (f"Style: WM,Poppins SemiBold,{max(14, round(44 * scale))},&H{a}FFFFFF,&H{a}FFFFFF,&H{a}000000,"
                f"&H{a}000000,0,0,0,0,100,100,0,0,1,{max(1, round(3 * scale))},0,7,0,0,0,1\n")
    # Teks identitas Template Frame: nama channel samar (40%), judul tebal dengan
    # outline gelap tebal + drop shadow agar terbaca di template terang, sumber kecil.
    brand_style = (
        f"Style: BrandGhost,Poppins SemiBold,{max(14, round(42 * scale))},&H99FFFFFF,&H99FFFFFF,"
        f"&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{max(1, round(2 * scale))},0,5,60,60,0,1\n"
        f"Style: BrandTitle,Poppins ExtraBold,{max(20, round(68 * scale))},&H00FFFFFF,&H00FFFFFF,"
        f"&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,{max(3, round(10 * scale))},"
        f"{max(2, round(5 * scale))},5,60,60,0,1\n"
        f"Style: BrandSm,Poppins SemiBold,{max(14, round(36 * scale))},&HCCFFFFFF,&HCCFFFFFF,"
        f"&H00000000,&H96000000,0,0,0,0,100,100,0,0,1,{max(2, round(6 * scale))},"
        f"{max(1, round(3 * scale))},5,60,60,0,1\n"
        f"Style: Artist,Poppins SemiBold,{max(18, round(44 * scale))},&H00FFFFFF,&H00FFFFFF,"
        f"&H00000000,&H96000000,0,0,0,0,100,100,0,0,1,{max(2, round(5 * scale))},"
        f"{max(2, round(4 * scale))},5,60,60,0,1\n")
    # style_def opsional per item brand — diperlukan untuk drawing \p1 karena
    # override warna inline (\1c/\3c) diabaikan libass pada vektor.
    extra_styles = ""
    if brand:
        seen = set()
        for b in brand:
            sd = b.get("style_def")
            if sd and sd not in seen:
                seen.add(sd)
                extra_styles += sd + "\n"

    head = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        + cap_style
        + title_style + wm_style + brand_style + extra_styles + "\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = []
    if title and title.strip():
        dur = min(3.0, total_dur)
        lines.append(f"Dialogue: 1,{ass_time(0)},{ass_time(dur)},Title,,0,0,0,,"
                     f"{{\\pos({width // 2},{round(height * title_y)})\\fad(150,250)\\q0}}{clean(title.strip())}")
    if watermark_text:
        m = round(width * 0.03)
        an = {"tl": 7, "tr": 9, "bl": 1, "br": 3}.get(watermark_pos, 9)
        x = m if an in (7, 1) else width - m
        y = m if an in (7, 9) else height - m
        lines.append(f"Dialogue: 2,{ass_time(0)},{ass_time(total_dur + 1)},WM,,0,0,0,,"
                     f"{{\\an{an}\\pos({x},{y})}}{clean(watermark_text)}")
    if brand:
        # brand = list of {"text","x","y","an","style","tags"} — tags = override inline ASS
        for b in brand:
            txt = (b.get("text") or "").strip()
            if not txt:
                continue
            an = b.get("an", 5)
            tags = b.get("tags") or ""
            lines.append(f"Dialogue: 3,{ass_time(0)},{ass_time(total_dur + 1)},{b.get('style', 'BrandSm')},,0,0,0,,"
                         f"{{\\an{an}\\pos({b['x']},{b['y']}){tags}}}{clean(txt)}")
    for ev in artist_events or []:
        # label nama artis per-shot: {s,e,text,x,y,an} — waktu = timeline output
        txt = clean(str(ev.get("text") or "").strip())
        if not txt:
            continue
        try:
            s, e = max(0.0, float(ev.get("s", 0))), max(0.1, float(ev.get("e", 0)))
        except (TypeError, ValueError):
            continue
        if e <= s:
            continue
        an = int(ev.get("an") or 5)
        x, y = int(ev.get("x") or width // 2), int(ev.get("y") or height)
        lines.append(f"Dialogue: 4,{ass_time(s)},{ass_time(e)},Artist,,0,0,0,,"
                     f"{{\\an{an}\\pos({x},{y})}}{txt}")
    if subtitles:
        offset = 0.0
        # pemecahan layar: default 3-6 kata per grup, maks ~64 karakter (2 baris);
        # chunk_mode 'word'/'chunk'/'sentence' menimpa lewat chunk_limits()
        # Pemecahan baris & shrink diukur dari lebar glyph font ASLI (px), bukan
        # tebakan jumlah karakter — baris terisi maksimal sesuai lebar layar dan
        # shrink hanya bekerja bila suatu baris benar-benar meluap.
        cw = _char_widths(st["font_family"])
        limit = width * 0.84
        max_lines = 3 if size >= 45 else 2
        cpl = min(32, max(10, int(limit / max(1.0, size * 0.55))))
        max_chars = max(16, min(64, cpl * max_lines))
        max_w, max_chars = chunk_limits(st, max_chars)
        big = round(size * 1.30)  # Hormozi Bounce: kata aktif membesar
        prev_cap_end = 0.0  # jaga: tidak ada 2 subtitle tampil bersamaan

        cap_events = []  # (s, e, inner, text) — dikumpulkan dulu agar shrink seragam per klip
        gmin = [100]

        def emit_cap(s, e, inner, text, shrink):
            nonlocal prev_cap_end
            if s < prev_cap_end:
                s = prev_cap_end
            if e <= s:
                return
            prev_cap_end = e
            cap_events.append((s, e, inner, text))
            if shrink < gmin[0]:
                gmin[0] = shrink

        emph_words = {w.strip().lower() for w in (st.get("emphasis_words") or "").split(",") if w.strip()}

        def _is_emph(txt):
            return bool(emph_words) and re.sub(r"^[^\w]+|[^\w]+$", "", txt.lower()) in emph_words

        # Glow kata khusus meniru nama channel sumber: bold + outline sewarna
        # teks (lebih tebal) + shadow — kesan "menyala".
        _ob = ass_color(st["outline_color"])
        _bld = "-1" if st["bold"] else "0"
        _sh = _shad_eff
        _gbord = outline + max(2, round(size * 0.05))
        _gpre = f"\\bord{_gbord}\\3c{emph_col}\\shad{_sh * 2}\\b1"
        _gpost = f"\\bord{outline}\\3c{_ob}\\shad{_sh}\\b{_bld}"

        def _glow(op, cl):
            if not op:
                return op, cl
            return (op[:-1] + _gpre + "}",
                    cl[:-1] + _gpost + "}" if cl else cl)

        def word_fx(active, is_emph=False):
            """Tag override untuk kata aktif sesuai template.
            is_emph: kata ada di emphasis_words -> warna khas walau tidak aktif.
            Tag penutup selalu kembali ke warna dasar — kata berikutnya yang
            emphasis mewarnai dirinya sendiri lewat tag bukaannya."""
            if not active:
                return _glow(f"{{\\c{emph_col}}}", f"{{\\c{base}}}") if is_emph else ("", "")
            # Kata emphasis: warna khusus selalu menang — termasuk saat aktif
            # (tidak tertutup warna highlight/overlay).
            col = emph_col if is_emph else hi
            if tpl == "hollow":
                # kata aktif: outline lebih tebal (fill tetap transparan)
                op, cl = (f"{{\\bord{outline + max(2, outline // 2)}}}",
                          f"{{\\bord{outline}}}")
            elif tpl == "bounce":
                op, cl = (f"{{\\c{col}\\fs{big}\\fscy115}}",
                          f"{{\\c{base}\\fs{size}\\fscy100}}")
            elif tpl == "comic":
                op, cl = (f"{{\\c{col}\\fscx112\\fscy112\\frz-3}}",
                          f"{{\\c{base}\\fscx100\\fscy100\\frz0}}")
            elif tpl == "pop":
                # Pop: kata aktif membesar 100 -> 115 -> 100 selama ~280 ms
                op, cl = (f"{{\\c{col}\\fscx100\\fscy100\\t(0,130,\\fscx115\\fscy115)"
                          f"\\t(130,280,\\fscx100\\fscy100)}}",
                          f"{{\\c{base}\\fscx100\\fscy100}}")
            else:
                op, cl = f"{{\\c{col}}}", f"{{\\c{base}}}"
            return _glow(op, cl) if is_emph else (op, cl)

        for seg_s, seg_e in segs:
            seg_dur = max(0.0, seg_e - seg_s)
            sel = []
            for idx, w in enumerate(words):
                if w["e"] <= seg_s or w["s"] >= seg_e:
                    continue
                t = overrides.get(str(idx), w["t"])
                if not t.strip():
                    continue
                sel.append({
                    "t": t.strip(),
                    "s": offset + (max(w["s"], seg_s) - seg_s),
                    "e": offset + (min(w["e"], seg_e) - seg_s),
                })
            groups = group_words(sel, max_w, max_chars)
            seg_end_out = offset + seg_dur
            for gi, g in enumerate(groups):
                g_end = g[-1]["e"]
                nxt_start = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else seg_end_out
                hold = min(nxt_start, g_end + 0.4, seg_end_out)
                strip_p = bool(st.get("strip_punct"))

                def _wtxt(x):
                    t = x["t"]
                    if strip_p:
                        t = re.sub(r"[^\w\s']", "", t)
                    return clean(t.upper() if st["uppercase"] else t)

                texts = [_wtxt(x) for x in g]
                breaks, max_px = _cap_breaks_px(texts, cw, size, limit, max_lines)
                # Font menyusut otomatis bila baris terpanjang melebihi 84% lebar
                shrink = 100 if max_px <= limit else max(55, int(limit / max_px * 100))
                pos = f"\\pos({width // 2},{y_at(g[0]['s'])})"
                if tpl == "karaoke":
                    # Satu event per grup dengan tag \k per kata: warna sorotan
                    # menyapu dari kiri ke kanan mengikuti ucapan (Primary=aktif).
                    parts = []
                    for wi, w in enumerate(g):
                        nxt_w = g[wi + 1]["s"] if wi + 1 < len(g) else hold
                        dur_cs = max(1, round((nxt_w - w["s"]) * 100))
                        sep = "\\N" if wi in breaks else " "
                        parts.append(f"{{\\k{dur_cs}}}{texts[wi]}" + (sep if wi < len(g) - 1 else ""))
                    text = "".join(parts)
                    emit_cap(g[0]["s"], hold, pos + f"\\1c{hi}\\2c{base}", text, shrink)
                    continue
                for wi, w in enumerate(g):
                    s = w["s"]
                    e = g[wi + 1]["s"] if wi + 1 < len(g) else hold
                    if e <= s:
                        continue
                    parts = []
                    for k, x in enumerate(g):
                        open_tag, close_tag = word_fx(k == wi, _is_emph(texts[k]))
                        parts.append(f"{open_tag}{texts[k]}{close_tag}" if open_tag else texts[k])
                    # sisipkan \N (baris baru) tepat sebelum kata yang memulai baris 2
                    text = parts[0]
                    for k in range(1, len(parts)):
                        text += ("\\N" if k in breaks else " ") + parts[k]
                    cx, yy = width // 2, y_at(s)
                    if tpl == "rise":
                        # Slide up: seluruh baris naik dari bawah saat kata aktif muncul
                        dy = max(8, round(size * 0.35))
                        dur = max(60, min(240, round((e - s) * 1000)))
                        inner = f"\\move({cx},{yy + dy},{cx},{yy},0,{dur})\\fad(0,80)"
                    elif tpl == "slide":
                        # Slide: baris masuk dari kiri
                        dx = max(10, round(size * 0.6))
                        dur = max(60, min(240, round((e - s) * 1000)))
                        inner = f"\\move({cx - dx},{yy},{cx},{yy},0,{dur})\\fad(0,80)"
                    elif tpl == "expand":
                        # Expand: seluruh baris mengembang 94% -> 100%
                        inner = (f"\\pos({cx},{yy})\\fscx94\\fscy94"
                                 f"\\t(0,240,\\fscx100\\fscy100)\\fad(0,80)")
                    elif tpl == "fade":
                        inner = f"\\pos({cx},{yy})\\fad(60,110)"
                    else:
                        inner = f"\\pos({cx},{yy})"
                    emit_cap(s, e, inner, text, shrink)
            offset = seg_end_out
        # Satu nilai shrink untuk seluruh klip: semua grup subtitle tampil dengan
        # ukuran yang sama (diukur dari grup terpanjang), tidak meloncat-loncat.
        gscale = f"\\fscx{gmin[0]}\\fscy{gmin[0]}" if gmin[0] < 100 else ""
        for s, e, inner, text in cap_events:
            lines.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Cap,,0,0,0,,{{{inner}{gscale}}}{text}")
    return head + "\n".join(lines) + "\n"


def caption_font_px(words, segments, width, height, style=None, overrides=None):
    """Ukuran font subtitle efektif (px dalam ruang PlayRes width×height) setelah
    skala resolusi + auto-shrink — dipakai endpoint metrik agar kotak contoh
    subtitle di UI proporsional persis dengan frame output."""
    st = {**DEFAULT_STYLE, **(style or {})}
    overrides = overrides or {}
    scale = height / 1920
    if width > height:  # landscape: caption relatif ke tinggi lebih kecil
        scale = height / 1080 * 0.75
    size = max(18, round(st["font_size"] * scale))
    cw = _char_widths(st["font_family"])
    limit = width * 0.84
    max_lines = 3 if size >= 45 else 2
    cpl = min(32, max(10, int(limit / max(1.0, size * 0.55))))
    max_chars = max(16, min(64, cpl * max_lines))
    max_w, max_chars = chunk_limits(st, max_chars)
    gmin = 100
    for seg_s, seg_e in segments or []:
        sel = []
        for idx, w in enumerate(words):
            if w["e"] <= seg_s or w["s"] >= seg_e:
                continue
            t = overrides.get(str(idx), w["t"])
            if not t.strip():
                continue
            sel.append({"t": t.strip(), "s": w["s"], "e": w["e"]})
        strip_p = bool(st.get("strip_punct"))
        for g in group_words(sel, max_w, max_chars):
            texts = []
            for x in g:
                t = re.sub(r"[^\w\s']", "", x["t"]) if strip_p else x["t"]
                texts.append(clean(t.upper() if st["uppercase"] else t))
            _breaks, max_px = _cap_breaks_px(texts, cw, size, limit, max_lines)
            shrink = 100 if max_px <= limit else max(55, int(limit / max_px * 100))
            if shrink < gmin:
                gmin = shrink
    return size * gmin / 100


def caption_cues(words, segments, width, height, style=None, overrides=None):
    """Cue subtitle terstruktur untuk overlay HTML preview (bukan ASS).

    Menghasilkan grup kata yang SAMA dengan build_ass — timing lokal per kata,
    teks final (uppercase/strip_punct), flag emphasis — sehingga overlay
    browser menampilkan highlight kata aktif yang sinkron dengan hasil render.
    Waktu bersifat lokal terhadap awal klip/preview (detik).
    Return: {"cues": [{"s","e","y","words":[{"t","s","e","emph"}]}]}
    """
    st = {**DEFAULT_STYLE, **(style or {})}
    overrides = overrides or {}
    scale = height / 1920
    if width > height:  # landscape: caption relatif ke tinggi lebih kecil
        scale = height / 1080 * 0.75
    size = max(18, round(st["font_size"] * scale))
    limit = width * 0.84
    max_lines = 3 if size >= 45 else 2
    cpl = min(32, max(10, int(limit / max(1.0, size * 0.55))))
    max_chars = max(16, min(64, cpl * max_lines))
    max_w, max_chars = chunk_limits(st, max_chars)
    strip_p = bool(st.get("strip_punct"))
    up = bool(st.get("uppercase"))
    emph_words = {w.strip().lower() for w in (st.get("emphasis_words") or "").split(",") if w.strip()}
    y = float(st.get("position_y") or 0.7)

    def wtxt(t):
        if strip_p:
            t = re.sub(r"[^\w\s']", "", t)
        return clean(t.upper() if up else t)

    def is_emph(txt):
        return bool(emph_words) and re.sub(r"^[^\w]+|[^\w]+$", "", txt.lower()) in emph_words

    cues = []
    prev_end = 0.0
    offset = 0.0
    for seg_s, seg_e in segments or []:
        seg_dur = max(0.0, seg_e - seg_s)
        sel = []
        for idx, w in enumerate(words):
            if w["e"] <= seg_s or w["s"] >= seg_e:
                continue
            t = overrides.get(str(idx), w["t"])
            if not t.strip():
                continue
            sel.append({"t": t.strip(),
                        "s": offset + (max(w["s"], seg_s) - seg_s),
                        "e": offset + (min(w["e"], seg_e) - seg_s)})
        groups = group_words(sel, max_w, max_chars)
        seg_end_out = offset + seg_dur
        for gi, g in enumerate(groups):
            g_end = g[-1]["e"]
            nxt_start = groups[gi + 1][0]["s"] if gi + 1 < len(groups) else seg_end_out
            hold = min(nxt_start, g_end + 0.4, seg_end_out)
            s0 = max(g[0]["s"], prev_end)
            if hold <= s0:
                continue
            ws = []
            for wi, w in enumerate(g):
                e = g[wi + 1]["s"] if wi + 1 < len(g) else hold
                txt = wtxt(w["t"])
                if not txt:
                    continue
                ws.append({"t": txt, "s": round(w["s"], 3),
                           "e": round(min(e, hold), 3),
                           "emph": 1 if is_emph(txt) else 0})
            if ws:
                cues.append({"s": round(s0, 3), "e": round(hold, 3), "y": round(y, 4), "words": ws})
                prev_end = hold
        offset = seg_end_out
    cues.sort(key=lambda c: c["s"])
    return {"cues": cues}
