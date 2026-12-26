// Shim APK Crazy Upload — dimuat SEBELUM app.js.
// Menggantikan backend FastAPI dengan modul lokal (ffmpeg-kit, Groq, dll).
(function () {
  'use strict';
  const Cap = window.Capacitor;
  const FF = Cap && Cap.registerPlugin ? Cap.registerPlugin('KlipkuFfmpeg') : null;
  const FS = Cap && Cap.registerPlugin ? Cap.registerPlugin('Filesystem') : null;
  const Share = Cap && Cap.registerPlugin ? Cap.registerPlugin('Share') : null;

  const DIRS = { filesDir: '', cacheDir: '', fontsDir: '', importsDir: '', exportsDir: '' };
  const SETTINGS_KEY = 'klipku_apk_settings_v1';
  const STYLE_KEY = 'klipku_apk_styles_v1';

  // mirror backend/db.py DEFAULT_SETTINGS + config.py PROVIDERS
  const DEFAULT_SETTINGS = {
    provider: 'groq',
    model: 'llama-3.1-8b-instant',
    transcribe_mode: 'groq',
    output_dir: null,
    clip_count: 5,
    clip_duration: '30-60',
    resolution: '1080p',
    caption_style_id: 'builtin-sinema',
    whisper_model: 'small',
    watermark: { mode: 'off', text: '', position: 'tr', opacity: 0.85, size: 0.18 },
    cookies_mode: 'off',
    cookies_browser: 'firefox',
    theme: 'dark',
    welcome_seen: false,
    groq_model_order: ['qwen/qwen3.8-27b', 'openai/gpt-oss-120b', 'openai/gpt-oss-20b', 'allam-2-7b'],
    title_examples: '',
    meta: { page_id: '', ig_id: '', access_token: '' },
    schedule_presets: [],
    whisper: {
      tiny: { installed: false }, base: { installed: false },
      small: { installed: false }, medium: { installed: false }, large: { installed: false },
    },
  };
  const PROVIDERS = {
    groq: {
      label: 'Groq',
      base: 'https://api.groq.com/openai/v1',
      models: ['llama-3.1-8b-instant', 'llama-3.3-70b-versatile', 'openai/gpt-oss-120b', 'openai/gpt-oss-20b'],
      key_url: 'https://console.groq.com/keys',
    },
    openrouter: {
      label: 'OpenRouter',
      base: 'https://openrouter.ai/api/v1',
      models: ['google/gemma-4-31b-it:free', 'openrouter/free'],
      key_url: 'https://openrouter.ai/keys',
    },
  };

  let stylesData = null;
  let customStyles = [];
  try { customStyles = JSON.parse(localStorage.getItem(STYLE_KEY) || '[]'); } catch { }

  async function ensureDirs() {
    if (DIRS.filesDir || !FF) return DIRS;
    try { Object.assign(DIRS, await FF.paths()); } catch (e) { /* abaikan */ }
    return DIRS;
  }

  function loadSettings() {
    try { return JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}'); }
    catch { return {}; }
  }
  function saveSettings(s) {
    try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(s)); } catch { }
  }

  function persistCustomStyles() {
    try { localStorage.setItem(STYLE_KEY, JSON.stringify(customStyles)); } catch { }
  }

  async function ensureStyles() {
    if (stylesData) return stylesData;
    try {
      const r = await fetch('apk-styles.json');
      stylesData = await r.json();
    } catch {
      stylesData = { styles: [], fonts: [], font_files: {}, default: null };
    }
    stylesData.styles = (stylesData.styles || []).concat(customStyles);
    return stylesData;
  }

  // ---------- pemilih file native ----------
  window.__apkPick = async function (accept) {
    if (!FF) return [];
    const a = String(accept || '');
    const mimes = /video|\.mp4|\.mov|\.mkv|\.webm|\.m4v|\.avi/i.test(a)
      ? ['video/*']
      : /image|png|jpe?g|webp/i.test(a)
      ? ['image/*']
      : /\.(ttf|otf)|font/i.test(a)
        ? ['font/ttf', 'font/otf', 'application/x-font-ttf', 'application/x-font-opentype', '*/*']
        : ['*/*'];
    try {
      const r = await FF.pickFile({ mimes });
      if (!r || r.canceled) return [];
      return [{ name: r.name, path: r.path, size: r.size, type: r.mime || '', __apkPath: true }];
    } catch (e) {
      console.warn('[apk] pickFile gagal', e);
      return [];
    }
  };

  // ---------- upload file (video impor) ----------
  window.__apkUpload = async function (kind, file, options) {
    return window.__apkApi('/web-upload/' + kind, { method: 'POST', body: { kind, file, options } });
  };

  // ---------- media URL ----------
  // path backend-style → URL yang bisa diputar WebView.
  // '/exports/x.mp4' dipetakan langsung; path virtual ('/clips/{id}/video',
  // '/sessions/{id}/source', dst.) diselesaikan lewat pipeline.resolveMediaUrl.
  const blobUrls = new Map();
  window.__apkMedia = function (path) {
    if (!path) return path;
    // path virtual → path file absolut
    try {
      if (window.__apkPipeline && window.__apkPipeline.resolveMediaUrl) {
        const abs = window.__apkPipeline.resolveMediaUrl(path);
        if (abs) {
          const key = 'abs:' + abs;
          if (blobUrls.has(key)) return blobUrls.get(key);
          const url = Cap.convertFileSrc(abs);
          blobUrls.set(key, url);
          return url;
        }
      }
    } catch { }
    const m = String(path).match(/^\/(exports|imports|captures)\/(.+)$/);
    if (!m) return path;
    const key = m[1] + '/' + decodeURIComponent(m[2]).split('?')[0];
    if (blobUrls.has(key)) return blobUrls.get(key);
    // convertFileSrc memetakan path file native → URL webview
    const abs = DIRS[m[1] === 'exports' ? 'exportsDir' : 'importsDir']
      ? (m[1] === 'exports' ? DIRS.exportsDir : DIRS.importsDir) + '/' + decodeURIComponent(m[2]).split('?')[0]
      : null;
    if (!abs) return path;
    try {
      const url = Cap.convertFileSrc(abs);
      blobUrls.set(key, url);
      return url;
    } catch {
      return path;
    }
  };

  // ---------- API shim ----------
  const notYet = (what) => { throw new Error((what || 'Fitur ini') + ' belum tersedia di APK (dalam pengembangan).'); };

  window.__apkApi = async function (path, { method = 'GET', body } = {}) {
    const p = String(path).split('?')[0];
    method = String(method).toUpperCase();

    // health & status
    if (p === '/health') return { app: 'apk', ok: true, version: '0.1.0' };
    if (p === '/active') return { jobs: [], percent: 0 };
    if (p === '/ready') return { ok: true, missing: [] };

    // settings
    if (p === '/settings' && method === 'GET') {
      const stored = loadSettings();
      const { _keys, ...rest } = stored;
      const settings = Object.assign({}, DEFAULT_SETTINGS, rest);
      settings.output_dir_effective = settings.output_dir || DIRS.exportsDir || '';
      const keys = {};
      for (const k of Object.keys(PROVIDERS)) keys[k] = !!(_keys && _keys[k]);
      return { settings, keys, providers: PROVIDERS };
    }
    if (p === '/settings' && (method === 'PUT' || method === 'POST')) {
      const stored = loadSettings();
      const patch = (body && body.settings) || body || {};
      delete patch._keys;
      Object.assign(stored, patch);
      saveSettings(stored);
      const { _keys, ...rest } = stored;
      const settings = Object.assign({}, DEFAULT_SETTINGS, rest);
      settings.output_dir_effective = settings.output_dir || DIRS.exportsDir || '';
      const keys = {};
      for (const k of Object.keys(PROVIDERS)) keys[k] = !!(_keys && _keys[k]);
      return { ok: true, settings, keys, providers: PROVIDERS };
    }
    const km = p.match(/^\/settings\/keys\/([^/]+)$/);
    if (km && method === 'PUT') {
      const prov = decodeURIComponent(km[1]);
      if (!PROVIDERS[prov]) throw new Error('provider tidak dikenal');
      const stored = loadSettings();
      stored._keys = stored._keys || {};
      const val = (body && body.key || '').trim();
      if (val) stored._keys[prov] = val; else delete stored._keys[prov];
      saveSettings(stored);
      const keys = {};
      for (const k of Object.keys(PROVIDERS)) keys[k] = !!(stored._keys && stored._keys[k]);
      return { ok: true, keys };
    }
    if (p === '/settings/cookies') return { ok: true };

    // caption styles (preset bawaan — port dari backend/styles.py)
    if (p === '/caption-styles' && method === 'GET') return ensureStyles();
    if (p === '/caption-styles' && method === 'POST') {
      const row = Object.assign({ id: 'custom-' + Date.now(), builtin: 0 }, body || {});
      customStyles.push(row); persistCustomStyles();
      const sd = await ensureStyles();
      return row;
    }
    if (p.startsWith('/caption-styles/') && method === 'PUT') {
      const id = decodeURIComponent(p.split('/').pop());
      const row = customStyles.find((x) => x.id === id);
      if (row) { Object.assign(row, body || {}); persistCustomStyles(); }
      return row || {};
    }
    if (p.startsWith('/caption-styles/') && method === 'DELETE') {
      const id = decodeURIComponent(p.split('/').pop());
      customStyles = customStyles.filter((x) => x.id !== id);
      persistCustomStyles();
      return { ok: true };
    }

    // fonts
    if (p === '/fonts') return { fonts: (await ensureStyles()).fonts };

    // recent links (tidak ada backend → selalu kosong)
    if (p === '/videos/recent-links' && method === 'GET') return { links: [] };
    if (p === '/videos/recent-links/dismiss') return { ok: true };
    if (p === '/videos/check-history') return { exists: false };
    if (p === '/videos/recent-links') return { links: [] };

    // template universal — belum diport
    if (p === '/templates/universal') return { templates: [] };

    // upload file
    if (p.startsWith('/web-upload/')) {
      const kind = p.split('/').pop();
      const f = body && body.file;
      if (kind === 'video' || kind === 'audio') {
        if (!f || !f.__apkPath) throw new Error('File video tidak ditemukan.');
        const opts = Object.assign({}, (body && body.options) || {});
        opts.file_path = f;
        if (window.__apkPipeline) return window.__apkPipeline.api('/sessions', { method: 'POST', body: opts });
        notYet('Import video');
      }
      // asset (thumbnail/font/template) & font — kembalikan path absolut hasil pick
      if (f && f.__apkPath) return { path: f.path, name: f.name, size: f.size, type: f.type || '' };
      notYet('Upload file');
    }

    // delegasikan sisanya ke pipeline lokal (sessions, clips, render, dst.)
    if (window.__apkPipeline && window.__apkPipeline.api) {
      return window.__apkPipeline.api(path, { method, body });
    }

    notYet('Endpoint ' + method + ' ' + p);
  };

  // ---------- boot ----------
  window.__apkBoot = async function () {
    await ensureDirs();
    try { await ensureStyles(); } catch { }
    try { FF && FF.setupFonts && FF.setupFonts(); } catch { }
  };

  // helper global untuk modul apk/*
  window.__apk = {
    FF, FS, Share, DIRS, PROVIDERS,
    ensureDirs, loadSettings, saveSettings, ensureStyles,
    getKey: (prov) => {
      const s = loadSettings();
      return (s._keys && s._keys[prov]) || '';
    },
    notYet,
  };
})();
