// Transkripsi Groq Whisper untuk APK — port backend/transcribe.py (mode groq).
// Audio diekstrak per segmen via ffmpeg-kit → mp3 16kHz mono 48kbps,
// diunggah ke Groq /audio/transcriptions (verbose_json + word timestamps).
(function () {
  'use strict';

  const CHUNK_S = 20 * 60;
  const CHUNK_S_LONG = 15 * 60;
  const AUDIO_BYTES_PER_SEC = 6000;
  const AUDIO_CHUNK_LIMIT = 20 * 1024 * 1024;
  const GROQ_STT_MODEL = 'whisper-large-v3';
  const GROQ_BASE = 'https://api.groq.com/openai/v1';

  const ID_SLANG_PROMPT =
    'Video Bahasa Indonesia gaul yang sering mencampur istilah bahasa Inggris. ' +
    'Istilah umum: gas, bestie, literally, no cap, based, slay, lowkey, highkey, ' +
    'nggak, enggak, wkwk, iyess, santuy, mager, gabut, receh, cuy, sis, anjir, ' +
    'flexing, salty, delulu, baper, rizz. ' +
    'Pertahankan kata persis seperti diucapkan apa adanya, jangan terjemahkan, ' +
    'jangan dikoreksi, dan eja istilah Inggris sesuai pelafalan aslinya.';
  const EN_SLANG_PROMPT =
    'Casual English speech often code-switched with Indonesian slang. ' +
    'Keep the original wording and spelling; do not translate or normalize.';

  const { FF, FS, DIRS, getKey, ensureDirs } = window.__apk || {};

  function chunkSeconds(duration) {
    return duration * AUDIO_BYTES_PER_SEC > AUDIO_CHUNK_LIMIT ? CHUNK_S_LONG : CHUNK_S;
  }

  let ffseq = 0;
  function ffmpeg(args, tag) {
    return new Promise((resolve, reject) => {
      const t = tag || ('tx' + (++ffseq));
      let done = false;
      const off = FF.addListener('ffmpegDone', (ev) => {
        if (ev.tag !== t || done) return;
        done = true; off.then((f) => f && f.remove());
        ev.success ? resolve(ev) : reject(new Error('ffmpeg gagal (code ' + ev.code + ')'));
      });
      FF.exec({ args, tag: t }).catch(reject);
      setTimeout(() => { if (!done) { done = true; off.then((f) => f && f.remove()); reject(new Error('ffmpeg timeout')); } }, 10 * 60 * 1000);
    });
  }

  async function extractAudio(src, out, start, dur) {
    await ffmpeg([
      '-hide_banner', '-y',
      '-ss', start.toFixed(3), '-t', dur.toFixed(3), '-i', src,
      '-map', '0:a:0', '-vn', '-ac', '1', '-ar', '16000',
      '-c:a', 'libmp3lame', '-b:a', '48k', out,
    ], 'aud' + ffseq);
  }

  async function readBase64(path) {
    // Filesystem Directory.DATA == context.filesDir → path relatif dari situ
    let rel = path;
    if (DIRS && DIRS.filesDir && path.startsWith(DIRS.filesDir)) {
      rel = path.slice(DIRS.filesDir.length).replace(/^\/+/, '');
    }
    const r = await FS.readFile({ path: rel, directory: 'DATA' });
    return r && r.data;
  }

  function b64ToBlob(b64, mime) {
    const bin = atob(b64);
    const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    return new Blob([u8], { type: mime });
  }

  async function groqChunk(path, key, language, onRetry) {
    const data = {
      model: GROQ_STT_MODEL,
      response_format: 'verbose_json',
      temperature: '0',
    };
    if (language === 'id' || language === 'en') data.language = language;
    data.prompt = language === 'en' ? EN_SLANG_PROMPT : ID_SLANG_PROMPT;
    // timestamp_granularities[] harus dikirim sebagai field array
    const fd = new FormData();
    for (const [k, v] of Object.entries(data)) fd.append(k, v);
    fd.append('timestamp_granularities[]', 'word');
    fd.append('timestamp_granularities[]', 'segment');
    const blob = b64ToBlob(await readBase64(path), 'audio/mpeg');
    const fname = path.split('/').pop() || 'audio.mp3';
    fd.append('file', blob, fname);

    const url = GROQ_BASE + '/audio/transcriptions';
    for (let attempt = 0; attempt < 4; attempt++) {
      const r = await fetch(url, {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + key },
        body: fd,
      });
      if ((r.status === 429 || r.status === 503) && attempt < 3) {
        const ra = parseFloat(r.headers.get('retry-after') || '10') || 10;
        if (onRetry) onRetry(Math.min(ra, 60));
        await new Promise((res) => setTimeout(res, Math.min(ra, 60) * 1000));
        continue;
      }
      if (r.status === 401 || r.status === 403) {
        throw new Error('API key Groq ditolak (HTTP ' + r.status + '). Periksa key di Pengaturan.');
      }
      if (r.status >= 400) {
        const txt = await r.text().catch(() => '');
        throw new Error('Transkrip Groq gagal (HTTP ' + r.status + '): ' + txt.slice(0, 300));
      }
      return r.json();
    }
    throw new Error('Transkrip Groq kena limit terus (HTTP 429/503). Coba lagi beberapa menit lagi.');
  }

  // transcribeGroq(srcPath, duration, workDir, language, onProgress)
  // → {words:[{t,s,e}], segments:[{s,e,text}], language}
  async function transcribeGroq(srcPath, duration, workDir, language, onProgress) {
    const key = getKey && getKey('groq');
    if (!key) throw new Error('API key Groq belum diisi. Buka Pengaturan, isi key Groq (gratis), lalu ulangi.');
    await ensureDirs();
    const words = [], segments = [];
    let lang = null;
    const cs = chunkSeconds(duration);
    const n = Math.max(1, Math.ceil(duration / cs));
    for (let i = 0; i < n; i++) {
      const start = i * cs;
      const dur = Math.min(cs, duration - start);
      if (dur <= 0.5) break;
      const mp3 = workDir + '/audio_' + String(i).padStart(2, '0') + '.mp3';
      if (onProgress) onProgress('transcribe', Math.round((i + 0.5) * 100 / n * 10) / 10,
        n > 1 ? `Transkrip online bagian ${i + 1} dari ${n}` : 'Transkrip online');
      await extractAudio(srcPath, mp3, start, dur);
      const res = await groqChunk(mp3, key, language,
        (w) => onProgress && onProgress('transcribe', null, `Rate limit Groq — tunggu ${w}s`));
      lang = lang || res.language;
      for (const w of res.words || []) {
        const t = String(w.word || '').trim();
        if (t) words.push({ t, s: Math.round((w.start + start) * 1000) / 1000, e: Math.round((w.end + start) * 1000) / 1000 });
      }
      for (const s of res.segments || []) {
        const txt = String(s.text || '').trim();
        if (txt) segments.push({ s: Math.round((s.start + start) * 1000) / 1000, e: Math.round((s.end + start) * 1000) / 1000, text: txt });
      }
      if (onProgress) onProgress('transcribe', Math.round((i + 1) * 100 / n * 10) / 10);
    }
    if (!words.length) throw new Error('Transkrip kosong: tidak ada ucapan yang terdeteksi di video ini.');
    return { engine: 'groq:' + GROQ_STT_MODEL, words, segments, language: lang };
  }

  window.__apkTranscribe = { transcribeGroq, extractAudio };
})();
