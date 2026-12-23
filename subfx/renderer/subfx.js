/* SubFX — subtitle engine inti.
 * Dipakai BERSAMA oleh preview.html (live, requestAnimationFrame) dan
 * shell.html (export frame-by-frame via Playwright). Semua state dihitung
 * deterministik dari waktu t, jadi preview == hasil export.
 *
 * API:
 *   const api = SubFX.mount(el, { preset, words, width, height, fps })
 *   api.renderAt(t)   // render frame pada detik t (0-based)
 *   api.destroy()
 *
 * words: [{ w: "teks", s: start_dt, e: end_dt }]  (detik, absolut)
 */
(function () {
  'use strict';

  /* ---------- easing ---------- */
  function cubicBezier(x1, y1, x2, y2) {
    const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
    const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
    const sx = t => ((ax * t + bx) * t + cx) * t;
    const sy = t => ((ay * t + by) * t + cy) * t;
    const dx = t => (3 * ax * t + 2 * bx) * t + cx;
    return function (x) {
      if (x <= 0) return 0; if (x >= 1) return 1;
      let t = x;
      for (let i = 0; i < 8; i++) {
        const err = sx(t) - x;
        if (Math.abs(err) < 1e-5) return sy(t);
        const d = dx(t);
        if (Math.abs(d) < 1e-6) break;
        t -= err / d;
      }
      // fallback bisection
      let lo = 0, hi = 1; t = x;
      for (let i = 0; i < 30; i++) {
        t = (lo + hi) / 2;
        if (sx(t) < x) lo = t; else hi = t;
      }
      return sy(t);
    };
  }
  const EASES = {
    spring: cubicBezier(0.34, 1.56, 0.64, 1),
    out: cubicBezier(0.22, 0.61, 0.36, 1),
    inout: cubicBezier(0.65, 0, 0.35, 1),
    back: cubicBezier(0.175, 0.885, 0.32, 1.275),
    linear: t => t,
  };
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const lerp = (a, b, k) => a + (b - a) * k;

  /* ---------- grouping kata -> cue ---------- */
  function groupWords(words, maxWords, maxChars) {
    const cues = [];
    let cur = [];
    for (const w of words) {
      const nxt = cur.length ? cur[cur.length - 1].e : -1;
      const chars = cur.reduce((n, x) => n + x.w.length + 1, 0);
      if (cur.length && (cur.length >= maxWords || chars + w.w.length > maxChars || w.s - nxt > 0.9)) {
        cues.push(cur); cur = [];
      }
      cur.push(w);
    }
    if (cur.length) cues.push(cur);
    return cues.map(ws => ({ words: ws, s: ws[0].s, e: ws[ws.length - 1].e }));
  }

  /* ---------- hex color lerp ---------- */
  function mixColor(c1, c2, k) {
    const p = h => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
    const a = p(c1), b = p(c2);
    return `rgb(${a.map((v, i) => Math.round(lerp(v, b[i], k))).join(',')})`;
  }

  /* ---------- mount ---------- */
  function mount(container, opts) {
    const p = opts.preset, W = opts.width || 1080, H = opts.height || 1920;
    const fps = opts.fps || 30;
    const words = (opts.words || []).slice().sort((a, b) => a.s - b.s);
    const cues = groupWords(words, p.max_words || 4, p.max_chars || 30);
    const anim = p.anim || {};
    const ease = EASES[anim.ease] || EASES.out;
    const enter = anim.enter || 0.15, exit = anim.exit || 0.12;

    // ---- DOM ----
    container.innerHTML = '';
    container.className = 'subfx-stage';
    container.style.width = W + 'px';
    container.style.height = H + 'px';
    const fontUrl = (opts.fontBase || 'fonts/') + p.font;
    const style = document.createElement('style');
    const sh = p.shadow || {};
    const bg = p.background || null;
    style.textContent = `
      @font-face { font-family: 'SubFXFont'; src: url('${fontUrl}'); }
      .subfx-cue { position:absolute; left:${(p.anchor.x * 100).toFixed(2)}%; top:${(p.anchor.y * 100).toFixed(2)}%;
        transform:translate(-50%,-50%); display:flex; align-items:center; justify-content:center;
        white-space:nowrap; font-family:'SubFXFont',sans-serif; font-weight:${p.font_weight || 400};
        font-size:${p.font_size}px; line-height:${p.line_height || 1.1}; letter-spacing:${p.letter_spacing || 0}px;
        ${bg ? `background:${bg.color}; border-radius:${bg.radius || 20}px; padding:${bg.pad_y}px ${bg.pad_x}px;` : ''}
        will-change:transform,opacity; }
      .subfx-word { display:inline-block; position:relative; padding:0 .04em;
        color:${p.color};
        -webkit-text-stroke:${p.outline_width || 0}px ${p.outline_color || '#000'};
        paint-order:stroke fill;
        text-shadow:${sh.x || 0}px ${sh.y || 0}px ${sh.blur || 0}px ${sh.color || 'transparent'};
        transform-origin:50% 60%; will-change:transform,color,opacity,text-shadow,filter; }
      .subfx-pill { position:absolute; left:0; top:0; height:100%; border-radius:${(anim.pill_radius ?? 999)}px;
        background:${anim.pill_color || '#FACC15'}; box-shadow:${anim.pill_glow || 'none'};
        opacity:0; pointer-events:none; z-index:0; }
      .subfx-word { z-index:1; }
    `;
    document.head.appendChild(style);

    const cueEls = cues.map(cue => {
      const el = document.createElement('div');
      el.className = 'subfx-cue';
      el.style.opacity = '0';
      if (anim.kind === 'pill') {
        const pill = document.createElement('div');
        pill.className = 'subfx-pill';
        el.appendChild(pill);
      }
      const wordEls = cue.words.map(w => {
        const s = document.createElement('span');
        s.className = 'subfx-word';
        s.textContent = w.w;
        el.appendChild(s);
        return s;
      });
      container.appendChild(el);
      return { cue, el, wordEls, pill: el.querySelector('.subfx-pill') };
    });

    // state pill (lerp antar frame)
    const pillState = { x: 0, w: 0, op: 0 };

    /* ---------- renderAt ---------- */
    function renderAt(t) {
      for (const c of cueEls) {
        const { cue } = c;
        // window cue: muncul sedikit sebelum kata pertama, hilang setelah kata terakhir
        const wIn = cue.s - 0.05, wOut = cue.e + exit + 0.18;
        const vis = t >= wIn && t <= wOut;
        c.el.style.display = vis ? 'flex' : 'none';
        if (!vis) continue;
        // fade tepi cue
        const fi = clamp((t - wIn) / 0.10, 0, 1);
        const fo = clamp((wOut - t) / 0.14, 0, 1);
        c.el.style.opacity = String(Math.min(fi, fo));

        let activeIdx = -1, bestD = 1e9;
        c.cue.words.forEach((w, i) => {
          const d = t < w.s ? w.s - t : t > w.e ? t - w.e : 0;
          if (d < bestD) { bestD = d; if (d === 0) activeIdx = i; }
        });
        if (activeIdx < 0) {
          // pilih kata terdekat
          c.cue.words.forEach((w, i) => {
            const d = Math.min(Math.abs(t - w.s), Math.abs(t - w.e));
            if (d < bestD) { bestD = d; activeIdx = i; }
          });
        }

        c.cue.words.forEach((w, i) => {
          const el = c.wordEls[i];
          const age = t - w.s;                    // detik sejak kata mulai
          const dur = Math.max(0.05, w.e - w.s);
          const kin = clamp(age / enter, 0, 1);   // masuk
          const kout = clamp((w.e + exit - t) / exit, 0, 1); // keluar
          const env = Math.min(ease(kin), ease(kout));      // amplop aktif 0..1
          const ke = ease(clamp(age / (enter * 1.4), 0, 1)); // progres pop
          const isActive = i === activeIdx && bestD === 0;
          applyWord(el, w, i, { t, env, ke, isActive, anim, p, ease });
        });

        if (anim.kind === 'pill' && c.pill) updatePill(c, activeIdx, t, pillState, anim);
      }
    }

    function applyWord(el, w, i, ctx) {
      const { t, env, ke, isActive, anim, p, ease } = ctx;
      const kind = anim.kind;
      let transform = 'none', opacity = '1', color = p.color;
      let textShadow = `${p.shadow.x || 0}px ${p.shadow.y || 0}px ${p.shadow.blur || 0}px ${p.shadow.color || 'transparent'}`;
      let filter = 'none', bgImg = 'none';

      switch (kind) {
        case 'pop': {
          const s = 1 + (anim.active_scale - 1) * ke * env;
          transform = `scale(${s.toFixed(4)}) translateY(${(-6 * ke * env).toFixed(2)}px)`;
          color = mixColor(p.color, p.active_color || '#FACC15', env);
          break;
        }
        case 'pill': {
          // warna mengikuti pill di bawahnya
          const a = env;
          color = a > 0.45 ? (anim.pill_text_color || '#111') : mixColor(p.color, '#111111', a * 0.4);
          transform = `scale(${(1 + 0.06 * ke * env).toFixed(4)})`;
          break;
        }
        case 'neon': {
          const pulse = 0.75 + 0.25 * Math.sin(t * (anim.pulse_speed || 5));
          const g = env * pulse;
          color = mixColor(p.color, anim.neon_color || '#22D3EE', env * 0.9);
          textShadow =
            `0 0 ${(10 + 22 * g).toFixed(1)}px ${anim.neon_color || '#22D3EE'},` +
            `0 0 ${(22 + 40 * g).toFixed(1)}px ${anim.neon_color2 || '#A855F7'},` +
            `0 0 ${(4 + 10 * g).toFixed(1)}px #FFFFFF`;
          filter = `brightness(${(1 + 0.35 * g).toFixed(3)})`;
          break;
        }
        case 'gradient': {
          const s = 1 + ((anim.active_scale || 1.2) - 1) * ke * env;
          transform = `scale(${s.toFixed(4)})`;
          if (env > 0.02) {
            const g = anim.gradient || ['#FACC15', '#FB923C'];
            bgImg = `linear-gradient(100deg, ${g.join(',')})`;
            el.style.backgroundImage = bgImg;
            el.style.backgroundClip = 'text';
            el.style.webkitBackgroundClip = 'text';
            el.style.color = 'transparent';
            el.style.webkitTextFillColor = 'transparent';
          } else {
            el.style.backgroundImage = 'none';
            el.style.color = p.color;
            el.style.webkitTextFillColor = p.color;
          }
          break;
        }
        case 'minimal': {
          // tiap kata slide-up + fade dengan stagger index
          const k = ease(clamp((t - w.s - i * (anim.word_stagger || 0.05)) / enter, 0, 1));
          const outK = clamp((w.e + exit - t) / exit, 0, 1);
          const a = Math.min(k, ease(outK));
          transform = `translateY(${((1 - a) * (anim.slide_px || 22)).toFixed(2)}px)`;
          opacity = a.toFixed(3);
          color = mixColor(p.color, p.active_color || '#FACC15', env * 0.8);
          break;
        }
        case 'comic': {
          const pop = ease(clamp(age0(w, t) / (enter * 1.2), 0, 1));
          const s = 1 + ((anim.active_scale || 1.25) - 1) * pop * env;
          const rot = (anim.rotate_deg || -6) * pop * env;
          transform = `rotate(${rot.toFixed(2)}deg) scale(${s.toFixed(4)})`;
          color = mixColor(p.color, p.active_color || '#FFE14D', env);
          textShadow = anim.offset_shadow || '6px 6px 0 #000';
          break;
        }
        default: {
          const s = 1 + 0.15 * ke * env;
          transform = `scale(${s.toFixed(4)})`;
          color = mixColor(p.color, p.active_color || '#FACC15', env);
        }
      }

      el.style.transform = transform;
      el.style.opacity = opacity;
      if (kind !== 'gradient') {
        el.style.color = color;
        el.style.webkitTextFillColor = color;
      }
      el.style.textShadow = textShadow;
      el.style.filter = filter;
      if (kind !== 'gradient') { el.style.backgroundImage = 'none'; }
    }
    function age0(w, t) { return t - w.s; }

    function updatePill(c, activeIdx, t, st, anim) {
      const pill = c.pill;
      if (!pill) return;
      const target = activeIdx >= 0 ? c.wordEls[activeIdx] : null;
      if (target) {
        // posisi pill relatif terhadap cue (parent .subfx-cue)
        const cueRect = c.el.getBoundingClientRect();
        const r = target.getBoundingClientRect();
        const pad = anim.pill_pad_x ?? 22;
        const tx = r.left - cueRect.left - pad;
        const tw = r.width + pad * 2;
        const k = anim.pill_lerp ?? 0.38;
        st.x = st.op > 0.01 ? lerp(st.x, tx, k) : tx;
        st.w = st.op > 0.01 ? lerp(st.w, tw, k) : tw;
        const w = c.cue.words[activeIdx];
        const env = clamp(Math.min((t - w.s) / (anim.enter || 0.12), (w.e + (anim.exit || 0.1) - t) / (anim.exit || 0.1)), 0, 1);
        st.op = lerp(st.op, env, 0.5);
      } else {
        st.op = lerp(st.op, 0, 0.3);
      }
      pill.style.transform = `translate(${st.x.toFixed(2)}px,0)`;
      pill.style.width = st.w.toFixed(2) + 'px';
      pill.style.top = '0';
      pill.style.height = '100%';
      pill.style.opacity = st.op.toFixed(3);
    }

    return {
      renderAt,
      cues,
      destroy() { container.innerHTML = ''; style.remove(); },
    };
  }

  window.SubFX = { mount, groupWords, EASES };
})();
