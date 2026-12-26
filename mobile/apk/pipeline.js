// Pipeline lokal APK — pengganti backend FastAPI untuk alur:
// import video -> transkrip Groq -> klip -> edit subtitle/judul -> render ffmpeg.
// Menyimpan state ke filesDir/apk-data/state.json (Format JSON sendiri).
(function () {
  'use strict';

  const { FF, FS, DIRS, ensureDirs, ensureStyles, getKey, notYet } = window.__apk || {};
  const CAP = window.__apkCaptions;

  const STATE_PATH = 'apk-data/state.json';
  const SIZES = {
    '916': { '540p': [540, 960], '720p': [720, 1280], '1080p': [1080, 1920], '2k': [1440, 2560], '4k': [2160, 3840] },
    'square': { '720p': [720, 720], '1080p': [1080, 1080], '2k': [1440, 1440], '4k': [2160, 2160] },
    'landscape': { '540p': [960, 540], '720p': [1280, 720], '1080p': [1920, 1080], '2k': [2560, 1440], '4k': [3840, 2160] },
  };
  const QUALITY = {
    '540p': { crf: '26', maxrate: '2M', bufsize: '4M' },
    '720p': { crf: '23', maxrate: '4M', bufsize: '8M' },
    '1080p': { crf: '23', maxrate: '8M', bufsize: '16M' },
    '2k': { crf: '18', maxrate: '16M', bufsize: '32M' },
    '4k': { crf: '16', maxrate: '30M', bufsize: '60M' },
  };
  const VERBATIM_STYLE_IDS = new Set([
    'builtin-impact', 'builtin-pill', 'builtin-neonpop', 'builtin-api', 'builtin-slidemasuk',
    'builtin-naikhalus', 'builtin-ungupop', 'builtin-karaokelive', 'builtin-hollowglow',
    'builtin-comicstrip', 'builtin-miringklasik', 'builtin-hormozi', 'builtin-glowputih',
    'builtin-comic', 'builtin-neon', 'builtin-boxminimal',
  ]);

  const S = {
    sessions: {},       // id -> session (dengan clips[])
    transcripts: {},    // sessionId -> {engine, words, segments}
    jobs: {},           // tag -> {kind, ref, pct, stage, detail, done, ok}
    edit: null,         // state /edit/save-session terakhir
    events: {},         // sessionId -> [events]
    seq: 0,
  };
  let loaded = false;
  let saveTimer = null;

  function newId(prefix) {
    return prefix + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  }
  function now() { return new Date().toISOString(); }

  async function load() {
    if (loaded) return;
    loaded = true;
    await ensureDirs();
    try {
      const r = await FS.readFile({ path: STATE_PATH, directory: 'DATA' });
      if (r && r.data) {
        const txt = decodeURIComponent(escape(atob(r.data)));
        const d = JSON.parse(txt);
        Object.assign(S.sessions, d.sessions || {});
        Object.assign(S.transcripts, d.transcripts || {});
        S.edit = d.edit || null;
      }
    } catch { /* state belum ada */ }
  }
  function save() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      try {
        const data = { sessions: S.sessions, transcripts: S.transcripts, edit: S.edit };
        const b64 = btoa(unescape(encodeURIComponent(JSON.stringify(data))));
        await FS.writeFile({ path: STATE_PATH, directory: 'DATA', data: b64, recursive: true });
      } catch (e) { console.warn('[apk] save state gagal', e); }
    }, 400);
  }

  function emit(sid, ev) {
    (S.events[sid] = S.events[sid] || []).push(Object.assign({ ts: Date.now() / 1000 }, ev));
    if (S.events[sid].length > 600) S.events[sid] = S.events[sid].slice(-600);
  }
  function setStage(sid, stage, detail) {
    const s = S.sessions[sid];
    if (!s) return;
    s.stage = stage; s.updated_at = now();
    emit(sid, { kind: 'stage', stage, ts: Date.now() / 1000 });
    if (detail) emit(sid, { kind: 'progress', stage, pct: 0, detail });
    save();
  }
  function setPct(sid, stage, pct, detail) {
    emit(sid, { kind: 'progress', stage, pct, detail: detail || '', ts: Date.now() / 1000 });
  }
  function log(sid, text) { emit(sid, { kind: 'log', text }); }

  // ---------- helpers video ----------

  async function probeVideo(path) {
    const r = await FF.probe({ path });
    if (!r || !r.ok) throw new Error('File video tidak bisa dibaca.');
    const v = (r.streams || []).find((x) => x.type === 'video');
    const a = (r.streams || []).find((x) => x.type === 'audio');
    let fps = 30;
    if (v && v.avgFrameRate) {
      const [n, d] = String(v.avgFrameRate).split('/').map(Number);
      if (n && d) fps = n / d;
    }
    return {
      duration: r.duration || 0, width: v ? v.width : 0, height: v ? v.height : 0,
      fps, hasAudio: !!a, size: r.size || 0, format: r.format || '',
    };
  }

  function even(x) { return Math.round(x / 2) * 2; }
  function outSize(fmt, resolution) {
    const key = fmt === 'landscape' ? 'landscape' : '916';
    return SIZES[key][resolution] || SIZES[key]['1080p'];
  }
  function qualityPreset(res) { return QUALITY[res] || { crf: '19' }; }

  function parseClipSegments(clip) {
    let raw = clip.segments;
    if (typeof raw === 'string') { try { raw = JSON.parse(raw || '[]'); } catch { raw = []; } }
    if (!Array.isArray(raw)) return [];
    const out = [];
    for (const it of raw) {
      try {
        let s, e, note = '';
        if (it && typeof it === 'object' && !Array.isArray(it)) { s = +it.s; e = +it.e; note = String(it.note || '').slice(0, 80); }
        else if (Array.isArray(it) && it.length >= 2) { s = +it[0]; e = +it[1]; }
        else continue;
        if (isFinite(s) && isFinite(e) && e - s >= 0.4) out.push({ s, e, note });
      } catch { }
    }
    return out;
  }

  function clipSegments(clip, sourceDur) {
    const custom = parseClipSegments(clip);
    if (custom.length) {
      const maxE = Math.max(...custom.map((x) => x.e));
      const srcDur = sourceDur && sourceDur > 0 ? sourceDur : maxE;
      const segs = [];
      for (const x of custom) {
        const s = Math.max(0, Math.min(x.s, srcDur));
        const e = Math.max(0, Math.min(x.e, srcDur));
        if (e - s >= 0.4) segs.push([Math.round(s * 1000) / 1000, Math.round(e * 1000) / 1000]);
      }
      if (segs.length) {
        if (clip.hook_clip_on && segs.length >= 2 && clip.peak_s != null) {
          const pk = +clip.peak_s;
          const [fs, fe] = segs[0];
          if (!(fs <= pk && pk < fe)) {
            const hS = Math.max(0, Math.min(pk, Math.max(0, srcDur - 2.5)));
            let hE = Math.min(srcDur, hS + 5);
            for (const [ss, se] of segs) if (ss <= pk && pk < se) { hE = Math.min(se, hS + 5); break; }
            if (hE - hS >= 1.5) segs.unshift([Math.round(hS * 1000) / 1000, Math.round(hE * 1000) / 1000]);
          }
        }
        return segs;
      }
    }
    const start = +clip.start_s || 0, end = +clip.end_s || start + 30;
    const total = Math.max(3, end - start);
    if (!clip.hook_clip_on || total < 10) return [[start, end]];
    const srcDur = sourceDur && sourceDur > end ? sourceDur : end;
    const hookDur = Math.min(5, Math.max(2.5, total * 0.25));
    const mainDur = Math.max(3, total - hookDur);
    let peak = clip.peak_s != null ? +clip.peak_s : start + total * 0.65;
    const hStart = Math.max(0, Math.min(peak, Math.max(0, srcDur - hookDur)));
    const hEnd = Math.min(srcDur, hStart + hookDur);
    let mStart, mEnd;
    if (hStart >= 3) {
      mEnd = hStart; mStart = Math.max(0, mEnd - mainDur);
      if (mEnd - mStart < 3) { mStart = start; mEnd = Math.min(srcDur, start + mainDur); }
    } else { mStart = start; mEnd = Math.min(srcDur, start + mainDur); }
    return [[hStart, hEnd], [mStart, mEnd]];
  }

  function captionStyleFor(fmt, style) {
    if (!style || typeof style !== 'object') return style;
    if (fmt === 'template916') {
      return Object.assign({}, style, { position_y: Math.max(0.45, (+style.position_y || 0.70) - 0.04) });
    }
    if (['face916', 'blurbg916', 'gaming916', 'landscape'].includes(fmt)) {
      const sid = style.id || '';
      if (VERBATIM_STYLE_IDS.has(sid) || sid.startsWith('cu_') || !style.builtin) return style;
      return Object.assign({}, style, {
        color: '#FFFFFF', outline_color: '#000000',
        outline_px: Math.min(3, parseInt(style.outline_px || 3, 10)),
        bold: 1, font_size: 56, position_y: 0.64,
      });
    }
    return style;
  }

  async function styleById(id) {
    const sd = await ensureStyles();
    return (sd.styles || []).find((x) => x.id === id) || null;
  }

  // ---------- ffmpeg runner ----------

  let ffseq = 0;
  function runFfmpeg(args, tag, onStats) {
    return new Promise((resolve, reject) => {
      const t = tag || ('job' + (++ffseq));
      let settled = false;
      const handles = [];
      FF.addListener('ffmpegDone', (ev) => {
        if (ev.tag !== t || settled) return;
        settled = true;
        handles.forEach((h) => h.then((x) => x && x.remove()).catch(() => { }));
        ev.success ? resolve(ev) : reject(new Error('ffmpeg gagal (code ' + ev.code + ')'));
      }).then((h) => handles.push(h));
      if (onStats) {
        FF.addListener('ffmpegStats', (ev) => {
          if (ev.tag === t && !settled) onStats(ev);
        }).then((h) => handles.push(h));
      }
      FF.exec({ args, tag: t }).catch((e) => { if (!settled) { settled = true; reject(e); } });
    });
  }

  function escFilterPath(p) {
    // escape untuk filter_complex: ' : , ; [ ] = dan backslash
    return String(p).replace(/\\/g, '/').replace(/'/g, "\\'").replace(/:/g, '\\:');
  }

  // ---------- render clip ----------

  // opts: {draft(clip fields override), words, style, resolution, subtitleOn, outPath, onProgress, previewWindow:[s,e]|null}
  async function renderClip(srcPath, info, clip, words, opts = {}) {
    const resolution = opts.resolution || clip.resolution || '1080p';
    const fmt = clip.format || 'original';
    const [W, H] = fmt === 'original'
      ? [even(info.width || 1080), even(info.height || 1920)]
      : outSize(fmt, resolution);
    const q = qualityPreset(resolution);
    const segs = clipSegments(clip, info.duration);
    await FS.mkdir({ path: 'exports', directory: 'DATA', recursive: true }).catch(() => { });

    const parts = [];
    const fc = [];
    let ai = 0;
    segs.forEach(([s, e], i) => {
      fc.push(`[0:v]trim=start=${s.toFixed(3)}:end=${e.toFixed(3)},setpts=PTS-STARTPTS[v${i}]`);
      if (info.hasAudio) fc.push(`[0:a]atrim=start=${s.toFixed(3)}:end=${e.toFixed(3)},asetpts=PTS-STARTPTS[a${i}]`);
    });
    const vlabels = segs.map((_, i) => `[v${i}]`).join('');
    const alabels = info.hasAudio ? segs.map((_, i) => `[a${i}]`).join('') : '';
    fc.push(`${vlabels}${alabels}concat=n=${segs.length}:v=1:a=${info.hasAudio ? 1 : 0}[cv]${info.hasAudio ? '[ca]' : ''}`);

    // format frame: crop 9:16 / square / landscape / original
    let geo = '';
    if (fmt !== 'original') {
      if (fmt === 'landscape') {
        geo = `scale=${W}:${H}:force_original_aspect_ratio=decrease,pad=${W}:${H}:(ow-iw)/2:(oh-ih)/2,setsar=1`;
      } else if (fmt === 'square') {
        geo = `scale=${W}:${H}:force_original_aspect_ratio=increase,crop=${W}:${H},setsar=1`;
      } else {
        // 916 formats: center crop ke 9:16 (v1 — tanpa face tracking)
        geo = `scale=${W}:${H}:force_original_aspect_ratio=increase,crop=${W}:${H},setsar=1`;
      }
    } else {
      geo = `scale=${W}:${H},setsar=1`;
    }
    fc.push(`[cv]${geo}[gv]`);

    // subtitle ASS burn (filter ass= + fontsdir, sama seperti backend/render.py)
    let assPath = null;
    const subOn = opts.subtitleOn !== false && clip.subtitle_on !== false && clip.subtitle_on !== 0;
    const topt = safeJson(clip.format_options, {});
    const fopts = (topt && typeof topt === 'object') ? (topt[fmt] || {}) : {};
    const title = (fopts.title_off ? null
      : ((clip.title_overlay && clip.hook_title) ? clip.hook_title : null));
    if ((subOn && words && words.length) || title) {
      const styleRow = opts.style || await styleById(clip.caption_style_id);
      const capStyle = captionStyleFor(fmt, styleRow || {});
      const overrides = safeJson(clip.caption_overrides, {});
      const ass = await CAP.buildAss(words, segs[0][0], segs[segs.length - 1][1], W, H, {
        style: capStyle, overrides,
        subtitles: subOn !== false,
        title,
        titleY: fmt === 'gaming916' ? 0.06 : 0.10,
        titleFont: fopts.font || null,
        titleSize: fopts.size || null,
        titleColor: fopts.color || null,
        segments: segs,
        watermarkText: '',
      });
      const name = 'ass_' + newId('s') + '.ass';
      await FS.writeFile({ path: 'exports/' + name, directory: 'DATA', data: ass });
      assPath = DIRS.exportsDir + '/' + name;
      fc.push(`[gv]ass='${escFilterPath(assPath)}':fontsdir='${escFilterPath(DIRS.fontsDir)}'[vout]`);
    } else {
      fc.push(`[gv]null[vout]`);
    }

    const args = ['-hide_banner', '-y', '-i', srcPath,
      '-filter_complex', fc.join(';'),
      '-map', '[vout]'];
    if (info.hasAudio) args.push('-map', '[ca]');
    args.push('-c:v', 'libx264', '-preset', 'veryfast', '-crf', q.crf || '23',
      '-pix_fmt', 'yuv420p');
    if (q.maxrate) args.push('-maxrate', q.maxrate, '-bufsize', q.bufsize);
    if (info.hasAudio) args.push('-c:a', 'aac', '-b:a', '128k');
    args.push('-movflags', '+faststart', opts.outPath);

    const tag = opts.tag || ('ren' + (++ffseq));
    await runFfmpeg(args, tag, opts.onStats);
    return { path: opts.outPath, W, H };
  }

  function safeJson(s, d) { try { return typeof s === 'string' ? JSON.parse(s || '') : (s || d); } catch { return d; } }

  // ---------- thumbnail ----------

  async function makeThumb(srcPath, atSec, outJpg) {
    await runFfmpeg(['-hide_banner', '-y', '-ss', atSec.toFixed(2), '-i', srcPath,
      '-frames:v', '1', '-q:v', '4', outJpg], 'th' + (++ffseq));
    return outJpg;
  }

  // ---------- pipeline sesi ----------

  async function runSession(sid, srcPath, options) {
    const s = S.sessions[sid];
    if (!s) return;
    const opts = safeJson(s.opts, {});
    try {
      setStage(sid, 'fetch', 'Membaca info video');
      const info = await probeVideo(srcPath);
      s.width = info.width; s.height = info.height;
      s.duration_s = info.duration; s.fps = info.fps; s.audio_track = info.hasAudio ? 1 : 0;
      s.updated_at = now(); save();

      setStage(sid, 'transcribe', 'Transkripsi audio (Groq)');
      const workDir = 'exports/work_' + sid;
      await FS.mkdir({ path: workDir, directory: 'DATA', recursive: true }).catch(() => { });
      const tr = await window.__apkTranscribe.transcribeGroq(
        srcPath, info.duration, DIRS.exportsDir + '/work_' + sid, options.language || null,
        (stage, pct, detail) => setPct(sid, stage, pct || 0, detail));
      S.transcripts[sid] = tr;
      s.language = tr.language || null;
      save();

      setStage(sid, 'detect', 'Menyiapkan klip');
      // v1: satu klip = seluruh video (potongan manual menyusul)
      const dur = info.duration;
      const clipDur = opts.clip_duration || '30-60';
      let len = 45;
      if (clipDur === '30') len = 30; else if (clipDur === '60') len = 60; else if (clipDur === '90') len = 90;
      else if (clipDur === '30-60') len = 45; else if (clipDur === '60-90') len = 75;
      len = Math.min(len, Math.max(3, dur - 0.5));
      const clip = {
        id: newId('c'), session_id: sid, rank: 1,
        start_s: 0, end_s: Math.round(len * 1000) / 1000,
        score_total: 80, score_hook: 80, score_flow: 80, score_value: 80, heat_score: 0,
        reason: 'Full video (mode APK)', hook_title: '', title_options: '[]',
        format: opts.format || 'face916',
        face_tracking: opts.format === 'original' ? 0 : 1,
        subtitle_on: opts.subtitle_on === false ? 0 : 1,
        title_overlay: opts.title_overlay ? 1 : 0,
        hook_clip_on: opts.hook_clip_on ? 1 : 0,
        peak_s: null, hook_seconds: 0, hook_transition: 'fade', hook_sound: 'none',
        segments: '[]', caption_style_id: opts.caption_style_id || 'builtin-sinema',
        caption_overrides: '{}', sub_lang: null,
        gaming_split: opts.gaming_split || 0.40, gaming_crop: '{}',
        resolution: opts.resolution || '1080p', source_channel: null,
        status: 'done', needs_review: 0, title_pending: 0,
        manual_title: null, upload_title: null, upload_desc: null, upload_tags: null,
        src_path: null, src_dur: null, local_words: '', error: null,
        output_path: null, thumb_path: null,
        format_options: JSON.stringify({}),
        created_at: now(), updated_at: now(),
      };
      s.clips = [clip];
      s.stage = 'done'; s.updated_at = now();
      emit(sid, { kind: 'stage', stage: 'done', ts: Date.now() / 1000 });
      save();
      // thumbnail di latar
      makeThumb(srcPath, Math.min(1, dur / 2), DIRS.exportsDir + '/' + sid + '_thumb.jpg')
        .then((p) => { clip.thumb_path = p; clip.updated_at = now(); save(); })
        .catch(() => { });
    } catch (e) {
      s.stage = 'error'; s.error = String(e && e.message || e); s.updated_at = now();
      emit(sid, { kind: 'stage', stage: 'error', ts: Date.now() / 1000 });
      emit(sid, { kind: 'log', text: 'ERROR: ' + s.error });
      save();
    }
  }

  // ---------- resolusi media virtual → path absolut ----------

  function clipById(cid) {
    for (const sid of Object.keys(S.sessions)) {
      const c = (S.sessions[sid].clips || []).find((x) => x.id === cid);
      if (c) return { clip: c, session: S.sessions[sid] };
    }
    return null;
  }

  function resolveMediaUrl(path) {
    // '/clips/{id}/video' → output_path; '/clips/{id}/thumb' → thumb_path;
    // '/sessions/{id}/source' → source_path; '/preview-media/x' → preview dir;
    // '/fonts/x' → www/fonts ( relatif, bukan file:// ); '/img-file?path=' → absolut
    const p = String(path || '');
    let m;
    if ((m = p.match(/^\/clips\/([^/]+)\/video/))) {
      const f = clipById(decodeURIComponent(m[1]));
      if (f && f.clip.output_path) return f.clip.output_path;
      if (f && f.session.source_path) return f.session.source_path;
      return null;
    }
    if ((m = p.match(/^\/clips\/([^/]+)\/thumb/))) {
      const f = clipById(decodeURIComponent(m[1]));
      return f && f.clip.thumb_path ? f.clip.thumb_path : null;
    }
    if ((m = p.match(/^\/sessions\/([^/]+)\/source/))) {
      const s = S.sessions[decodeURIComponent(m[1])];
      return s ? s.source_path : null;
    }
    if ((m = p.match(/^\/preview-media\/(.+)$/))) {
      return DIRS.exportsDir + '/preview/' + decodeURIComponent(m[1]);
    }
    if (p.startsWith('/fonts/')) return null; // ditangani relatif oleh webview
    if (p.startsWith('/img-file')) {
      const q = p.split('path=')[1];
      if (!q) return null;
      const abs = decodeURIComponent(q.split('&')[0]);
      return abs.startsWith(DIRS.filesDir) ? abs : null;
    }
    if (p.startsWith('/exports/') || p.startsWith('/imports/')) {
      const rel = p.slice(1);
      const dir = rel.startsWith('exports/') ? DIRS.exportsDir : DIRS.importsDir;
      const rest = rel.split('/').slice(1).join('/');
      return dir + '/' + decodeURIComponent(rest.split('?')[0]);
    }
    return null;
  }

  // ---------- API router ----------

  async function api(path, { method = 'GET', body } = {}) {
    await load();
    const p = String(path).split('?')[0];
    const q = new URLSearchParams(String(path).split('?')[1] || '');
    method = String(method).toUpperCase();
    let m;

    // ===== sessions =====
    if (p === '/sessions' && method === 'GET') {
      const limit = parseInt(q.get('limit') || '50', 10);
      return { sessions: Object.values(S.sessions)
        .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))
        .slice(0, limit) };
    }
    if (p === '/sessions' && method === 'POST') return createSession(body || {});
    if ((m = p.match(/^\/sessions\/([^/]+)$/)) && method === 'GET') {
      const s = S.sessions[decodeURIComponent(m[1])];
      if (!s) throw new Error('sesi tidak ada');
      return Object.assign({}, s, {
        clips: (s.clips || []).slice().sort((a, b) => (b.score_total - a.score_total) || (a.rank - b.rank)),
        result_dir: DIRS.exportsDir,
        progress: null, fc_used: false,
      });
    }
    if ((m = p.match(/^\/sessions\/([^/]+)\/logs$/)) && method === 'GET') {
      return { lines: (S.events[decodeURIComponent(m[1])] || []).map((e) => e.text || '').filter(Boolean) };
    }
    if ((m = p.match(/^\/sessions\/([^/]+)\/cancel$/)) && method === 'POST') {
      const s = S.sessions[decodeURIComponent(m[1])];
      if (s && ['queued', 'fetch', 'transcribe', 'detect', 'fetch_clips', 'render'].includes(s.stage)) {
        s.stage = 'cancelled'; s.updated_at = now(); emit(s.id, { kind: 'stage', stage: 'cancelled', ts: Date.now() / 1000 }); save();
      }
      return { ok: true };
    }
    if ((m = p.match(/^\/sessions\/([^/]+)\/retry$/)) && method === 'POST') return { ok: true };
    if (p === '/sessions' && method === 'GET') return { sessions: [] };

    // ===== clips =====
    if ((m = p.match(/^\/clips\/([^/]+)\/words$/)) && method === 'GET') return clipWords(decodeURIComponent(m[1]), q);
    if ((m = p.match(/^\/clips\/([^/]+)\/sub-cues$/)) && method === 'POST') return clipSubCues(decodeURIComponent(m[1]), body || {});
    if ((m = p.match(/^\/clips\/([^/]+)\/caption-metrics$/)) && method === 'POST') return clipCaptionMetrics(decodeURIComponent(m[1]), body || {});
    if ((m = p.match(/^\/clips\/([^/]+)\/preview-video$/)) && method === 'POST') return clipPreviewVideo(decodeURIComponent(m[1]), body || {});
    if ((m = p.match(/^\/clips\/([^/]+)\/render-status$/)) && method === 'GET') return clipRenderStatus(decodeURIComponent(m[1]));
    if ((m = p.match(/^\/clips\/([^/]+)\/render$/)) && method === 'POST') { clipRender(decodeURIComponent(m[1]), body || {}); return { ok: true }; }
    if ((m = p.match(/^\/clips\/([^/]+)$/)) && method === 'PATCH') return clipPatch(decodeURIComponent(m[1]), body || {});
    if ((m = p.match(/^\/clips\/([^/]+)$/)) && method === 'GET') {
      const f = clipById(decodeURIComponent(m[1]));
      if (!f) throw new Error('klip tidak ada');
      return f.clip;
    }
    if ((m = p.match(/^\/clips\/([^/]+)\/faces$/)) && method === 'GET') return { faces: [], facecam: null, tracks: [] };
    if ((m = p.match(/^\/clips\/([^/]+)\/artists$/)) && method === 'GET') return { artists: [] };
    if ((m = p.match(/^\/clips\/([^/]+)\/thumb-alts$/)) && method === 'GET') return { best: null, alts: [] };
    if ((m = p.match(/^\/clips\/([^/]+)\/auto-thumbnail$/)) && method === 'POST') return { ok: true };
    if ((m = p.match(/^\/clips\/([^/]+)\/regenerate-title$/)) && method === 'POST') return { ok: true, titles: [] };
    if ((m = p.match(/^\/clips\/([^/]+)\/translate$/)) && method === 'POST') return { ok: true };
    if ((m = p.match(/^\/clips\/([^/]+)\/layout$/)) && method === 'POST') return { ok: true };
    if ((m = p.match(/^\/clips\/([^/]+)\/thumbnail$/)) && method === 'PUT') return { ok: true };
    if ((m = p.match(/^\/sessions\/([^/]+)\/gaming-crop$/)) && method === 'PUT') return { ok: true, updated: 0 };
    if ((m = p.match(/^\/sessions\/([^/]+)\/render-all$/)) && method === 'POST') {
      const sid = decodeURIComponent(m[1]);
      const s = S.sessions[sid];
      if (s) (s.clips || []).forEach((c) => clipRender(c.id, {}));
      return { ok: true };
    }

    // ===== edit session =====
    if (p === '/edit/save-session' && method === 'POST') { S.edit = body || {}; save(); return { ok: true }; }
    if (p === '/edit/save-session' && method === 'GET') return S.edit || {};
    if (p === '/edit/save-session' && method === 'DELETE') { S.edit = null; save(); return { ok: true }; }
    if (p === '/edit/generate-hook-title' && method === 'POST') return { title: '' };
    if (p === '/api/edit/render-progress') return { pct: 0, stage: 'idle' };
    if (p === '/api/edit/render' && method === 'POST') {
      // render gabungan — delegasikan ke render clip biasa
      if (body && body.clip_id) clipRender(body.clip_id, {});
      return { ok: true };
    }

    // ===== tools / engine / model (stub) =====
    if (p === '/api/tools' || p.startsWith('/api/tools/')) return p.endsWith('/cancel') ? { ok: true } : { jobs: [] };
    if (p === '/models/whisper') return { models: {} };
    if (p === '/engine/ytdlp' || p === '/engine/update-ytdlp') return { ok: true };
    if (p === '/selftest') return { ok: true };
    if (p === '/preview') return { ok: false };
    if (p === '/yt-preview') throw new Error('Preview link YouTube belum didukung di APK.');
    if (p === '/video/thumbnail') throw new Error('Thumbnail remote belum didukung di APK.');
    if (p === '/api/history' || p === '/api/history/delete' || p === '/api/history/resync' || p === '/api/videos/sync') return { sessions: [], ok: true };
    if (p === '/artists' || p.startsWith('/artists/')) return { artists: [] };
    if (p === '/brand/presets' || p === '/brand/templates' || p.startsWith('/brand/')) return { items: [], templates: [], presets: [] };
    if (p === '/api/capcut/import' || p === '/api/capcut/styles') return { ok: true, styles: [] };
    if (p.startsWith('/upload/') || p.startsWith('/api/social') || p.startsWith('/api/upload')) return { ok: true, items: [], queue: [] };
    if (p === '/settings/test-key/groq' || p.startsWith('/settings/test-key')) return { ok: true };
    if (p === '/settings/test-cookies') return { ok: true };
    if (p === '/settings/models/groq' || p.startsWith('/settings/models/')) return { models: [] };
    if (p === '/fonts/custom' || p.startsWith('/fonts/custom')) return { fonts: [] };

    notYet('Endpoint ' + method + ' ' + p);
  }

  // ---------- implementasi endpoint inti ----------

  async function createSession(body) {
    const src = body.file_path;
    let srcPath = null;
    if (src && typeof src === 'object' && src.__apkPath) srcPath = src.path;
    else if (typeof src === 'string' && src) srcPath = src;
    if (!srcPath) {
      if (body.url) throw new Error('Download link YouTube belum didukung di APK ini — pilih file video dari HP.');
      throw new Error('File video tidak ditemukan. Pilih video dulu.');
    }
    const sid = newId('s');
    const s = {
      id: sid, source_type: 'file', source_url: body.url || null,
      source_path: srcPath, title: null, duration_s: null,
      width: null, height: null, fps: null, audio_track: 0,
      language: body.language || null, provider: 'groq',
      model: 'whisper-large-v3', transcribe_mode: 'groq',
      clip_count: body.clip_count || 1, clip_duration: body.clip_duration || '30-60',
      stage: 'queued', error: null, output_dir: DIRS.exportsDir,
      opts: JSON.stringify(body), heatmap: '[]',
      clips: [], gaming_crop: '{}', gaming_split: body.gaming_split || 0.40,
      created_at: now(), updated_at: now(),
    };
    S.sessions[sid] = s;
    save();
    runSession(sid, srcPath, body); // async — jangan ditunggu
    return { id: sid, siblings: [] };
  }

  function clipWords(cid, q) {
    const f = clipById(cid);
    if (!f) throw new Error('klip tidak ada');
    const { clip, session } = f;
    const tr = S.transcripts[session.id] || { words: [], segments: [] };
    const words = tr.words || [];
    const ov = safeJson(clip.caption_overrides, {});
    const maxDur = session.duration_s || null;

    const draft = Object.assign({}, clip);
    if (q.get('start_s') != null) draft.start_s = Math.max(0, +q.get('start_s'));
    if (q.get('end_s') != null) draft.end_s = Math.min(+q.get('end_s'), maxDur || +q.get('end_s'));
    if (q.get('segments')) {
      try { draft.segments = q.get('segments'); } catch { }
    }
    if (q.get('hook_clip_on') != null) draft.hook_clip_on = q.get('hook_clip_on') === 'true' || q.get('hook_clip_on') === '1';
    if (q.get('peak_s') != null) draft.peak_s = +q.get('peak_s');
    draft.hook_clip_on = 0; // preview = konten saja (sesuai backend)

    const segs = clipSegments(draft, maxDur);
    const timeline = [], out = [];
    let offset = 0;
    segs.forEach(([ss, se], si) => {
      timeline.push({ s: ss, e: se, offset: Math.round(offset * 1000) / 1000 });
      words.forEach((w, i) => {
        if (w.e <= ss || w.s >= se) return;
        const ws = Math.max(w.s, ss), we = Math.min(w.e, se);
        out.push({
          i, orig: w.t, t: ov[String(i)] != null ? ov[String(i)] : w.t,
          s: Math.round((offset + ws - ss) * 1000) / 1000,
          e: Math.round((offset + we - ss) * 1000) / 1000,
          src_s: Math.round(ws * 1000) / 1000, seg: si,
        });
      });
      offset += se - ss;
    });
    return {
      clip, words: out, timeline,
      style: null, // diisi client via caption-styles
      source: { width: session.width || 1920, height: session.height || 1080, duration_s: session.duration_s || clip.end_s },
      facecam: null, heatmap: [],
    };
  }

  async function clipSubCues(cid, body) {
    const f = clipById(cid);
    if (!f) throw new Error('klip tidak ada');
    const { clip, session } = f;
    const tr = S.transcripts[session.id] || { words: [] };
    const info = { width: session.width || 1920, height: session.height || 1080 };
    const fmt = body.format || clip.format || 'face916';
    const [W, H] = (fmt === 'original')
      ? [even(session.width || 1920), even(session.height || 1080)]
      : outSize(fmt, '540p');
    const styleId = body.caption_style_id || clip.caption_style_id;
    const base = await styleById(styleId);
    const styleRow = Object.assign({}, base || {}, body.style_patch || {});
    const capStyle = captionStyleFor(fmt, styleRow);
    const draft = Object.assign({}, clip, body);
    draft.format = fmt;
    const segs = clipSegments(draft, session.duration_s);
    const overrides = safeJson(clip.caption_overrides, {});
    const words = tr.words || [];
    const cues = CAP.captionCues(words, segs, W, H, capStyle, overrides).cues;
    const fontPx = await CAP.captionFontPx(words, segs, W, H, capStyle, overrides);
    return {
      cues, font_frac: Math.round(fontPx / Math.max(1, H) * 1e6) / 1e6,
      style: pickStyleKeys(capStyle), w: W, h: H,
    };
  }

  function pickStyleKeys(st) {
    const keys = ['font_family', 'font_size', 'color', 'highlight_color', 'outline_color',
      'outline_px', 'bold', 'uppercase', 'box', 'position_y', 'template', 'letter_spacing',
      'glow_color', 'glow_px', 'chunk_mode', 'allow_box', 'emphasis_color'];
    const o = {};
    for (const k of keys) o[k] = st[k];
    return o;
  }

  async function clipCaptionMetrics(cid, body) {
    const f = clipById(cid);
    if (!f) throw new Error('klip tidak ada');
    const { clip, session } = f;
    const tr = S.transcripts[session.id] || { words: [] };
    const fmt = body.format || clip.format || 'face916';
    const [W, H] = (fmt === 'original')
      ? [even(session.width || 1920), even(session.height || 1080)]
      : outSize(fmt, '540p');
    const styleId = body.caption_style_id || clip.caption_style_id;
    const styleRow = Object.assign({}, await styleById(styleId) || {}, body.style_patch || {});
    const capStyle = captionStyleFor(fmt, styleRow);
    const draft = Object.assign({}, clip, body);
    const segs = clipSegments(draft, session.duration_s);
    const overrides = safeJson(clip.caption_overrides, {});
    const px = await CAP.captionFontPx(tr.words || [], segs, W, H, capStyle, overrides);
    return { px, w: W, h: H };
  }

  async function clipPreviewVideo(cid, body) {
    const f = clipById(cid);
    if (!f) throw new Error('klip tidak ada');
    const { clip, session } = f;
    if (!session.source_path) throw new Error('Video sumber tidak ada');
    const info = await probeVideo(session.source_path);
    const draft = Object.assign({}, clip, body || {});
    draft.hook_clip_on = 0;
    // jendela preview [timestamp, +seconds] → segments window (port _preview_draft)
    const base = Object.assign({}, draft); base.segments = '[]'; base.hook_clip_on = 0;
    const segsFull = clipSegments(base, session.duration_s);
    const total = segsFull.reduce((a, [s, e]) => a + Math.max(0, e - s), 0);
    const secs = Math.min(120, Math.max(2, +(body.seconds || 4)));
    const at = Math.min(Math.max(0, +(body.timestamp || 0)), Math.max(0, total - secs));
    const win = [], acc0 = [0];
    let acc = 0;
    for (const [ss, se] of segsFull) {
      const d = Math.max(0, se - ss);
      const a = Math.max(at, acc) - acc, b = Math.min(at + secs, acc + d) - acc;
      if (b - a >= 0.4) win.push({ s: Math.round((ss + a) * 1000) / 1000, e: Math.round((ss + b) * 1000) / 1000, note: 'preview' });
      acc += d;
      if (acc >= at + secs) break;
    }
    if (!win.length && segsFull.length) {
      const [ss, se] = segsFull[0];
      win.push({ s: ss, e: Math.min(se, ss + secs), note: 'preview' });
    }
    draft.segments = JSON.stringify(win);
    draft.resolution = '540p';
    const styleRow = await styleById(clip.caption_style_id);
    const tr = S.transcripts[session.id] || { words: [] };
    const sig = JSON.stringify({ f: draft.format, fo: draft.format_options, sub: draft.subtitle_on,
      at: Math.round(at * 10) / 10, win, cs: draft.caption_style_id, ts: Date.now() });
    const name = 'pv_' + cid.slice(-6) + '_' + Math.abs(hash(sig)) + '.mp4';
    const out = DIRS.exportsDir + '/preview/' + name;
    await FS.mkdir({ path: 'exports/preview', directory: 'DATA', recursive: true }).catch(() => { });
    // cache sederhana: render ulang selalu (preview 540p cepat); TODO: hash-cache
    const job = { pct: 0, stage: 'render', detail: 'Preview 540p' };
    S.jobs['pv' + cid] = job; save();
    try {
      await renderClip(session.source_path, info, draft, tr.words || [], {
        resolution: '540p', style: styleRow,
        subtitleOn: !!draft.subtitle_on,
        outPath: out, tag: 'pv' + cid.slice(-6),
      });
      job.done = true; job.ok = true; job.pct = 100;
    } catch (e) {
      job.done = true; job.ok = false; job.detail = String(e.message || e);
      throw e;
    } finally { save(); }
    return { url: '/preview-media/' + name };
  }

  function hash(str) {
    let h = 0;
    for (let i = 0; i < str.length; i++) { h = ((h << 5) - h + str.charCodeAt(i)) | 0; }
    return h;
  }

  function clipPatch(cid, body) {
    const f = clipById(cid);
    if (!f) throw new Error('klip tidak ada');
    const { clip } = f;
    const allowed = ['caption_style_id', 'caption_overrides', 'title_overlay', 'hook_clip_on',
      'peak_s', 'segments', 'hook_title', 'manual_title', 'upload_title', 'upload_desc',
      'upload_tags', 'face_tracking', 'format', 'subtitle_on', 'resolution', 'gaming_split',
      'gaming_crop', 'format_options', 'start_s', 'end_s', 'hook_seconds', 'hook_transition',
      'hook_sound', 'source_channel', 'sub_lang'];
    for (const k of allowed) {
      if (body[k] === undefined) continue;
      let v = body[k];
      if (k === 'caption_overrides' || k === 'gaming_crop' || k === 'format_options' || k === 'segments') {
        v = typeof v === 'string' ? v : JSON.stringify(v);
      }
      if (k === 'face_tracking' || k === 'subtitle_on' || k === 'title_overlay' || k === 'hook_clip_on') v = v ? 1 : 0;
      clip[k] = v;
    }
    clip.updated_at = now();
    save();
    return clip;
  }

  function clipRender(cid, body) {
    const f = clipById(cid);
    if (!f) throw new Error('klip tidak ada');
    const { clip, session } = f;
    const jobKey = 'r' + cid;
    if (S.jobs[jobKey] && !S.jobs[jobKey].done) throw new Error('Render sedang berjalan.');
    const job = { pct: 0, stage: 'render', detail: 'Menyiapkan', done: false, ok: null, out: null };
    S.jobs[jobKey] = job;
    clip.status = 'rendering'; clip.updated_at = now(); save();
    (async () => {
      try {
        if (!session.source_path) throw new Error('Video sumber tidak ada');
        const info = await probeVideo(session.source_path);
        const tr = S.transcripts[session.id] || { words: [] };
        const styleRow = await styleById(clip.caption_style_id);
        const dir = DIRS.exportsDir + '/' + session.id;
        await FS.mkdir({ path: 'exports/' + session.id, directory: 'DATA', recursive: true }).catch(() => { });
        const out = dir + '/' + clip.id + '.mp4';
        job.detail = 'Render ' + (clip.format || 'original');
        await renderClip(session.source_path, info, clip, tr.words || [], {
          style: styleRow, outPath: out, tag: jobKey,
          onStats: (st) => { job.pct = Math.min(99, Math.round((st.time || 0))); job.detail = 'Render ' + Math.round(st.time || 0) + 's'; },
        });
        clip.output_path = out;
        clip.status = 'done';
        job.done = true; job.ok = true; job.pct = 100; job.out = out;
        // thumbnail bila belum ada
        if (!clip.thumb_path) {
          const mid = (clipSegments(clip, session.duration_s)[0] || [0, 5])[0] + 1;
          makeThumb(session.source_path, mid, DIRS.exportsDir + '/' + clip.id + '_thumb.jpg')
            .then((p) => { clip.thumb_path = p; save(); }).catch(() => { });
        }
      } catch (e) {
        clip.status = 'failed'; clip.error = String(e && e.message || e);
        job.done = true; job.ok = false; job.detail = clip.error;
      } finally {
        clip.updated_at = now(); save();
      }
    })();
    return { ok: true };
  }

  function clipRenderStatus(cid) {
    const f = clipById(cid);
    if (!f) throw new Error('klip tidak ada');
    const { clip } = f;
    const job = S.jobs['r' + cid] || {};
    return {
      status: clip.status, percent: job.pct || 0,
      stage: job.stage || '', detail: job.detail || '',
      output_path: clip.output_path, updated_at: clip.updated_at, error: clip.error,
    };
  }

  // ---------- events polling (pengganti EventSource) ----------

  const eventCursor = {};
  function eventsSince(sid) {
    const all = S.events[sid] || [];
    const cur = eventCursor[sid] || 0;
    eventCursor[sid] = all.length;
    return all.slice(cur);
  }

  window.__apkPipeline = {
    api, resolveMediaUrl, eventsSince, load,
    clipRender, clipPreviewVideo,
  };
})();
