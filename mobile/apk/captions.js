// Port backend/captions.py → JS untuk APK.
// Perbedaan: lebar glyph diukur via canvas measureText (font sudah dimuat
// lewat document.fonts), bukan render ffmpeg drawtext.
(function () {
  'use strict';

  const DEFAULT_STYLE = {
    font_family: 'Arial',
    font_size: 82,
    color: '#FFFFFF',
    highlight_color: '#FFD500',
    outline_color: '#000000',
    outline_px: 6,
    bold: 1,
    uppercase: 1,
    words_per_line: 4,
    position_y: 0.64,
    template: '',
    letter_spacing: 0,
    strip_punct: 0,
    emphasis_words: '',
    emphasis_color: '#FFD500',
    chunk_mode: 'auto',
    glow_color: '',
    glow_px: 0,
    allow_box: 0,
    box: 0,
  };

  const REF_SIZE = 100;
  const CHARSET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,!?;:'\"-()…°@#$%&*+=/\\|<>[]{}~`^";

  function chunkLimits(st, maxChars) {
    const mode = String((st && st.chunk_mode) || 'auto').toLowerCase();
    if (mode === 'word') return [1, maxChars];
    if (mode === 'chunk') return [3, maxChars];
    if (mode === 'sentence') return [12, Math.min(160, Math.max(64, maxChars * 3))];
    const wpl = parseInt((st && st.words_per_line) || 4, 10) || 4;
    return [Math.max(3, Math.min(6, wpl)), maxChars];
  }

  function assColor(hex) {
    const h = String(hex || '#FFFFFF').replace('#', '');
    const r = h.slice(0, 2), g = h.slice(2, 4), b = h.slice(4, 6);
    return ('&H00' + b + g + r).toUpperCase();
  }

  function assTime(t) {
    t = Math.max(0, t);
    const cs = Math.round(t * 100);
    const p = (n, w) => String(n).padStart(w, '0');
    return `${Math.floor(cs / 360000)}:${p(Math.floor(cs / 6000) % 60, 2)}:${p(Math.floor(cs / 100) % 60, 2)}.${p(cs % 100, 2)}`;
  }

  function clean(text) {
    return String(text == null ? '' : text)
      .replace(/\\/g, '')
      .replace(/\{/g, '(').replace(/\}/g, ')')
      .replace(/\n/g, ' ');
  }

  function groupWords(words, maxWords, maxChars = 64) {
    const groups = [], cur = [];
    let curLen = 0;
    words.forEach((w, i) => {
      const add = w.t.length + (cur.length ? 1 : 0);
      cur.push(w); curLen += add;
      const nxt = i + 1 < words.length ? words[i + 1] : null;
      const brk = cur.length >= maxWords
        || curLen > maxChars
        || /[.,?!…;:]$/.test(w.t)
        || (nxt != null && nxt.s - w.e > 0.5)
        || nxt == null;
      if (brk) { groups.push(cur.slice()); cur.length = 0; curLen = 0; }
    });
    return groups;
  }

  // ---------- metrik glyph via canvas ----------

  const _charWCache = {};
  let _mc = null;
  function _canvas() {
    if (!_mc) {
      _mc = document.createElement('canvas');
      _mc.width = 8; _mc.height = 8;
    }
    return _mc.getContext('2d');
  }

  async function ensureFamilyFont(family) {
    if (!family || family === 'Arial') return;
    const fam = String(family).replace(/"/g, '');
    try {
      await Promise.race([
        document.fonts.load(`${REF_SIZE}px "${fam}"`),
        new Promise((r) => setTimeout(r, 1500)),
      ]);
    } catch { /* fallback estimasi */ }
  }

  // lebar tiap karakter @REF_SIZE px — diukur dengan font yang benar-benar termuat
  async function charWidths(family) {
    const key = String(family || '');
    if (_charWCache[key]) return _charWCache[key];
    await ensureFamilyFont(key);
    const ctx = _canvas();
    ctx.font = `${REF_SIZE}px "${key.replace(/"/g, '')}", sans-serif`;
    const widths = {};
    for (const ch of new Set(CHARSET)) {
      if (ch === ' ') continue;
      widths[ch] = ctx.measureText(ch).width;
    }
    widths[' '] = ctx.measureText('A A').width - ctx.measureText('AA').width;
    if (!(widths[' '] > 0)) widths[' '] = (widths['A'] || REF_SIZE * 0.3) * 0.33;
    _charWCache[key] = widths;
    return widths;
  }

  function textPx(text, cw, size) {
    if (cw == null) return text.length * size * 0.55;
    const scale = size / REF_SIZE;
    let total = 0;
    for (const ch of text) {
      total += cw[ch] != null ? cw[ch]
        : cw[ch.toUpperCase()] != null ? cw[ch.toUpperCase()]
        : cw['A'] != null ? cw['A'] : REF_SIZE * 0.55;
    }
    return total * scale;
  }

  function capBreaksPx(texts, cw, size, limit, maxLines) {
    const spacePx = textPx(' ', cw, size);
    const breaks = new Set();
    const widths = [];
    let cur = 0, lines = 1;
    texts.forEach((t, i) => {
      const w = textPx(t, cw, size);
      const need = w + (cur > 0 ? spacePx : 0);
      if (cur > 0 && cur + need > limit && lines < maxLines) {
        breaks.add(i); widths.push(cur); lines++; cur = w;
      } else {
        cur += need;
      }
    });
    widths.push(cur);
    return [breaks, widths.length ? Math.max(...widths) : 0];
  }

  // ---------- builder utama ----------

  async function buildAss(words, clipStart, clipEnd, width, height, opts = {}) {
    const {
      style = null, overrides = {}, positions = null, subtitles = true,
      title = null, titleY = 0.10, watermarkText = '', watermarkPos = 'tr',
      watermarkOpacity = 0.85, segments = null, brand = null,
      titleFont = null, titleSize = null, titleColor = null,
      artistEvents = null,
    } = opts;

    const st = Object.assign({}, DEFAULT_STYLE, style || {});
    if (!st.allow_box) st.box = 0;
    const scale = width > height ? (height / 1080) * 0.75 : height / 1920;
    const size = Math.max(18, Math.round(st.font_size * scale));
    const outline = Math.max(1, Math.round(st.outline_px * scale));

    function yAt(t) {
      let yy = null;
      const ps = positions || [];
      for (let k = 0; k < ps.length; k++) {
        const [ps0, pe, py] = ps[k];
        const last = k === ps.length - 1;
        if (ps0 <= t && (t < pe || last || pe <= ps0)) { yy = py; break; }
      }
      return Math.round(height * (yy != null ? yy : st.position_y));
    }

    const base = assColor(st.color), hi = assColor(st.highlight_color);
    const emphCol = assColor(st.emphasis_color || '#FFD500');
    const tpl = st.template || '';
    const italic = tpl === 'thin' ? -1 : 0;
    const hollow = tpl === 'hollow';
    const baseCol = hollow ? base.replace('&H00', '&HFF') : base;

    const segs = (segments && segments.length ? segments : [[clipStart, clipEnd]])
      .map((s) => Array.isArray(s) ? s : [s.s, s.e]);
    const totalDur = segs.reduce((a, [s, e]) => a + Math.max(0, e - s), 0);

    const lsp = Math.max(0, Math.min(60, Math.round((st.letter_spacing || 0) * scale)));
    const glowHex = String(st.glow_color || '').trim().replace('#', '');
    const glowPx = Math.max(0, Math.min(40, parseInt(st.glow_px || 0, 10) || 0));
    const hasGlow = glowHex.length === 6 && glowPx > 0;
    const shadEff = hasGlow ? Math.max(1, Math.round(glowPx * scale)) : Math.max(1, Math.floor(outline / 2));

    let capStyle;
    if (st.box) {
      const boxCol = tpl === 'berita' ? '&H00000000' : assColor(st.outline_color);
      capStyle = `Style: Cap,${st.font_family},${size},${baseCol},${baseCol},${boxCol},&H00000000,${st.bold ? -1 : 0},${italic},0,0,100,100,${lsp},0,3,${outline},0,5,40,40,0,1\n`;
    } else {
      const back = hasGlow
        ? ('&H80' + glowHex.slice(4, 6) + glowHex.slice(2, 4) + glowHex.slice(0, 2)).toUpperCase()
        : '&H80000000';
      capStyle = `Style: Cap,${st.font_family},${size},${baseCol},${baseCol},${assColor(st.outline_color)},${back},${st.bold ? -1 : 0},${italic},0,0,100,100,${lsp},0,1,${outline},${shadEff},5,40,40,0,1\n`;
    }
    const tsize = Math.max(16, Math.round((titleSize || 76) * scale));
    const tcol = titleColor ? assColor(titleColor) : '&H00FFFFFF';
    const titleStyle = `Style: Title,${titleFont || 'Poppins ExtraBold'},${tsize},${tcol},${tcol},&H00FFFFFF,&H00000000,0,0,0,0,100,100,0,0,3,${Math.max(2, Math.round(16 * scale))},0,5,60,60,0,1\n`;
    const a = (v) => Math.round((1 - Math.max(0.05, Math.min(1, v))) * 255).toString(16).padStart(2, '0').toUpperCase();
    const wmStyle = `Style: WM,Poppins SemiBold,${Math.max(14, Math.round(44 * scale))},&H${a(watermarkOpacity)}FFFFFF,&H${a(watermarkOpacity)}FFFFFF,&H${a(watermarkOpacity)}000000,&H${a(watermarkOpacity)}000000,0,0,0,0,100,100,0,0,1,${Math.max(1, Math.round(3 * scale))},0,7,0,0,0,1\n`;
    const brandStyle =
      `Style: BrandGhost,Poppins SemiBold,${Math.max(14, Math.round(42 * scale))},&H99FFFFFF,&H99FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,${Math.max(1, Math.round(2 * scale))},0,5,60,60,0,1\n` +
      `Style: BrandTitle,Poppins ExtraBold,${Math.max(20, Math.round(68 * scale))},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,${Math.max(3, Math.round(10 * scale))},${Math.max(2, Math.round(5 * scale))},5,60,60,0,1\n` +
      `Style: BrandSm,Poppins SemiBold,${Math.max(14, Math.round(36 * scale))},&HCCFFFFFF,&HCCFFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,0,0,1,${Math.max(2, Math.round(6 * scale))},${Math.max(1, Math.round(3 * scale))},5,60,60,0,1\n` +
      `Style: Artist,Poppins SemiBold,${Math.max(18, Math.round(44 * scale))},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,0,0,1,${Math.max(2, Math.round(5 * scale))},${Math.max(2, Math.round(4 * scale))},5,60,60,0,1\n`;

    let extraStyles = '';
    if (brand) {
      const seen = new Set();
      for (const b of brand) {
        const sd = b.style_def;
        if (sd && !seen.has(sd)) { seen.add(sd); extraStyles += sd + '\n'; }
      }
    }

    const head =
      '[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n' +
      `PlayResX: ${width}\nPlayResY: ${height}\n\n` +
      '[V4+ Styles]\n' +
      'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, ' +
      'Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, ' +
      'MarginR, MarginV, Encoding\n' +
      capStyle + titleStyle + wmStyle + brandStyle + extraStyles + '\n' +
      '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n';

    const lines = [];
    if (title && String(title).trim()) {
      const dur = Math.min(3.0, totalDur);
      lines.push(`Dialogue: 1,${assTime(0)},${assTime(dur)},Title,,0,0,0,,{\\pos(${Math.floor(width / 2)},${Math.round(height * titleY)})\\fad(150,250)\\q0}}${clean(String(title).trim())}`);
    }
    if (watermarkText) {
      const m = Math.round(width * 0.03);
      const an = { tl: 7, tr: 9, bl: 1, br: 3 }[watermarkPos] || 9;
      const x = an === 7 || an === 1 ? m : width - m;
      const y = an === 7 || an === 9 ? m : height - m;
      lines.push(`Dialogue: 2,${assTime(0)},${assTime(totalDur + 1)},WM,,0,0,0,,{\\an${an}\\pos(${x},${y})}}${clean(watermarkText)}`);
    }
    if (brand) {
      for (const b of brand) {
        const txt = String(b.text || '').trim();
        if (!txt) continue;
        const an = b.an || 5;
        const tags = b.tags || '';
        lines.push(`Dialogue: 3,${assTime(0)},${assTime(totalDur + 1)},${b.style || 'BrandSm'},,0,0,0,,{\\an${an}\\pos(${b.x},${b.y})${tags}}}${clean(txt)}`);
      }
    }
    for (const ev of artistEvents || []) {
      const txt = clean(String(ev.text || '').trim());
      if (!txt) continue;
      const s = Math.max(0, parseFloat(ev.s) || 0);
      const e = Math.max(0.1, parseFloat(ev.e) || 0);
      if (e <= s) continue;
      const an = parseInt(ev.an, 10) || 5;
      const x = parseInt(ev.x, 10) || Math.floor(width / 2);
      const y = parseInt(ev.y, 10) || height;
      lines.push(`Dialogue: 4,${assTime(s)},${assTime(e)},Artist,,0,0,0,,{\\an${an}\\pos(${x},${y})}}${txt}`);
    }

    if (subtitles) {
      let offset = 0;
      const cw = await charWidths(st.font_family);
      const limit = width * 0.84;
      const maxLines = size >= 45 ? 3 : 2;
      const cpl = Math.min(32, Math.max(10, Math.floor(limit / Math.max(1, size * 0.55))));
      let maxChars = Math.max(16, Math.min(64, cpl * maxLines));
      const [maxW, mc2] = chunkLimits(st, maxChars);
      maxChars = mc2;
      const big = Math.round(size * 1.30);
      let prevCapEnd = 0;

      const capEvents = [];
      const gmin = [100];
      const emitCap = (s, e, inner, text, shrink) => {
        let ss = s;
        if (ss < prevCapEnd) ss = prevCapEnd;
        if (e <= ss) return;
        prevCapEnd = e;
        capEvents.push([ss, e, inner, text]);
        if (shrink < gmin[0]) gmin[0] = shrink;
      };

      const emphWords = new Set(String(st.emphasis_words || '').split(',')
        .map((w) => w.trim().toLowerCase()).filter(Boolean));
      const isEmph = (txt) => emphWords.size > 0
        && txt.toLowerCase().replace(/^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu, '') !== ''
        && emphWords.has(txt.toLowerCase().replace(/^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu, ''));

      const ob = assColor(st.outline_color);
      const bld = st.bold ? '-1' : '0';
      const gbord = outline + Math.max(2, Math.round(size * 0.05));
      const gpre = `\\bord${gbord}\\3c${emphCol}\\shad${shadEff * 2}\\b1`;
      const gpost = `\\bord${outline}\\3c${ob}\\shad${shadEff}\\b${bld}`;
      const glow = (op, cl) => {
        if (!op) return [op, cl];
        return [op.slice(0, -1) + gpre + '}', cl ? cl.slice(0, -1) + gpost + '}' : cl];
      };

      const wordFx = (active, emph = false) => {
        if (!active) {
          return emph ? glow(`{\\c${emphCol}}`, `{\\c${baseCol}}`) : ['', ''];
        }
        const col = emph ? emphCol : hi;
        let op, cl;
        if (tpl === 'hollow') {
          op = `{\\bord${outline + Math.max(2, Math.floor(outline / 2))}}`; cl = `{\\bord${outline}}`;
        } else if (tpl === 'bounce') {
          op = `{\\c${col}\\fs${big}\\fscy115}`; cl = `{\\c${baseCol}\\fs${size}\\fscy100}`;
        } else if (tpl === 'comic') {
          op = `{\\c${col}\\fscx112\\fscy112\\frz-3}`; cl = `{\\c${baseCol}\\fscx100\\fscy100\\frz0}`;
        } else if (tpl === 'pop') {
          op = `{\\c${col}\\fscx100\\fscy100\\t(0,130,\\fscx115\\fscy115)\\t(130,280,\\fscx100\\fscy100)}`;
          cl = `{\\c${baseCol}\\fscx100\\fscy100}`;
        } else {
          op = `{\\c${col}}`; cl = `{\\c${baseCol}}`;
        }
        return emph ? glow(op, cl) : [op, cl];
      };

      const stripP = !!st.strip_punct;
      const up = !!st.uppercase;
      const wtxt = (t) => {
        let x = t;
        if (stripP) x = x.replace(/[^\p{L}\p{N}\s']/gu, '');
        return clean(up ? x.toUpperCase() : x);
      };

      for (const [segS, segE] of segs) {
        const segDur = Math.max(0, segE - segS);
        const sel = [];
        words.forEach((w, idx) => {
          if (w.e <= segS || w.s >= segE) return;
          const t = (overrides && overrides[String(idx)] != null) ? overrides[String(idx)] : w.t;
          if (!String(t).trim()) return;
          sel.push({ t: String(t).trim(), s: offset + (Math.max(w.s, segS) - segS), e: offset + (Math.min(w.e, segE) - segS) });
        });
        const groups = groupWords(sel, maxW, maxChars);
        const segEndOut = offset + segDur;
        groups.forEach((g, gi) => {
          const gEnd = g[g.length - 1].e;
          const nxtStart = gi + 1 < groups.length ? groups[gi + 1][0].s : segEndOut;
          const hold = Math.min(nxtStart, gEnd + 0.4, segEndOut);
          const texts = g.map((x) => wtxt(x.t));
          const [breaks, maxPx] = capBreaksPx(texts, cw, size, limit, maxLines);
          const shrink = maxPx <= limit ? 100 : Math.max(55, Math.floor(limit / maxPx * 100));
          const pos = `\\pos(${Math.floor(width / 2)},${yAt(g[0].s)})`;
          if (tpl === 'karaoke') {
            const parts = [];
            g.forEach((w, wi) => {
              const nxtW = wi + 1 < g.length ? g[wi + 1].s : hold;
              const durCs = Math.max(1, Math.round((nxtW - w.s) * 100));
              const sep = breaks.has(wi) ? '\\N' : ' ';
              parts.push(`{\\k${durCs}}${texts[wi]}` + (wi < g.length - 1 ? sep : ''));
            });
            emitCap(g[0].s, hold, pos + `\\1c${hi}\\2c${baseCol}`, parts.join(''), shrink);
            return;
          }
          g.forEach((w, wi) => {
            const s = w.s;
            const e = wi + 1 < g.length ? g[wi + 1].s : hold;
            if (e <= s) return;
            const parts = g.map((x, k) => {
              const [ot, ct] = wordFx(k === wi, isEmph(texts[k]));
              return ot ? ot + texts[k] + ct : texts[k];
            });
            let text = parts[0];
            for (let k = 1; k < parts.length; k++) text += (breaks.has(k) ? '\\N' : ' ') + parts[k];
            const cx = Math.floor(width / 2), yy = yAt(s);
            let inner;
            if (tpl === 'rise') {
              const dy = Math.max(8, Math.round(size * 0.35));
              const dur = Math.max(60, Math.min(240, Math.round((e - s) * 1000)));
              inner = `\\move(${cx},${yy + dy},${cx},${yy},0,${dur})\\fad(0,80)`;
            } else if (tpl === 'slide') {
              const dx = Math.max(10, Math.round(size * 0.6));
              const dur = Math.max(60, Math.min(240, Math.round((e - s) * 1000)));
              inner = `\\move(${cx - dx},${yy},${cx},${yy},0,${dur})\\fad(0,80)`;
            } else if (tpl === 'expand') {
              inner = `\\pos(${cx},${yy})\\fscx94\\fscy94\\t(0,240,\\fscx100\\fscy100)\\fad(0,80)`;
            } else if (tpl === 'fade') {
              inner = `\\pos(${cx},${yy})\\fad(60,110)`;
            } else {
              inner = `\\pos(${cx},${yy})`;
            }
            emitCap(s, e, inner, text, shrink);
          });
        });
        offset = segEndOut;
      }
      const gscale = gmin[0] < 100 ? `\\fscx${gmin[0]}\\fscy${gmin[0]}` : '';
      for (const [s, e, inner, text] of capEvents) {
        lines.push(`Dialogue: 0,${assTime(s)},${assTime(e)},Cap,,0,0,0,,{${inner}${gscale}}}${text}`);
      }
    }
    return head + lines.join('\n') + '\n';
  }

  async function captionFontPx(words, segments, width, height, style = null, overrides = {}) {
    const st = Object.assign({}, DEFAULT_STYLE, style || {});
    const scale = width > height ? (height / 1080) * 0.75 : height / 1920;
    const size = Math.max(18, Math.round(st.font_size * scale));
    const cw = await charWidths(st.font_family);
    const limit = width * 0.84;
    const maxLines = size >= 45 ? 3 : 2;
    const cpl = Math.min(32, Math.max(10, Math.floor(limit / Math.max(1, size * 0.55))));
    let maxChars = Math.max(16, Math.min(64, cpl * maxLines));
    const [maxW, mc2] = chunkLimits(st, maxChars);
    maxChars = mc2;
    let gmin = 100;
    const stripP = !!st.strip_punct, up = !!st.uppercase;
    for (const [segS, segE] of segments || []) {
      const sel = [];
      words.forEach((w, idx) => {
        if (w.e <= segS || w.s >= segE) return;
        const t = overrides[String(idx)] != null ? overrides[String(idx)] : w.t;
        if (!String(t).trim()) return;
        sel.push({ t: String(t).trim(), s: w.s, e: w.e });
      });
      for (const g of groupWords(sel, maxW, maxChars)) {
        const texts = g.map((x) => {
          let t = x.t;
          if (stripP) t = t.replace(/[^\p{L}\p{N}\s']/gu, '');
          return clean(up ? t.toUpperCase() : t);
        });
        const [, maxPx] = capBreaksPx(texts, cw, size, limit, maxLines);
        const shrink = maxPx <= limit ? 100 : Math.max(55, Math.floor(limit / maxPx * 100));
        if (shrink < gmin) gmin = shrink;
      }
    }
    return size * gmin / 100;
  }

  function captionCues(words, segments, width, height, style = null, overrides = {}) {
    const st = Object.assign({}, DEFAULT_STYLE, style || {});
    const scale = width > height ? (height / 1080) * 0.75 : height / 1920;
    const size = Math.max(18, Math.round(st.font_size * scale));
    const limit = width * 0.84;
    const maxLines = size >= 45 ? 3 : 2;
    const cpl = Math.min(32, Math.max(10, Math.floor(limit / Math.max(1, size * 0.55))));
    let maxChars = Math.max(16, Math.min(64, cpl * maxLines));
    const [maxW, mc2] = chunkLimits(st, maxChars);
    maxChars = mc2;
    const stripP = !!st.strip_punct, up = !!st.uppercase;
    const emphWords = new Set(String(st.emphasis_words || '').split(',').map((w) => w.trim().toLowerCase()).filter(Boolean));
    const y = parseFloat(st.position_y != null ? st.position_y : 0.7);
    const wtxt = (t) => {
      let x = t;
      if (stripP) x = x.replace(/[^\p{L}\p{N}\s']/gu, '');
      return clean(up ? x.toUpperCase() : x);
    };
    const isEmph = (txt) => emphWords.size > 0
      && emphWords.has(txt.toLowerCase().replace(/^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu, ''));

    const cues = [];
    let prevEnd = 0, offset = 0;
    for (const seg of segments || []) {
      const [segS, segE] = Array.isArray(seg) ? seg : [seg.s, seg.e];
      const segDur = Math.max(0, segE - segS);
      const sel = [];
      words.forEach((w, idx) => {
        if (w.e <= segS || w.s >= segE) return;
        const t = overrides[String(idx)] != null ? overrides[String(idx)] : w.t;
        if (!String(t).trim()) return;
        sel.push({ t: String(t).trim(), s: offset + (Math.max(w.s, segS) - segS), e: offset + (Math.min(w.e, segE) - segS) });
      });
      const groups = groupWords(sel, maxW, maxChars);
      const segEndOut = offset + segDur;
      groups.forEach((g, gi) => {
        const gEnd = g[g.length - 1].e;
        const nxtStart = gi + 1 < groups.length ? groups[gi + 1][0].s : segEndOut;
        const hold = Math.min(nxtStart, gEnd + 0.4, segEndOut);
        const s0 = Math.max(g[0].s, prevEnd);
        if (hold <= s0) return;
        const ws = [];
        g.forEach((w, wi) => {
          const e = wi + 1 < g.length ? g[wi + 1].s : hold;
          const txt = wtxt(w.t);
          if (!txt) return;
          ws.push({ t: txt, s: Math.round(w.s * 1000) / 1000, e: Math.round(Math.min(e, hold) * 1000) / 1000, emph: isEmph(txt) ? 1 : 0 });
        });
        if (ws.length) {
          cues.push({ s: Math.round(s0 * 1000) / 1000, e: Math.round(hold * 1000) / 1000, y: Math.round(y * 10000) / 10000, words: ws });
          prevEnd = hold;
        }
      });
      offset = segEndOut;
    }
    cues.sort((a, b) => a.s - b.s);
    return { cues };
  }

  window.__apkCaptions = { buildAss, captionCues, captionFontPx, chunkLimits, groupWords, assTime, assColor, clean, charWidths, ensureFamilyFont };
})();
