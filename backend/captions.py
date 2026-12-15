"""Caption word-by-word sebagai file ASS (satu sumber untuk render).

Kata dikelompokkan per 1-3 kata. Kata yang sedang diucapkan diberi warna highlight.
"""
import re

DEFAULT_STYLE = {
    "font_family": "Arial",
    "font_size": 82,           # pada tinggi 1920; diskalakan ke resolusi output
    "color": "#FFFFFF",
    "highlight_color": "#FFD400",
    "outline_color": "#000000",
    "outline_px": 6,
    "bold": 1,
    "uppercase": 1,
    "words_per_line": 4,
    "position_y": 0.64,
    "template": "",   # '' | 'bounce' | 'box' | 'karaoke' | 'berita' | 'comic' | 'thin'
}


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


def _caption_breaks(texts, cpl=32, max_lines=2):
    """Indeks kata yang memulai baris baru — maks max_lines baris, ±cpl huruf/baris.
    cpl adaptif mengikuti ukuran font (font besar -> baris lebih pendek) agar
    ukuran font benar-benar terlihat tanpa shrink proporsional."""
    breaks = set()
    line_len = 0
    lines = 1
    for i, t in enumerate(texts):
        need = len(t) + (1 if line_len else 0)
        if line_len and line_len + need > cpl and lines < max_lines:
            breaks.add(i)
            lines += 1
            line_len = len(t)
        else:
            line_len += need
    return breaks


def build_ass(words, clip_start, clip_end, width, height, style=None, overrides=None, positions=None,
              subtitles=True, title=None, title_y=0.10, watermark_text="", watermark_pos="tr",
              watermark_opacity=0.85, segments=None, brand=None,
              title_font=None, title_size=None, title_color=None):
    """words: transkrip penuh [{t,s,e}]. Kembalikan teks file ASS untuk satu klip.

    positions: [(s, e, y)] posisi vertikal caption (0..1) per rentang waktu klip.
    y=None berarti posisi bawaan gaya. e=0 di segmen terakhir = sampai akhir.
    title: judul hook yang tampil di 3 detik pertama (None = tidak ada).
    segments: daftar segmen sumber [(src_s, src_e), ...] untuk mode Hook 5 detik di depan.
    """
    st = {**DEFAULT_STYLE, **(style or {})}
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
    tpl = st.get("template") or ""
    italic = -1 if tpl == "thin" else 0
    # Hollow Outline: fill transparan (alpha FF) → hanya garis tepi yang tampak
    hollow = tpl == "hollow"
    if hollow:
        base = base.replace("&H00", "&HFF", 1)

    segs = list(segments) if segments else [(clip_start, clip_end)]
    total_dur = sum(max(0.0, e - s) for s, e in segs)

    if st.get("box"):
        # BorderStyle 3 = kotak solid; libass memakai OutlineColour sebagai warna kotak.
        # Template 'berita': kotak hitam semi-transparan (alpha CC) khas dokumenter.
        box_col = "&HCC000000" if tpl == "berita" else ass_color(st["outline_color"])
        cap_style = (f"Style: Cap,{st['font_family']},{size},{base},{base},{box_col},"
                     f"&H00000000,{-1 if st['bold'] else 0},{italic},0,0,100,100,0,0,3,{outline},0,5,40,40,0,1\n")
    else:
        cap_style = (f"Style: Cap,{st['font_family']},{size},{base},{base},{ass_color(st['outline_color'])},"
                     f"&H80000000,{-1 if st['bold'] else 0},{italic},0,0,100,100,0,0,1,{outline},{max(1, outline // 2)},"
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
        f"{max(1, round(3 * scale))},5,60,60,0,1\n")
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
    if subtitles:
        offset = 0.0
        # pemecahan layar: 3-6 kata per grup, maks ~64 karakter (2 baris)
        max_w = max(3, min(6, int(st["words_per_line"] or 4)))
        # Karakter per baris adaptif mengikuti ukuran font: font besar -> baris
        # lebih pendek. Tanpa ini, auto-shrink di bawah menetralkan selisih ukuran
        # (font 100 vs 200 menghasilkan tinggi yang sama karena shrink ∝ 1/size).
        cpl = min(32, max(10, int(width * 0.84 / max(1.0, size * 0.55))))
        max_lines = 4 if cpl < 14 else (3 if cpl < 20 else 2)
        max_chars = max(16, min(64, cpl * max_lines))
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

        def word_fx(active):
            """Tag override untuk kata aktif sesuai template."""
            if not active:
                return "", ""
            if tpl == "hollow":
                # kata aktif: outline lebih tebal (fill tetap transparan)
                return (f"{{\\bord{outline + max(2, outline // 2)}}}",
                        f"{{\\bord{outline}}}")
            if tpl == "bounce":
                return f"{{\\c{hi}\\fs{big}\\fscy115}}", f"{{\\c{base}\\fs{size}\\fscy100}}"
            if tpl == "comic":
                return f"{{\\c{hi}\\fscx112\\fscy112\\frz-3}}", f"{{\\c{base}\\fscx100\\fscy100\\frz0}}"
            return f"{{\\c{hi}}}", f"{{\\c{base}}}"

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
                texts = [clean(x["t"].upper() if st["uppercase"] else x["t"]) for x in g]
                breaks = _caption_breaks(texts, cpl, max_lines)
                # Font menyusut otomatis bila baris terpanjang melebihi 84% lebar
                lens, cur_len = [], 0
                for i, t in enumerate(texts):
                    if i in breaks:
                        lens.append(cur_len)
                        cur_len = 0
                    cur_len += len(t) + (1 if cur_len else 0)
                lens.append(cur_len)
                maxlen = max(lens) if lens else 1
                est_w = maxlen * size * 0.55
                shrink = 100 if est_w <= width * 0.84 else max(55, int(width * 0.84 / est_w * 100))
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
                        open_tag, close_tag = word_fx(k == wi)
                        parts.append(f"{open_tag}{texts[k]}{close_tag}" if open_tag else texts[k])
                    # sisipkan \N (baris baru) tepat sebelum kata yang memulai baris 2
                    text = parts[0]
                    for k in range(1, len(parts)):
                        text += ("\\N" if k in breaks else " ") + parts[k]
                    emit_cap(s, e, f"\\pos({width // 2},{y_at(s)})", text, shrink)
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
    cpl = min(32, max(10, int(width * 0.84 / max(1.0, size * 0.55))))
    max_lines = 4 if cpl < 14 else (3 if cpl < 20 else 2)
    max_chars = max(16, min(64, cpl * max_lines))
    max_w = max(3, min(6, int(st["words_per_line"] or 4)))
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
        for g in group_words(sel, max_w, max_chars):
            texts = [clean(x["t"].upper() if st["uppercase"] else x["t"]) for x in g]
            breaks = _caption_breaks(texts, cpl, max_lines)
            lens, cur_len = [], 0
            for i, t in enumerate(texts):
                if i in breaks:
                    lens.append(cur_len)
                    cur_len = 0
                cur_len += len(t) + (1 if cur_len else 0)
            lens.append(cur_len)
            maxlen = max(lens) if lens else 1
            est_w = maxlen * size * 0.55
            shrink = 100 if est_w <= width * 0.84 else max(55, int(width * 0.84 / est_w * 100))
            if shrink < gmin:
                gmin = shrink
    return size * gmin / 100
