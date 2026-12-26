// Crazy Upload UI (tanpa framework).
const $ = (id) => document.getElementById(id);
const isWeb = !window.klipku;
// Mode APK Android (Capacitor): backend FastAPI tidak ada — API dirutekan
// ke shim lokal window.__apkApi, dan fitur jadwal/auto-upload disembunyikan.
const IS_APK = !!(window.Capacitor && window.Capacitor.isNativePlatform && window.Capacitor.isNativePlatform());
if (IS_APK) {
  document.querySelector('.nav[data-view="schedule"]')?.remove();
  document.querySelector('#st-tabs .tab-btn[data-sttab="social"]')?.remove();
  document.querySelector('[data-stpane="social"]')?.remove();
}
const K = window.klipku || {
  backendInfo: async () => {
    const res = await fetch('/web-info');
    if (!res.ok) throw new Error('Mesin web gagal dihubungi.');
    return res.json();
  },
  openExternal: (url) => window.open(url, '_blank', 'noopener,noreferrer'),
  pickVideo: () => pickBrowserFile('.mp4,.mov,.mkv,.webm,.m4v,.avi'),
  pickImage: () => pickBrowserFile('.png,.jpg,.jpeg,.webp'),
  pickImages: () => pickBrowserFiles('.png,.jpg,.jpeg,.webp'),
  pickFonts: () => pickBrowserFiles('.ttf,.otf'),
  pathForFile: (file) => file,
};

// Konfigurasi Kreator untuk layar awal & tombol "Dukung Kreator".
const CREATOR = {
  youtubeHandle: '@klipku.studio',
  youtubeUrl: 'https://www.youtube.com/channel/UC_OhI-HCZ65iOma2utL3B7A?sub_confirmation=1',
  saweriaUrl: 'https://saweria.co/rayacill',
};

let B = null; // { url, token }
let APP_VERSION = '';
let filePath = null;
let submitting = false;
let current = null; // id sesi yang sedang dibuka
let es = null; // EventSource progres
let settingsCache = null;
let ready = { ok: false, missing: [] };

const FORMAT_LABEL = { face916: 'Face 9:16', gaming916: 'Gaming', blurbg916: 'Blur BG', template916: 'Template Frame', square: 'Square', landscape: 'Landscape', original: 'Asli' };
const STAGES = ['fetch', 'transcribe', 'detect', 'fetch_clips', 'render'];
const STAGE_LABEL = { queued: 'Menunggu antrian', fetch: 'Ambil video', transcribe: 'Transkrip', detect: 'Cari momen', fetch_clips: 'Unduh potongan klip', render: 'Render', done: 'Selesai', error: 'Gagal', cancelled: 'Dibatalkan' };
// bobot tiap tahap terhadap total progres (render paling lama)
const WEIGHT = { fetch: 0.15, transcribe: 0.30, detect: 0.10, fetch_clips: 0.15, render: 0.30 };
// alur video-penuh tanpa tahap fetch_clips — bobotnya dialihkan ke render
const STAGES_NOFC = ['fetch', 'transcribe', 'detect', 'render'];
const WEIGHT_NOFC = { fetch: 0.15, transcribe: 0.30, detect: 0.10, render: 0.45 };
const RUNNING = ['queued', 'fetch', 'transcribe', 'detect', 'fetch_clips', 'render'];

// ---------- util ----------

async function api(path, { method = 'GET', body } = {}) {
  if (IS_APK) {
    if (!window.__apkApi) throw new Error('Mesin lokal APK belum siap.');
    return window.__apkApi(path, { method, body });
  }
  const res = await fetch(B.url + path, {
    method,
    headers: { 'X-Klipku-Token': B.token, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
  return data;
}
const media = (path) => IS_APK
  ? (window.__apkMedia ? window.__apkMedia(path) : path)
  : `${B.url}${path}${path.includes('?') ? '&' : '?'}t=${B.token}`;

// EventSource tiruan untuk APK — polling event pipeline lokal tiap 800ms.
function apkEventSource(id) {
  let closed = false, timer = null;
  const obj = {
    onmessage: null,
    close() { closed = true; clearInterval(timer); },
  };
  timer = setInterval(() => {
    if (closed || !obj.onmessage || !window.__apkPipeline) return;
    try {
      for (const ev of window.__apkPipeline.eventsSince(id) || []) {
        obj.onmessage({ data: JSON.stringify(ev) });
      }
    } catch { }
  }, 800);
  return obj;
}

function pickBrowserFile(accept) {
  return pickBrowserFiles(accept).then((f) => f[0] || null);
}

function pickBrowserFiles(accept) {
  if (IS_APK && window.__apkPick) return window.__apkPick(accept);
  return new Promise((resolve) => {
    const input = el('input', { type: 'file', accept, multiple: true });
    input.onchange = () => resolve(Array.from(input.files || []));
    input.oncancel = () => resolve([]);
    input.click();
  });
}

async function uploadFile(kind, file, options) {
  if (IS_APK && window.__apkUpload) return window.__apkUpload(kind, file, options);
  const headers = { 'X-Klipku-Token': B.token };
  if (options) headers['X-Klipku-Session'] = encodeURIComponent(JSON.stringify(options));
  const res = await fetch(`${B.url}/web-upload/${kind}?filename=${encodeURIComponent(file.name)}`, {
    method: 'POST', headers, body: file,
  });
  const result = await res.json();
  if (!res.ok) throw new Error(result.detail || `HTTP ${res.status}`);
  return result;
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $('toast');
  t.textContent = msg;
  t.className = 'toast' + (bad ? ' bad' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add('hidden'), bad ? 7000 : 3500);
}

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}

// grup tombol pilih-satu (format, durasi, dsb.)
function choice(id, onChange) {
  const box = $(id);
  const set = (v) => box.querySelectorAll('button').forEach((x) => {
    const on = x.dataset.v === v;
    x.classList.toggle('on', on);
    if (x.getAttribute('role') === 'radio' || box.getAttribute('role') === 'radiogroup') x.setAttribute('aria-checked', String(on));
  });
  box.addEventListener('click', (ev) => {
    const b = ev.target.closest('button');
    if (!b || !box.contains(b)) return;
    set(b.dataset.v);
    onChange && onChange(b.dataset.v);
  });
  return { get: () => (box.querySelector('button.on') || {}).dataset?.v, set };
}

function fmtDur(s) {
  if (!s && s !== 0) return '';
  s = Math.round(s);
  return s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
function fmtElapsed(sec) {
  sec = Math.max(0, Math.round(sec));
  const m = Math.floor(sec / 60);
  return m ? `${m} mnt ${sec % 60} dtk` : `${sec} dtk`;
}
function overallPct(stage, pct, fc = true) {
  if (stage === 'done') return 100;
  const order = fc ? STAGES : STAGES_NOFC;
  const w = fc ? WEIGHT : WEIGHT_NOFC;
  const i = order.indexOf(stage);
  if (i < 0) return 0;
  const before = order.slice(0, i).reduce((a, s) => a + w[s], 0);
  return Math.min(100, (before + w[stage] * (pct || 0) / 100) * 100);
}

// ---------- navigasi ----------

function show(view) {
  if (view === 'edit' && !EDT.sid) { toast('Pilih proyek dari halaman Hasil video dulu.'); view = 'history'; }
  document.querySelectorAll('.view').forEach((v) => v.classList.toggle('on', v.id === `view-${view}`));
  const navKey = view === 'session' || view === 'editor' ? 'history' : view;
  document.querySelectorAll('.nav').forEach((n) => {
    const on = n.dataset.view === navKey;
    n.classList.toggle('on', on);
    if (on) n.setAttribute('aria-current', 'page'); else n.removeAttribute('aria-current');
  });
  if (view !== 'session' && view !== 'editor' && es) { es.close(); es = null; }
  if (view !== 'editor') { const v = $('ed-video'); if (v) v.pause(); }
  if (view !== 'edit') pauseAllEditVideos();
  const esub = $('nav-edit-sub');
  if (esub) esub.classList.toggle('hidden', view !== 'edit');
  if (view === 'history') {
    loadHistory();
    clearInterval(HIST_TIMER);
    HIST_TIMER = setInterval(loadHistorySoft, 10000);
  } else {
    clearInterval(HIST_TIMER); HIST_TIMER = null;
  }
  if (view === 'edit') { renderEditStrip(); edtControlsSync(); edtMaybeRestore(); }
  if (view === 'schedule') { if (IS_APK) return show('create'); loadSchedule(); }
  if (view === 'settings') loadSettings();
  if (view === 'create') refreshRunNote();
  if (view === 'process') { loadProcess(); clearInterval(PROC_TIMER); PROC_TIMER = setInterval(loadProcess, 3000); }
  else {
    clearInterval(PROC_TIMER);
    clearTimeout(PROC_NEXT_TIMER); PROC_NEXT_TIMER = null; PROC_NEXT_AT = 0;
    const nx = $('proc-next'); if (nx) nx.classList.add('hidden');
  }
  document.querySelector('main').scrollTop = 0;
}
document.querySelectorAll('.nav').forEach((n) => n.addEventListener('click', () => show(n.dataset.view)));
// sub-menu section sidebar (Edit): lompat ke bagian yang bersangkutan
document.querySelectorAll('#nav-edit-sub [data-goto]').forEach((b) => {
  b.addEventListener('click', () => {
    const t = document.querySelector(b.dataset.goto);
    if (t) t.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
});

// ---------- Proses: monitor antrean render ----------

let PROC_TIMER = null;
let PROC_NEXT_AT = 0;
let PROC_NEXT_TIMER = null;

// Semua sesi selesai -> tampilkan tombol Berikutnya + hitung mundur 10 dtk ke Hasil video
function updateProcNext(allDone) {
  const box = $('proc-next');
  if (!box) return;
  clearTimeout(PROC_NEXT_TIMER);
  PROC_NEXT_TIMER = null;
  if (!allDone) { box.classList.add('hidden'); PROC_NEXT_AT = 0; return; }
  const auto = $('proc-next-auto');
  if (auto && !auto.checked) {
    // Skip otomatis: tombol tetap tampil, tidak ada hitung mundur/redirect.
    PROC_NEXT_AT = 0;
    box.classList.remove('hidden');
    const c = $('proc-next-count');
    if (c) c.textContent = '';
    return;
  }
  if (!PROC_NEXT_AT) PROC_NEXT_AT = Date.now() + 10000;
  box.classList.remove('hidden');
  const tick = () => {
    const left = Math.max(0, Math.ceil((PROC_NEXT_AT - Date.now()) / 1000));
    const c = $('proc-next-count');
    if (c) c.textContent = `Otomatis ke Hasil video dalam ${left} dtk`;
    if (left <= 0) { PROC_NEXT_AT = 0; show('history'); return; }
    PROC_NEXT_TIMER = setTimeout(tick, 500);
  };
  tick();
}
$('proc-next-btn')?.addEventListener('click', () => {
  PROC_NEXT_AT = 0;
  clearTimeout(PROC_NEXT_TIMER);
  show('history');
});
{
  const auto = $('proc-next-auto');
  if (auto) {
    auto.checked = localStorage.getItem('klipku_proc_auto') !== '0';
    auto.addEventListener('change', () => {
      localStorage.setItem('klipku_proc_auto', auto.checked ? '1' : '0');
      PROC_NEXT_AT = 0; // reset hitung mundur agar langsung berlaku
    });
  }
}
const PROC_STAGE_LABEL = {
  queued: 'Antre', fetch: 'Ambil video', transcribe: 'Transkrip', detect: 'Cari momen',
  fetch_clips: 'Unduh potongan klip', render: 'Render', done: 'Selesai', error: 'Gagal', cancelled: 'Dibatalkan',
};

let PROC_SID = null; // sesi yang sedang dipantau di panel "Proses berjalan"

function syncProcProgress(d) {
  // Tampilkan sesi berjalan/terbaru di panel progress halaman Proses.
  const p = d.progress || {};
  PROC_SID = d.id;
  RUN.stage = p.stage || d.stage || 'queued';
  RUN.pct = p.pct || 0;
  RUN.detail = p.detail || '';
  RUN.start = RUN.start || (d.created_at ? new Date(d.created_at).getTime() / 1000 : null);
  if (RUNNING.includes(RUN.stage)) {
    RUN.end = null;
  } else if (!RUN.end) {
    // Terminal (done/gagal/batal): bekukan waktu di updated_at sesi —
    // tanpa ini timer terus berjalan walau proses sudah 100%.
    RUN.end = d.updated_at ? new Date(d.updated_at).getTime() / 1000 : Date.now() / 1000;
  }
  drawProgress(d);
  // Log teknis: muat sekali per sesi
  const pre = $('s-log');
  if (pre && pre.dataset.sid !== d.id) {
    pre.dataset.sid = d.id;
    pre.textContent = '';
    api(`/sessions/${d.id}/logs`).then((r) => {
      if (PROC_SID === d.id) pre.textContent = (r.logs || []).join('\n');
    }).catch(() => {});
  }
}

async function loadProcess() {
  const box = $('proc-active');
  const list = $('proc-list');
  const live = $('proc-live');
  if (!box || !list) return;
  try {
    const sessions = await api('/sessions?limit=30');
    const rows = (sessions.sessions || sessions || []).slice(0, 30);
    const details = [];
    for (const s of rows) {
      try { details.push(await api(`/sessions/${s.id}`)); } catch { details.push(s); }
    }
    box.innerHTML = '';
    list.innerHTML = '';
    if (live) live.classList.toggle('hidden', !details.length);
    const isRunning = (d) => {
      const st = d.stage || 'queued';
      return (d.clips || []).some((c) => ['pending', 'rendering', 'tracking'].includes(c.status)) ||
        ['queued', 'fetch', 'transcribe', 'detect', 'fetch_clips', 'render'].includes(st);
    };
    const focus = details.find(isRunning) || details[0];
    if (focus) syncProcProgress(focus);
    const allDone = details.length > 0 && !details.some(isRunning);
    updateProcNext(allDone);
    const nxTitle = $('proc-next-title');
    if (nxTitle) {
      const last = details[0];
      nxTitle.textContent = allDone && last
        ? `Terakhir diproses: ${last.title || last.source_url || last.source_path || '-'}`
        : '';
    }
    if (window.klipku) klipku.setPowerSave(details.some(isRunning));
    for (const d of details) {
      const clips = d.clips || [];
      const stage = d.stage || d.status || 'queued';
      const running = clips.some((c) => ['pending', 'rendering', 'tracking'].includes(c.status)) ||
        ['queued', 'fetch', 'transcribe', 'detect', 'fetch_clips', 'render'].includes(stage);
      autoNotifyCheck(d);
      const card = el('div', { class: 'proc-card' });
      const head = el('div', { class: 'pc-head' });
      head.append(
        el('span', { class: 'pc-title', title: d.source_url || d.source_path || '' },
          d.title || d.source_url || d.source_path || 'Sesi'),
        el('span', { class: `st-chip st-${stage}` }, PROC_STAGE_LABEL[stage] || stage || '?'),
      );
      card.append(head);
      if (d.auto_summary) {
        const sm = d.auto_summary;
        card.append(el('div', { class: 'hint mt-s' },
          `Otomatis: ${sm.ready} siap upload · ${sm.review} perlu dicek · ${sm.failed} gagal` +
          (sm.fail_reasons && sm.fail_reasons.length ? ` — ${sm.fail_reasons[0]}` : '')));
      }
      const prog = d.progress;
      const stagePct = prog && prog.pct != null ? prog.pct : null;
      // persen keseluruhan: 0% saat mulai download, 100% saat semua klip selesai render
      const fcCard = d.fc_used !== false;
      const ovCard = overallPct(stage, stagePct || 0, fcCard);
      if (running) {
        card.append(el('div', { class: 'pc-prog' },
          el('span', { class: 'pc-prog-t' }, (prog && prog.detail) || PROC_STAGE_LABEL[stage] || stage),
          el('span', { class: 'pc-prog-p' }, `${Math.floor(ovCard)}%`)));
        const bar = el('div', { class: 'meter big mt-s' },
          el('span', { style: `width:${Math.min(100, ovCard)}%` }));
        card.append(bar);
      }
      // Aksi per kartu: Batalkan + Log teknis
      const acts = el('div', { class: 'pc-acts' });
      if (running) {
        acts.append(el('button', {
          class: 'danger xs', type: 'button',
          onclick: async () => {
            try { await api(`/sessions/${d.id}/cancel`, { method: 'POST' }); toast('Membatalkan…'); loadProcess(); }
            catch (e) { toast(e.message, true); }
          },
        }, 'Batalkan'));
      }
      const logDet = el('details', { class: 'log' });
      const logSum = el('summary', { class: 'hint' }, 'Log teknis');
      const logPre = el('pre', {});
      logDet.append(logSum, logPre);
      logSum.onclick = async (ev) => {
        ev.preventDefault();
        if (logPre.dataset.loaded) { logDet.open = !logDet.open; return; }
        try {
          const r = await api(`/sessions/${d.id}/logs`);
          logPre.textContent = (r.logs || []).join('\n') || '(belum ada log)';
          logPre.dataset.loaded = '1';
        } catch { logPre.textContent = 'Gagal memuat log.'; }
        logDet.open = true;
      };
      acts.append(logDet);
      card.append(acts);
      for (const c of clips) {
        const row = el('div', { class: 'pc-clip' });
        const stLabel = { pending: 'Antre', tracking: 'Analisis', rendering: 'Render', done: 'Selesai', failed: 'Gagal', skipped: 'Dilewati', cancelled: 'Batal' }[c.status] || c.status;
        row.append(
          el('span', { class: `st-chip st-${c.status === 'done' ? 'done' : c.status === 'failed' ? 'failed' : 'running'}` }, `#${c.rank} ${stLabel}`),
          el('span', { class: 'grow' }, c.hook_title || c.reason || ''),
        );
        if (c.status === 'done' && c.output_path) {
          const open = el('button', { class: 'ghost xs', onclick: () => openSession(d.id) }, 'Buka');
          row.append(open);
        } else if (c.status === 'failed') {
          const retry = el('button', { class: 'ghost xs', onclick: async () => {
            try { await api(`/clips/${c.id}/render`, { method: 'POST' }); toast('Render diulang.'); loadProcess(); }
            catch (e) { toast(e.message, true); }
          } }, 'Coba Lagi');
          row.append(retry);
          if (c.error) row.append(el('span', { class: 'hint' }, String(c.error).slice(0, 80)));
        }
        card.append(row);
      }
      list.append(card);
    }
    if (!list.children.length) list.append(el('p', { class: 'hint' }, 'Belum ada proses.'));
  } catch (e) {
    list.innerHTML = '';
    list.append(el('p', { class: 'hint' }, `Gagal memuat: ${e.message}`));
  }
}

// ---------- 1. sumber ----------

function parseUrlLines() {
  const seen = new Set();
  const out = [];
  for (const raw of ($('url').value || '').split(/\r?\n/)) {
    const s = raw.trim();
    if (s && !seen.has(s)) {
      seen.add(s);
      out.push(s);
    }
  }
  return out;
}

function updateMultilinkUi() {
  const links = parseUrlLines();
  const badge = $('multilink-badge');
  if (badge) {
    const multi = links.length > 1 && !filePath;
    badge.classList.toggle('hidden', !multi);
    if (multi) {
      badge.textContent = links.length > 10
        ? `⚠ ${links.length} / 10 link — maksimal 10 link per sesi, kelebihan akan ditolak`
        : `🔗 ${links.length} / 10 link siap diproses · tiap link jadi kartu progres sendiri di halaman Proses`;
    }
  }
  updateMoreSummary();
}

function setFile(p) {
  filePath = p;
  const name = p ? (isWeb ? p.name : p.split(/[\\/]/).pop()) : '';
  $('drop').classList.toggle('has-file', !!p);
  $('file-chip').classList.toggle('hidden', !p);
  $('source-alt').classList.toggle('hidden', !!p);
  $('file-name').textContent = name;
  $('file-name').title = isWeb ? name : p || '';
  if (p) { $('url').value = ''; hideDupBanner(); }
  updateMultilinkUi();
  updateRunButton();
}
$('pick').onclick = async () => { const p = await K.pickVideo(); if (p) setFile(p); };
$('clear-file').onclick = () => { setFile(null); $('url').focus(); };

// Tombol Paste: baca clipboard sistem (Electron bridge dulu, navigator.clipboard fallback)
$('paste').onclick = async () => {
  let text = '';
  try { text = (await window.klipku?.readClipboard?.()) || ''; } catch { /* abaikan */ }
  if (!text) {
    try { text = await navigator.clipboard.readText(); } catch { /* abaikan */ }
  }
  text = (text || '').trim();
  if (!text) { toast('Clipboard kosong atau tidak bisa diakses.'); return; }
  // gabung baris lama + baru, buang baris kosong & duplikat, jaga urutan
  const seen = new Set();
  const lines = [];
  for (const raw of ($('url').value + '\n' + text).split(/\r?\n/)) {
    const s = raw.trim();
    if (s && !seen.has(s)) { seen.add(s); lines.push(s); }
  }
  $('url').value = lines.join('\n');
  $('url').dispatchEvent(new Event('input', { bubbles: true }));
  toast(lines.length > 10
    ? `Link ditempel — ${lines.length} link terdeteksi (maksimal 10 per sesi).`
    : 'Link ditempel dari clipboard.');
};

// Tombol Clear kecil: kosongkan kotak link
$('clear-url').onclick = () => {
  $('url').value = '';
  $('url').dispatchEvent(new Event('input', { bubbles: true }));
  $('url').focus();
};
$('url').addEventListener('input', () => {
  $('clear-url')?.classList.toggle('hidden', !$('url').value.trim());
  if ($('url').value.trim()) setFile(null);
  else updateMultilinkUi();
  updateRunButton();
  schedulePreview();
});

// ---------- Riwayat Link Tersimpan (quick-pick) ----------
const DISMISSED_KEY = 'cu_dismissed_links';
function dismissedLinks() {
  try { return new Set(JSON.parse(localStorage.getItem(DISMISSED_KEY) || '[]')); }
  catch { return new Set(); }
}
function dismissLinkLocal(url) {
  const s = dismissedLinks();
  s.add(url);
  localStorage.setItem(DISMISSED_KEY, JSON.stringify([...s].slice(-300)));
}
async function loadRecentLinks() {
  const box = $('recent-links'), row = $('recent-links-row');
  if (!box || !row) return;
  try {
    const r = await api('/videos/recent-links');
    const dis = dismissedLinks();
    const links = (r.links || []).filter((l) => !dis.has(l.url));
    if (!links.length) { box.classList.add('hidden'); return; }
    box.classList.remove('hidden');
    row.innerHTML = '';
    links.forEach((l) => {
      const b = el('div', { class: 'recent-chip', title: l.url },
        el('span', { class: 'rc-title' }, l.title || l.url),
        el('span', { class: `rc-tag${l.cached ? ' ok' : ''}` }, l.cached ? 'cache' : 'link'),
        el('button', { class: 'rc-del', type: 'button', title: 'Hapus dari riwayat' }, '✕'));
      b.onclick = () => {
        $('url').value = l.url;
        $('url').dispatchEvent(new Event('input', { bubbles: true }));
        toast(l.cached
          ? 'Link cache dipakai — video akan diambil dari cache lokal tanpa download ulang.'
          : 'Link dipakai dari riwayat.');
      };
      b.querySelector('.rc-del').onclick = async (ev) => {
        ev.stopPropagation();
        dismissLinkLocal(l.url);
        try { await api('/videos/recent-links/dismiss', { url: l.url }); } catch { /* biarkan tersembunyi via localStorage */ }
        b.remove();
        if (!row.children.length) box.classList.add('hidden');
        toast('Link dihapus dari riwayat.');
      };
      row.append(b);
    });
  } catch { /* endpoint belum siap — biarkan tersembunyi */ }
}

// ---------- 2. Pratinjau instan (metadata ringan via /preview) ----------

let pvTimer = null;
let pvSeq = 0;
let dupInfo = null; // {url, session_id, title, date, clips} bila link sudah pernah diproses
function schedulePreview() {
  clearTimeout(pvTimer);
  pvTimer = setTimeout(fetchPreview, 900);
}

function dupMessage(d) {
  const tgl = d.date ? new Date(d.date).toLocaleDateString('id-ID', { day: 'numeric', month: 'long', year: 'numeric' }) : '';
  return `Video ini sudah pernah berhasil diproses menjadi ${d.clips} potongan video momen${tgl ? ` pada ${tgl}` : ''} dan tersimpan di Hasil video. Apakah Anda tetap ingin memproses/mengunduhnya lagi?`;
}

function showDupBanner(d) {
  const box = $('pv-dup');
  if (!box) return;
  $('pv-dup-msg').textContent = dupMessage(d);
  box.classList.remove('hidden');
}
function hideDupBanner() {
  dupInfo = null;
  const box = $('pv-dup');
  if (box) box.classList.add('hidden');
}

async function checkVideoHistory(u) {
  dupInfo = null;
  hideDupBanner();
  if (!u.toLowerCase().startsWith('http')) return;
  try {
    const d = await api(`/videos/check-history?url=${encodeURIComponent(u)}`);
    if (d && d.found) {
      dupInfo = { url: u, session_id: d.session_id, title: d.title, date: d.date, clips: d.clips };
      showDupBanner(dupInfo);
    }
  } catch { /* abaikan — cek riwayat opsional */ }
}
let pvItems = [];   // metadata semua link yang sedang ditampilkan
let pvActive = 0;   // indeks kartu yang aktif (disinkron ke Template Tumbnail)

function fmtDurClock(d) {
  return d ? `${Math.floor(d / 60)}:${String(Math.round(d % 60)).padStart(2, '0')}` : '';
}

async function fetchPreview() {
  const urls = parseUrlLines().filter((u) => u.toLowerCase().startsWith('http')).slice(0, 10);
  const body = $('pv-body'), hint = $('pv-hint'), cnt = $('pv-count');
  const seq = ++pvSeq;
  if (!urls.length) {
    body.classList.add('hidden');
    if (cnt) cnt.textContent = '';
    hint.textContent = 'Tempel link untuk melihat detail video.';
    checkVideoHistory('');
    pvItems = [];
    return;
  }
  checkVideoHistory(urls[0]); // banner duplikat cukup untuk link pertama
  hint.textContent = urls.length > 1 ? `Mengambil info ${urls.length} video…` : 'Mengambil info video…';
  // peta cache dari riwayat (untuk lencana CACHE per kartu)
  const cachedMap = {};
  try {
    const r = await api('/videos/recent-links');
    (r.links || []).forEach((l) => { cachedMap[l.url] = !!l.cached; });
  } catch { /* opsional */ }
  // metadata semua link diambil paralel
  const results = await Promise.all(urls.map(async (u) => {
    let m = null;
    try { m = await api(`/preview?url=${encodeURIComponent(u)}`); }
    catch { m = await oembedFallback(u); }
    let dup = false;
    try {
      const d = await api(`/videos/check-history?url=${encodeURIComponent(u)}`);
      dup = !!(d && d.found);
    } catch { /* abaikan */ }
    return { url: u, meta: m, dup, cached: !!cachedMap[u] };
  }));
  if (seq !== pvSeq) return;
  pvItems = results;
  pvActive = 0;
  renderPvCards();
  hint.textContent = 'Pratinjau metadata — belum ada render.';
}

function renderPvCards() {
  const body = $('pv-body'), single = $('pv-single'), grid = $('pv-grid');
  const multi = pvItems.length > 1;
  body.classList.remove('hidden');
  body.classList.toggle('multi', multi);
  single.classList.toggle('hidden', multi);
  grid.classList.toggle('hidden', !multi);
  grid.innerHTML = '';
  const cnt = $('pv-count');
  if (cnt) cnt.textContent = pvItems.length ? `Pratinjau ${pvItems.length} / 10 video` : '';
  if (!multi) {
    const it = pvItems[0];
    if (!it || !it.meta) {
      body.classList.add('hidden');
      $('pv-hint').textContent = 'Pratinjau belum tersedia untuk link ini — judul & detail tetap bisa diproses.';
      return;
    }
    $('pv-title').textContent = it.meta.title || '(tanpa judul)';
    $('pv-channel').textContent = it.meta.channel || '';
    $('pv-dur').textContent = fmtDurClock(it.meta.duration);
    showPreviewThumb(it.url, it.meta.thumbnail);
    pvActive = 0;
    drawUniPreview();
    return;
  }
  pvItems.forEach((it, i) => {
    const m = it.meta || {};
    const img = el('img', {
      alt: '', referrerpolicy: 'no-referrer',
      style: 'width: 120px !important; height: 68px !important; max-width: none !important; object-fit: cover; display: block;',
    });
    const card = el('div', {
      class: 'pv-card', role: 'button', tabindex: '0',
      style: 'display: flex; flex-direction: row; align-items: center; gap: 10px;',
    },
      el('div', {
        class: 'pv-card-media',
        style: 'flex: 0 0 120px; width: 120px; height: 68px; min-width: 120px; max-width: 120px; border-radius: 6px; overflow: hidden; position: relative;',
      },
        el('span', { class: 'pv-num' }, `#${i + 1}`),
        img,
        fmtDurClock(m.duration) ? el('span', { class: 'pv-durb' }, fmtDurClock(m.duration)) : null),
      el('div', {
        class: 'pv-card-info',
        style: 'flex: 1; min-width: 0; overflow: hidden;',
      },
        el('b', { class: 'pv-card-title' }, m.title || '(tanpa judul)'),
        el('span', { class: 'hint' }, m.channel || '—'),
        el('span', { class: `pv-st${it.dup ? ' warn' : it.cached ? ' ok' : ''}` },
          it.dup ? 'Pernah diproses' : it.cached ? 'Cache' : 'Siap')));
    const pick = () => activatePvCard(i);
    card.onclick = pick;
    card.onkeydown = (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); } };
    grid.append(card);
    bindThumbChain(img, it.url, m.thumbnail);
  });
  activatePvCard(Math.min(pvActive, pvItems.length - 1));
}

// Klik kartu → jadikan sumber aktif untuk kanvas Template Tumbnail
function activatePvCard(i) {
  if (!pvItems.length) return;
  pvActive = Math.max(0, Math.min(i, pvItems.length - 1));
  const it = pvItems[pvActive];
  const m = it.meta || {};
  document.querySelectorAll('#pv-grid .pv-card').forEach((c, j) => {
    c.classList.toggle('active', j === pvActive);
  });
  $('pv-title').textContent = m.title || '(tanpa judul)';
  $('pv-channel').textContent = m.channel || '';
  $('pv-dur').textContent = fmtDurClock(m.duration);
  const img = $('pv-img');
  bindThumbChain(img, it.url, m.thumbnail); // rantai fallback sama seperti kartu
  img.classList.remove('hidden');
  drawUniPreview();
}

// Rantai fallback thumbnail: maxres -> hq -> mq (YouTube) -> thumbnail metadata -> proxy backend.
function ytVideoId(u) {
  const m = (u || '').match(/(?:youtube\.com\/(?:watch\?[^ ]*v=|shorts\/|embed\/|live\/)|youtu\.be\/)([\w-]{6,})/i);
  return m ? m[1] : null;
}
function thumbChain(u, thumb) {
  const id = ytVideoId(u);
  const cands = [];
  if (id) {
    cands.push(`https://i.ytimg.com/vi/${id}/maxresdefault.jpg`,
               `https://i.ytimg.com/vi/${id}/hqdefault.jpg`,
               `https://i.ytimg.com/vi/${id}/mqdefault.jpg`);
  }
  if (thumb) cands.push(thumb);
  cands.push(media(`/video/thumbnail?url=${encodeURIComponent(u)}`));
  return [...new Set(cands)];
}
function bindThumbChain(img, u, thumb) {
  const chain = thumbChain(u, thumb);
  let i = 0;
  img.classList.remove('hidden');
  img.onerror = () => {
    i += 1;
    if (i < chain.length) img.src = chain[i];
    else { img.classList.add('hidden'); img.onerror = null; }
  };
  img.src = chain[0];
}
function showPreviewThumb(u, thumb) {
  bindThumbChain($('pv-img'), u, thumb);
}

// Fallback pratinjau tanpa backend: YouTube oEmbed -> noembed.com
async function oembedFallback(u) {
  const isYt = /youtube\.com|youtu\.be/i.test(u);
  try {
    if (isYt) {
      const r = await fetch(`https://www.youtube.com/oembed?url=${encodeURIComponent(u)}&format=json`);
      if (r.ok) {
        const d = await r.json();
        return { title: d.title, channel: d.author_name, thumbnail: d.thumbnail_url, duration: null };
      }
    }
    const r2 = await fetch(`https://noembed.com/embed?url=${encodeURIComponent(u)}`);
    if (r2.ok) {
      const d = await r2.json();
      if (d && d.title) {
        return { title: d.title, channel: d.author_name || '', thumbnail: d.thumbnail_url || '', duration: null };
      }
    }
  } catch { /* abaikan */ }
  return null;
}
const drop = $('drop');
['dragenter', 'dragover'].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.add('over'); }));
['dragleave', 'drop'].forEach((e) => drop.addEventListener(e, () => drop.classList.remove('over')));
drop.addEventListener('drop', (ev) => {
  ev.preventDefault();
  const f = ev.dataTransfer.files[0];
  if (!f) return;
  if (!/\.(mp4|mov|mkv|webm|m4v|avi)$/i.test(f.name)) return toast('Format file belum didukung. Pakai MP4, MOV, MKV, atau WEBM.', true);
  setFile(K.pathForFile(f));
});
['dragover', 'drop'].forEach((e) => window.addEventListener(e, (ev) => ev.preventDefault()));

// ---------- 2. format ----------

const FORMAT_SIZES = {
  vertical: [[720, 1280], [1080, 1920], [1440, 2560], [2160, 3840]],
  square: [[720, 720], [1080, 1080], [1440, 1440], [2160, 2160]],
  landscape: [[1280, 720], [1920, 1080], [2560, 1440], [3840, 2160]],
};

function updateResolutionLabels(format) {
  const sizes = FORMAT_SIZES[format] || FORMAT_SIZES.vertical;
  Array.from($('res').options).forEach((option, i) => {
    const label = { '2k': '2K', '4k': '4K' }[option.value] || option.value;
    option.textContent = `${label} · ${sizes[i].join('×')}`;
  });
}

const fmtChoice = choice('format', (v) => {
  $('split-box').classList.toggle('hidden', v !== 'gaming916');
  updateResolutionLabels(v);
  drawUniPreview();
});
updateResolutionLabels(fmtChoice.get());
$('split').addEventListener('input', () => {
  $('split-val').textContent = `${$('split').value}%`;
  drawUniPreview();
});

// ---------- 3. caption (preset dipilih di sini, dirender oleh renderPresets) ----------

let createStyleId = null;
$('subs').addEventListener('change', () => {
  $('create-presets').classList.toggle('dim', !$('subs').checked);
  $('sub-lang-box').classList.toggle('dim', !$('subs').checked);
});

// ---------- 4. Fokus momen: chip multi-pilih ----------

const FOCUS_ITEMS = [
  'Lucu', 'Plot Twist / Kejutan Tak Terduga', 'Emosional / Mengharukan',
  'Debat Panas / Konflik', 'Motivasi', 'Edukasi / Fakta Menarik',
  'Heboh', 'Curhat Colongan', 'Pertanyaan Pancingan',
];
const focusSel = new Set(['Lucu']); // default: chip "Lucu" aktif
(function buildFocusChips() {
  const box = $('focus-chips');
  if (!box) return;
  FOCUS_ITEMS.forEach((label) => {
    const on = focusSel.has(label);
    const b = el('button', { type: 'button', 'aria-pressed': String(on), class: on ? 'on' : '' }, label);
    b.onclick = () => {
      const on = !focusSel.has(label);
      if (on) focusSel.add(label); else focusSel.delete(label);
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', String(on));
    };
    box.append(b);
  });
})();
function focusPrompt() {
  const chips = FOCUS_ITEMS.filter((l) => focusSel.has(l));
  const note = ($('prompt') && $('prompt').value || '').trim();
  const parts = [];
  if (chips.length) parts.push(`Fokus momen: ${chips.join(', ')}`);
  if (note) parts.push(note);
  return parts.join('. ') || null;
}

// ---------- 5/6. Gaya judul & subtitle kustom ----------

function titleStyleOpts() {
  const o = {};
  // font/warna judul untuk kanvas branding & overlay viral (incl. Gaming)
  if (!['template916', 'square', 'face916', 'blurbg916', 'landscape', 'gaming916'].includes(fmtChoice.get())) return o;
  const f = $('tpl-font') && $('tpl-font').value;
  if (f) o.title_font = f;
  return o;
}
function subStyleOpts() {
  const o = {};
  const f = $('sub-font') && $('sub-font').value;
  const s = parseInt($('sub-size') && $('sub-size').value, 10);
  const c = $('sub-color') && $('sub-color').value;
  if (f) o.sub_font = f;
  if (s) o.sub_size = s;
  if (c && c !== '#FFFFFF') o.sub_color = c;
  return o;
}

// ---------- 8. Provider transkrip ----------

const trChoice = choice('trprov', () => {});

// ---------- aksi cepat per video: download / transkrip / momen ----------

const TOOL_KIND = { 'tool-full': 'full' };
let toolPoll = null;
let toolBusy = false;
let TOOL_QUEUE = [];    // antrian {kind,url} untuk multi-link
let TOOL_SUMMARY = [];  // ringkasan job yang sudah selesai
let TOOL_ALL_URLS = []; // semua link pada antrean berjalan

function toolFirstUrl() {
  const lines = parseUrlLines();
  return (lines[0] || ($('url').value || '').trim().split('\n')[0] || '').trim();
}
function fmtToolTime(s) {
  s = Math.max(0, Math.floor(s || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
function toolResultNode(st) {
  const box = el('div');
  const r = st.result;
  if (st.status === 'error') {
    box.append(el('div', { class: 'tool-err' }, `Gagal: ${st.error || 'tidak diketahui'}`));
    return box;
  }
  if (st.status === 'cancelled') {
    box.append(el('div', {}, 'Dibatalkan.'));
    return box;
  }
  if (st.status !== 'done' || !r) return box;
  if (st.kind === 'download') {
    box.append(el('div', {}, `Video tersimpan: ${r.file}`));
    box.append(el('div', { class: 'hint' }, `${r.title || ''}${r.channel ? ' · ' + r.channel : ''} · ${r.size_mb} MB`));
  } else if (st.kind === 'full') {
    box.append(el('div', {}, `Video tersimpan: ${r.file}`));
    box.append(el('div', { class: 'hint' },
      `${r.title || ''}${r.channel ? ' · ' + r.channel : ''} · ${r.size_mb} MB · ${fmtToolTime(r.duration)} · ${r.words} kata`));
    if (r.text) box.append(el('pre', { class: 'tool-text' }, r.text.slice(0, 2000)));
    box.append(el('div', {}, `Ditemukan ${r.count} momen:`));
    const ul = el('div', { class: 'tool-moments' });
    (r.moments || []).forEach((m, i) => {
      ul.append(el('div', { class: 'tool-moment' },
        `${i + 1}. ${fmtToolTime(m.start_s)}–${fmtToolTime(m.end_s)}  ${m.title || '(tanpa judul)'}${m.score != null ? `  · skor ${m.score}` : ''}`));
    });
    box.append(ul);
    box.append(el('div', { class: 'hint' }, 'Sesi klip potongan asli dibuat otomatis setelah semua link selesai.'));
  } else if (st.kind === 'transcribe') {
    box.append(el('div', {}, `Transkrip selesai: ${r.words} kata · ${fmtToolTime(r.duration)} · bahasa ${r.language || '-'}`));
    if (r.text) box.append(el('pre', { class: 'tool-text' }, r.text.slice(0, 3000)));
    box.append(el('div', { class: 'hint' }, `Tersimpan: ${r.file}`));
  } else if (st.kind === 'moments') {
    box.append(el('div', {}, `Ditemukan ${r.count} momen:`));
    const ul = el('div', { class: 'tool-moments' });
    (r.moments || []).forEach((m, i) => {
      ul.append(el('div', { class: 'tool-moment' },
        `${i + 1}. ${fmtToolTime(m.start_s)}–${fmtToolTime(m.end_s)}  ${m.title || '(tanpa judul)'}${m.score != null ? `  · skor ${m.score}` : ''}`));
    });
    box.append(ul);
  }
  return box;
}
function toolStatusNode(st) {
  const box = el('div');
  const headLabel = { download: 'Download Video', transcribe: 'Transkrip', moments: 'Deteksi Momen', full: 'Download Momen' }[st.kind] || st.kind;
  box.append(el('div', { class: 'tool-head' },
    `${headLabel} — ${st.status}${st.pct ? ` ${Math.round(st.pct)}%` : ''}`));
  if (st.status === 'running' || st.status === 'queued') {
    box.append(el('button', {
      class: 'danger sm', type: 'button', style: 'margin:6px 0',
      onclick: async (ev) => {
        ev.target.disabled = true;
        ev.target.textContent = 'Menghentikan…';
        try { await api(`/api/tools/${st.id}/cancel`, { method: 'POST' }); }
        catch (e) { toast(e.message, true); }
        // Hentikan juga antrean link berikutnya + aktifkan kembali tombol.
        TOOL_QUEUE = [];
        TOOL_ALL_URLS = [];
        document.querySelectorAll('#tool-btns button').forEach((b) => { b.disabled = false; });
      },
    }, '⏹ Stop'));
  }
  const log = (st.log || []).slice(-40);
  if (log.length) box.append(el('pre', { class: 'tool-log' }, log.join('\n')));
  box.append(toolResultNode(st));
  return box;
}
function renderToolOut(st) {
  const mk = (box) => {
    for (const s of TOOL_SUMMARY) box.append(el('div', { class: 'hint' }, s));
    box.append(toolStatusNode(st));
    return box;
  };
  const out = $('tool-out');
  if (out) {
    out.classList.remove('hidden');
    out.textContent = '';
    mk(out);
  }
  // Panel yang sama juga tampil di halaman Proses selama job berjalan
  const live = $('tool-live-body');
  const panel = $('tool-live-panel');
  if (live && panel) {
    live.textContent = '';
    mk(live);
    panel.classList.remove('hidden');
  }
}
async function startToolJob(kind, url) {
  const r = await api(`/api/tools/${kind}`, {
    method: 'POST',
    body: { url, language: $('lang') ? ($('lang').value || null) : null,
            clip_count: parseInt($('count')?.value || 5, 10) || 5,
            clip_duration: (durChoice.get() || '30-60'),
            prompt: (focusPrompt() || null) },
  });
  pollTool(r.job);
}
function toolSummaryLine(st) {
  const r = st.result || {};
  const name = r.title || st.kind || '';
  if (st.status === 'done') {
    if (st.kind === 'full') return `✓ ${name} — ${r.count ?? '?'} momen`;
    return `✓ ${name} — selesai`;
  }
  return `✗ ${name} — ${st.error || st.status}`;
}
async function pollTool(jid) {
  try {
    const st = await api(`/api/tools/${jid}`);
    renderToolOut(st);
    if (['done', 'error', 'cancelled'].includes(st.status)) {
      TOOL_SUMMARY.push(toolSummaryLine(st));
      if (TOOL_QUEUE.length) {
        const next = TOOL_QUEUE.shift();
        renderToolOut({ kind: next.kind, status: 'running', pct: 0, log: [`Berikutnya: ${next.url}`], result: null });
        try { await startToolJob(next.kind, next.url); return; }
        catch (e) { toast(e.message, true); }
      }
      // Semua link selesai -> otomatis buat klip potongan asli (format Original)
      // supaya hasilnya muncul di halaman Hasil video.
      if (st.kind === 'full' && TOOL_ALL_URLS.length) {
        const urls = TOOL_ALL_URLS.slice();
        TOOL_ALL_URLS = [];
        toolBusy = false;
        toolPoll = null;
        document.querySelectorAll('#tool-btns button').forEach((b) => { b.disabled = false; });
        try {
          const body = urls.length > 1 ? { urls } : { url: urls[0] };
          Object.assign(body, {
            clip_count: (urls.length > 1)
              ? Math.max(1, Math.min(20, parseInt($('count')?.value || 5, 10) || 5))
              : (cutTotalCuts() || Math.max(1, Math.min(20, parseInt($('count')?.value || 5, 10) || 5))),
            clip_duration: durChoice.get() || '30-60',
            format: 'original', resolution: $('res')?.value || '1080p',
            subtitle_on: false, language: $('lang')?.value || null,
            manual_cuts: (urls.length === 1) ? cutManualFlat(urls[0]) : null,
            manual_cuts_map: (urls.length > 1) ? cutManualMapFor(urls) : null,
          });
          const s = await api('/sessions', { method: 'POST', body });
          if (cutTotalCuts()) { CUT_BY_URL = {}; cutClearAllRowsDom(); cutSyncChip(); }
          TOOL_SUMMARY.push('⚙ Membuat klip potongan asli…');
          renderToolOut({ kind: 'full', status: 'done', pct: 100, log: [], result: null });
          toast(`${urls.length > 1 ? urls.length + ' sesi' : 'Sesi'} klip dibuat — diproses di halaman Proses.`);
          show('process');
          pollActive();
          return;
        } catch (e) {
          TOOL_SUMMARY.push(`✗ Gagal membuat klip: ${e.message}`);
          renderToolOut(st);
          toast(e.message, true);
        }
      }
      toolBusy = false;
      toolPoll = null;
      document.querySelectorAll('#tool-btns button').forEach((b) => { b.disabled = false; });
      return;
    }
    toolPoll = setTimeout(() => pollTool(jid), 2000);
  } catch (e) {
    toolBusy = false; toolPoll = null;
    document.querySelectorAll('#tool-btns button').forEach((b) => { b.disabled = false; });
    const out = $('tool-out');
    if (out) { out.classList.remove('hidden'); out.textContent = `Gagal memuat status: ${e.message}`; }
  }
}
Object.entries(TOOL_KIND).forEach(([id, kind]) => {
  const btn = $(id);
  if (!btn) return;
  btn.addEventListener('click', async () => {
    if (toolBusy) return;
    // Semua baris link diproses berurutan — bukan hanya yang pertama.
    const urls = parseUrlLines();
    if (!urls.length) return toast('Tempel link video dulu.', true);
    toolBusy = true;
    TOOL_QUEUE = urls.slice(1).map((u) => ({ kind, url: u }));
    TOOL_ALL_URLS = urls.slice();
    TOOL_SUMMARY = [];
    document.querySelectorAll('#tool-btns button').forEach((b) => { b.disabled = true; });
    const out = $('tool-out');
    if (out) { out.classList.remove('hidden'); out.textContent = urls.length > 1 ? `Memproses ${urls.length} video berurutan…` : 'Memulai…'; }
    try {
      await startToolJob(kind, urls[0]);
      show('process'); // pindah ke halaman Proses — progres & hasil tampil di sana
    } catch (e) {
      toolBusy = false;
      TOOL_QUEUE = [];
      document.querySelectorAll('#tool-btns button').forEach((b) => { b.disabled = false; });
      toast(e.message, true);
    }
  });
});

// ---------- opsi lainnya ----------

const durChoice = choice('duration', updateMoreSummary);
function updateMoreSummary() {
  const d = durChoice.get() || '30-60';
  const label = d.includes('-') ? `${d.replace('-', '–')} dtk` : `${d} dtk`;
  const links = parseUrlLines();
  const multi = links.length > 1 && !filePath;
  const compile = false; // mode kompilasi dinonaktifkan (tombol dihapus)
  $('count').disabled = compile;
  const n = Math.max(1, Math.min(20, parseInt($('count').value, 10) || 5));
  const compileHint = $('compile-hint');
  if (compileHint) compileHint.textContent = multi
    ? (compile
      ? 'Semua potongan yang cocok di seluruh video akan dijahit jadi 1 klip.'
      : `Multi-Link aktif (${links.length} video): ${n} klip per video, hasil digabung satu sesi.`)
    : compile
      ? 'Semua potongan yang cocok di seluruh video akan dijahit jadi 1 klip.'
      : 'Kosongkan untuk cari momen viral otomatis seperti biasa.';
  const lang = $('lang').value;
  const langTxt = lang === 'id' ? ' · Indonesia' : lang === 'en' ? ' · Inggris' : '';
  $('more-sum').textContent = `Durasi ${label} · ${multi ? (compile ? '1 klip kompilasi' : `${links.length} link × ${n} klip`) : compile ? '1 klip kompilasi' : `${n} klip`} · ${$('res').selectedOptions[0].textContent}${langTxt}`;
}
['count', 'res', 'lang'].forEach((id) => $(id).addEventListener('input', updateMoreSummary));
// validasi batas 1-20 hanya saat blur (tidak mengganggu ketikan)
$('count').addEventListener('blur', () => {
  $('count').value = Math.max(1, Math.min(20, parseInt($('count').value, 10) || 20));
  updateMoreSummary();
});

// ---------- Reset ke Default halaman Buat klip ----------
function resetCreateDefaults() {
  // Subtitle: preset "Sinema" (default)
  createStyleId = 'builtin-sinema';
  if (typeof renderCreatePresets === 'function') renderCreatePresets();
  // Fokus momen: hanya "Lucu"
  focusSel.clear();
  focusSel.add('Lucu');
  document.querySelectorAll('#focus-chips button').forEach((b) => {
    const on = focusSel.has(b.textContent.trim());
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
  });
  // Durasi 60-90, 20 klip, 1080p, bahasa otomatis
  durChoice.set('60-90');
  $('count').value = '20';
  $('res').value = '1080p';
  $('lang').value = '';
  updateMoreSummary();
  toast('Setelan dikembalikan ke default.');
}
$('create-reset') && ($('create-reset').onclick = resetCreateDefaults);

// ---------- kesiapan + tombol utama ----------

function updateRunButton() {
  const hasSource = !!($('url').value.trim() || filePath);
  $('run').disabled = submitting || !hasSource || !ready.ok;
  $('run').title = !hasSource ? 'Tempel link atau pilih file dulu' : !ready.ok ? 'Lengkapi pengaturan dulu' : '';
}

async function refreshRunNote() {
  try {
    const st = await api('/settings');
    settingsCache = st;
    const tm = ['groq', 'offline'].includes(st.settings.transcribe_mode) ? st.settings.transcribe_mode : 'groq';
    const want = tm;
    if (trChoice.get() !== want) trChoice.set(want);
    const p = st.settings.provider;
    const tmode = tm;
    const offline = tmode === 'offline';
    const trProvider = 'groq';
    const missing = [];
    if (!offline && !st.keys[trProvider]) {
      missing.push(`API key ${st.providers[trProvider].label} untuk transkrip online (atau ubah Transkrip ke Offline)`);
    }
    if (offline && !st.settings.whisper[st.settings.whisper_model].installed) missing.push('model transkrip offline');
    if (!st.keys[p] && !(p === trProvider && !offline && missing.length)) missing.push(`API key ${st.providers[p].label}`);
    ready = { ok: !missing.length, missing };
    const box = $('ready');
    box.innerHTML = '';
    if (missing.length) {
      box.append(el('span', { class: 'warn' }, `Belum siap: ${missing.join(', ')}.`),
        el('button', { class: 'ghost sm', onclick: () => show('settings') }, 'Buka Pengaturan'));
    } else {
      box.append(el('span', {}, `AI ${st.providers[p].label} · transkrip ${offline ? 'offline' : 'Groq Whisper'} · hasil ke ${st.settings.output_dir_effective}`));
    }
  } catch { /* backend belum siap */ }
  updateRunButton();
}

$('run').onclick = async () => {
  if (submitting) return;
  const links = parseUrlLines();
  const url = links[0] || '';
  if (dupInfo && dupInfo.url === url) { openDupModal(); return; }
  if (!links.length && !filePath) return toast('Tempel link video atau pilih file dulu.', true);
  if (links.length > 10) return toast('Maksimal 10 link video dalam satu sesi multi-link.', true);
  submitting = true;
  $('run').disabled = true;
  try {
    const multi = links.length > 1;
    const compile = false; // mode kompilasi dinonaktifkan (tombol dihapus)
    const options = {
      url: url || null,
      urls: multi ? links : null,
      file_path: url || isWeb ? null : filePath,
      clip_count: multi
        ? Math.max(1, Math.min(20, parseInt($('count').value, 10) || 5))
        : (cutTotalCuts() || (compile ? 1 : Math.max(1, Math.min(20, parseInt($('count').value, 10) || 5)))),

      clip_duration: durChoice.get(),
      format: fmtChoice.get(),
      uni_template: UNI.template || null,
      title_fx: UNI.fx || 'normal',
      creator_logo: UNI.logoPath || null,
      logo_size: UNI.logoPath ? (Number($('uni-logo-size')?.value || 60) / 100) : null,
      channel_names: uniChannelNames(),
      brand_color: UNI.brandColor || null,
      brand_size: UNI.brandSize ? Number(UNI.brandSize) : null,
      resolution: $('res').value,
      language: $('lang').value || null,
      subtitle_on: $('subs').checked,
      subtitle_lang: $('subs').checked ? ($('sub-lang').value || null) : null,
      gaming_split: Number($('split').value) / 100,
      caption_style_id: createStyleId,
      title_overlay: $('title-ov').checked,
      hook_clip_on: $('hook-clip').checked,
      prompt: focusPrompt(),
      compile_mode: compile,
      manual_cuts: multi ? null : cutManualFlat(url),
      manual_cuts_map: multi ? cutManualMapFor(links) : null,
      auto_full: $('auto-full') ? $('auto-full').checked : false,
      transcribe_mode: trChoice.get() || 'groq',
      ...titleStyleOpts(),
      ...subStyleOpts(),
    };
    if (isWeb && !url) toast('Mengunggah video…');
    const s = isWeb && !url
      ? await uploadFile('video', filePath, options)
      : await api('/sessions', { method: 'POST', body: options });
    $('url').value = '';
    if ($('prompt')) $('prompt').value = '';
    updateMultilinkUi();
    setFile(null);
    if (s.siblings && s.siblings.length) {
      toast(`${s.siblings.length + 1} job dibuat — satu kartu progres per link.`);
    }
    show('process');
    pollActive();
  } catch (e) {
    toast(e.message, true);
  } finally {
    submitting = false;
    updateRunButton();
  }
}

// Mode otomatis penuh: pengingat tetap nyala + notifikasi + bunyi saat selesai/gagal
(function initAutoFull() {
  const cb = $('auto-full');
  if (!cb) return;
  cb.checked = localStorage.getItem('klipku_auto_full') === '1';
  const syncAutoFullUi = () => {
    const box = $('auto-full-box');
    if (box) box.classList.toggle('on', cb.checked);
    const run = $('run');
    if (run) run.textContent = cb.checked ? 'Buat klip otomatis →' : 'Buat klip →';
  };
  cb.addEventListener('change', () => {
    localStorage.setItem('klipku_auto_full', cb.checked ? '1' : '0');
    syncAutoFullUi();
  });
  syncAutoFullUi();
  if (window.klipku) klipku.setPowerSave(false); // pastikan tidak tertinggal dari sesi sebelumnya
})();

let _beepCtx = null;
function _beep(freq = 880, dur = 0.15, type = 'sine', vol = 0.18, when = 0) {
  try {
    _beepCtx = _beepCtx || new (window.AudioContext || window.webkitAudioContext)();
    const t = _beepCtx.currentTime + when;
    const o = _beepCtx.createOscillator();
    const g = _beepCtx.createGain();
    o.type = type; o.frequency.value = freq;
    g.gain.setValueAtTime(vol, t);
    g.gain.exponentialRampToValueAtTime(0.001, t + dur);
    o.connect(g); g.connect(_beepCtx.destination);
    o.start(t); o.stop(t + dur + 0.02);
  } catch { /* audio diblokir browser */ }
}

// Preview efek suara transisi — rumus sama dengan _synth_sound di backend/pipeline.py
function edtPlaySound(kind) {
  try {
    _beepCtx = _beepCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (_beepCtx.state === 'suspended') _beepCtx.resume();
    const ctx = _beepCtx;
    const sr = 48000, dur = 1.2, n = Math.floor(sr * dur);
    const buf = ctx.createBuffer(2, n, sr);
    for (let ch = 0; ch < 2; ch++) {
      const d = buf.getChannelData(ch);
      for (let i = 0; i < n; i++) {
        const t = i / sr;
        let v;
        if (kind === 'pop') {
          const f = 150 - 110 * Math.min(1, t / 0.12);
          v = Math.sin(2 * Math.PI * f * t) * Math.max(0, 1 - t / 0.2) * 0.9;
        } else if (kind === 'ding') {
          v = (Math.sin(2 * Math.PI * 880 * t) + 0.5 * Math.sin(2 * Math.PI * 1318.5 * t))
            * Math.exp(-t * 4.5) * 0.5;
        } else if (kind === 'whoosh') {
          const env = Math.sin(Math.PI * Math.min(1, t / dur)) ** 2;
          v = (Math.random() * 2 - 1) * env * 0.30;
        } else { // riser
          const f = 180 + 1400 * (t / dur) ** 1.5;
          v = Math.sin(2 * Math.PI * f * t) * (t / dur) ** 1.5 * 0.4;
        }
        d[i] = Math.max(-1, Math.min(1, v));
      }
    }
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    src.start();
  } catch { /* audio diblokir */ }
}
const AUTO_NOTIFIED = new Set(); // "sid:stage" yang sudah dinotifikasi
function autoNotifyCheck(d) {
  let opts = {};
  try { opts = JSON.parse(d.opts || '{}'); } catch { /* abaikan */ }
  if (!opts.auto_full) return;
  const key = `${d.id}:${d.stage}`;
  if (AUTO_NOTIFIED.has(key)) return;
  AUTO_NOTIFIED.add(key);
  const sum = d.auto_summary || {};
  const title = d.title || d.source_url || 'Video';
  if (d.stage === 'done') {
    const msg = `${sum.ready ?? '?'} siap upload, ${sum.review ?? '?'} perlu dicek, ${sum.failed ?? '?'} gagal`;
    if (window.klipku && klipku.notify) klipku.notify('Crazy Upload — Selesai', `${title}: ${msg}`);
    else if (window.Notification) { try { new Notification('Crazy Upload — Selesai', { body: `${title}: ${msg}` }); } catch {} }
    _beep(880, 0.18); _beep(1174, 0.28, 'sine', 0.18, 0.18);
    toast(`Mode otomatis selesai — ${msg}.`);
  } else if (d.stage === 'error') {
    const msg = String(d.error || 'kesalahan tidak diketahui').slice(0, 140);
    if (window.klipku && klipku.notify) klipku.notify('Crazy Upload — Gagal', `${title}: ${msg}`);
    else if (window.Notification) { try { new Notification('Crazy Upload — Gagal', { body: `${title}: ${msg}` }); } catch {} }
    _beep(220, 0.4, 'sawtooth', 0.12); _beep(180, 0.4, 'sawtooth', 0.12, 0.15);
  }
};

// ---------- History Duplicate Guard: banner & modal ----------

function openDupModal() {
  if (!dupInfo) return;
  $('dup-msg').textContent = dupMessage(dupInfo);
  $('dup-modal').classList.remove('hidden');
}
$('pv-dup-view') && ($('pv-dup-view').onclick = () => {
  if (dupInfo) { openSession(dupInfo.session_id); hideDupBanner(); }
});
$('pv-dup-hide') && ($('pv-dup-hide').onclick = hideDupBanner);
$('dup-view') && ($('dup-view').onclick = () => {
  $('dup-modal').classList.add('hidden');
  if (dupInfo) { const sid = dupInfo.session_id; hideDupBanner(); openSession(sid); }
});
$('dup-again') && ($('dup-again').onclick = () => {
  $('dup-modal').classList.add('hidden');
  hideDupBanner();
  $('run').click();
});
$('dup-modal') && $('dup-modal').addEventListener('click', (ev) => {
  if (ev.target === $('dup-modal')) $('dup-modal').classList.add('hidden');
});

// ---------- potong manual: user menentukan start/end sendiri (maks 10) ----------
// Potongan disimpan PER VIDEO: kunci = YouTube video ID ('' untuk file lokal).
// Baris input selalu mewakili video yang sedang dipilih di strip player.
let CUT_BY_URL = {};
let CUT_CUR_URL = null;
const CUT_ROWS = 10;
const CUT_ROWSETS = {}; // key vid|'' -> {el} — satu set baris per video

function parseTimecode(v) {
  // "12:30" / "1:02:30" seperti biasa, atau CUKUP ANGKA:
  // 2 digit terakhir = detik, sisanya = menit → "530"=5:30, "1230"=12:30,
  // "7545"=75:45 (=1:15:45). 1-2 digit = detik biasa ("45"=0:45).
  v = (v || '').trim();
  if (!v) return null;
  if (v.includes(':')) {
    const parts = v.split(':').map((p) => parseFloat(p));
    if (parts.some((p) => Number.isNaN(p)) || parts.length < 2 || parts.length > 3) return null;
    let sec = 0;
    for (const p of parts) sec = sec * 60 + p;
    return sec >= 0 ? sec : null;
  }
  if (!/^\d+$/.test(v)) return null;
  if (v.length <= 2) return parseInt(v, 10);
  const ss = parseInt(v.slice(-2), 10);
  const mm = parseInt(v.slice(0, -2), 10);
  if (ss > 59) return null;
  return mm * 60 + ss;
}
function fmtTc(s) {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  const mm = String(m).padStart(2, '0'), ss = String(x).padStart(2, '0');
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}
function tcDigitsToSec(d) {
  // angka murni -> detik: 1-2 digit = detik; >=3 digit -> 2 terakhir detik,
  // sisanya menit. Kalau "detik" >59, fallback ke total detik.
  if (d.length <= 2) return parseInt(d, 10);
  const ss = parseInt(d.slice(-2), 10);
  const mm = parseInt(d.slice(0, -2), 10);
  return ss > 59 ? parseInt(d, 10) : mm * 60 + ss;
}
function cutRows() { return [...document.querySelectorAll('#cut-rows .cut-rowset.active .cut-row')]; }
// Satu set 10 baris per video — DOM baris tidak ditukar-tukar saat pindah
// tab, jadi penanda & status "sedang menandai" tiap video tetap utuh.
function cutTimeField(cls, ph) {
  const w = el('span', { style: 'display:inline-flex;align-items:center;gap:3px;flex:none' });
  const mn = el('button', { class: 'ghost sm cut-step', type: 'button', title: 'Kurangi 1 detik' }, '−');
  const inp = el('input', { class: cls, inputmode: 'numeric', placeholder: ph, autocomplete: 'off', style: 'width:76px' });
  const pl = el('button', { class: 'ghost sm cut-step', type: 'button', title: 'Tambah 1 detik' }, '+');
  mn.onclick = () => cutStep(inp, -1);
  pl.onclick = () => cutStep(inp, 1);
  w.append(mn, inp, pl);
  return { w, inp };
}
function cutNewCutRow(i) {
  const row = el('div', { class: 'row gap-s cut-row', 'data-i': i + 1, style: 'margin:2px 0;align-items:center' });
  const del = el('button', { class: 'ghost sm cut-del', type: 'button', title: 'Hapus baris ini',
    style: 'flex:none;width:34px;padding:2px 0;line-height:1' }, '×');
  del.onclick = () => {
    const si = row.querySelector('.cut-s'), ei = row.querySelector('.cut-e');
    si.value = ''; ei.value = '';
    delete si.dataset.digits; delete ei.dataset.digits;
    cutInfoText();
  };
  const fs = cutTimeField('cut-s', '1230');
  const fe = cutTimeField('cut-e', '1545');
  row.append(
    el('span', { class: 'hint', style: 'width:20px;flex:none' }, `${i + 1}.`),
    fs.w,
    el('span', { class: 'hint', style: 'width:16px;flex:none;text-align:center' }, '→'),
    fe.w,
    del,
  );
  return row;
}
function cutRowsetFill(scope, cuts) {
  scope.querySelectorAll('.cut-row').forEach((row, i) => {
    const c = cuts[i];
    const si = row.querySelector('.cut-s'), ei = row.querySelector('.cut-e');
    si.value = c ? fmtTc(c.s) : '';
    ei.value = c ? fmtTc(c.e) : '';
    delete si.dataset.digits;
    delete ei.dataset.digits;
  });
}
function cutRowsHead() {
  const head = el('div', { class: 'row gap-s', style: 'margin:2px 0 4px;align-items:center' });
  head.append(
    el('span', { class: 'hint', style: 'width:20px;flex:none' }, ''),
    el('span', { class: 'hint', style: 'width:170px;flex:none;font-weight:600' }, 'Mulai'),
    el('span', { class: 'hint', style: 'width:16px;flex:none;text-align:center' }, '→'),
    el('span', { class: 'hint', style: 'width:170px;flex:none;font-weight:600' }, 'Selesai'),
    el('span', { style: 'width:34px;flex:none' }, ''),
  );
  return head;
}
function cutRowset(key) {
  let rs = CUT_ROWSETS[key];
  if (!rs) {
    const wrap = el('div', {
      class: 'cut-rowset' + (CUT_CUR_URL === key ? ' active' : ''), 'data-key': key,
    });
    wrap.append(cutRowsHead());
    // Dua kolom eksplisit: baris 1-5 kiri, 6-10 kanan — deterministic,
    // tidak bergantung pada auto-placement grid.
    const colL = el('div', { class: 'cut-col' });
    const colR = el('div', { class: 'cut-col' });
    for (let i = 0; i < CUT_ROWS; i++) (i < 5 ? colL : colR).append(cutNewCutRow(i));
    wrap.append(colL, colR);
    $('cut-rows').append(wrap);
    rs = CUT_ROWSETS[key] = { el: wrap };
    cutRowsetFill(wrap, CUT_BY_URL[key] || []);
  }
  return rs.el;
}
// Kosongkan SEMUA baris di semua rowset (dipakai tombol Hapus Semua).
function cutClearAllRowsDom() {
  document.querySelectorAll('#cut-rows .cut-row').forEach((row) => {
    const si = row.querySelector('.cut-s'), ei = row.querySelector('.cut-e');
    si.value = ''; ei.value = '';
    delete si.dataset.digits; delete ei.dataset.digits;
  });
}
function cutCollect() {
  // {cuts:[{s,e}], error:'...'} — baris kosong diabaikan, terisi sebagian = error
  const cuts = [];
  for (const row of cutRows()) {
    const sv = row.querySelector('.cut-s').value.trim();
    const ev = row.querySelector('.cut-e').value.trim();
    if (!sv && !ev) continue;
    const s = parseTimecode(sv), e = parseTimecode(ev);
    if (s == null || e == null) return { cuts: [], error: `Baris ${row.dataset.i}: format salah (pakai menit:detik).` };
    if (!(s < e) || e - s < 5) return { cuts: [], error: `Baris ${row.dataset.i}: akhir harus > awal (min 5 detik).` };
    cuts.push({ s, e });
  }
  cuts.sort((a, b) => a.s - b.s);
  return { cuts, error: '' };
}
// Versi longgar untuk penyimpanan antar-tab: baris setengah jadi diabaikan.
function cutCollectLenient() {
  const cuts = [];
  for (const row of cutRows()) {
    const sv = row.querySelector('.cut-s').value.trim();
    const ev = row.querySelector('.cut-e').value.trim();
    if (!sv && !ev) continue;
    const s = parseTimecode(sv), e = parseTimecode(ev);
    if (s == null || e == null || !(s < e) || e - s < 5) continue;
    cuts.push({ s, e });
  }
  cuts.sort((a, b) => a.s - b.s);
  return cuts;
}
// Tombol −/+ di samping input waktu: geser nilai 1 detik.
function cutStep(inp, d) {
  const cur = parseTimecode(inp.value);
  const nv = Math.max(0, (cur == null ? 0 : cur) + d);
  inp.value = fmtTc(nv);
  delete inp.dataset.digits;
  cutInfoText();
}
function cutSaveRowsTo(url) {
  if (url == null) return;
  const cuts = cutCollectLenient();
  const hasAny = cutRows().some((r) =>
    r.querySelector('.cut-s').value.trim() || r.querySelector('.cut-e').value.trim());
  if (cuts.length || hasAny) CUT_BY_URL[url] = cuts; else delete CUT_BY_URL[url];
}
// Pindah editor ke video lain: simpan baris lama (rowset lama masih
// 'active' saat disimpan), lalu aktifkan rowset milik video baru.
function cutSyncToUrl(url) {
  const rs = cutRowset(url);
  if (CUT_CUR_URL !== url) {
    if (CUT_CUR_URL != null) cutSaveRowsTo(CUT_CUR_URL);
    document.querySelectorAll('#cut-rows .cut-rowset.active')
      .forEach((n) => n.classList.remove('active'));
    rs.classList.add('active');
    CUT_CUR_URL = url;
  }
  cutInfoText();
}
// Semua potongan manual saat ini: {url: [{s,e}]} + sinkronkan baris aktif.
function cutAllMap() {
  if (CUT_CUR_URL != null) cutSaveRowsTo(CUT_CUR_URL);
  const m = {};
  for (const [u, c] of Object.entries(CUT_BY_URL)) if (c.length) m[u] = c;
  return m;
}
function cutManualMapFor(urls) {
  const m = cutAllMap();
  const o = {};
  for (const u of urls) {
    const c = m[ytVideoId(u)];
    if (c && c.length) o[u] = c.map((x) => [x.s, x.e]);
  }
  return Object.keys(o).length ? o : null;
}
function cutManualFlat(url) {
  const m = cutAllMap();
  const c = m[ytVideoId(url)] || m[''];
  return c && c.length ? c.map((x) => [x.s, x.e]) : null;
}
function cutTotalCuts() {
  return Object.values(cutAllMap()).reduce((a, c) => a + c.length, 0);
}
function cutTabsRender() {
  const box = $('cut-tabs');
  if (!box) return;
  if (CUT_SLOTS.length < 2) { box.classList.add('hidden'); box.innerHTML = ''; return; }
  box.classList.remove('hidden');
  box.innerHTML = '';
  const sel = cutSelSlot();
  CUT_SLOTS.forEach((s, i) => {
    const b = el('button', {
      class: 'ghost sm cut-tab' + (s === sel ? ' on' : ''), type: 'button',
      title: `Potongan untuk video ${i + 1}`,
    }, `Video ${i + 1}`);
    b.onclick = () => cutSelectSlot(s);
    box.append(b);
  });
}
function cutSyncChip() {
  const chip = $('cut-chip');
  if (!chip) return;
  const map = cutAllMap();
  const vids = Object.keys(map).length;
  const n = Object.values(map).reduce((a, c) => a + c.length, 0);
  if (n) {
    const total = Object.values(map).flat().reduce((a, c) => a + (c.e - c.s), 0);
    chip.classList.remove('hidden');
    chip.textContent = `Potongan manual: ${n} rentang${vids > 1 ? ` · ${vids} video` : ''} · total ${fmtDur(total)}`;
  } else {
    chip.classList.add('hidden');
    chip.textContent = '';
  }
}
function cutInfoText() {
  const info = $('cut-info');
  if (!info) return;
  const { cuts, error } = cutCollect();
  if (error) {
    // Baris yang sedang ditandai (baru Mulai terisi) bukan kesalahan input.
    const slot = typeof cutActiveSlot === 'function' ? cutActiveSlot() : null;
    if (slot && slot._pendRow && error.startsWith(`Baris ${slot._pendRow.dataset.i}`)) {
      info.textContent = 'Menandai…';
      return;
    }
    info.textContent = error;
    return;
  }
  if (!cuts.length) { info.textContent = ''; return; }
  const total = cuts.reduce((a, c) => a + (c.e - c.s), 0);
  info.textContent = `${cuts.length} potongan valid · total durasi ${fmtDur(total)}` +
    (cuts.length > 1 ? ` · ${cuts.map((c) => `${fmtTc(c.s)}–${fmtTc(c.e)}`).join(', ')}` : '');
}
(function initCutRows() {
  const box = $('cut-rows');
  if (!box) return;
  box.addEventListener('input', (ev) => {
    // format live: ketik angka -> titik dua otomatis (0041 -> 00:41).
    // dataset.digits = digit mentah yang diketik — bukan dibaca ulang dari
    // teks terformat ("01:01" -> "0101" akan salah baca).
    const inp = ev.target;
    if (inp.classList && (inp.classList.contains('cut-s') || inp.classList.contains('cut-e'))) {
      let d;
      if (inp.dataset.digits == null) {
        d = inp.value.replace(/\D/g, ''); // nilai awal (prefill/paste)
      } else if (ev.inputType === 'insertText' || ev.inputType === 'insertCompositionText') {
        d = inp.dataset.digits + (ev.data || '').replace(/\D/g, '');
      } else if (ev.inputType && ev.inputType.startsWith('delete')) {
        d = inp.dataset.digits.slice(0, -1);
      } else {
        d = inp.value.replace(/\D/g, '');
      }
      inp.dataset.digits = d;
      if (d) {
        inp.value = fmtTc(tcDigitsToSec(d));
        inp.setSelectionRange(inp.value.length, inp.value.length);
      } else {
        inp.value = '';
      }
    }
    cutInfoText();
  });
})();
$('cut-open') && ($('cut-open').onclick = () => {
  cutInfoText();
  $('cut-modal').classList.remove('hidden');
  // Pindahkan fokus ke modal — kalau fokus masih di input URL, shortcut
  // Q/W tertelan sebagai ketikan dan marker terasa "tidak bereaksi".
  if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
  $('cut-modal').focus();
  cutPlayerSetup();
});
$('cut-cancel') && ($('cut-cancel').onclick = () => {
  if (CUT_CUR_URL != null) cutSaveRowsTo(CUT_CUR_URL);
  cutStopAll();
  $('cut-modal').classList.add('hidden');
});
$('cut-modal') && $('cut-modal').addEventListener('click', (ev) => {
  if (ev.target === $('cut-modal')) {
    if (CUT_CUR_URL != null) cutSaveRowsTo(CUT_CUR_URL);
    cutStopAll();
    $('cut-modal').classList.add('hidden');
  }
});
$('cut-apply') && ($('cut-apply').onclick = () => {
  const { error } = cutCollect();
  if (error) return toast(error, true);
  const total = cutTotalCuts();
  if (!total) return toast('Isi minimal satu potongan (mulai & selesai).', true);
  cutSyncChip();
  cutStopAll();
  $('cut-modal').classList.add('hidden');
  // langsung proses — tanpa harus klik Download Momen lagi
  const links = parseUrlLines();
  if (links.length >= 1) { $('tool-full').click(); return; }
  if (filePath) { $('run').click(); return; }
  toast('Potongan manual tersimpan — tempel link video lalu klik Download Momen.');
});
$('cut-clear') && ($('cut-clear').onclick = () => {
  CUT_BY_URL = {};
  cutSyncChip();
  cutClearAllRowsDom();
  cutInfoText();
});
cutSyncChip();

// ---------- potong manual: marker In/Out dari YouTube IFrame Player ----------
// Streaming langsung — tidak perlu download dulu. Waktu diambil dari
// player.getCurrentTime() lalu diisi ke baris potong manual pertama yang kosong.
// Embed via youtube-nocookie + postMessage API — youtube.com/embed dari
// Electron sering kena dinding "auth" (Sign in to confirm you're not a bot),
// sedangkan domain nocookie umumnya tetap bisa memutar tanpa login.
let CUT_PLAYER = null;      // ctrl slot yang sedang dipilih
let CUT_SLOTS = [];         // semua slot video (persist antar buka modal)
let CUT_SEL = -1;
let _ytMsgBound = false;

const YT_ORIGIN = 'https://www.youtube-nocookie.com';

function ytBindMsg() {
  if (_ytMsgBound) return;
  _ytMsgBound = true;
  window.addEventListener('message', (ev) => {
    const slot = CUT_SLOTS.find((s) => s.ctrl && s.ctrl._win && ev.source === s.ctrl._win);
    if (!slot) return;
    const p = slot.ctrl;
    let d;
    try { d = JSON.parse(ev.data); } catch { return; }
    if (d.event !== 'infoDelivery' || !d.info) return;
    const i = d.info;
    if (typeof i.currentTime === 'number') p._t = i.currentTime;
    if (typeof i.playerState === 'number') p._st = i.playerState;
    if (typeof i.duration === 'number' && i.duration > 0) {
      p._dur = i.duration;
      clearTimeout(slot.fbT);
      cutTlRender(slot);
    }
    if (i.errorCode != null) {
      const codes = { 2: 'tidak ditemukan', 5: 'error player',
        100: 'tidak ditemukan', 101: 'embed dilarang', 150: 'embed dilarang' };
      slot.dead = true;
      slot.label.textContent = `Video ${slot.idx + 1} — ${codes[i.errorCode] || `error ${i.errorCode}`}`;
      cutSlotFallback(slot);
      if (CUT_PLAYER === p) cutMarkStatus(`Video ${slot.idx + 1}: ${codes[i.errorCode] || `error ${i.errorCode}`} — mencoba preview lokal…`);
    }
  });
}

function ytPost(p, func, args) {
  if (!p || !p._win) return;
  try {
    p._win.postMessage(JSON.stringify({ event: 'command', func, args: args || [] }), YT_ORIGIN);
  } catch { /* abaikan */ }
}

function cutMarkStatus(t) {
  const el = $('cut-mark-status');
  if (el) el.textContent = t || '';
}

// Hentikan semua player saat modal ditutup — iframe YouTube tetap
// berbunyi walau modal disembunyikan.
function cutStopAll() {
  CUT_SLOTS.forEach((s) => {
    try { if (s.ctrl && s.ctrl.pauseVideo) s.ctrl.pauseVideo(); } catch { /* abaikan */ }
  });
}

function cutSelSlot() { return CUT_SLOTS[CUT_SEL] || null; }

// Video terpilih jadi player utama besar di #cut-player-main;
// slot lain jadi thumbnail di #cut-player-strip (lihat cutSelectSlot).

function cutSelectSlot(slot) {
  // Penanda pending TIDAK di-finalkan saat pindah video — barisnya milik
  // rowset video itu sendiri, jadi bisa dilanjutkan kapan saja.
  CUT_SEL = CUT_SLOTS.indexOf(slot);
  CUT_PLAYER = slot.ctrl;
  CUT_SLOTS.forEach((s) => {
    s.frame.style.borderColor = s === slot ? 'var(--accent)' : 'transparent';
    s.el.classList.toggle('sel', s === slot); // video terpilih membesar, lainnya mengecil
  });
  // Layout sederhana: slot terpilih jadi player UTAMA besar di atas,
  // sisanya thumbnail kecil rapi di strip bawah. Tanpa transform 3D.
  const main = $('cut-player-main');
  const strip = $('cut-player-strip');
  if (main && strip) {
    main.append(slot.el);
    CUT_SLOTS.filter((s) => s !== slot).forEach((s) => strip.append(s.el));
  }
  CUT_SLOTS.forEach((s) => {
    s.el.style.transform = '';
    s.el.style.zIndex = '';
    s.el.style.opacity = '';
    s._cf = 1; // tanpa scale cover flow — penanda tidak perlu counter-scale
  });
  slot.el.scrollIntoView({ block: 'nearest', inline: 'center' });
  cutSyncToUrl(slot.vid);
  cutTabsRender();
  cutTlRender(slot);
  cutMarkStatus(`Video ${slot.idx + 1} dipilih — Tandai Awal (Q) / Akhir (W).`);
  if (slot.dead && !slot._fbusy && !slot._fbFail) cutSlotFallback(slot);
}

function cutIframeCtrl(slot, f) {
  return {
    _vid: slot.vid, _win: f.contentWindow, _t: 0, _st: -1, _dur: 0,
    getCurrentTime() { return this._t; },
    getPlayerState() { return this._st; },
    getDuration() { return this._dur; },
    playVideo() { ytPost(this, 'playVideo'); },
    pauseVideo() { ytPost(this, 'pauseVideo'); },
    seek(t) { ytPost(this, 'seekTo', [t, true]); },
    loadVideoById() { /* slot terikat per-video — tidak dipakai */ },
  };
}

function cutVideoCtrl(slot, v) {
  return {
    _vid: slot.vid, _win: null, _t: 0, _st: -1, _dur: 0,
    getCurrentTime() { return v.currentTime || 0; },
    getPlayerState() { return v.ended ? 0 : (v.paused ? 2 : 1); },
    getDuration() { return v.duration || 0; },
    playVideo() { v.play().catch(() => {}); },
    pauseVideo() { v.pause(); },
    seek(t) { try { v.currentTime = t; } catch { /* abaikan */ } },
    loadVideoById() { /* abaikan */ },
  };
}

function cutMakeSlot(link, vid, idx) {
  const elx = el('div', { class: 'cut-slot', 'data-vid': vid });
  const frame = el('div', { style: 'width:100%;aspect-ratio:16/9;background:#000;border-radius:8px;overflow:hidden;border:2px solid transparent;position:relative' });
  const label = el('div', { class: 'hint', style: 'margin-top:4px;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis' },
    `Video ${idx + 1}`);
  // Jalur timeline: wadah scroll (tl) + inner selebar durasi*pxs.
  // Zoom = menambah pxs → jalur makin panjang dan bisa di-scroll.
  const tl = el('div', { class: 'cut-tl' });
  const tlIn = el('div', { class: 'cut-tl-inner' });
  tl.append(tlIn);
  elx.append(frame, tl, label); // timeline di bawah bingkai — tidak menutupi video
  const fdel = el('button', {
    class: 'ghost sm cut-slot-del', type: 'button', title: 'Hapus video ini dari daftar',
    style: 'position:absolute;top:4px;right:4px;z-index:5;padding:1px 7px;line-height:1.4;font-weight:700',
  }, '×');
  fdel.onclick = (ev) => { ev.stopPropagation(); cutRemoveSlot(slot); };
  frame.appendChild(fdel);
  const slot = { vid, link, el: elx, frame, label, tl, tlIn, ctrl: null, fbT: null, dead: false, _fbusy: false, idx,
    _pendS: null, _pendE: null, _pendRow: null, _pairs: [], _pxs: 0 };
  elx.onclick = () => cutSelectSlot(slot);
  // Embed YouTube di Electron SELALU diblokir bot-check — jangan buat
  // iframe sama sekali (iframe juga merebut fokus keyboard sehingga
  // shortcut Q/W mati). Langsung ke preview video lokal via cutSlotFallback.
  slot.ctrl = {
    _vid: vid, _win: null, _t: 0, _st: -1, _dur: 0,
    getCurrentTime() { return this._t; },
    getPlayerState() { return this._st; },
    getDuration() { return this._dur; },
    playVideo() {}, pauseVideo() {}, seek() {}, loadVideoById() {},
  };
  tl.title = 'Klik = seek • double-klik = fit penuh • geser garis M/A = atur • klik M/A = putar';
  // Klik di area kosong timeline = seek ke posisi itu.
  tl.addEventListener('click', (ev) => {
    if (ev.target !== tl && ev.target !== tlIn) return;
    if (!slot.ctrl || typeof slot.ctrl.getDuration !== 'function') return;
    const dur = slot.ctrl.getDuration();
    if (!(dur > 0) || typeof slot.ctrl.seek !== 'function') return;
    slot.ctrl.seek(cutTlTimeAt(slot, ev.clientX));
  });
  // Scroll wheel = zoom jalur ke posisi kursor; double-click = fit penuh.
  tl.addEventListener('wheel', (ev) => {
    if (!slot.ctrl || !(slot.ctrl.getDuration() > 0)) return;
    ev.preventDefault();
    cutTlZoom(slot, ev.clientX, ev.deltaY < 0 ? 0.65 : 1.55);
  }, { passive: false });
  tl.addEventListener('dblclick', () => { slot._pxs = 0; cutTlRender(slot); });
  return slot;
}

// Hapus slot video: buang player + potongannya + baris link di textarea,
// lalu pilih ulang slot berikutnya (atau tutup strip bila kosong).
function cutRemoveSlot(slot) {
  try { if (slot.ctrl && slot.ctrl.pauseVideo) slot.ctrl.pauseVideo(); } catch { /* abaikan */ }
  CUT_SLOTS = CUT_SLOTS.filter((s) => s !== slot);
  slot.el.remove();
  delete CUT_BY_URL[slot.vid];
  slot._pairs = [];
  const rs = CUT_ROWSETS[slot.vid];
  if (rs) { rs.el.remove(); delete CUT_ROWSETS[slot.vid]; }
  const u = $('url');
  if (u && u.value) {
    const lines = u.value.split(/\r?\n/);
    const kept = lines.filter((l) => ytVideoId(l) !== slot.vid);
    if (kept.length !== lines.length) {
      u.value = kept.join('\n');
      u.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }
  CUT_SLOTS.forEach((s, i) => {
    s.idx = i;
    if (!s.dead) s.label.textContent = `Video ${i + 1}` + (s.ctrl._win ? '' : ' · lokal');
  });
  if (!CUT_SLOTS.length) {
    CUT_SEL = -1;
    CUT_PLAYER = null;
    cutTabsRender();
    cutPlayerSetup();
    return;
  }
  const next = CUT_SLOTS[Math.min(Math.max(CUT_SEL, 0), CUT_SLOTS.length - 1)];
  cutSelectSlot(next);
}

// ---------- penanda Mulai/Akhir di timeline tiap player ----------
function cutActiveSlot() {
  return CUT_SLOTS.find((s) => s.ctrl === CUT_PLAYER) || null;
}

// Baris kosong pertama untuk penanda berikutnya.
function cutFirstEmptyRow() {
  return cutRows().find((r) => {
    const sv = r.querySelector('.cut-s').value.trim();
    const ev = r.querySelector('.cut-e').value.trim();
    return !sv && !ev;
  }) || null;
}
// Tulis waktu ke salah satu kolom baris — penanda dan kolom selalu sinkron.
function cutRowSetTime(row, which, t) {
  const inp = row && row.querySelector(which === 's' ? '.cut-s' : '.cut-e');
  if (!inp) return;
  inp.value = fmtTc(t);
  delete inp.dataset.digits;
  cutInfoText();
}

// Model timeline: inner selebar durasi*pxs px di dalam wadah scroll (tl).
// Zoom = menambah pxs → jalur makin panjang; user scroll untuk menjelajah.
// Batas zoom: minimum = fit penuh (pxs = W/dur), maksimum ≈ 8 detik terlihat.
function cutPxs(slot) {
  const dur = slot.ctrl && slot.ctrl.getDuration ? slot.ctrl.getDuration() : 0;
  const W = (slot.tl && slot.tl.clientWidth) || 600;
  if (!(dur > 0)) return { pxs: 2, W, dur: 1 };
  if (!slot._pxs) slot._pxs = W / dur;
  slot._pxs = Math.min(Math.max(slot._pxs, W / dur), W / 8);
  return { pxs: slot._pxs, W, dur };
}
// Waktu video (detik) pada posisi clientX di atas tl.
function cutTlTimeAt(slot, clientX) {
  const { pxs, W, dur } = cutPxs(slot);
  const r = slot.tl.getBoundingClientRect();
  const x = Math.min(W, Math.max(0, clientX - r.left));
  return Math.min(dur, Math.max(0, (slot.tl.scrollLeft + x) / pxs));
}
// Zoom ke arah kursor: f<1 = perbesar (pxs naik → jalur makin panjang).
function cutTlZoom(slot, clientX, f) {
  const { pxs, W, dur } = cutPxs(slot);
  if (!(dur > 0)) return;
  const r = slot.tl.getBoundingClientRect();
  const frac = Math.min(1, Math.max(0, (clientX - r.left) / W));
  const tCur = (slot.tl.scrollLeft + frac * W) / pxs;
  const np = Math.min(Math.max(pxs * f, W / dur), W / 8);
  slot._pxs = np;
  slot.tl.scrollLeft = Math.min(Math.max(tCur * np - frac * W, 0), Math.max(0, dur * np - W));
  cutTlRender(slot);
}
// Scroll jalur agar waktu t berada di tengah viewport.
function cutViewEnsure(slot, t) {
  const { pxs, W, dur } = cutPxs(slot);
  if (!(dur > 0)) return;
  slot.tl.scrollLeft = Math.min(Math.max(t * pxs - W / 2, 0), Math.max(0, dur * pxs - W));
}

function cutTlRender(slot) {
  const tl = slot.tl;
  if (!tl || !slot.tlIn) return;
  tl.querySelectorAll('.cut-mk').forEach((n) => n.remove());
  const { pxs, dur } = cutPxs(slot);
  if (!(dur > 0)) return;
  slot.tlIn.style.width = (dur * pxs) + 'px';
  // Pair tersimpan: posisi diturunkan LANGSUNG dari isi baris — edit manual
  // di kolom juga menggeser penandanya (sinkron dua arah). Baris yang sudah
  // dihapus/dikosongkan menghapus penandanya.
  slot._pairs = (slot._pairs || []).filter((pr) => {
    const s = parseTimecode(pr.row.querySelector('.cut-s').value);
    const e = parseTimecode(pr.row.querySelector('.cut-e').value);
    pr.s = s; pr.e = e;
    return s != null && e != null && e > s;
  });
  const mk = (t, k, pend, pi) => {
    // Balik-scale mengikuti transform slot — ukuran penanda di layar konstan.
    const inv = 1 / (slot._cf || 1);
    const h = el('div', {
      class: 'cut-mk' + (pend ? ' pend' : ''), 'data-k': k, 'data-pi': pi,
      style: `left:${(t * pxs).toFixed(1)}px;transform:scale(${inv.toFixed(3)})`,
      title: `${k === 'M' ? 'Mulai' : 'Akhir'}: ${fmtTc(t)}`,
    });
    h.onpointerdown = (ev) => cutMkDrag(ev, slot, k, pi);
    slot.tlIn.append(h);
  };
  slot._pairs.forEach((pr, pi) => { mk(pr.s, 'M', false, pi); mk(pr.e, 'A', false, pi); });
  if (slot._pendS != null) mk(slot._pendS, 'M', true, -1);
  if (slot._pendE != null) mk(slot._pendE, 'A', true, -1);
}

function cutMkDrag(ev, slot, kind, pi) {
  ev.preventDefault();
  ev.stopPropagation();
  cutSelectSlot(slot);
  const durNow = () => (slot.ctrl && slot.ctrl.getDuration ? slot.ctrl.getDuration() : 0);
  if (!(durNow() > 0)) {
    cutMarkStatus('Video belum termuat — tidak bisa geser penanda.');
    return;
  }
  const pend = pi < 0; // penanda pending (sedang ditandai) vs pair tersimpan
  const tl = slot.tl;
  let moved = false, lastT = null;
  const sx = ev.clientX, sy = ev.clientY;
  const move = (e) => {
    if (Math.abs(e.clientX - sx) > 4 || Math.abs(e.clientY - sy) > 4) moved = true;
    const t = cutTlTimeAt(slot, e.clientX);
    lastT = t;
    const which = kind === 'M' ? 's' : 'e';
    if (pend) {
      if (kind === 'M') slot._pendS = t; else slot._pendE = t;
      cutRowSetTime(slot._pendRow, which, t);
    } else {
      const pr = slot._pairs[pi];
      if (pr) cutRowSetTime(pr.row, which, t); // posisi marker ikut dari baris
    }
    cutTlRender(slot);
    cutMarkStatus(`${kind === 'M' ? 'Mulai' : 'Akhir'} digeser: ${fmtTc(t)}`);
  };
  const up = () => {
    window.removeEventListener('pointermove', move);
    window.removeEventListener('pointerup', up);
    // Klik tanpa geser = putar dari posisi penanda untuk cek adegan.
    if (!moved && lastT != null && slot.ctrl && typeof slot.ctrl.seek === 'function') {
      try {
        slot.ctrl.seek(lastT);
        if (typeof slot.ctrl.playVideo === 'function') slot.ctrl.playVideo();
        cutMarkStatus(`Memutar dari ${fmtTc(lastT)} — klik lagi / geser untuk menandai.`);
      } catch { /* abaikan */ }
    }
    cutTryCommit(slot);
  };
  window.addEventListener('pointermove', move);
  window.addEventListener('pointerup', up);
  move(ev);
}

// Validasi pasangan pending — nilainya sudah tertulis live di baris target.
function cutTryCommit(slot) {
  const s = slot._pendS, e = slot._pendE, row = slot._pendRow;
  if (s == null || !row) return;
  if (e == null) {
    cutMarkStatus(`Mulai: ${fmtTc(s)} — tekan W / geser penanda A untuk Akhir`);
    return;
  }
  if (!(e > s) || e - s < 5) {
    cutMarkStatus('Akhir harus lebih besar dari Mulai (min 5 detik) — geser penanda dulu.');
    return;
  }
  slot._pairs.push({ row, s, e });
  slot._pendS = null; slot._pendE = null; slot._pendRow = null;
  cutTlRender(slot);
  cutMarkStatus(`Tersimpan ke baris ${row.dataset.i}: ${fmtTc(s)}–${fmtTc(e)} — siap tandai berikutnya`);
}

// Fallback per-slot: ganti iframe dengan <video> mp4 lokal (<=360p, cache
// backend per video). Antarmuka ctrl tetap sama sehingga marker In/Out jalan.
async function cutSlotFallback(slot) {
  if (!slot || slot.ctrl._dur > 0 || slot._fbusy) return;
  slot._fbusy = true;
  clearTimeout(slot.fbT);
  slot.label.textContent = `Video ${slot.idx + 1} — mengunduh preview…`;
  try {
    const r = await api(`/yt-preview?url=${encodeURIComponent(slot.link)}`);
    if (!CUT_SLOTS.includes(slot)) { slot._fbusy = false; return; }
    // Hanya buang media lama — JANGAN innerHTML='' karena ikut menghapus
    // tombol × hapus video yang menempel di frame.
    slot.frame.querySelectorAll('iframe,video').forEach((n) => n.remove());
    const v = document.createElement('video');
    v.controls = true;
    v.playsInline = true;
    v.preload = 'auto';
    v.style.cssText = 'width:100%;height:100%;background:#000;display:block';
    v.src = media(r.url);
    slot.frame.appendChild(v);
    slot.ctrl = cutVideoCtrl(slot, v);
    const wasSel = cutSelSlot() === slot;
    if (wasSel) CUT_PLAYER = slot.ctrl;
    v.addEventListener('loadedmetadata', () => {
      slot.ctrl._dur = v.duration || 0;
      slot.label.textContent = `Video ${slot.idx + 1} · ${fmtTc(v.duration || 0)} · lokal`;
      cutTlRender(slot);
    });
    if (wasSel) cutMarkStatus('Preview lokal siap — Tandai Awal (Q) / Akhir (W) aktif.');
  } catch (e) {
    slot.dead = true;
    slot._fbFail = true; // jangan retry otomatis — klik × lalu paste ulang kalau mau coba lagi
    slot.label.textContent = `Video ${slot.idx + 1} — preview gagal`;
    if (cutSelSlot() === slot) {
      cutMarkStatus(`Preview lokal gagal: ${e.message || e} — isi kolom manual seperti biasa.`);
    }
  }
  slot._fbusy = false;
}

function cutPlayerSetup() {
  const wrap = $('cut-player-wrap');
  const np = $('cut-noplayer');
  const strip = $('cut-player-strip');
  if (!wrap || !strip) return;
  const seenV = new Set();
  const links = parseUrlLines()
    .map((l) => ({ link: l, vid: ytVideoId(l) }))
    .filter((x) => x.vid && !seenV.has(x.vid) && seenV.add(x.vid))
    .slice(0, 10);
  if (!links.length) {
    wrap.classList.add('hidden');
    CUT_SLOTS = [];
    CUT_SEL = -1;
    CUT_PLAYER = null;
    cutTabsRender();
    // Tanpa link YouTube: baris potong berlaku untuk file/tanpa video tertentu.
    cutSyncToUrl('');
    if (np) {
      np.classList.remove('hidden');
      np.textContent = parseUrlLines().length
        ? 'Marker streaming hanya untuk link YouTube — isi kolom manual seperti biasa.'
        : 'Tempel link YouTube (bisa lebih dari satu) untuk memakai marker In/Out streaming.';
    }
    return;
  }
  if (np) np.classList.add('hidden');
  wrap.classList.remove('hidden');
  ytBindMsg();
  // Buang slot yang link-nya sudah tidak ada; sisanya dipakai ulang
  // (memindah node iframe tidak me-reload player).
  const wanted = new Set(links.map((x) => x.vid));
  CUT_SLOTS = CUT_SLOTS.filter((s) => wanted.has(s.vid));
  strip.innerHTML = '';
  links.forEach((x, i) => {
    let s = CUT_SLOTS.find((sl) => sl.vid === x.vid);
    if (!s) {
      s = cutMakeSlot(x.link, x.vid, i);
      CUT_SLOTS.push(s);
      cutSlotFallback(s); // langsung unduh preview lokal — tanpa iframe
    }
    s.idx = i;
    if (!s._fbusy && !s.dead) {
      const d = s.ctrl.getDuration();
      s.label.textContent = d > 0
        ? `Video ${i + 1} · ${fmtTc(d)} · lokal`
        : `Video ${i + 1} — memuat preview…`;
    }
    strip.append(s.el);
  });
  // Pertahankan pilihan sebelumnya bila masih ada; default video pertama.
  const prevVid = CUT_PLAYER && CUT_PLAYER._vid;
  const target = CUT_SLOTS.find((s) => s.vid === prevVid) || CUT_SLOTS[0];
  if (target) cutSelectSlot(target);
}

function cutMarkIn() {
  const slot = cutActiveSlot();
  if (!slot || !slot.ctrl || typeof slot.ctrl.getCurrentTime !== 'function') {
    return toast('Pilih video di strip player dulu.', true);
  }
  if (!(slot.ctrl.getDuration() > 0)) {
    return cutMarkStatus('Video belum termuat / tidak bisa diputar — coba video YouTube lain atau isi manual.');
  }
  const row = cutFirstEmptyRow();
  if (!row) {
    cutMarkStatus('');
    return toast('Slot potong manual (10/10) sudah penuh', true);
  }
  slot._pendRow = row;
  slot._pendS = slot.ctrl.getCurrentTime();
  slot._pendE = null;
  cutViewEnsure(slot, slot._pendS);
  cutRowSetTime(row, 's', slot._pendS);
  cutTlRender(slot);
  cutMarkStatus(`Video ${slot.idx + 1} — Mulai: ${fmtTc(slot._pendS)} → baris ${row.dataset.i} — tekan W / geser penanda`);
}

function cutMarkOut() {
  const slot = cutActiveSlot();
  if (!slot || !slot.ctrl || typeof slot.ctrl.getCurrentTime !== 'function') return;
  if (slot._pendS == null || !slot._pendRow) {
    cutMarkStatus('Tandai Awal (Q) dulu.');
    return;
  }
  slot._pendE = slot.ctrl.getCurrentTime();
  cutViewEnsure(slot, slot._pendE);
  cutRowSetTime(slot._pendRow, 'e', slot._pendE);
  cutTlRender(slot);
  cutTryCommit(slot);
}

{ const mi = $('cut-mark-in');
  if (mi) mi.onclick = cutMarkIn; }
{ const mo = $('cut-mark-out');
  if (mo) mo.onclick = cutMarkOut; }
{ const mp = $('cut-play-toggle');
  if (mp) mp.onclick = () => {
    if (!CUT_PLAYER) return;
    try {
      const st = CUT_PLAYER.getPlayerState?.();
      if (st === 1) CUT_PLAYER.pauseVideo(); else CUT_PLAYER.playVideo();
    } catch { /* abaikan */ }
  }; }
document.addEventListener('keydown', (ev) => {
  const modal = $('cut-modal');
  if (!modal || modal.classList.contains('hidden')) return;
  const t = ev.target;
  // Input potong hanya menerima angka — Q/W tidak mungkin diketik di sana,
  // jadi shortcut tetap boleh jalan walau kursor ada di kolom waktu.
  const inCutInput = t && t.classList && (t.classList.contains('cut-s') || t.classList.contains('cut-e'));
  if (t && !inCutInput && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
  const k = ev.key.toLowerCase();
  if (k === 'q') { ev.preventDefault(); cutMarkIn(); }
  else if (k === 'w') { ev.preventDefault(); cutMarkOut(); }
});
// Klik di dalam iframe YouTube memindahkan fokus keyboard KE iframe —
// keydown Q/W lalu tidak sampai ke halaman. Saat modal Potong Manual
// terbuka, kembalikan fokus begitu ada iframe yang mengambilnya.
setInterval(() => {
  const modal = $('cut-modal');
  if (!modal || modal.classList.contains('hidden')) return;
  const ae = document.activeElement;
  if (ae && ae.tagName === 'IFRAME') { try { ae.blur(); } catch { /* abaikan */ } }
}, 300);

// ---------- Edit: section aktif -> label sticky + nav sidebar ----------
(function initEditSectSpy() {
  const col = document.querySelector('.ez-leftcol');
  const cur = document.getElementById('ez-sectcur');
  const navBtns = [...document.querySelectorAll('#nav-edit-sub button')];
  if (!col || !cur) return;
  // [selector, label sticky, index nav-sub] — index sesuai urutan tombol sidebar
  const SECTIONS = [
    ['#edt-p-format', '1 · Format output', 0],
    ['#edt-p-subtitle', '2 · Subtitle', 1],
    ['.ez-titlebar', '3 · Thumbnail', 2],
    ['.ez-card.ez-thcard', '3 · Thumbnail', 2],
    ['.ez-clipcol', '3 · Thumbnail', 2],
    ['.ez-resultcol', '4 · Render', 3],
  ];
  function spy() {
    if (!col.clientHeight) return;
    // di dasar scroll, section terakhir (Render) tidak pernah mencapai
    // garis probe karena lebih pendek dari viewport — paksa aktif di sana
    const scrollable = col.scrollHeight > col.clientHeight + 6;
    const nearEnd = scrollable && col.scrollTop + col.clientHeight >= col.scrollHeight - 6;
    let label = SECTIONS[0][1], zone = 0;
    if (nearEnd) {
      label = '4 · Render'; zone = 3;
    } else {
      const limit = col.getBoundingClientRect().top + 48;
      for (const [sel, lbl, zi] of SECTIONS) {
        const el = col.querySelector(sel);
        if (!el || !el.offsetHeight) continue;
        if (el.getBoundingClientRect().top <= limit) { label = lbl; zone = zi; }
      }
    }
    if (cur.textContent !== label) cur.textContent = label;
    navBtns.forEach((b, i) => b.classList.toggle('on', i === zone));
  }
  col.addEventListener('scroll', spy, { passive: true });
  // ganti format output mengubah tinggi section tanpa scroll — amati
  // perubahan atribut (class/style) di seluruh kolom supaya label ikut
  new MutationObserver(spy).observe(col, {
    childList: true, subtree: true,
    attributes: true, attributeFilter: ['class', 'style', 'hidden'],
  });
  spy();
})();

// ---------- sesi: progres + galeri ----------

const RUN = { start: null, stage: null, pct: 0, detail: '', timer: null, stages: new Set() };

async function openSession(id) {
  current = id;
  Object.assign(RUN, { start: null, stage: null, pct: 0, detail: '', stages: new Set() });
  show('session');
  $('gallery').innerHTML = '';
  $('s-log').textContent = '';
  await renderSession();
  if (es) es.close();
  es = IS_APK ? apkEventSource(id) : new EventSource(media(`/sessions/${id}/events`));
  es.onmessage = (m) => onEvent(JSON.parse(m.data));
  clearInterval(RUN.timer);
  RUN.timer = setInterval(tickTime, 1000);
}

let renderTimer = null;
function scheduleRender() {
  clearTimeout(renderTimer);
  renderTimer = setTimeout(renderSession, 250);
}

function onEvent(e) {
  if (e.kind === 'log') {
    const pre = $('s-log');
    pre.textContent += e.text + '\n';
    pre.scrollTop = pre.scrollHeight;
    return;
  }
  if (e.kind === 'stage') {
    if (RUNNING.includes(e.stage) && (!RUN.start || ['done', 'error', 'cancelled'].includes(RUN.stage))) RUN.start = e.ts;
    RUN.stage = e.stage;
    RUN.stages.add(e.stage);
    if (!RUNNING.includes(e.stage)) RUN.end = e.ts;
    else RUN.end = null;
    RUN.pct = 0;
    RUN.detail = '';
    drawProgress();
    scheduleRender();
    return;
  }
  if (e.kind === 'progress') {
    if (!RUN.start) RUN.start = e.ts;
    RUN.stage = e.stage;
    RUN.stages.add(e.stage);
    RUN.pct = e.pct;
    RUN.detail = e.detail || '';
    drawProgress();
    return;
  }
  scheduleRender();
}

function tickTime() {
  if (!RUN.start) { $('p-time').textContent = ''; return; }
  const end = RUN.end || Date.now() / 1000;
  $('p-time').textContent = `${RUNNING.includes(RUN.stage) ? 'Berjalan' : 'Waktu'} ${fmtElapsed(end - RUN.start)}`;
}

function drawProgress(session) {
  const stage = RUN.stage || (session && session.stage) || 'queued';
  const running = RUNNING.includes(stage);
  const box = $('progress');
  box.classList.toggle('done', stage === 'done');
  box.classList.toggle('error', stage === 'error');
  box.classList.toggle('cancelled', stage === 'cancelled');
  box.classList.toggle('compact', stage === 'done');
  const fc = (session && session.fc_used !== undefined) ? !!session.fc_used
    : (RUN.stages.has('fetch_clips') || stage === 'fetch_clips');
  const total = stage === 'done' ? 100 : overallPct(stage, RUN.pct, fc);
  $('p-pct').textContent = running || stage === 'done' ? `${Math.floor(total)}%` : STAGE_LABEL[stage];
  $('bar-fill').style.width = `${total}%`;
  let label = STAGE_LABEL[stage] || stage;
  if (running && STAGES.includes(stage)) label = `${label} · ${Math.floor(RUN.pct || 0)}%`;
  if (stage === 'done' && session) {
    const ok = session.clips.filter((c) => c.status === 'done').length;
    label = `${ok} klip selesai`;
  }
  if (!running && stage !== 'done') $('p-pct').textContent = '';
  $('p-stage').textContent = label;
  $('p-detail').textContent = running ? RUN.detail : '';
  const idx = STAGES.indexOf(stage);
  $('steps').querySelectorAll('li').forEach((li, i) => {
    li.classList.toggle('on', i === idx);
    li.classList.toggle('done', idx > i || stage === 'done');
  });
  $('s-cancel').classList.toggle('hidden', !running);
  $('s-retry').classList.toggle('hidden', !['error', 'cancelled'].includes(stage));
  // badge progres di sidebar (nav Proses) — selalu tampil selama proses aktif
  const np = $('nav-proc-prog');
  if (np) {
    const showBadge = running;
    np.classList.toggle('hidden', !showBadge);
    if (showBadge) {
      np.textContent = `${Math.floor(total)}%`;
      np.style.setProperty('--np', `${total}%`);
      np.title = `${STAGE_LABEL[stage] || stage} · ${Math.floor(total)}%`;
    }
  }
  tickTime();
}

async function renderSession() {
  if (!current) return;
  let s;
  try { s = await api(`/sessions/${current}`); } catch (e) { return toast(e.message, true); }
  if (!RUN.stage || !RUNNING.includes(RUN.stage)) RUN.stage = s.stage;
  $('s-title').textContent = s.title || s.source_url || 'Sesi';
  $('s-title').title = s.title || s.source_url || '';
  $('s-meta').textContent = [s.width && `${s.width}×${s.height}`, s.duration_s && fmtDur(s.duration_s),
    s.created_at && s.created_at.replace('T', ' ').slice(0, 16)].filter(Boolean).join(' · ');
  const running = RUNNING.includes(s.stage);
  $('s-render').disabled = running || !s.clips.length;
  $('s-folder').dataset.path = s.result_dir;
  drawProgress(s);
  const err = $('s-error');
  const failed = s.clips.filter((c) => c.status === 'failed').length;
  const msg = s.stage === 'error' ? s.error : (s.stage === 'done' && failed ? `${failed} klip gagal dirender. Buka kartunya untuk detail, lalu render ulang.` : '');
  err.classList.toggle('hidden', !msg);
  err.textContent = msg || '';

  const g = $('gallery');
  const playing = [...g.querySelectorAll('video')].some((v) => !v.paused);
  if (playing && !running) return; // jangan ganggu video yang sedang diputar
  g.innerHTML = '';
  if (!s.clips.length) {
    if (!running) g.append(el('div', { class: 'empty' }, el('p', {}, s.stage === 'error' ? 'Belum ada klip karena proses berhenti sebelum AI memilih momen.' : 'Belum ada klip.')));
    return;
  }
  for (const c of s.clips) g.append(clipCard(c, running));
}

function clipSegs(c) {
  try {
    const arr = Array.isArray(c.segments) ? c.segments : JSON.parse(c.segments || '[]');
    return Array.isArray(arr) ? arr.filter((x) => x && Number(x.e) > Number(x.s)) : [];
  } catch { return []; }
}

function clipCard(c, running) {
  const shape = c.format === 'square' ? ' square' : c.format === 'landscape' ? ' landscape' : '';
  const ver = encodeURIComponent(c.updated_at);
  let inner;
  if (c.status === 'done') {
    inner = el('video', { src: `${media(`/clips/${c.id}/video`)}&v=${ver}`, controls: true, preload: 'metadata',
      poster: c.thumb_path ? `${media(`/clips/${c.id}/thumb`)}&v=${ver}` : null });
  } else {
    const txt = c.status === 'failed' ? 'Render gagal' : c.status === 'rendering' ? 'Sedang render…'
      : c.status === 'tracking' ? 'Mencari wajah…' : c.status === 'cancelled' ? 'Dibatalkan' : 'Menunggu giliran';
    inner = el('div', { class: 'ph' }, el('span', { class: c.status === 'failed' ? 'state-err' : '' }, txt),
      c.status === 'failed' && c.error ? el('span', { class: 'sub' }, c.error.slice(0, 140)) : null);
  }
  const segs = clipSegs(c);
  const dur = segs.length ? segs.reduce((a, x) => a + (Number(x.e) - Number(x.s)), 0) : (c.end_s - c.start_s);
  const metaTxt = segs.length
    ? `${Math.round(dur)} dtk · ${segs.length} potongan · ${FORMAT_LABEL[c.format]}`
    : `${Math.round(dur)} dtk · ${FORMAT_LABEL[c.format]} · mulai ${fmtDur(c.start_s)}`;
  const note = trackNote(c);
  return el('article', { class: `clip ${c.status}` },
    el('div', { class: `media${shape}` }, inner,
      el('span', { class: 'rank' }, `#${c.rank}`),
      el('span', { class: 'score', title: `Hook ${c.score_hook} · Flow ${c.score_flow} · Value ${c.score_value}` }, String(c.score_total))),
    el('div', { class: 'title', title: c.reason || '' }, c.hook_title),
    el('div', { class: 'meta' }, metaTxt),
    note ? el('div', { class: 'sub' }, note) : null,
    el('div', { class: 'actions' },
      el('button', { class: 'primary sm', disabled: running, onclick: () => openEdit(c.session_id, c.id) }, 'Edit'),
      c.output_path && isWeb ? el('a', { class: 'ghost sm', href: media(`/clips/${c.id}/video`), download: c.output_path.split('/').pop() }, 'Unduh MP4') : null,
      c.output_path && !isWeb ? el('button', { class: 'ghost sm', onclick: () => K.showItem(c.output_path) }, 'Tampilkan file') : null,
      c.status === 'failed' ? el('button', { class: 'ghost sm', disabled: running, onclick: () => rerenderClip(c) }, 'Render ulang') : null));
}

async function rerenderClip(c) {
  try {
    await api(`/clips/${c.id}/render`, { method: 'POST' });
    toast(`Klip #${c.rank} masuk antrian render.`);
    scheduleRender();
  } catch (e) { toast(e.message, true); }
}

function trackNote(c) {
  const tags = [];
  const segs = clipSegs(c);
  if (segs.length) tags.push(`✂️ Kompilasi ${segs.length} potongan`);
  if (c.heat_score >= 55) tags.push(`🔥 Most Replayed ${c.heat_score}%`);
  if (c.hook_clip_on) tags.push('⚡ Hook 5 dtk');
  if (c.format === 'gaming916') {
    try {
      const gc = JSON.parse(c.gaming_crop || '{}');
      if (gc.mode === 'manual') {
        tags.push('Crop manual');
        return tags.join(' · ');
      }
    } catch { /* abaikan */ }
  }
  const t = c.tracking;
  if (t && c.face_tracking) {
    if (c.format === 'gaming916') tags.push(t.facecam ? 'Facecam ketemu' : 'Facecam tengah');
    else if (['face916', 'square'].includes(c.format)) {
      if (t.face_shots < t.shots) tags.push(`${t.shots - t.face_shots} shot tanpa wajah`);
      if (c.format === 'face916' && t.dual_shots) tags.push(`${t.dual_shots} shot 2 orang`);
    }
  }
  return tags.join(' · ');
}

$('back').onclick = () => show('history');
$('s-folder').onclick = () => K.openPath($('s-folder').dataset.path);
$('s-cancel').onclick = async () => {
  const sid = PROC_SID || current; if (!sid) return;
  // Tombol tidak pernah dikunci — klik ulang selalu mengirim permintaan batal.
  // Backend memaksa status "Dibatalkan" setelah 10 dtk bila proses belum berhenti.
  try {
    await api(`/sessions/${sid}/cancel`, { method: 'POST' });
    toast('Membatalkan…');
  } catch (e) { toast(e.message, true); }
};
$('s-retry').onclick = async () => {
  const sid = PROC_SID || current; if (!sid) return;
  try { await api(`/sessions/${sid}/retry`, { method: 'POST' }); RUN.start = null; scheduleRender(); pollActive(); } catch (e) { toast(e.message, true); }
};
$('s-render').onclick = async () => {
  try { await api(`/sessions/${current}/render-all`, { method: 'POST' }); RUN.start = null; scheduleRender(); pollActive(); } catch (e) { toast(e.message, true); }
};

// ---------- indikator proses di sidebar ----------

let activeTimer = null;
let ACTIVE_ID = null;
const AJ_C = 2 * Math.PI * 31; // keliling lingkaran r=31
async function pollActive() {
  clearTimeout(activeTimer);
  let data = { jobs: [] };
  try { data = await api('/active'); } catch { /* abaikan */ }
  const box = $('active-job');
  const jobs = data.jobs || [];
  box.classList.toggle('hidden', !jobs.length);
  ACTIVE_ID = jobs.length ? jobs[0].id : null;
  if (jobs.length) {
    const pct = Math.max(0, Math.min(100, Math.round(data.percent || 0)));
    const fg = $('aj-ring-fg');
    fg.style.strokeDasharray = `${AJ_C}`;
    fg.style.strokeDashoffset = `${AJ_C * (1 - pct / 100)}`;
    $('aj-pct').textContent = `${pct}%`;
    const finished = jobs.filter((j) => (j.overall || 0) >= 100).length;
    const still = jobs.length - finished;
    $('aj-sub').textContent = still > 0
      ? `Memproses ${finished} / ${jobs.length} video`
      : `${pct}% Selesai`;
    box.onclick = () => show('process');
    activeTimer = setTimeout(pollActive, 1000);
  } else if (document.querySelector('#view-history.on')) {
    // batch selesai -> segarkan tab Berhasil/Gagal (dedupe backend sudah jalan)
    loadHistory();
  }
}

// ---------- history ----------

function statusChip(s) {
  if (RUNNING.includes(s.stage)) return el('span', { class: 'st run' }, 'Sedang diproses');
  if (s.stage === 'done') return el('span', { class: 'st done' }, `Selesai · ${s.done_count} klip`);
  if (s.stage === 'error') return el('span', { class: 'st error', title: s.error || '' }, 'Gagal');
  if (s.stage === 'cancelled') return el('span', { class: 'st cancelled' }, 'Dibatalkan');
  return el('span', { class: 'st' }, s.stage);
}

// ---------- Hasil video: tab Berhasil / Gagal ----------

const HV = { tab: 'ok', sessions: [], pendingRetry: new Set(), clips: {} };
const hvIsFail = (s) => ['error', 'cancelled'].includes(s.stage);
function ytVideoId(u) {
  const m = String(u || '').match(/(?:youtube\.com\/(?:watch\?[^#]*v=|shorts\/|live\/|embed\/)|youtu\.be\/|studio\.youtube\.com\/video\/)([\w-]{11})/);
  return m ? m[1] : '';
}

function hvBindTabs() {
  const bk = $('hv-back');
  if (bk && !bk._hvBound) {
    bk._hvBound = true;
    bk.onclick = () => show('process');
  }
  const ref = $('hv-refresh');
  if (ref && !ref._hvBound) {
    ref._hvBound = true;
    ref.onclick = async () => {
      ref.disabled = true;
      const old = ref.textContent;
      ref.textContent = 'Memindai...';
      try {
        const outDir = ($('outdir') && ($('outdir').title || $('outdir').textContent || '').trim())
          || (() => { try { return localStorage.getItem('klipku_output_dir') || ''; } catch { return ''; } })();
        const r = await api('/api/videos/sync', { method: 'POST', body: { output_dir: outDir || undefined } });
        const n = (r && (r.touched || (r.completed || []).length || r.promoted)) || 0;
        const extra = r && r.removed_failed ? `, ${r.removed_failed} entri Gagal dibersihkan` : '';
        toast(n ? `Daftar hasil video diperbarui (${n} proyek disinkronkan${extra}).` : `Daftar hasil video diperbarui${extra}.`);
      } catch (e) {
        toast(e.message, true);
      } finally {
        ref.disabled = false;
        ref.textContent = old || '↻ Perbarui';
      }
      loadHistory();
    };
  }
  document.querySelectorAll('.hv-tabs [data-hv]').forEach((b) => {
    if (b._hvBound) return;
    b._hvBound = true;
    b.onclick = () => {
      HV.tab = b.dataset.hv;
      document.querySelectorAll('.hv-tabs [data-hv]').forEach((x) => {
        const on = x === b;
        x.classList.toggle('on', on);
        x.setAttribute('aria-selected', String(on));
      });
      renderHistoryList();
    };
  });
  const del = $('hv-del-fail');
  if (del && !del._hvBound) {
    del._hvBound = true;
    del.onclick = async () => {
      const fails = HV.sessions.filter(hvIsFail);
      if (!fails.length) return;
      if (!confirm(`Hapus ${fails.length} proses gagal dari daftar?`)) return;
      for (const s of fails) {
        try { await api(`/sessions/${s.id}`, { method: 'DELETE' }); } catch { /* lanjut */ }
      }
      toast(`${fails.length} proses gagal dihapus.`);
      loadHistory();
    };
  }
}

// Kolom hasil video: judul sesi di atas, klip momen jejer ke kanan (scroll horizontal)
function hvSessionCol(s) {
  const when = new Date(s.created_at).toLocaleString('id-ID', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  const del = el('button', {
    class: 'ghost sm', 'aria-label': 'Hapus sesi',
    onclick: async (ev) => {
      ev.stopPropagation();
      if (!confirm('Hapus sesi ini dari Hasil video? File klip yang sudah jadi tetap ada di folder hasil.')) return;
      await api(`/sessions/${s.id}`, { method: 'DELETE' });
      loadHistory();
    },
  }, 'Hapus');
  const head = el('div', { class: 'hv-col-head' },
    el('div', { class: 'min0' },
      el('div', { class: 'hv-col-title', title: `${s.title || s.source_url || ''} — klik untuk edit`,
        role: 'button', tabindex: '0', onclick: () => openEdit(s.id),
        onkeydown: (ev) => { if (ev.key === 'Enter') openEdit(s.id); } },
        s.title || s.source_url || s.source_path || 'Tanpa judul'),
      el('div', { class: 'hint' },
        [when, s.duration_s ? `video ${fmtDur(s.duration_s)}` : null,
         `${s.done_count || 0} klip`].filter(Boolean).join(' · '))),
    statusChip(s),
    el('button', { class: 'primary hv-edit-btn', onclick: () => openEdit(s.id) }, 'Edit'),
    el('button', { class: 'ghost sm', onclick: () => openSession(s.id) }, 'Detail'),
    del);
  const clipsBox = el('div', { class: 'hv-clips' });
  const fill = () => {
    const clips = HV.clips[s.id];
    clipsBox.innerHTML = '';
    if (!clips) { clipsBox.append(el('p', { class: 'hint' }, 'Memuat klip…')); return; }
    if (!clips.length) { clipsBox.append(el('p', { class: 'hint' }, 'Belum ada klip.')); return; }
    const running = RUNNING.includes(s.stage);
    for (const c of clips) clipsBox.append(clipCard(c, running));
  };
  fill();
  if (!(s.id in HV.clips)) {
    api(`/sessions/${s.id}`)
      .then((d) => { HV.clips[s.id] = d.clips || []; fill(); })
      .catch(() => { HV.clips[s.id] = []; fill(); });
  }
  return el('div', { class: 'hv-col' }, head, clipsBox);
}

function renderHistoryList() {
  const box = $('history-list');
  box.innerHTML = '';
  const fails = HV.sessions.filter(hvIsFail);
  const oks = HV.sessions.filter((s) => !hvIsFail(s));
  const on = HV.tab === 'fail' ? fails : oks;
  const okN = $('hv-ok-n'); if (okN) okN.textContent = String(oks.length);
  const fN = $('hv-fail-n'); if (fN) fN.textContent = String(fails.length);
  const delAll = $('hv-del-fail');
  if (delAll) delAll.classList.toggle('hidden', !fails.length);
  if (!on.length) {
    box.append(el('div', { class: 'empty' }, el('p', {},
      HV.tab === 'fail' ? 'Tidak ada proses yang gagal' : 'Belum ada video yang berhasil diproses'),
      HV.tab === 'ok' ? el('button', { class: 'primary', onclick: () => show('create') }, 'Buat klip pertama') : null));
    return;
  }
  for (const s of on) {
    if (!hvIsFail(s)) { box.append(hvSessionCol(s)); continue; }
    const img = s.cover_clip ? el('img', { src: media(`/clips/${s.cover_clip}/thumb`), alt: '' }) : el('div', { class: 'noimg' });
    const del = el('button', {
      class: 'ghost sm', 'aria-label': 'Hapus sesi',
      onclick: async (ev) => {
        ev.stopPropagation();
        if (!confirm('Hapus sesi ini dari Hasil video? File klip yang sudah jadi tetap ada di folder hasil.')) return;
        await api(`/sessions/${s.id}`, { method: 'DELETE' });
        loadHistory();
      },
    }, 'Hapus');
    const when = new Date(s.created_at).toLocaleString('id-ID', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
    const acts = [del];
    if (hvIsFail(s)) {
      const busy = HV.pendingRetry.has(s.id);
      acts.unshift(el('button', {
        class: 'primary sm', type: 'button', disabled: busy,
        onclick: async (ev) => {
          ev.stopPropagation();
          const btn = ev.currentTarget;
          if (btn.disabled || HV.pendingRetry.has(s.id)) return;
          HV.pendingRetry.add(s.id);
          btn.disabled = true;
          const oldTxt = btn.textContent;
          btn.textContent = 'Memproses...';
          const vid = ytVideoId(s.source_url);
          const tkey = String(s.title || '').trim().toLowerCase();
          const sameSrc = (x) => hvIsFail(x) && x.id !== s.id && (
            (vid && ytVideoId(x.source_url) === vid) ||
            (tkey.length >= 10 && String(x.title || '').trim().toLowerCase() === tkey));
          try {
            // hapus catatan gagal kembar (video_id / judul sama) di backend dulu
            try {
              await api('/api/history/delete', {
                method: 'POST',
                body: { video_id: vid || undefined, url: s.source_url || undefined,
                        title: s.title || undefined, exclude_id: s.id },
              });
            } catch { /* gagal hapus kembar tidak membatalkan retry */ }
            // retry-fresh: sesi gagal dihapus permanen dari DB, sesi baru dibuat
            const ns = await api(`/sessions/${s.id}/retry-fresh`, { method: 'POST' });
            HV.pendingRetry.delete(s.id);
            // buang item yang diklik + semua catatan gagal kembar untuk sumber sama
            HV.sessions = HV.sessions.filter((x) => x.id !== s.id && !sameSrc(x));
            if (ns && ns.id) HV.sessions.unshift(ns);
            renderHistoryList();
            toast('Proses diulang — dipantau di halaman Proses.');
            show('process');
            pollActive();
          } catch (e) {
            HV.pendingRetry.delete(s.id);
            btn.disabled = false;
            btn.textContent = oldTxt;
            toast(e.message, true);
          }
        },
      }, busy ? 'Memproses...' : 'Coba Lagi'));
    }
    const meta = el('div', { class: 'meta' },
      el('div', { class: 't' }, s.title || s.source_url || s.source_path || 'Tanpa judul'),
      el('div', { class: 'hint' }, [when, s.duration_s ? `video ${fmtDur(s.duration_s)}` : null,
        hvIsFail(s) && s.error ? String(s.error).slice(0, 80) : null].filter(Boolean).join(' · ')));
    const openItem = () => (hvIsFail(s) ? openSession(s.id) : openEdit(s.id));
    box.append(el('div', { class: 'item', role: 'button', tabindex: '0', onclick: openItem,
      onkeydown: (ev) => { if (ev.key === 'Enter') openItem(); } },
      img, meta, statusChip(s), ...acts));
  }
}

let HIST_TIMER = null;
let HIST_SIG = '';

async function loadHistory() {
  hvBindTabs();
  try {
    const data = await api('/sessions?limit=100');
    HV.sessions = data.sessions || [];
    HV.clips = {};
    HIST_SIG = HV.sessions.map((s) => `${s.id}:${s.updated_at || ''}`).join('|');
  } catch (e) { return toast(e.message, true); }
  renderHistoryList();
}

// Refresh ringan tiap 10 dtk selama di halaman Hasil video: hanya render ulang
// bila ada sesi baru/berubah — hasil terbaru selalu muncul di urutan atas.
async function loadHistorySoft() {
  try {
    const data = await api('/sessions?limit=100');
    const sig = (data.sessions || []).map((s) => `${s.id}:${s.updated_at || ''}`).join('|');
    if (sig === HIST_SIG) return;
    HIST_SIG = sig;
    HV.sessions = data.sessions || [];
    HV.clips = {};
    renderHistoryList();
  } catch { /* abaikan — coba lagi siklus berikutnya */ }
}

// ---------- Edit: studio 3 zona — strip thumbnail, preview utama, panel kontrol + cover ----------

const EDT = {
  sid: null, session: null, clips: [], active: null, frameWH: null,
  format: 'template916', face: true, subs: true, styleId: null,
  uniTpl: '', uniTpls: [], customStyleId: null,
  hookSec: 3, trans: 'fade', sound: 'none',
  people: 'auto', blurLv: 20, gameSwap: false, fcVideo: '', fcAudioTop: false,
  singleScreen: false,        // format 9:16: ON = 1 layar, OFF = split 2 orang
  th: { top: null, bottom: null },
  thPos: { top: { x: 0, y: 0 }, bottom: { x: 0, y: 0 } },
  titlePos: { x: 0, y: 0 },
  genTitle: null, titleHistory: [], titleOn: true, titleFx: 'normal', titleAnim: 'normal',
  titleFont: '', titleSize: 90,
  ccStyles: [], ccLoaded: false,
  faceCands: [], facesKey: '', facesSid: null, facesDone: false,
  channels: { youtube: '', facebook: '', instagram: '', tiktok: '' },
  chanOff: {},
  logoPath: '', logoSize: 20, // ukuran logo permanen 20%
  resultPath: '',             // path file video hasil render gabungan
};
function edtLogoSyncUI() {
  const nm = $('edt-logo-name');
  if (nm) nm.textContent = EDT.logoPath ? String(EDT.logoPath).split(/[\\/]/).pop() : 'belum ada';
  const cl = $('edt-logo-clear');
  if (cl) cl.classList.toggle('hidden', !EDT.logoPath);
}
function edtFcVideoSyncUI() {
  const nm = $('edt-fcvideo-name');
  if (nm) nm.textContent = EDT.fcVideo ? String(EDT.fcVideo).split(/[\\/]/).pop() : 'dari video sumber';
  const cl = $('edt-fcvideo-clear');
  if (cl) cl.classList.toggle('hidden', !EDT.fcVideo);
  const ar = $('edt-fcaudio-row');
  if (ar) ar.classList.toggle('hidden', !EDT.fcVideo);
}
function edtFcVideoApply(path) {
  EDT.fcVideo = path || '';
  edtFcVideoSyncUI();
  edtPreviewSync();
}
function edtLogoApply(path, sizePct) {
  EDT.logoPath = path || '';
  EDT.logoSize = 20;
  try {
    if (EDT.logoPath) localStorage.setItem('cu_creator_logo', EDT.logoPath);
    else localStorage.removeItem('cu_creator_logo');
    localStorage.setItem('cu_logo_size', String(EDT.logoSize));
  } catch { /* abaikan */ }
  edtLogoSyncUI();
  edtSchedulePreviewVideo();
  scheduleEditSave();
}
function edtLogoLoad() {
  // prioritas: logo tersimpan di format_options klip aktif -> localStorage global
  let p = '', sz = 0;
  try {
    const fo = JSON.parse((edtActive() || {}).format_options || '{}');
    const f = fo[EDT.format] || {};
    if (f.creator_logo) p = String(f.creator_logo);
    if (+f.logo_size > 0) sz = Math.round(+f.logo_size * 100);
  } catch { /* abaikan */ }
  if (!p) { try { p = localStorage.getItem('cu_creator_logo') || ''; } catch { p = ''; } }
  if (!sz) { try { sz = parseInt(localStorage.getItem('cu_logo_size') || '30', 10) || 30; } catch { sz = 30; } }
  EDT.logoPath = p;
  EDT.logoSize = 20; // permanen 20% — ukuran tersimpan diabaikan
  edtLogoSyncUI();
}
const EDT_CHAN_KEYS = ['youtube', 'facebook', 'instagram', 'tiktok'];
function edtChannelsAll() {
  const o = {};
  for (const k of EDT_CHAN_KEYS) {
    const v = String(EDT.channels[k] || '').trim().slice(0, 60);
    if (v) o[k] = v;
  }
  return o;
}
function edtChannelsClean() {
  const o = edtChannelsAll();
  for (const k of EDT_CHAN_KEYS) if (EDT.chanOff[k]) delete o[k];
  return o;
}
function edtFoApplyLogo(o) {
  if (EDT.logoPath) { o.creator_logo = EDT.logoPath; o.logo_size = 0.20; }
  else { delete o.creator_logo; delete o.logo_size; }
}
function edtChanNamesSaved() {
  try { return JSON.parse(localStorage.getItem('cu_chan_names') || 'null'); } catch { return null; }
}
function edtChannelSync() {
  for (const k of EDT_CHAN_KEYS) {
    const inp = $(`edt-ch-${k}`);
    if (inp) EDT.channels[k] = inp.value;
  }
  const src = $('edt-ch-source');
  if (src) EDT.sourceChan = src.value;
  // persist nama channel secara global agar tidak hilang saat app ditutup
  try {
    localStorage.setItem('cu_chan_names', JSON.stringify({
      ...edtChannelsAll(), source: String(EDT.sourceChan || '').trim().slice(0, 80),
    }));
  } catch { /* abaikan */ }
  edtSchedulePreviewVideo();
  scheduleEditSave();
}
function edtChanOffSync() {
  document.querySelectorAll('.edt-ch-on').forEach((cb) => {
    const k = cb.dataset.k;
    if (cb.checked) delete EDT.chanOff[k]; else EDT.chanOff[k] = true;
  });
}
function edtChannelsFill(src) {
  for (const k of EDT_CHAN_KEYS) {
    const v = src && src[k] != null ? String(src[k]) : '';
    EDT.channels[k] = v;
    const inp = $(`edt-ch-${k}`);
    if (inp) inp.value = v;
  }
}
function edtChanClipSync() {
  const c = edtActive();
  const inp = $('edt-ch-source');
  // klip tanpa source_channel -> pakai nama tersimpan global, jangan kosongkan input
  const _saved = edtChanNamesSaved();
  const _fb = _saved ? String(_saved.source || '').trim() : '';
  if (inp && c && document.activeElement !== inp) inp.value = c.source_channel || _fb;
  edtChannelSync();
}

function pauseAllEditVideos() {
  document.querySelectorAll('#view-edit video, #view-edit audio').forEach((m) => {
    try { m.pause(); } catch { /* abaikan */ }
  });
}

async function openEdit(sid, clipId) {
  let s;
  try { s = await api(`/sessions/${sid}`); } catch (e) { return toast(e.message, true); }
  EDT.sid = sid;
  EDT.session = s;
  EDT.clips = s.clips || [];
  EDT.customStyleId = null;
  EDT.resultPath = '';
  edtResultFileSync();
  const done = EDT.clips.filter((c) => c.status === 'done');
  const ref = done[0] || EDT.clips[0];
  if (ref) {
    EDT.format = ref.format || 'template916';
    EDT.face = !!ref.face_tracking;
    EDT.subs = ref.subtitle_on !== false;
    EDT.styleId = ref.caption_style_id || null;
  }
  const want = clipId && EDT.clips.find((x) => x.id === clipId);
  EDT.active = (want || done[0] || EDT.clips[0] || {}).id || null;
  EDT.uniTpl = '';
  try {
    const fo = JSON.parse((ref && ref.format_options) || '{}');
    const fopts = fo[EDT.format] || {};
    EDT.uniTpl = fopts.uni_template || '';
    if (fopts.fx && typeof UNI_FX !== 'undefined' && UNI_FX.some(([id]) => id === fopts.fx)) {
      EDT.titleFx = fopts.fx;
    }
    if (fopts.title_anim) EDT.titleAnim = fopts.title_anim;
    if (fopts.title_font) EDT.titleFont = fopts.title_font;
    const _p = String(fopts.people || '').toLowerCase();
    EDT.people = _p === 'auto' ? 'auto' : ([2, 3, 4].includes(+fopts.people) ? +fopts.people : 2);
    EDT.blurLv = +fopts.blur > 0 ? +fopts.blur : 20;
    if (fopts.channels && typeof fopts.channels === 'object') edtChannelsFill(fopts.channels);
    // fallback: nama channel tersimpan global (tidak hilang antar sesi/app restart)
    const _gn = edtChanNamesSaved();
    if (_gn) {
      if (!Object.keys(edtChannelsAll()).length) edtChannelsFill(_gn);
      const _gs = String(_gn.source || '').trim();
      const _si = $('edt-ch-source');
      if (_gs && _si && !_si.value.trim()) _si.value = _gs;
    }
  } catch { /* abaikan */ }
  try { EDT.gameSwap = !!(JSON.parse((ref && ref.gaming_crop) || '{}').swap); } catch { EDT.gameSwap = false; }
  try {
    const _fo = JSON.parse((ref && ref.format_options) || '{}');
    EDT.singleScreen = !!((_fo.face916 || {}).split_screen === false);
  } catch { /* abaikan */ }
  if (!STYLES.length) await loadStyles();
  EDT.sessTitle = s.title || s.source_url || '';
  EDT.sessDims = s.width && s.height ? `${s.width}×${s.height}` : '';
  const st = $('edt-src-title');
  if (st) { st.textContent = s.title || s.source_url || 'Video sumber'; st.title = st.textContent; }
  edtHeadSync();
  show('edit');
  renderEditStrip();
  edtLogoLoad();
  edtLoadVideo();
  edtControlsSync();
  edtChanClipSync();
  edtThOnClip();
  edtFacesLoad();
}

function edtActive() { return EDT.clips.find((c) => c.id === EDT.active) || null; }
function edtHeadSync() {
  const c = edtActive();
  const t = $('edt-title');
  if (t) { t.textContent = c ? (c.hook_title || `Klip #${c.rank}`) : 'Edit'; t.title = t.textContent; }
  const bt = $('edt-big-title');
  if (bt) { bt.textContent = c ? (c.hook_title || `Klip #${c.rank}`) : (EDT.sessTitle || 'Edit'); bt.title = bt.textContent; }
  const bs = $('edt-big-sub');
  if (bs) bs.textContent = [EDT.sessTitle, EDT.sessDims,
    `${EDT.clips.filter((x) => x.status === 'done').length} klip siap`]
    .filter(Boolean).join(' · ');
  const m = $('edt-meta');
  if (m) m.textContent = [EDT.sessTitle, EDT.sessDims,
    `${EDT.clips.filter((x) => x.status === 'done').length} klip siap`]
    .filter(Boolean).join(' · ');
  edtResultFileSync();
}
// klip 'done' atau 'failed' yang masih punya file output bisa dipilih & dirender ulang
function edtClipReady(c) { return !!c && (c.status === 'done' || (c.status === 'failed' && !!c.output_path)); }

function edtClipDur(c) {
  const segs = clipSegs(c);
  return segs.length ? segs.reduce((a, x) => a + (Number(x.e) - Number(x.s)), 0) : (c.end_s - c.start_s);
}

function renderEditStrip() {
  const box = $('edt-strip');
  if (!box) return;
  box.innerHTML = '';
  if (!EDT.clips.length) {
    box.append(el('p', { class: 'hint' }, 'Proyek ini belum punya klip.'));
    return;
  }
  for (const c of EDT.clips) {
    const pick = () => {
      if (EDT.active === c.id) return;
      const v = $('edt-video'); if (v) v.pause();
      const rv = $('edt-result'); if (rv) rv.pause();
      // simpan nama channel sumber yang diketik ke klip sebelumnya
      const prev = edtActive();
      const sinp = $('edt-ch-source');
      if (prev && sinp && String(sinp.value || '').trim() !== String(prev.source_channel || '').trim()) {
        const sv = String(sinp.value || '').trim().slice(0, 80);
        prev.source_channel = sv || null;
        api(`/clips/${prev.id}`, { method: 'PATCH', body: { source_channel: sv } }).catch(() => {});
      }
      EDT.active = c.id;
      edtChanClipSync();
      edtHeadSync();
      edtResultFileSync();
      renderEditStrip();
      edtStripCenter(true);
      edtLoadVideo();
      edtPreviewSync();
      edtThOnClip();
      edtFacesLoad();
    };
    const card = el('div', {
      class: `edt-pick${EDT.active === c.id ? ' on' : ''}${c.status === 'done' ? '' : ' off'}`,
      role: 'button', tabindex: '0', title: c.hook_title || '', onclick: pick,
      onkeydown: (ev) => { if (ev.key === 'Enter') pick(); },
    });
    const thumbBox = el('div', { class: 'edt-pick-thumb' });
    if (c.status === 'done') {
      thumbBox.append(el('img', {
        src: `${media(`/clips/${c.id}/thumb`)}&v=${encodeURIComponent(c.updated_at || '')}`,
        alt: '', loading: 'lazy',
      }));
    } else {
      thumbBox.append(el('div', { class: 'edt-pick-ph' },
        { failed: 'Render gagal', rendering: 'Render…', tracking: 'Analisis…', cancelled: 'Batal' }[c.status] || 'Belum siap'));
    }
    thumbBox.append(el('span', { class: 'edt-pick-title' }, c.hook_title || `Klip #${c.rank}`));
    card.append(thumbBox);
    card.append(el('div', { class: 'edt-pick-meta' },
      el('span', { class: 'edt-clip-rank' }, `#${c.rank}`),
      /pengisi otomatis/i.test(c.reason || '') ? el('span', { class: 'hint auto-badge' }, 'Otomatis') : null,
      c.needs_review ? el('span', { class: 'hint review-badge', title: 'Mode otomatis: skor rendah / hasil coba ulang / pengisi heatmap — periksa sebelum upload' }, 'Perlu dicek') : null,
      c.title_pending ? el('span', { class: 'hint tp-badge', title: 'Judul belum dipoles AI (kuota habis) — klik "Buat ulang dengan AI" di kolom judul' }, 'Judul mentah') : null,
      el('span', { class: 'hint' }, `${Math.round(edtClipDur(c))} dtk`)));
    box.append(card);
  }
  renderClipPanels();
  edtStripCenter();
  requestAnimationFrame(edtStripFocus);
  box.querySelectorAll('.edt-pick-thumb img').forEach((im) => {
    if (!im.complete) im.addEventListener('load', () => { edtStripCenter(); edtStripFocus(); }, { once: true });
  });
}

function edtStripCenter(smooth) {
  const box = $('edt-strip');
  if (!box) return;
  const on = box.querySelector('.edt-pick.on');
  if (!on) return;
  const r = on.getBoundingClientRect();
  const s = box.getBoundingClientRect();
  const target = box.scrollTop + (r.top + r.height / 2) - (s.top + s.height / 2);
  box.scrollTo({ top: target, behavior: smooth ? 'smooth' : 'auto' });
}

function edtStripFocus() {
  const box = $('edt-strip');
  if (!box) return;
  const s = box.getBoundingClientRect();
  const mid = s.top + s.height / 2;
  const half = s.height / 2 || 1;
  box.querySelectorAll('.edt-pick').forEach((card) => {
    const r = card.getBoundingClientRect();
    const d = Math.abs(r.top + r.height / 2 - mid) / half;
    // maksimal 1.0 — kartu tidak boleh lebih besar dari slot layout-nya,
    // kalau tidak thumbnail "keluar" menimpa kartu tetangga
    const sc = Math.max(0.8, 1.0 - d * 0.22);
    card.style.transform = `scale(${sc.toFixed(3)})`;
    card.style.zIndex = sc > 0.88 ? '3' : '1';
    card.classList.toggle('focus', sc > 0.88);
  });
}

(function () {
  const box = $('edt-strip');
  if (!box) return;
  let tick = false;
  box.addEventListener('scroll', () => {
    if (tick) return;
    tick = true;
    requestAnimationFrame(() => { tick = false; edtStripFocus(); });
  });
})();

// Format output: cover-flow — item di bawah mouse tampil besar, lainnya kecil
function edtFmtMouseFocus(ev) {
  const box = $('edt-format');
  if (!box) return;
  const mx = ev.clientX, my = ev.clientY;
  box.querySelectorAll('button').forEach((b) => {
    const r = b.getBoundingClientRect();
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    const d = Math.hypot(mx - cx, my - cy) / 140;
    const sc = Math.max(0.6, 1.22 - d);
    b.style.transform = `scale(${sc.toFixed(3)})`;
    b.style.zIndex = sc > 1 ? '3' : '1';
    b.classList.toggle('focus', sc > 1.05);
  });
}

function edtFmtMouseReset() {
  const box = $('edt-format');
  if (!box) return;
  box.querySelectorAll('button').forEach((b) => {
    b.style.transform = '';
    b.style.zIndex = '';
    b.classList.remove('focus');
  });
}

(function () {
  const box = $('edt-format');
  if (!box) return;
  let tick = false;
  box.addEventListener('mousemove', (ev) => {
    if (tick) return;
    tick = true;
    requestAnimationFrame(() => { tick = false; edtFmtMouseFocus(ev); });
  });
  box.addEventListener('mouseleave', edtFmtMouseReset);
})();

function edtLoadVideo() {
  const c = edtActive();
  const v = $('edt-video');
  if (!v) return;
  v.pause();
  EDT.frameWH = null;
  edtFrameRatioApply();
  _edtCueData = null; _cueIdx = -1; _cueActive = -1; _cueSpans = [];
  const _ov = $('edt-sub-overlay');
  if (_ov) _ov.innerHTML = '';
  if (!edtClipReady(c)) {
    v.removeAttribute('src');
    try { v.load(); } catch { /* abaikan */ }
    const sh = $('edt-stage-hint');
    if (sh) sh.textContent = 'Pilih klip di atas untuk memuat preview.';
    return;
  }
  v.src = `${media(`/clips/${c.id}/video`)}&v=${encodeURIComponent(c.updated_at || '')}`;
  const sh2 = $('edt-stage-hint');
  if (sh2) sh2.textContent = `Klip #${c.rank} — ${c.hook_title || ''}`;
  edtSchedulePreviewVideo();
}

// Preview video pendek per format — render draft 4 dtk di backend, diputar di
// panel kanan sebagai review sebelum render penuh.
let _edtPvTimer = null, _edtPvSeq = 0;
let _edtPvBusy = false, _edtPvAgain = false;

function edtSchedulePreviewVideo() {
  if (!EDT.sid) return;
  clearTimeout(_edtPvTimer);
  _edtPvTimer = setTimeout(edtLoadPreviewVideo, 900);
}

async function edtLoadPreviewVideo() {
  const c = edtActive();
  const v = $('edt-video');
  if (!edtClipReady(c) || !v) return;
  if (_edtPvBusy) { _edtPvAgain = true; return; }
  _edtPvBusy = true;
  const seq = ++_edtPvSeq;
  try {
    const fmt = EDT.format;
    let fo = {};
    try { fo = JSON.parse(c.format_options || '{}'); } catch { fo = {}; }
    const cur = { ...(fo[fmt] || {}) };
    if (fmt === 'template916' || fmt === 'square') {
      cur.template_id = null; cur.preset_id = null;
      if (EDT.uniTpl) cur.uni_template = EDT.uniTpl; else delete cur.uni_template;
    } else {
      delete cur.uni_template; delete cur.template_id; delete cur.preset_id;
    }
    if (fmt === 'face916') {
      cur.people = EDT.people; cur.split_screen = !EDT.singleScreen;
      // nama artis terdeteksi -> label nama di video 9:16 (per-shot, panel orangnya)
      const an = (EDT.faceCands || [])
        .filter((f) => (f.name || '').trim())
        .map((f) => ({ name: String(f.name).trim().slice(0, 40), t: +f.t || 0, crop: f.crop || null }))
        .slice(0, 10);
      if (an.length) cur.artist_names = an; else delete cur.artist_names;
    }
    if (fmt === 'blurbg916') cur.blur = EDT.blurLv;
    if (fmt === 'gaming916') {
      const _isImg = /\.(png|jpe?g|webp|bmp|gif)$/i.test(EDT.fcVideo || '');
      if (EDT.fcVideo && _isImg) { cur.facecam_image = EDT.fcVideo; delete cur.facecam_video; }
      else if (EDT.fcVideo) { cur.facecam_video = EDT.fcVideo; delete cur.facecam_image; }
      else { delete cur.facecam_video; delete cur.facecam_image; }
      if (EDT.fcVideo) cur.audio_top = !!EDT.fcAudioTop; else delete cur.audio_top;
    }
    edtFoApplyLogo(cur);
    const ch = edtChannelsAll();
    const off = EDT_CHAN_KEYS.filter((k) => EDT.chanOff[k]);
    for (const k of Object.keys(fo)) {
      const o = { ...(fo[k] || {}) };
      if (Object.keys(ch).length) o.channels = ch; else delete o.channels;
      if (off.length) o.channels_off = off.slice(); else delete o.channels_off;
      edtFoApplyLogo(o);
      fo[k] = o;
    }
    fo[fmt] = { ...(fo[fmt] || {}), ...cur,
      ...(Object.keys(ch).length ? { channels: ch } : {}),
      ...(off.length ? { channels_off: off.slice() } : {}) };
    if (!Object.keys(ch).length) delete fo[fmt].channels;
    if (!off.length) delete fo[fmt].channels_off;
    if (EDT.titleOn === false) fo[fmt].title_off = true; else delete fo[fmt].title_off;
    {
      const _fxv = String(EDT.titleFx || 'normal');
      if (_fxv !== 'normal' && !_fxv.startsWith('cc:')) { fo[fmt].fx = _fxv; delete fo[fmt].capcut; }
      else {
        delete fo[fmt].fx;
        const _cc = _fxv.startsWith('cc:') ? edtCcParams(_fxv.slice(3)) : null;
        if (_cc) fo[fmt].capcut = _cc; else delete fo[fmt].capcut;
      }
      if (EDT.titleAnim && EDT.titleAnim !== 'normal') fo[fmt].title_anim = EDT.titleAnim;
      else delete fo[fmt].title_anim;
      if (EDT.titleFont) fo[fmt].title_font = EDT.titleFont; else delete fo[fmt].title_font;
    }
    // durasi preview = seluruh durasi klip yang sudah dipotong (maks 30 dtk)
    const cdur = edtClipDurS(c);
    const pvStyleId = await edtResolveStyleId().catch(() => null);
    const body = {
      format: fmt, face_tracking: ['face916', 'square', 'gaming916'].includes(fmt) ? true : EDT.face,
      // Subtitle tidak pernah di-burn ke preview — overlay HTML live yang
      // menampilkannya, jadi frame video tetap sama untuk semua gaya subtitle
      // (cache backend juga tidak lagi terpengaruh perubahan style).
      subtitle_on: false, caption_style_id: pvStyleId || EDT.customStyleId || EDT.styleId,
      format_options: fo, timestamp: 0, seconds: cdur,
      source_channel: String(EDT.sourceChan || '').trim().slice(0, 80),
    };
    if (fmt === 'gaming916') {
      let gc = {};
      try { gc = JSON.parse(c.gaming_crop || '{}'); } catch { gc = {}; }
      gc.swap = EDT.gameSwap;
      body.gaming_crop = gc;
    }
    const res = await fetch(`${B.url}/clips/${c.id}/preview-video`, {
      method: 'POST',
      headers: { 'X-Klipku-Token': B.token, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok || seq !== _edtPvSeq) return;
    const d = await res.json().catch(() => null);
    if (!d || !d.url || seq !== _edtPvSeq) return;
    v.src = `${media(d.url)}&v=${Date.now()}`;
    v.load();
  } catch { /* pertahankan video lama */ }
  finally {
    _edtPvBusy = false;
    if (_edtPvAgain) { _edtPvAgain = false; edtSchedulePreviewVideo(); }
  }
}

const EDT_FMT_CLS = {
  face916: 'f-face', template916: 'f-tpl', gaming916: 'f-gaming',
  blurbg916: 'f-blur', square: 'f-square', landscape: 'f-land',
  original: 'f-land',
};
const EDT_FMT_TAG = {
  gaming916: 'GAMING', blurbg916: 'BLUR BG', template916: 'TEMPLATE',
  face916: 'FACE 9:16', square: 'SQUARE', landscape: 'LANDSCAPE', original: 'ASLI',
};

function _bg(elm, url, extraCls) {
  if (!elm) return;
  elm.classList.toggle('hidden', !url);
  if (extraCls) elm.classList.toggle(extraCls, !!url);
  if (url) {
    if (elm.dataset.src !== url) { elm.src = url; elm.dataset.src = url; }
  } else {
    elm.removeAttribute('src');
    delete elm.dataset.src;
  }
}

function edtFrameRatioApply() {
  const frame = $('edt-frame');
  if (!frame) return;
  const wh = EDT.frameWH;
  const wrap = frame.parentElement;
  if (wh && wh.w && wh.h && wrap) {
    // ukuran mengikuti rasio video asli, muat penuh tanpa letterbox
    const r = wh.w / wh.h;
    const maxW = Math.max(120, wrap.clientWidth - 8);
    const maxH = Math.max(160, window.innerHeight * 0.52);
    let w = maxH * r, h = maxH;
    if (w > maxW) { w = maxW; h = w / r; }
    frame.style.width = `${Math.round(w)}px`;
    frame.style.height = `${Math.round(h)}px`;
    frame.style.aspectRatio = 'auto';
    frame.style.maxHeight = 'none';
  } else {
    frame.style.width = 'min(100%, 300px)';
    frame.style.height = 'auto';
    frame.style.aspectRatio = '16 / 9';
    frame.style.maxHeight = '';
  }
}
window.addEventListener('resize', () => { if (EDT.sid) edtFrameRatioApply(); });

function edtPreviewSync() {
  const frame = $('edt-frame');
  if (!frame || !EDT.sid) return;
  frame.className = `edt-frame ${EDT_FMT_CLS[EDT.format] || 'f-face'}`;
  edtFrameRatioApply();
  edtSubPreview();
  edtSchedulePreviewVideo();
  scheduleEditSave();
}

(function () {
  const v = $('edt-video');
  if (!v) return;
  v.addEventListener('loadedmetadata', () => {
    if (v.videoWidth && v.videoHeight) {
      EDT.frameWH = { w: v.videoWidth, h: v.videoHeight };
      edtFrameRatioApply();
    }
  });
  v.addEventListener('emptied', () => { EDT.frameWH = null; edtFrameRatioApply(); });
})();

function edtFeatSync() {
  const f = EDT.format;
  const show = (id, on) => { const n = $(id); if (n) n.classList.toggle('hidden', !on); };
  show('edt-p-template', f === 'template916' || f === 'square');
  show('edt-feat-face916', f === 'face916');
  show('edt-feat-blur916', f === 'blurbg916');
  show('edt-feat-gaming916', f === 'gaming916');
}

const edtFmt = choice('edt-format', (v) => { EDT.format = v; edtFeatSync(); edtTplRender(); edtPreviewSync(); });
$('edt-gameswap').addEventListener('change', () => { EDT.gameSwap = $('edt-gameswap').checked; edtPreviewSync(); });
{ const ton = $('edt-title-on');
  if (ton) ton.addEventListener('change', () => {
    EDT.titleOn = ton.checked;
    edtThDraw();
    edtPreviewSync();
    scheduleEditSave();
  }); }
// Template judul: 17 preset (normal + 16 fx) + template CapCut — sinkron dgn
// backend _fx_title_items / capcut.py. Popup berisi preview visual tiap gaya.
function edtCcParams(sid) {
  const s = (EDT.ccStyles || []).find((x) => x.id === sid);
  return s ? s.params : null;
}
function edtFxName(id) {
  if (typeof id === 'string' && id.startsWith('cc:')) {
    const s = (EDT.ccStyles || []).find((x) => `cc:${x.id}` === id);
    return s ? s.name : 'CapCut';
  }
  const f = (typeof UNI_FX !== 'undefined') ? UNI_FX.find(([k]) => k === id) : null;
  return f ? f[1] : 'Normal';
}
async function edtCcLoad() {
  if (EDT.ccLoaded) return;
  EDT.ccLoaded = true;
  try {
    const r = await api('/api/capcut/styles');
    EDT.ccStyles = r.styles || [];
  } catch { EDT.ccStyles = []; }
  edtFxSync();
  edtThDraw();
}
// Preview live gaya CapCut: teks contoh di-style langsung dari params
// (fill/gradient, stroke, shadow) — lebih informatif daripada cover_icon.
function edtCcHexRgba(hex, a) {
  const h = String(hex || '').replace('#', '');
  if (h.length !== 6) return hex || '#000';
  const n = parseInt(h, 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a == null ? 1 : a})`;
}
function edtCcPreviewEl(p) {
  // Layered preview meniru renderer ASS: shadow glow (bawah) → ring stroke
  // (terluas→tersempit) → fill utama. Semua layer absolute di atas sizer.
  const wrap = el('span', { class: 'cc-prev-wrap' });
  wrap.style.cssText = 'position:relative;display:block;text-align:center;padding:6px 2px';
  const FF = (EDT.titleFont || 'Poppins').replace(/["\\]/g, '');
  if (EDT.titleFont) ensureFont(EDT.titleFont);
  const FS = 22;
  const L = 'position:absolute;left:0;right:0;top:0;display:block;text-align:center;' +
    `font:800 ${FS}px "${FF}", sans-serif;line-height:1.15;` +
    'paint-order:stroke fill;-webkit-text-stroke-join:round;';
  const mk = () => { const s = el('span', {}, 'CONTOH'); s.style.cssText = L; return s; };
  // shadow layers → text-shadow majemuk (CSS mendukung list)
  const shadows = (Array.isArray(p.shadows) && p.shadows.length ? p.shadows
    : (p.shadow && p.shadow.color ? [p.shadow] : [])).slice(0, 6);
  const shCss = shadows.filter((s) => s.color && (s.dist || 0) > 0).map((s) => {
    const px = Math.max(1, Math.round(FS * s.dist * 0.04));
    const a = (s.angle || 0) * Math.PI / 180;
    const dx = Math.round(px * Math.sin(a));
    const dy = Math.round(-px * Math.cos(a));
    const blur = (s.feather || 0) > 0 ? Math.max(1, Math.round(FS * s.feather * 0.5))
      : Math.round(px * 0.6);
    return `${dx}px ${dy}px ${blur}px ${edtCcHexRgba(s.color, s.alpha)}`;
  });
  if (shCss.length) {
    const sh = mk();
    sh.style.color = 'transparent';
    sh.style.textShadow = shCss.join(', ');
    wrap.append(sh);
  }
  // stroke rings — semua kecuali tersempit jadi underlay; tersempit di fill utama
  const strokes = (Array.isArray(p.strokes) && p.strokes.length ? p.strokes
    : (p.stroke && parseFloat(p.stroke_w || 0) > 0
      ? [{ color: p.stroke, w: parseFloat(p.stroke_w), alpha: 1 }] : []))
    .filter((s) => s.color && (parseFloat(s.w) || 0) > 0);
  strokes.slice(0, -1).forEach((st) => {
    const r = mk();
    r.style.color = 'transparent';
    r.style.webkitTextStroke = `${(parseFloat(st.w) * 0.5).toFixed(3)}em ${st.color}`;
    if ((st.alpha == null ? 1 : st.alpha) < 1) r.style.opacity = st.alpha;
    wrap.append(r);
  });
  // fill utama + stroke tersempit
  const sp = mk();
  if (p.fill2 && p.fill2 !== p.fill) {
    sp.style.background = `linear-gradient(180deg, ${p.fill || '#fff'}, ${p.fill2})`;
    sp.style.webkitBackgroundClip = 'text';
    sp.style.backgroundClip = 'text';
    sp.style.color = 'transparent';
  } else {
    sp.style.color = p.fill || '#FFFFFF';
  }
  const last = strokes[strokes.length - 1];
  if (last) sp.style.webkitTextStroke = `${(parseFloat(last.w) * 0.5).toFixed(3)}em ${last.color}`;
  wrap.append(sp);
  // sizer (in-flow) supaya wrap punya tinggi
  const sz = el('span', {}, 'CONTOH');
  sz.style.cssText = `visibility:hidden;font:800 ${FS}px "${FF}", sans-serif;line-height:1.15;`;
  wrap.append(sz);
  return wrap;
}
// Daftar animasi judul — id harus sama dgn _TITLE_ANIMS di backend render.py
// (_title_anim_tags). Preview CSS di style.css (.anim-prev.ax-*).
const EDT_ANIMS = [
  ['normal', 'Normal', ''],
  ['fade', 'Fade', 'ax-fade'],
  ['pop', 'Pop', 'ax-pop'],
  ['bounce', 'Memantul', 'ax-bounce'],
  ['naik', 'Naik', 'ax-slideup'],
  ['kiri', 'Geser Kiri', 'ax-slideleft'],
  ['kanan', 'Geser Kanan', 'ax-slideright'],
  ['putar', 'Putar', 'ax-spin'],
  ['zoom', 'Zoom', 'ax-zoom'],
];
// Sinkron select font judul — opsi = semua family font yang dikenal backend
// (bawaan + custom + CapCut). '' = default per format.
function edtFontSelectSync() {
  const sel = $('edt-title-font');
  if (!sel || !FONTS.length) return;
  const cur = sel.value || EDT.titleFont || '';
  sel.innerHTML = '';
  sel.append(el('option', { value: '' }, '— Default —'));
  FONTS.forEach((n) => sel.append(el('option', { value: n }, n)));
  sel.value = FONTS.includes(cur) ? cur : (EDT.titleFont && FONTS.includes(EDT.titleFont) ? EDT.titleFont : '');
  EDT.titleFont = sel.value;
}
{ const fsel = $('edt-title-font');
  if (fsel) fsel.addEventListener('change', () => {
    EDT.titleFont = fsel.value;
    if (EDT.titleFont) {
      ensureFont(EDT.titleFont);
      // font load async — gambar ulang kanvas & kartu saat font siap
      document.fonts && document.fonts.load(`800 20px "${EDT.titleFont}"`)
        .then(() => { edtThDraw(); edtFxSync(); }).catch(() => {});
    }
    // render ulang kartu CapCut & Animasi supaya preview langsung pakai font baru
    const cc = $('edt-cc-grid'), ag = $('edt-anim-grid');
    if (cc) cc.querySelectorAll('.fx-card').forEach((n) => n.remove());
    if (ag) ag.querySelectorAll('.fx-card').forEach((n) => n.remove());
    edtFxSync();
    edtThDraw();
    edtPreviewSync();
    scheduleEditSave();
  }); }
{ const ts = $('edt-title-size');
  if (ts) {
    ts.value = String(EDT.titleSize || 90);
    const tv0 = $('edt-title-size-val'); if (tv0) tv0.textContent = ts.value;
    ts.addEventListener('input', () => {
      EDT.titleSize = Math.max(40, Math.min(140, +ts.value || 90));
      const tv = $('edt-title-size-val'); if (tv) tv.textContent = ts.value;
      edtThDraw();
      scheduleEditSave();
    });
  } }
function edtFxSync() {
  const grid = $('edt-fx-grid');
  const cc = $('edt-cc-grid');
  const ag = $('edt-anim-grid');
  const btn = $('edt-title-fx-btn');
  edtFontSelectSync();
  // section Animasi: kartu dengan preview gerak CSS (loop)
  if (ag && !ag.children.length) {
    for (const [id, name, css] of EDT_ANIMS) {
      const pv = el('span', { class: `anim-prev ${css}`.trim() }, 'CONTOH');
      if (EDT.titleFont) { pv.style.fontFamily = `"${EDT.titleFont.replace(/["\\]/g, '')}", sans-serif`; ensureFont(EDT.titleFont); }
      const b = el('button', { class: 'fx-card', type: 'button', role: 'radio',
        'aria-checked': 'false', title: name, 'data-anim': id },
        el('span', { class: 'fx-thumb' }, pv),
        el('span', {}, name));
      b.onclick = () => {
        EDT.titleAnim = id;
        edtPreviewSync();
        scheduleEditSave();
        edtFxSync();
        edtFxPop(false);
      };
      ag.append(b);
    }
  }
  if (grid && typeof UNI_FX !== 'undefined' && !grid.children.length) {
    for (const [id, name, sample] of UNI_FX) {
      const b = el('button', { class: `fx-card fx-${id}`, type: 'button', role: 'radio',
        'aria-checked': 'false', title: name, 'data-fx': id },
        el('span', { class: 'fx-thumb' }),
        el('span', {}, name));
      b.querySelector('.fx-thumb').innerHTML = sample;
      b.onclick = () => {
        EDT.titleFx = id;
        edtThDraw();
        edtPreviewSync();
        scheduleEditSave();
        edtFxSync();
        edtFxPop(false);
      };
      grid.append(b);
    }
  }
  // section CapCut: kartu berisi cover_icon.png asli dari CapCut
  if (cc && !cc.dataset.built) {
    cc.dataset.built = '1';
    if (!EDT.ccStyles.length) {
      cc.append(el('div', { class: 'ez-fxpop-empty' },
        'Belum ada template CapCut — install CapCut PC & pakai text style, lalu klik ⟳'));
    }
    const rescan = el('button', { class: 'ghost sm', type: 'button',
      title: 'Pindai ulang cache CapCut PC' }, '⟳ Impor ulang');
    rescan.onclick = async () => {
      rescan.disabled = true;
      try { await api('/api/capcut/import', { method: 'POST' }); } catch { /* abaikan */ }
      EDT.ccLoaded = false;
      await edtCcLoad();
      rescan.disabled = false;
    };
    cc.append(rescan);
  }
  if (cc && EDT.ccStyles.length) {
    // render ulang hanya bila jumlah berubah (cover sudah ada)
    const want = EDT.ccStyles.length;
    const cards = cc.querySelectorAll('.fx-card');
    if (cards.length !== want) {
      cc.querySelectorAll('.fx-card,.ez-fxpop-empty').forEach((n) => n.remove());
      for (const s of EDT.ccStyles) {
        const fid = `cc:${s.id}`;
        const b = el('button', { class: 'fx-card', type: 'button', role: 'radio',
          'aria-checked': 'false', title: s.name, 'data-fx': fid },
          el('span', { class: 'fx-thumb' }, edtCcPreviewEl(s.params || {})),
          el('span', {}, s.name));
        b.onclick = () => {
          EDT.titleFx = fid;
          edtThDraw();
          edtPreviewSync();
          scheduleEditSave();
          edtFxSync();
          edtFxPop(false);
        };
        cc.append(b);
      }
    }
  }
  const cur = EDT.titleFx || 'normal';
  if (grid) [...grid.children].forEach((c) => {
    if (!c.dataset.fx) return;
    const on = c.dataset.fx === cur && !cur.startsWith('cc:');
    c.classList.toggle('on', on);
    c.setAttribute('aria-checked', String(on));
  });
  if (cc) [...cc.children].forEach((c) => {
    if (!c.dataset.fx) return;
    const on = c.dataset.fx === cur;
    c.classList.toggle('on', on);
    c.setAttribute('aria-checked', String(on));
  });
  const curA = EDT.titleAnim || 'normal';
  if (ag) [...ag.children].forEach((c) => {
    if (!c.dataset.anim) return;
    const on = c.dataset.anim === curA;
    c.classList.toggle('on', on);
    c.setAttribute('aria-checked', String(on));
  });
  if (btn) {
    const an = (EDT_ANIMS.find(([id]) => id === curA) || [])[1];
    btn.textContent = `${edtFxName(cur)}${an && an !== 'Normal' ? ` · ${an}` : ''} ▾`;
  }
}
function edtFxPop(open) {
  const p = $('edt-fx-pop');
  if (!p) return;
  p.classList.toggle('hidden', !open);
  if (open) {
    edtCcLoad();
    // buka di tab sesuai pilihan aktif: gaya CapCut -> tab CapCut
    edtFxTab(String(EDT.titleFx || '').startsWith('cc:') ? 'cc' : 'fx');
  }
}
{ const fx = $('edt-title-fx-btn');
  if (fx) fx.addEventListener('click', () => { edtFxSync(); edtFxPop(true); }); }
function edtFxTab(name) {
  const p = $('edt-fx-pop');
  if (!p) return;
  p.querySelectorAll('.ez-fxpop-tab').forEach((t) => {
    const on = t.dataset.tab === name;
    t.classList.toggle('on', on);
    t.setAttribute('aria-selected', String(on));
  });
  const show = { fx: 'edt-fx-grid', cc: 'edt-cc-grid', anim: 'edt-anim-grid' }[name] || 'edt-fx-grid';
  ['edt-fx-grid', 'edt-cc-grid', 'edt-anim-grid'].forEach((id) => {
    const g = $(id);
    if (g) g.classList.toggle('hidden', id !== show);
  });
}
{ const tp = $('edt-fx-pop');
  if (tp) tp.querySelectorAll('.ez-fxpop-tab').forEach((t) => {
    t.addEventListener('click', () => edtFxTab(t.dataset.tab));
  }); }
{ const px = $('edt-fx-pop-x');
  if (px) px.addEventListener('click', () => edtFxPop(false)); }
{ const pp = $('edt-fx-pop');
  if (pp) pp.addEventListener('click', (e) => { if (e.target === pp) edtFxPop(false); }); }
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') edtFxPop(false);
});
{ const ss = $('edt-single-screen');
  if (ss) ss.addEventListener('change', () => {
    EDT.singleScreen = ss.checked;
    edtPreviewSync();
    scheduleEditSave();
  }); }
$('edt-subs-on').addEventListener('change', () => {
  EDT.subs = $('edt-subs-on').checked;
  edtControlsSync();
  edtPreviewSync();
  scheduleEditSave();
});
for (const k of EDT_CHAN_KEYS) {
  const inp = $(`edt-ch-${k}`);
  if (inp) inp.addEventListener('input', edtChannelSync);
}
{
  const sinp = $('edt-ch-source');
  if (sinp) sinp.addEventListener('input', edtChannelSync);
  document.querySelectorAll('.edt-ch-on').forEach((cb) => {
    cb.addEventListener('change', () => { edtChanOffSync(); edtChannelSync(); });
  });
  const sv = $('edt-ch-save');
  if (sv) sv.addEventListener('click', () => {
    edtChannelSync();
    const profs = uniChanProfiles();
    const p = { ...(edtChannelsAll ? edtChannelsAll() : {}), source: String(EDT.sourceChan || '').trim() };
    if (Object.keys(p).some((k) => p[k])) {
      profs.push(p);
      try { localStorage.setItem('cu_chan_profiles', JSON.stringify(profs.slice(-10))); } catch { /* abaikan */ }
    }
    toast('Profil channel tersimpan.');
  });
  const dl = $('edt-ch-del');
  if (dl) dl.addEventListener('click', () => {
    ['source', ...EDT_CHAN_KEYS].forEach((k) => {
      const i = $(`edt-ch-${k}`);
      if (i) i.value = '';
    });
    edtChannelSync();
    toast('Nama channel dihapus.');
  });
  const lp = $('edt-logo-pick');
  if (lp) lp.addEventListener('click', async () => {
    try {
      let p = null;
      if (isWeb) {
        const f = await pickBrowserFile('.png,.jpg,.jpeg,.webp');
        if (f) p = (await uploadFile('asset', f)).path;
      } else {
        p = await K.pickImage();
      }
      if (!p) return;
      edtLogoApply(p, EDT.logoSize);
    } catch (e) { toast(e.message, true); }
  });
  const lc = $('edt-logo-clear');
  if (lc) lc.addEventListener('click', () => edtLogoApply('', EDT.logoSize));
  const fp = $('edt-fcvideo-pick');
  if (fp) fp.addEventListener('click', async () => {
    try {
      let p = null;
      if (isWeb) {
        const f = await pickBrowserFile('video/*,image/*,.mp4,.mov,.mkv,.webm,.m4v,.avi,.png,.jpg,.jpeg,.webp,.bmp,.gif');
        if (f) p = (await uploadFile('asset', f)).path;
      } else {
        p = (K.pickMedia ? await K.pickMedia() : await K.pickVideo());
      }
      if (p) edtFcVideoApply(p);
    } catch (e) { toast(e.message, true); }
  });
  const fcl = $('edt-fcvideo-clear');
  if (fcl) fcl.addEventListener('click', () => edtFcVideoApply(''));
  const fat = $('edt-fcaudio-top');
  if (fat) fat.addEventListener('change', () => { EDT.fcAudioTop = fat.checked; edtPreviewSync(); });
}
function edtSegPick(id, fn) {
  const box = $(id);
  if (!box) return;
  box.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-v]');
    if (!b) return;
    [...box.children].forEach((x) => {
      const on = x === b;
      x.classList.toggle('on', on);
      x.setAttribute('aria-checked', String(on));
    });
    fn(b.dataset.v);
  });
}
edtSegPick('edt-people', (v) => { EDT.people = Math.min(4, Math.max(2, +v || 2)); edtPreviewSync(); });
edtSegPick('edt-blur', (v) => { EDT.blurLv = Math.min(48, Math.max(2, +v || 20)); edtPreviewSync(); });
// Label % posisi subtitle — horizontal selalu tengah (backend \pos lebar/2).
function edtSubPosLabel() {
  const hid = $('edt-sub-pos');
  const lb = $('edt-sub-posval');
  if (hid && lb) lb.textContent = `${hid.value || 70}%`;
}
$('edt-shoot-auto').addEventListener('click', async () => {
  const c = edtActive();
  if (!edtClipReady(c)) return toast('Pilih klip selesai dulu.', true);
  EDT.people = 'auto';
  EDT.face = true;
  let fo = {};
  try { fo = JSON.parse(c.format_options || '{}'); } catch { fo = {}; }
  const cur = { ...(fo.face916 || {}) };
  cur.people = 'auto';
  cur.split_screen = !EDT.singleScreen;
  fo.face916 = cur;
  try {
    await api(`/clips/${c.id}`, {
      method: 'PATCH',
      body: { format: 'face916', face_tracking: true, format_options: fo },
    });
    await api(`/clips/${c.id}/render`, { method: 'POST' });
    toast('Shoot otomatis berjalan — kamera mengikuti suara pembicara.');
    if (typeof pollActive === 'function') pollActive();
    edtSchedulePreviewVideo();
    scheduleEditSave();
  } catch (e) { toast(e.message, true); }
});
edtFeatSync();
$('edt-tr-on').addEventListener('change', () => { $('edt-sub-lang').disabled = !$('edt-tr-on').checked; });
$('edt-sub-lang').disabled = true;
['edt-sub-font', 'edt-sub-size', 'edt-sub-color',
 'edt-sub-lspace', 'edt-sub-emph', 'edt-sub-emphc'].forEach((id) => {
  const n = $(id);
  if (n) n.addEventListener('input', () => { edtSubPreview(); edtPreviewSync(); edtSubOptsPersist(); });
});
['edt-anim', 'edt-sub-nopunct', 'edt-sub-hl', 'edt-sub-chunk'].forEach((id) => {
  const n = $(id);
  if (n) n.addEventListener('change', () => { edtSubPreview(); edtPreviewSync(); edtSubOptsPersist(); });
});
{
  const sv = $('edt-sub-save');
  if (sv) sv.addEventListener('click', edtSubOptsSave);
}
// Popup gaya subtitle: daftar preset pindah ke modal agar panel tidak penuh.
// Tab popup Gaya Subtitle: 'klasik' = preset lama, 'baru' = preset cu_*.
let ESM_TAB = 'klasik';
{
  const open = $('edt-style-open'), close = $('edt-style-close'), modal = $('edt-style-modal');
  if (open && modal) open.addEventListener('click', () => {
    modal.classList.remove('hidden');
    edtPresetsRender();
  });
  if (close && modal) close.addEventListener('click', () => modal.classList.add('hidden'));
  if (modal) modal.addEventListener('click', (ev) => {
    if (ev.target === modal) modal.classList.add('hidden');
  });
  modal && modal.querySelectorAll('.esm-tab').forEach((tb) => {
    tb.addEventListener('click', () => {
      ESM_TAB = tb.dataset.esmTab || 'klasik';
      modal.querySelectorAll('.esm-tab').forEach((x) => x.classList.toggle('on', x === tb));
      edtPresetsRender();
    });
  });
}
// Opsi animasi subtitle (nilai = caption_styles.template di backend).
const SUB_ANIM_OPTS = [
  ['', 'Biasa'], ['fade', 'Fade'], ['rise', 'Naik'], ['slide', 'Geser'],
  ['pop', 'Pop'], ['expand', 'Mengembang'], ['bounce', 'Bounce'],
  ['karaoke', 'Karaoke'], ['comic', 'Comic'], ['thin', 'Miring Tipis'],
  ['hollow', 'Hollow'], ['berita', 'Berita'], ['box', 'Kotak'],
];
{
  const an = $('edt-anim');
  if (an && !an.options.length) {
    SUB_ANIM_OPTS.forEach(([v, l]) => an.append(el('option', { value: v }, l)));
  }
}

const TPL_COLOR_HEX = {
  'abu abu': '#9aa0a6', biru: '#3b82f6', 'biru tua': '#1d4ed8',
  hijau: '#22c55e', 'hijau tua': '#15803d', hitam: '#111827',
  kuning: '#eab308', 'kuning tua': '#a16207', merah: '#ef4444', 'merah tua': '#b91c1c',
};

function edtTplBtn(id, name, img, deletable) {
  const b = el('button', { class: 'edt-tpl', type: 'button', role: 'radio', 'aria-checked': 'false', title: name || id || 'Template' });
  b.dataset.tpl = id || '';
  if (img) b.append(el('img', { src: img, alt: name || '', loading: 'lazy' }));
  b.append(el('span', {}, (name || '').slice(0, 14)));
  if (deletable) {
    const del = el('span', { class: 'edt-tpl-del', title: 'Hapus template', 'aria-hidden': 'true' }, '×');
    del.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Hapus template "${name || id}"?`)) return;
      try {
        await api(`/templates/universal/${encodeURIComponent(id)}`, { method: 'DELETE' });
      } catch (err) { return toast(err.message, true); }
      EDT.uniTpls = (EDT.uniTpls || []).filter((t) => t.id !== id);
      if (EDT.uniTpl === id) EDT.uniTpl = '';
      edtTplRender();
      edtPreviewSync();
      toast('Template dihapus.');
    };
    b.append(del);
  }
  b.onclick = () => {
    // klik lagi pada template aktif = lepas pilihan
    EDT.uniTpl = (EDT.uniTpl === (id || '') && id) ? '' : (id || '');
    edtTplRender();
    edtPreviewSync();
  };
  return b;
}

function edtTplGroup(color, items, deletable) {
  const g = el('div', { class: 'tpl-group' });
  const hex = TPL_COLOR_HEX[color.toLowerCase()] ||
    `hsl(${[...color].reduce((a, ch) => a + ch.charCodeAt(0) * 37, 0) % 360} 60% 55%)`;
  g.append(el('div', { class: 'tpl-group-lbl' },
    el('i', { style: `background:${hex}` }), color));
  const row = el('div', { class: 'tpl-group-row' });
  items.forEach((t) => row.append(edtTplBtn(t.id, t.label, media(`/templates/universal/${encodeURIComponent(t.id)}/file`), deletable)));
  g.append(row);
  return g;
}

async function edtTplRender() {
  const grid = $('edt-tpl-grid');
  if (!grid) return;
  grid.innerHTML = '';
  // template universal hanya untuk format bingkai 9:16 / kotak
  const TPL_OK = ['template916', 'square'];
  if (TPL_OK.includes(EDT.format)) {
    if (!EDT.uniTpls.length) {
      try { EDT.uniTpls = (await api('/templates/universal')).templates || []; } catch { EDT.uniTpls = []; }
    }
    // kelompokkan per warna: "template abu abu 1" -> warna "abu abu", gaya "1"
    const groups = new Map();
    for (const t of EDT.uniTpls) {
      const stem = (t.name || t.id || '').replace(/\.[a-z]+$/i, '');
      const m = /^template\s+(.+?)\s+(\d+)$/i.exec(stem);
      const color = m ? m[1].trim() : 'Lainnya';
      const style = m ? `#${+m[2]}` : stem.slice(0, 12);
      if (!groups.has(color)) groups.set(color, []);
      groups.get(color).push({ id: t.id, label: style, num: m ? +m[2] : 999, mt: +t.mtime || 0 });
    }
    [...groups.keys()].sort((a, b) => {
      if (a === 'Lainnya') return -1;
      if (b === 'Lainnya') return 1;
      return a.localeCompare(b, 'id');
    }).forEach((color) => {
      // Lainnya (upload): terbaru di atas; grup warna: urut nomor gaya
      const items = groups.get(color).sort(color === 'Lainnya'
        ? (a, b) => b.mt - a.mt || a.id.localeCompare(b.id)
        : (a, b) => a.num - b.num);
      grid.append(edtTplGroup(color, items, color === 'Lainnya'));
    });
    if (!groups.size) grid.append(el('p', { class: 'hint' }, 'Belum ada template.'));
  } else {
    grid.append(el('p', { class: 'hint' }, 'Template 9:16 tidak tersedia untuk format ini.'));
  }
  [...grid.querySelectorAll('.edt-tpl')].forEach((c) => {
    const on = (c.dataset.tpl || '') === EDT.uniTpl;
    c.classList.toggle('on', on);
    c.setAttribute('aria-checked', String(on));
  });
  edtPreviewSync();
}

$('edt-tpl-add').addEventListener('click', async () => {
  try {
    const files = await pickAssetPaths();
    if (!files.length) return;
    let lastId = '';
    let ok = 0;
    for (const f of files) {
      try {
        const r = await api('/templates/universal', { method: 'POST', body: { path: f.path, name: f.name } });
        lastId = r.template.id;
        ok++;
      } catch (e) { toast(e.message, true); }
    }
    if (!ok) return;
    EDT.uniTpls = [];
    await edtTplRender();
    if (lastId) { EDT.uniTpl = lastId; edtTplRender(); edtPreviewSync(); }
    toast(ok === files.length ? `${ok} template ditambahkan.` : `${ok}/${files.length} template ditambahkan.`);
  } catch (e) { toast(e.message, true); }
});

function edtPresetsRender() {
  const box = $('edt-presets');
  if (!box) return;
  box.innerHTML = '';
  // Preset otomatis "Edit HH:MM" (hasil override font/ukuran/warna) tidak ditampilkan
  // sebagai kotak — perubahannya cukup terlihat di preview & video.
  // Tab: preset ber-ID cu_* masuk tab "CRAZY UPLOAD (Baru)", sisanya "Klasik (Lama)".
  const isCu = (x) => String(x.id || '').startsWith('cu_');
  const list = STYLES.filter((x) => x.id !== '__draft' && !/^Edit \d{1,2}[:.]\d{2}/.test(x.name || ''))
    .filter((x) => (ESM_TAB === 'baru') === isCu(x));
  for (const st of list) {
    box.append(presetButton(st, st.id === EDT.styleId, () => {
      EDT.styleId = st.id;
      EDT.customStyleId = null;
      edtSubOptsSync(st);
      edtPresetsRender();
      edtSubPreview();
      edtPreviewSync();
    }));
  }
  edtSubPreview();
}

// Tiru perhitungan build_ass backend: ukuran font efektif SETELAH auto-shrink
// dan skala resolusi preview, supaya kotak preview = proporsi frame output.
function edtSubVideoPx(s, fmt) {
  const isLand = fmt === 'landscape' || fmt === 'original';
  // square memakai kanvas 9:16 (540x960) sama seperti format 916 lainnya.
  const pW = isLand ? 960 : 540;
  const pH = isLand ? 540 : 960;
  const dH = isLand ? 1080 : 1920;
  const scale = isLand ? (pH / 1080) * 0.75 : (pH / dH);
  const size = Math.max(18, Math.round(s * scale));
  const cpl = Math.min(32, Math.max(10, Math.floor(pW * 0.84 / Math.max(1, size * 0.55))));
  const maxLines = cpl < 14 ? 4 : (cpl < 20 ? 3 : 2);
  const words = 'Kata aktif selalu terlihat'.split(' ');
  const breaks = new Set();
  let lineLen = 0, lines = 1;
  words.forEach((t, i) => {
    const need = t.length + (lineLen ? 1 : 0);
    if (lineLen && lineLen + need > cpl && lines < maxLines) { breaks.add(i); lines++; lineLen = t.length; }
    else lineLen += need;
  });
  const lens = [];
  let cur = 0;
  words.forEach((t, i) => { if (breaks.has(i)) { lens.push(cur); cur = 0; } cur += t.length + (cur ? 1 : 0); });
  lens.push(cur);
  const maxlen = Math.max(...lens, 1);
  const estW = maxlen * size * 0.55;
  const shrink = estW <= pW * 0.84 ? 100 : Math.max(55, Math.floor(pW * 0.84 / estW * 100));
  return { px: size * shrink / 100, pH };
}

// Metrik font efektif dari backend (persis sama dengan build_ass) — kotak
// preview subtitle proporsional pixel-perfect dengan frame output.
let _edtCapTimer = null, _edtCapSeq = 0, _edtCapMetric = null;

function edtClipDurS(c) {
  let cdur = Math.max(0, (c.end_s || 0) - (c.start_s || 0));
  try {
    const segs = JSON.parse(c.segments || '[]');
    if (Array.isArray(segs) && segs.length) {
      cdur = segs.reduce((a, x) => a + Math.max(0, (x.e || 0) - (x.s || 0)), 0);
    }
  } catch { /* abaikan */ }
  return Math.min(Math.max(4, cdur), 30);
}

function edtSubMetricsFetch(sig) {
  const c = edtActive();
  if (!c || !c.id || !EDT.sid) return;
  clearTimeout(_edtCapTimer);
  _edtCapTimer = setTimeout(async () => {
    const seq = ++_edtCapSeq;
    try {
      const base = STYLES.find((x) => x.id === EDT.styleId) || STYLES[0] || {};
      const sIn = parseInt(($('edt-sub-size') || {}).value, 10);
      const body = {
        format: EDT.format,
        caption_style_id: EDT.customStyleId || EDT.styleId,
        timestamp: 0, seconds: edtClipDurS(c),
        style_patch: {
          font_family: f || base.font_family,
          font_size: Math.min(200, Math.max(20, sIn || base.font_size || 48)),
          words_per_line: base.words_per_line || 3,
          uppercase: base.uppercase ?? 1,
          strip_punct: ($('edt-sub-nopunct') && $('edt-sub-nopunct').checked) ? 1 : 0,
          chunk_mode: ($('edt-sub-chunk') && $('edt-sub-chunk').value) || base.chunk_mode || 'auto',
        },
      };
      const r = await api(`/clips/${c.id}/caption-metrics`, { method: 'POST', body });
      if (seq !== _edtCapSeq) return;
      _edtCapMetric = { sig, px: r.px, h: r.h };
      edtSubPreview();
    } catch { /* estimasi lokal tetap dipakai */ }
  }, 250);
}

// ---------- Overlay subtitle live (HTML/CSS, tanpa render FFmpeg) ----------
// Cue word-level dari /clips/{cid}/sub-cues — grup & timing identik dengan
// build_ass, jadi highlight kata aktif sinkron dgn hasil render akhir.
let _edtCueData = null, _edtCueSig = null, _edtCueTimer = null, _edtCueSeq = 0;
let _cueIdx = -1, _cueActive = -1, _cueSpans = [], _cueRAF = null;

const ESP_ANIM = { fade: 'a-fade', rise: 'a-rise', slide: 'a-slide', pop: 'a-pop',
  expand: 'a-expand', bounce: 'a-bounce' };

function edtSubCuesSchedule() {
  clearTimeout(_edtCueTimer);
  _edtCueTimer = setTimeout(edtSubCuesFetch, 300);
}

async function edtSubCuesFetch() {
  const c = edtActive();
  const ov = $('edt-sub-overlay');
  if (!c || !c.id || !EDT.sid || !ov) { _edtCueData = null; return; }
  const sig = [c.id, EDT.format, EDT.subs, JSON.stringify(edtSubOptsCollect()),
               EDT.styleId, EDT.customStyleId].join('|');
  if (_edtCueData && _edtCueData.sig === sig) return;
  const seq = ++_edtCueSeq;
  try {
    // Style di-resolve sama seperti preview-video -> cue = persis style render.
    const pvStyleId = await edtResolveStyleId().catch(() => null);
    if (seq !== _edtCueSeq) return;
    const r = await api(`/clips/${c.id}/sub-cues`, {
      method: 'POST',
      body: {
        format: EDT.format,
        caption_style_id: pvStyleId || EDT.customStyleId || EDT.styleId,
        timestamp: 0, seconds: edtClipDurS(c),
      },
    });
    if (seq !== _edtCueSeq) return;
    _edtCueData = { sig, cid: c.id, r };
    _cueIdx = -1; _cueActive = -1;
    edtSubOverlayEnsure();
  } catch { /* overlay kosong — preview video tetap berfungsi */ }
}

function edtSubOverlayEnsure() {
  if (_cueRAF) return;
  const tick = () => { try { edtSubOverlayTick(); } catch { /* abaikan */ } _cueRAF = requestAnimationFrame(tick); };
  _cueRAF = requestAnimationFrame(tick);
}

function edtSubOverlayTick() {
  const ov = $('edt-sub-overlay'), v = $('edt-video');
  if (!ov || !v) return;
  const d = _edtCueData && _edtCueData.r;
  const cur = edtActive();
  const isPv = !!(v.src && v.src.includes('preview-media'));
  const show = !!(d && d.cues && d.cues.length && isPv && EDT.subs !== false &&
                 cur && _edtCueData.cid === cur.id);
  if (!show) {
    if (_cueIdx !== -2) { ov.innerHTML = ''; ov.classList.add('hidden'); _cueIdx = -2; _cueActive = -1; _cueSpans = []; }
    return;
  }
  ov.classList.remove('hidden');
  const t = v.currentTime || 0;
  const cues = d.cues;
  let ci = -1;
  for (let i = 0; i < cues.length; i++) {
    if (t >= cues[i].s && t < cues[i].e) { ci = i; break; }
    if (cues[i].s > t) break;
  }
  if (ci < 0) {
    if (_cueIdx !== -2) { ov.innerHTML = ''; _cueIdx = -2; _cueActive = -1; _cueSpans = []; }
    return;
  }
  if (ci !== _cueIdx) { edtSubOverlayBuild(ov, d, cues[ci]); _cueIdx = ci; }
  const ws = cues[ci].words;
  let ai = -1;
  for (let i = 0; i < ws.length; i++) { if (t >= ws[i].s) ai = i; else break; }
  if (ai === _cueActive) return;
  _cueActive = ai;
  for (let i = 0; i < _cueSpans.length; i++) _cueSpans[i].classList.toggle('act', i === ai);
}

function edtSubOverlayBuild(ov, d, cue) {
  const st = d.style || {};
  const frame = $('edt-frame');
  const fh = Math.max(1, (frame && frame.clientHeight) || 300);
  // font_frac = fontSize/tinggi-kanvas (sama dgn fontsize/PlayResY di ASS)
  const fs = Math.max(4, Math.round((d.font_frac || 0) * fh));
  const ds = Math.max(1, st.font_size || fs);
  ensureFont(st.font_family);
  const eff = {
    color: st.color, outline_color: st.outline_color, outline_px: st.outline_px,
    bold: st.bold, uppercase: st.uppercase,
    box: (st.box && st.allow_box) ? 1 : 0,
  };
  const cueEl = el('div', { class: `esp-cue ${ESP_ANIM[st.template] || ''}` });
  cueEl.style.top = `${Math.round((cue.y ?? (st.position_y ?? 0.7)) * 100)}%`;
  const hlOn = !$('edt-sub-hl') || $('edt-sub-hl').checked;
  cueEl.style.setProperty('--esp-hi', hlOn ? (st.highlight_color || '#FFD34D') : (st.color || '#FFFFFF'));
  cueEl.style.setProperty('--esp-emp', st.emphasis_color || '#FFD500');
  Object.assign(cueEl.style, edtSubTextMetrics(fs, eff, st.letter_spacing || 0,
    st.font_family || 'Poppins', ds));
  const gpx = Math.max(0, Math.min(40, +st.glow_px || 0));
  if (st.glow_color && /^#[0-9a-fA-F]{6}$/.test(st.glow_color) && gpx > 0) {
    const g = Math.max(1, Math.round(gpx * fs / ds));
    cueEl.style.textShadow = `0 0 ${g}px ${st.glow_color}, 0 0 ${Math.round(g * 1.8)}px ${st.glow_color}`;
  }
  const spans = [];
  cue.words.forEach((w, i) => {
    if (i) cueEl.append(' ');
    const sp = el('span', { class: `esp-w${w.emph ? ' emp' : ''}` }, w.t);
    spans.push(sp);
    cueEl.append(sp);
  });
  ov.replaceChildren(cueEl);
  _cueSpans = spans;
  _cueActive = -1;
}

// Tiru caption_style_for backend: format viral memaksa look untuk preset
// bawaan (putih/outline tipis/posisi tetap); style kustom & Impact/Pill verbatim.
function edtCapEff(st, fmt) {
  const s = { ...st };
  if (fmt === 'template916') {
    s.position_y = Math.max(0.45, (st.position_y ?? 0.70) - 0.04);
  } else if (['face916', 'blurbg916', 'gaming916', 'landscape'].includes(fmt)) {
    const sid = st.id || '';
    const verbatim = ['builtin-impact', 'builtin-pill',
      'builtin-neonpop', 'builtin-api', 'builtin-slidemasuk', 'builtin-naikhalus',
      'builtin-ungupop', 'builtin-karaokelive', 'builtin-hollowglow',
      'builtin-comicstrip', 'builtin-miringklasik',
      'builtin-hormozi', 'builtin-glowputih', 'builtin-comic',
      'builtin-neon', 'builtin-boxminimal'].includes(sid) ||
      sid.startsWith('cu_') || !st.builtin;
    if (!verbatim) {
      // Harus sama persis dengan caption_style_for backend:
      // font_size ikut dipaksa 56 + bold, bukan hanya warna/outline.
      s.color = '#FFFFFF'; s.outline_color = '#000000';
      s.outline_px = Math.min(3, st.outline_px || 3);
      s.bold = 1; s.font_size = 56; s._forcedSize = 56;
      s.position_y = 0.64;
    }
  }
  return s;
}

function edtSubPreview() {
  const box = $('edt-sub-preview-in');
  if (!box) return;
  const st = STYLES.find((x) => x.id === EDT.styleId) || STYLES[0];
  const base = st || {};
  const f = ($('edt-sub-font') && $('edt-sub-font').value) || base.font_family || 'Poppins';
  const s = parseInt($('edt-sub-size') && $('edt-sub-size').value, 10) || base.font_size || 48;
  const c = (($('edt-sub-color') && $('edt-sub-color').value) || base.color || '#FFFFFF').toLowerCase();
  const pv = parseInt(($('edt-sub-pos') || {}).value, 10);
  const posY = Number.isFinite(pv) ? pv / 100 : (base.position_y ?? 0.7);
  // Style efektif = apa yang backend pakai (termasuk override input &
  // pemaksaan format viral) supaya kotak = frame output persis.
  const ckMode = ($('edt-sub-chunk') && $('edt-sub-chunk').value) || base.chunk_mode || 'auto';
  const dirtyBasic = (f && f !== base.font_family) || (s && s !== base.font_size) ||
    (c && c !== String(base.color).toLowerCase()) ||
    Math.abs(posY - (base.position_y ?? 0.7)) > 0.005 ||
    ckMode !== (base.chunk_mode || 'auto') || !!EDT.customStyleId;
  const eff = edtCapEff({ ...base, builtin: dirtyBasic ? 0 : base.builtin,
    color: c || base.color, position_y: posY }, EDT.format);
  eff.box = 0;  // overlay/kotak latar subtitle nonaktif global (sama dgn backend)
  const fcls = EDT_FMT_CLS[EDT.format] || 'f-face';
  box.className = `edt-subprev-in ${fcls}`;
  // Ukuran frame = tinggi video player dengan rasio format tetap — dihitung
  // eksplisit (bukan aspect-ratio + max-width) agar tidak pernah distorsi.
  const vf = $('edt-frame');
  const vh = (vf && vf.clientHeight) || 300;
  const ratio = fcls === 'f-land' ? 16 / 9 : (fcls === 'f-square' ? 1 : 9 / 16);
  const wrapW = (box.parentElement && box.parentElement.clientWidth) || 320;
  let fh = Math.min(vh, wrapW / ratio);
  let fw = fh * ratio;
  box.style.height = `${Math.round(fh)}px`;
  box.style.width = `${Math.round(fw)}px`;
  box.style.aspectRatio = 'auto';
  const c2 = edtActive();
  const sig = [c2 && c2.id, EDT.format, s, f, EDT.styleId, EDT.customStyleId, ckMode].join('|');
  let vp;
  if (_edtCapMetric && _edtCapMetric.sig === sig) {
    vp = { px: _edtCapMetric.px, pH: _edtCapMetric.h };
  } else {
    vp = edtSubVideoPx(eff._forcedSize || s, EDT.format);  // estimasi lokal sampai metrik tiba
    edtSubMetricsFetch(sig);
  }
  ensureFont(f);
  // Rasio fontSize murni dari tinggi kanvas output (#edt-frame.clientHeight,
  // tanpa letterbox — object-fit:cover + rasio format sama). fs/fh = px/pH
  // identik dengan fontsize/PlayResY di ASS, jadi kotak = frame video.
  const frac = vp.px / Math.max(1, vp.pH);
  const fs = Math.max(4, Math.round(frac * fh));
  const hlOn = !$('edt-sub-hl') || $('edt-sub-hl').checked;
  const hiC = hlOn ? (eff.highlight_color || '#FFD34D') : (eff.color || '#FFFFFF');
  // Mode 1 Kata: pratinjau menampilkan tepat satu kata — sama seperti output ASS.
  const line = ckMode === 'word'
    ? el('span', { style: `color:${hiC}` }, eff.uppercase ? 'AKTIF' : 'aktif')
    : el('span', {},
        'Kata ',
        el('span', { style: `color:${hiC}` }, eff.uppercase ? 'AKTIF' : 'aktif'),
        ' selalu terlihat');
  const sample = el('span', { class: 'spv-pos' }, line);
  const lsIn = $('edt-sub-lspace');
  const lspEff = (lsIn && String(lsIn.value).trim() !== '')
    ? (parseInt(lsIn.value, 10) || 0) : (base.letter_spacing || 0);
  Object.assign(sample.style, edtSubTextMetrics(fs, eff, lspEff, f, eff._forcedSize || s));
  sample.style.top = `${Math.round((eff.position_y ?? 0.7) * 100)}%`;
  box.replaceChildren(sample);
  edtSubCuesSchedule();
}

// SATU-SATUNYA kalkulasi metrik teks subtitle — fontSize, lineHeight,
// letterSpacing, padding & text-stroke semua diturunkan dari fs yang dihitung
// terhadap tinggi kanvas output (sama dengan fontsize/PlayResY di file ASS).
// ds = ukuran font dalam satuan desain (font_size efektif, termasuk paksaan
// format viral) — dipakai sebagai pembagi agar outline/spacing ikut menyusut
// saat auto-shrink \fscx bekerja, persis seperti di renderer libass.
function edtSubTextMetrics(fs, eff, lspEff, fontFamily, ds) {
  const d = Math.max(1, ds || fs);
  const m = {
    fontFamily: `"${fontFamily}"`,
    fontSize: `${fs}px`,
    color: eff.color || '#FFFFFF',
    fontWeight: eff.bold ? '700' : '400',
    textTransform: eff.uppercase ? 'uppercase' : 'none',
    lineHeight: '1.25',
  };
  if (eff.box) {
    m.background = eff.outline_color || '#000';
    m.padding = `${Math.max(1, Math.round(fs * 0.08))}px ${Math.max(3, Math.round(fs * 0.22))}px`;
    m.borderRadius = '4px';
  } else {
    const ow = Math.max(0.5, Math.round(((eff.outline_px || 2) * fs / d) * 10) / 10);
    m.webkitTextStroke = `${ow}px ${eff.outline_color || '#000'}`;
    m.paintOrder = 'stroke fill';
  }
  if ((lspEff || 0) > 0) {
    m.letterSpacing = `${Math.max(0.5, (lspEff * fs / d))}px`;
  }
  return m;
}

function edtSubOptsSync(st) {
  const font = $('edt-sub-font');
  if (font && st) {
    const cur = font.value;
    font.innerHTML = '<option value="">— Font preset —</option>';
    FONTS.forEach((n) => font.append(el('option', { value: n }, n)));
    font.value = cur || '';
  }
  if (st) {
    $('edt-sub-size').placeholder = `Preset: ${st.font_size}`;
    $('edt-sub-color').value = String(st.color || '#FFFFFF').toLowerCase();
    const ps = $('edt-sub-pos');
    if (ps) ps.value = String(Math.round((st.position_y ?? 0.7) * 100));
    edtSubPosLabel();
    const an = $('edt-anim');
    if (an) an.value = st.template || '';
    const ck = $('edt-sub-chunk');
    if (ck) ck.value = st.chunk_mode || 'auto';
    const ls = $('edt-sub-lspace');
    if (ls) { ls.placeholder = String(st.letter_spacing || 0); ls.value = ''; }
    const np = $('edt-sub-nopunct');
    if (np) np.checked = !!st.strip_punct;
    const em = $('edt-sub-emph');
    if (em) { em.placeholder = st.emphasis_words || 'mis. keren, viral'; em.value = ''; }
    const ec = $('edt-sub-emphc');
    if (ec) ec.value = String(st.emphasis_color || '#FFD500').toLowerCase();
  }
}

function edtControlsSync() {
  if (!EDT.sid) return;
  edtFmt.set(EDT.format);
  const fc = $('edt-face');
  if (fc) fc.checked = EDT.face;
  const gs = $('edt-gameswap');
  if (gs) gs.checked = EDT.gameSwap;
  const sscr = $('edt-single-screen');
  if (sscr) sscr.checked = EDT.singleScreen;
  const ton = $('edt-title-on');
  if (ton) ton.checked = EDT.titleOn !== false;
  edtFxSync();
  edtCcLoad();
  const pp = $('edt-people');
  if (pp) [...pp.children].forEach((x) => {
    const on = +x.dataset.v === EDT.people;
    x.classList.toggle('on', on);
    x.setAttribute('aria-checked', String(on));
  });
  const bl = $('edt-blur');
  if (bl) [...bl.children].forEach((x) => {
    const on = Math.abs(+x.dataset.v - EDT.blurLv) < 0.01;
    x.classList.toggle('on', on);
    x.setAttribute('aria-checked', String(on));
  });
  edtFeatSync();
  const son = $('edt-subs-on');
  if (son) son.checked = EDT.subs !== false;
  const subSec = $('edt-p-sub');
  if (subSec) subSec.classList.toggle('subs-off', EDT.subs === false);
  edtArtistRender();
  edtPresetsRender();
  edtSubOptsSync(STYLES.find((x) => x.id === EDT.styleId) || STYLES[0]);
  edtSubOptsRestore();
  $('edt-sub-lang').value = '';
  edtTplRender();
  edtPreviewSync();
}

// ---------- Subtitle: simpan default font/ukuran/warna (bertahan saat restart) ----------
const SUB_OPTS_KEY = 'edt.subopts.v1';

function edtSubOptsCollect() {
  const data = {
    font: ($('edt-sub-font') && $('edt-sub-font').value) || '',
    size: ($('edt-sub-size') && $('edt-sub-size').value) || '',
    color: (($('edt-sub-color') && $('edt-sub-color').value) || '#FFFFFF').toLowerCase(),
    anim: ($('edt-anim') && $('edt-anim').value) || '',
    chunk: ($('edt-sub-chunk') && $('edt-sub-chunk').value) || 'auto',
    lspace: ($('edt-sub-lspace') && $('edt-sub-lspace').value) || '',
    nopunct: !!($('edt-sub-nopunct') && $('edt-sub-nopunct').checked),
    emph: ($('edt-sub-emph') && $('edt-sub-emph').value) || '',
    emphc: (($('edt-sub-emphc') && $('edt-sub-emphc').value) || '#FFD500').toLowerCase(),
    hl: !$('edt-sub-hl') || $('edt-sub-hl').checked,
  };
  const ps = $('edt-sub-pos-save');
  if (ps && ps.checked) {
    data.pos = parseInt($('edt-sub-pos').value, 10) || 64;
    data.posOn = true;
  }
  return data;
}

function edtSubOptsPersist() {
  try { localStorage.setItem(SUB_OPTS_KEY, JSON.stringify(edtSubOptsCollect())); } catch { /* abaikan */ }
}

function edtSubOptsSave() {
  edtSubOptsPersist();
  toast('Font, ukuran & warna subtitle disimpan sebagai default.');
}

function edtSubOptsRestore() {
  let d = null;
  try { d = JSON.parse(localStorage.getItem(SUB_OPTS_KEY) || 'null'); } catch { d = null; }
  if (!d) return;
  const f = $('edt-sub-font');
  if (f && d.font) f.value = d.font;
  const s = $('edt-sub-size');
  if (s && d.size) s.value = d.size;
  const c = $('edt-sub-color');
  if (c && d.color) c.value = d.color;
  const an = $('edt-anim');
  if (an && d.anim != null) an.value = d.anim;
  const ck = $('edt-sub-chunk');
  if (ck && d.chunk != null) ck.value = d.chunk;
  const ls = $('edt-sub-lspace');
  if (ls && d.lspace != null) ls.value = d.lspace;
  const np = $('edt-sub-nopunct');
  if (np && d.nopunct != null) np.checked = !!d.nopunct;
  const em = $('edt-sub-emph');
  if (em && d.emph != null) em.value = d.emph;
  const ec = $('edt-sub-emphc');
  if (ec && d.emphc) ec.value = d.emphc;
  const hl = $('edt-sub-hl');
  if (hl && d.hl != null) hl.checked = !!d.hl;
  if (d.pos != null) {
    const ps = $('edt-sub-pos');
    if (ps) ps.value = String(d.pos);
    const po = $('edt-sub-pos-save');
    if (po) po.checked = !!d.posOn;
  }
  edtSubPosLabel();
  edtSubPreview();
}

async function edtPutThumb(blob) {
  const c = edtActive();
  if (!edtClipReady(c)) return toast('Pilih klip selesai dulu.', true);
  const res = await fetch(`${B.url}/clips/${c.id}/thumbnail`, {
    method: 'PUT', headers: { 'X-Klipku-Token': B.token }, body: blob,
  });
  const d = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(d.detail || `HTTP ${res.status}`);
  toast('Thumbnail tersimpan ke klip.');
}

// ---------- Edit: kanvas thumbnail hook 9:16 + artis + render gabungan ----------

function edtThTitle() {
  const man = ($('edt-manual-title') && $('edt-manual-title').value || '').trim();
  const c = edtActive();
  return man || EDT.genTitle || (c && c.hook_title) || '';
}

// Gaya template judul kanvas — padanan visual dari _fx_title_items (backend/render.py).
// fx 'normal' mempertahankan gaya gradasi bawaan thumbnail.
const EDT_FX_COL = { yel: '#FACC15', red: '#E51914', gold: '#FFD700', gray: '#808080' };
// Gaya CapCut (effectStyle.json): fill + stroke + shadow — padanan _capcut_title_item.
function edtThTitleCc(ctx, lines, size, cx, cy, cp) {
  const ffam = (EDT.titleFont || 'Poppins').replace(/["\\]/g, '');
  if (EDT.titleFont) ensureFont(EDT.titleFont);
  ctx.save();
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  const fs = size;
  const lh = fs * 1.15;
  ctx.font = `800 ${Math.round(fs)}px "${ffam}", sans-serif`;
  const H = lines.length * lh;
  const y0 = cy - H / 2 + lh / 2;
  // 1) shadow layers — copy teks warna shadow digeser + blur feather
  //    (padanan layer ASS di _capcut_title_item)
  const shadows = (Array.isArray(cp.shadows) && cp.shadows.length ? cp.shadows
    : (cp.shadow && cp.shadow.color ? [cp.shadow] : [])).slice(0, 6);
  for (const sh of shadows) {
    if (!sh.color || !(sh.dist > 0)) continue;
    const px = Math.max(1, Math.round(fs * sh.dist * 0.04));
    const a = (sh.angle || 0) * Math.PI / 180;
    const dx = Math.round(px * Math.sin(a));
    const dy = Math.round(-px * Math.cos(a));
    const fe = (sh.feather || 0) > 0 ? Math.max(0.5, Math.min(8, sh.feather * fs * 0.5))
      : px * 0.6;
    ctx.save();
    ctx.globalAlpha = sh.alpha == null ? 1 : Math.max(0, Math.min(1, sh.alpha));
    ctx.shadowColor = sh.color;
    ctx.shadowBlur = fe;
    ctx.shadowOffsetX = 0;
    ctx.shadowOffsetY = 0;
    ctx.fillStyle = sh.color;
    lines.forEach((l, i) => ctx.fillText(l, cx + dx, y0 + i * lh));
    ctx.restore();
  }
  // 2) stroke rings — tiap stroke = ring outline (terluas dulu)
  const strokes = (Array.isArray(cp.strokes) && cp.strokes.length ? cp.strokes
    : (cp.stroke && parseFloat(cp.stroke_w || 0) > 0
      ? [{ color: cp.stroke, w: parseFloat(cp.stroke_w), alpha: 1 }] : []))
    .filter((s) => s.color && (parseFloat(s.w) || 0) > 0);
  for (const st of strokes) {
    const w = parseFloat(st.w) || 0;
    const lw = Math.max(1, Math.min(fs * 0.4, Math.round(fs * w * 0.5)));
    ctx.save();
    ctx.globalAlpha = st.alpha == null ? 1 : Math.max(0, Math.min(1, st.alpha));
    ctx.strokeStyle = st.color;
    ctx.lineWidth = lw;
    lines.forEach((l, i) => ctx.strokeText(l, cx, y0 + i * lh));
    ctx.restore();
  }
  // 3) fill: gradasi fill→fill2 vertikal bila ada, else solid
  const fill = cp.fill || '#FFFFFF';
  let fstyle = fill;
  if (cp.fill2) {
    const g = ctx.createLinearGradient(0, cy - H / 2, 0, cy + H / 2);
    g.addColorStop(0, fill); g.addColorStop(1, cp.fill2);
    fstyle = g;
  }
  ctx.fillStyle = fstyle;
  lines.forEach((l, i) => ctx.fillText(l, cx, y0 + i * lh));
  ctx.restore();
}
function edtThTitleFx(ctx, lines, size, cx, cy, fx) {
  if (typeof fx === 'string' && fx.startsWith('cc:')) {
    const cp = edtCcParams(fx.slice(3));
    if (cp) { edtThTitleCc(ctx, lines, size, cx, cy, cp); return; }
    fx = 'normal';
  }
  const valid = (typeof UNI_FX !== 'undefined') && UNI_FX.some(([id]) => id === fx);
  fx = valid ? fx : 'normal';
  const { yel, red, gray } = EDT_FX_COL;
  const W_ = '#FFFFFF', K_ = '#000000';
  const ffam = (EDT.titleFont || 'Poppins').replace(/["\\]/g, '');
  if (EDT.titleFont) ensureFont(EDT.titleFont); else ensureFont('Poppins');
  ctx.save();
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  const fs = size;
  const lh = fs * 1.05;
  const pad = fs * 0.3;
  const setF = (sz, it, wt) => { ctx.font = `${it ? 'italic ' : ''}${wt || 800} ${Math.round(sz)}px "${ffam}", sans-serif`; };
  setF(fs);
  // kelompok baris untuk gaya 2-baris (split seperti _split_two backend)
  const half = Math.ceil(lines.length / 2);
  const g1 = lines.slice(0, half), g2 = lines.slice(half);
  const grpW = (g, sz) => { setF(sz || fs); return Math.max(...g.map((l) => ctx.measureText(l).width), 1); };
  const txt = (str, x, y, fill, stroke, lw) => {
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw || Math.max(3, fs * 0.13); ctx.strokeText(str, x, y); }
    if (fill) { ctx.fillStyle = fill; ctx.fillText(str, x, y); }
  };
  const rrect = (x, y, w, h, r, fill, stroke, lw) => {
    ctx.beginPath();
    ctx.roundRect(x - w / 2, y - h / 2, w, h, r);
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw || 2; ctx.stroke(); }
  };
  const vbar = (x, y0, y1, w, col) => { ctx.fillStyle = col; ctx.fillRect(x - w / 2, y0, w, y1 - y0); };
  const hbar = (x0, x1, y, w, col) => { ctx.fillStyle = col; ctx.fillRect(x0, y - w / 2, x1 - x0, w); };
  // gambar satu baris teks solid/hollow di (x,y)
  const line = (str, x, y, o = {}) => {
    const sz = o.sz || fs, it = !!o.it;
    setF(sz, it, o.wt);
    txt(str, x, y, o.fill === undefined ? W_ : o.fill, o.stroke, o.lw);
  };
  // Kata kunci terakhir (1-2 kata) — aksen otomatis agar tidak datar.
  const ACC = '#FFD500';
  const accentSpan = (str) => {
    const p = String(str || '').split(/\s+/).filter(Boolean);
    if (p.length < 2) return { pre: str, acc: '' };
    const n = p.length >= 4 ? 2 : 1;
    return { pre: p.slice(0, -n).join(' '), acc: p.slice(-n).join(' ') };
  };
  const accWidth = (str, sz) => { setF(sz || fs); return ctx.measureText(str).width; };
  // blok baris tengah di cy2 dengan tinggi total htot
  const stackY = (g, cy2, sz, gap) => {
    const lh2 = (sz || fs) * (gap || 1.05);
    const y0 = cy2 - (g.length * lh2) / 2 + lh2 / 2;
    return g.map((_, i) => y0 + i * lh2);
  };
  const grad = () => {
    const g = ctx.createLinearGradient(0, cy - fs, 0, cy + fs * lines.length);
    g.addColorStop(0, '#FFFFFF'); g.addColorStop(1, '#FFE600');
    return g;
  };
  const H = lines.length * lh;
  const top = cy - H / 2;
  const bot = cy + H / 2;
  const mw = Math.max(...lines.map((l) => { setF(fs); return ctx.measureText(l).width; }), 1);

  if (fx === 'normal') {
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: grad(), stroke: K_, lw: Math.max(4, fs * 0.16) }));
    // aksen otomatis: 1-2 kata terakhir berwarna kuning agar tidak datar
    const li = lines.length - 1;
    const { acc } = accentSpan(lines[li] || '');
    if (acc) {
      setF(fs);
      const lwFull = ctx.measureText(lines[li]).width;
      const accCx = cx + lwFull / 2 - accWidth(acc) / 2;
      txt(acc, accCx, ys[li], ACC, K_, Math.max(4, fs * 0.16));
    }
  } else if (fx === 'vblock') {
    // Viral Block Kuning: blok kuning miring -2°, teks hitam ekstra tebal
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(-2 * Math.PI / 180);
    const bw = mw + pad * 2.4, bh = H + fs * 0.34;
    ctx.fillStyle = yel;
    ctx.fillRect(-bw / 2, -bh / 2, bw, bh);
    const ys = stackY(lines, 0);
    lines.forEach((l, i) => line(l, 0, ys[i], { fill: K_, stroke: null, wt: 900 }));
    ctx.restore();
  } else if (fx === 'hotred') {
    // Hook Merah Panas: putih tebal + shadow gelap + 1-2 kata terakhir di blok merah
    const ys = stackY(lines, cy);
    ctx.save();
    ctx.fillStyle = 'rgba(0,0,0,.5)';
    lines.forEach((l, i) => { setF(fs); ctx.fillText(l, cx, ys[i] + fs * 0.06); });
    ctx.restore();
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: W_, stroke: K_, lw: Math.max(4, fs * 0.14), wt: 900 }));
    const li = lines.length - 1;
    const { acc } = accentSpan(lines[li] || '');
    if (acc) {
      const aw = accWidth(acc) + fs * 0.5, ah = fs * 1.18;
      const lwFull = accWidth(lines[li]);
      const ax = cx + lwFull / 2 - aw / 2 + fs * 0.1;
      rrect(ax, ys[li], aw, ah, ah * 0.3, red);
      setF(fs, false, 900);
      txt(acc, ax, ys[li], W_, null);
    }
  } else if (fx === 'komedi') {
    // Komedi Bold: italic, outline hitam tebal, gradasi putih→kuning ke bawah
    const ys = stackY(lines, cy);
    const g = ctx.createLinearGradient(0, top, 0, bot);
    g.addColorStop(0, '#FFFFFF'); g.addColorStop(1, '#FFE600');
    lines.forEach((l, i) => line(l, cx, ys[i], { it: true, fill: g, stroke: K_, lw: Math.max(6, fs * 0.22), wt: 900 }));
  } else if (fx === 'cleanshadow') {
    // Clean Shadow: putih sangat tebal tanpa kotak + bayangan lembut gelap
    const ys = stackY(lines, cy);
    ctx.save();
    ctx.shadowColor = 'rgba(0,0,0,.55)';
    ctx.shadowBlur = fs * 0.16;
    ctx.shadowOffsetY = fs * 0.05;
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: W_, stroke: null, wt: 900 }));
    ctx.restore();
  } else if (fx === 'splitaccent') {
    // Split Accent: baris1 kecil putih dlm kapsul hitam, baris2 besar kuning stroke hitam
    const fsS = fs * 0.52;
    const g1use = g1.length ? g1 : [' '];
    const g2lines = g2.length ? g2 : lines.slice(-1);
    const w1 = grpW(g1use, fsS) + pad * 2;
    const h1 = g1use.length * fsS * 1.15 + fs * 0.26;
    const h2 = g2lines.length * lh;
    const gapb = fs * 0.3;
    const tot = h1 + gapb + h2;
    const cy1 = cy - tot / 2 + h1 / 2;
    const cy2 = cy + tot / 2 - h2 / 2;
    rrect(cx, cy1, w1, h1, h1 * 0.5, K_);
    const ys1 = stackY(g1use, cy1, fsS, 1.1);
    g1use.forEach((l, i) => line(l, cx, ys1[i], { sz: fsS, fill: W_, stroke: null, wt: 800 }));
    const ys2 = stackY(g2lines, cy2);
    g2lines.forEach((l, i) => line(l, cx, ys2[i], { fill: '#FFE600', stroke: K_, lw: Math.max(5, fs * 0.2), wt: 900 }));
  } else if (fx === 'newsticker') {
    // News Ticker: strip gelap semi-transparan + aksen vertikal merah/kuning kiri
    const ys = stackY(lines, cy);
    const bw = mw + pad * 3.4, bh = H + fs * 0.36;
    ctx.fillStyle = 'rgba(8,10,16,.8)';
    ctx.fillRect(cx - bw / 2, cy - bh / 2, bw, bh);
    const ax = cx - bw / 2 + fs * 0.34;
    const aw = fs * 0.2;
    ctx.fillStyle = red;
    ctx.fillRect(ax - aw / 2, cy - bh / 2 + fs * 0.14, aw, bh * 0.5 - fs * 0.14);
    ctx.fillStyle = yel;
    ctx.fillRect(ax - aw / 2, cy, aw, bh * 0.5 - fs * 0.14);
    lines.forEach((l, i) => line(l, cx + fs * 0.34, ys[i], { fill: W_, stroke: null, wt: 800 }));
  } else if (fx === 'hormozi') {
    // Hormozi Hijau: putih bold + 1-2 kata terakhir di blok hijau SupoClip
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: W_, stroke: K_, lw: Math.max(3, fs * 0.12), wt: 900 }));
    const li = lines.length - 1;
    const { acc } = accentSpan(lines[li] || '');
    if (acc) {
      const aw = accWidth(acc) + fs * 0.6, ah = fs * 1.24;
      const lwFull = accWidth(lines[li]);
      const ax = cx + lwFull / 2 - aw / 2 + fs * 0.12;
      rrect(ax, ys[li], aw, ah, ah * 0.5, '#00BF49');
      setF(fs, false, 900);
      txt(acc, ax, ys[li], '#04120A', null);
    }
  } else if (fx === 'tiktokpink') {
    // TikTok Pink: putih bold + kata kunci pink #FE2C55 ber-glow
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: W_, stroke: K_, lw: Math.max(4, fs * 0.14), wt: 900 }));
    const li = lines.length - 1;
    const { acc } = accentSpan(lines[li] || '');
    if (acc) {
      const lwFull = accWidth(lines[li]);
      const ax = cx + lwFull / 2 - accWidth(acc) / 2;
      ctx.save();
      ctx.shadowColor = 'rgba(254,44,85,.85)';
      ctx.shadowBlur = fs * 0.2;
      setF(fs, false, 900);
      txt(acc, ax, ys[li], '#FE2C55', K_, Math.max(4, fs * 0.14));
      ctx.restore();
    }
  } else if (fx === 'cyberneon') {
    // Cyber Neon: cyan dengan glow magenta
    const ys = stackY(lines, cy);
    ctx.save();
    ctx.shadowColor = '#FF2DFF';
    ctx.shadowBlur = fs * 0.3;
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: '#00E5FF', stroke: K_, lw: Math.max(3, fs * 0.1), wt: 900 }));
    ctx.restore();
  } else if (fx === 'darkpill' || fx === 'goldpill') {
    // Dark/Gold Pill: teks di dalam kapsul gelap semi-transparan
    const bw = mw + pad * 2.6, bh = H + fs * 0.4;
    rrect(cx, cy, bw, bh, bh * 0.5, fx === 'goldpill' ? 'rgba(16,16,20,.82)' : 'rgba(0,0,0,.68)');
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: fx === 'goldpill' ? '#FFB800' : W_, stroke: null, wt: 900 }));
  } else if (fx === 'vkom1' || fx === 'vkom2' || fx === 'vpop') {
    // Viral 3-baris: 1-2 kata hook (1.35x) + 2 baris sisa seimbang, lh ~0.95
    const words = lines.join(' ').split(/\s+/).filter(Boolean);
    const n1 = words.length >= 6 ? 2 : 1;
    const rest = words.slice(n1);
    const n2 = Math.ceil(rest.length / 2);
    const grp = [words.slice(0, n1).join(' '), rest.slice(0, n2).join(' '), rest.slice(n2).join(' ')]
      .filter(Boolean);
    const conf = {
      vkom1: { c: ['#FF2B2B', '#FFFFFF', '#FFE600'], sz: [fs * 1.35, fs, fs], it1: true, sh1: true },
      vkom2: { c: ['#FF2B2B', '#FFE600', '#FFFFFF'], sz: [fs * 1.35, fs, fs] },
      vpop:  { c: ['#FFE600', '#FFFFFF', '#FF2B2B'], sz: [fs * 1.35, fs, fs * 1.1] },
    }[fx];
    const adv = conf.sz.map((z) => z * 0.95);
    const total = adv.reduce((a, b) => a + b, 0);
    let yy = cy - total / 2;
    grp.forEach((g, i) => {
      const sz = conf.sz[i], yC = yy + adv[i] / 2;
      yy += adv[i];
      if (conf.sh1 && i === 0) {
        setF(sz, conf.it1, 900);
        ctx.fillStyle = 'rgba(0,0,0,.55)';
        ctx.fillText(g, cx, yC + sz * 0.07);
      }
      line(g, cx, yC, { sz, fill: conf.c[i], stroke: K_, lw: Math.max(8, fs * 0.2), wt: 900, it: i === 0 && conf.it1 });
    });
  } else if (fx === 'box') {
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i]));
    const bw = mw + pad * 2, bh = H + pad * 0.6, t = Math.max(2, fs * 0.05);
    ctx.strokeStyle = W_; ctx.lineWidth = t;
    ctx.strokeRect(cx - bw / 2, top - bh / 2 + t / 2 + (H - bh) / 2, bw, bh);
  } else if (fx === 'lines_tb') {
    const ys = stackY(lines, cy);
    const lw = Math.max(2, fs * 0.05), ext = fs * 0.5;
    hbar(cx - mw / 2 - ext, cx + mw / 2 + ext, top - fs * 0.35, lw, W_);
    hbar(cx - mw / 2 - ext, cx + mw / 2 + ext, bot + fs * 0.35, lw, W_);
    lines.forEach((l, i) => line(l, cx, ys[i]));
  } else if (fx === 'hollow') {
    // baris atas hollow (stroke saja), baris bawah solid
    const fsh = Math.round(fs * 0.92);
    const all = [...g1.map((l) => ({ l, g: 1 })), ...g2.map((l) => ({ l, g: 2 }))];
    const lh2 = lh * 1.15;
    const cy2 = cy - ((all.length - 1) * lh2) / 2;
    all.forEach((o, i) => {
      const y = cy2 + i * lh2;
      if (o.g === 1) line(o.l, cx, y, { sz: fsh, fill: null, stroke: W_, lw: Math.max(5, fs * 0.16) });
      else line(o.l, cx, y);
    });
  } else if (fx === 'brackets' || fx === 'brackets_bold' || fx === 'left_bracket') {
    const bold = fx !== 'brackets';
    const bw = bold ? Math.max(8, fs * 0.2) : Math.max(5, fs * 0.12);
    const gap = bold ? fs * 0.55 : fs * 0.35;
    const arm = fs * (bold ? 0.55 : 0.4);
    const bh = H + fs * 0.5;
    const sides = fx === 'left_bracket' ? [-1] : [-1, 1];
    for (const sd of sides) {
      const bx = cx + sd * (mw / 2 + gap + bw / 2);
      vbar(bx, cy - bh / 2, cy + bh / 2, bw, W_);
      hbar(bx - bw / 2 - arm, bx + bw / 2, cy - bh / 2 + bw / 2, bw, W_);
      hbar(bx - bw / 2 - arm, bx + bw / 2, cy + bh / 2 - bw / 2, bw, W_);
    }
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i]));
  } else if (fx === 'corner') {
    const arm = fs * 0.55, c = W_, off = fs * 0.3;
    const x0 = cx - mw / 2 - off, x1 = cx + mw / 2 + off;
    // L kiri-atas & kanan-bawah
    vbar(x0, top - arm, top, Math.max(3, fs * 0.09), c);
    hbar(x0, x0 + arm, top - arm / 2, Math.max(3, fs * 0.09), c);
    vbar(x1, bot, bot + arm, Math.max(3, fs * 0.09), c);
    hbar(x1 - arm, x1, bot + arm / 2, Math.max(3, fs * 0.09), c);
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i]));
  } else if (fx === 'dash') {
    const dl = fs * 1.5, lw = Math.max(3, fs * 0.09);
    hbar(cx - dl / 2, cx + dl / 2, top - fs * 0.32, lw, W_);
    hbar(cx - dl / 2, cx + dl / 2, bot + fs * 0.32, lw, W_);
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i]));
  } else if (fx === 'yellow_box' || fx === 'lowerthird') {
    // dua grup: g1 blok warna + teks kontras, g2 kotak/teks kedua
    const useRed = fx === 'lowerthird';
    const col1 = useRed ? red : yel, col2 = useRed ? W_ : yel;
    const t1 = useRed ? W_ : K_, t2 = useRed ? K_ : yel;
    const fs2 = fs * (useRed ? 0.88 : 0.92);
    const w1 = grpW(g1, fs) + pad * 2, h1 = g1.length * lh + fs * 0.28;
    const w2 = grpW(g2.length ? g2 : [' '], fs2) + pad * 1.6, h2 = (g2.length || 1) * fs2 * 1.15 + fs * 0.24;
    const gapb = fs * 0.3;
    const tot = h1 + (g2.length ? gapb + h2 : 0);
    const cy1 = cy - tot / 2 + h1 / 2;
    const cy2 = cy + tot / 2 - h2 / 2;
    rrect(cx, cy1, w1, h1, fs * 0.12, col1);
    const ys1 = stackY(g1, cy1);
    g1.forEach((l, i) => line(l, cx, ys1[i], { fill: t1, stroke: null }));
    if (g2.length) {
      if (useRed) rrect(cx, cy2, w2, h2, fs * 0.08, col2);
      else rrect(cx, cy2, w2, h2, fs * 0.1, null, col2, Math.max(2, fs * 0.05));
      const ys2 = stackY(g2, cy2, fs2, 1.15);
      g2.forEach((l, i) => line(l, cx, ys2[i], { sz: fs2, fill: t2, stroke: null }));
    }
  } else if (fx === 'tiltbox') {
    ctx.translate(cx, cy);
    ctx.rotate(-5 * Math.PI / 180);
    const bw = mw + pad * 2, bh = H + pad * 0.6, t = Math.max(2, fs * 0.05);
    ctx.strokeStyle = W_; ctx.lineWidth = t;
    ctx.strokeRect(-bw / 2, -bh / 2 + t / 2, bw, bh);
    const ys = stackY(lines, 0);
    lines.forEach((l, i) => line(l, 0, ys[i]));
    ctx.rotate(5 * Math.PI / 180);
    ctx.translate(-cx, -cy);
  } else if (fx === 'search') {
    const ph = H + fs * 0.5, pw = mw + fs * 2.4;
    rrect(cx, cy, pw, ph, ph / 2, red);
    // kaca pembesar sederhana di kiri
    const mr = ph * 0.32, mx = cx - pw / 2 + mr + fs * 0.15;
    ctx.beginPath(); ctx.arc(mx, cy, mr, 0, Math.PI * 2);
    ctx.fillStyle = W_; ctx.fill();
    ctx.beginPath(); ctx.arc(mx, cy, mr - fs * 0.08, 0, Math.PI * 2);
    ctx.fillStyle = red; ctx.fill();
    ctx.save(); ctx.translate(mx + mr * 0.7, cy + mr * 0.7); ctx.rotate(Math.PI / 4);
    ctx.fillStyle = W_; ctx.fillRect(-fs * 0.05, 0, fs * 0.1, mr * 0.9); ctx.restore();
    const tx = cx + mr * 0.4;
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, tx, ys[i]));
  } else if (fx === 'subbar') {
    const ys = stackY(lines, cy - fs * 0.15);
    lines.forEach((l, i) => line(l, cx, ys[i]));
    const bw = Math.min(mw * 0.55, fs * 5.5), bh = Math.max(4, fs * 0.22);
    rrect(cx, bot + fs * 0.3, bw, bh, bh / 2, W_);
  } else if (fx === 'twotone') {
    // g1 italic terang, g2 italic redup — dua nada
    const fs2 = fs * 0.9, lh2 = lh * 1.15;
    const all = [...g1.map((l) => ({ l, dim: false })), ...g2.map((l) => ({ l, dim: true }))];
    const gapX = g2.length ? lh2 * 0.2 : 0;
    const cy2 = cy - ((all.length - 1) * lh2 + gapX) / 2;
    let y = cy2;
    all.forEach((o, i) => {
      if (i === g1.length && g2.length) y += lh2 * 0.2;
      line(o.l, cx, y + lh2 / 2, { sz: o.dim ? fs2 : fs, it: true, fill: o.dim ? gray : W_, stroke: K_, lw: Math.max(3, fs * 0.1) });
      y += lh2 * (o.dim ? 0.9 : 1);
    });
  } else if (fx === 'corners') {
    const arm = fs * 0.5, off = fs * 0.35, lw = Math.max(3, fs * 0.09), c = W_;
    const x0 = cx - mw / 2 - off, x1 = cx + mw / 2 + off;
    const y0 = top - off, y1 = bot + off;
    for (const [sx, sy] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) {
      const px = sx < 0 ? x0 : x1, py = sy < 0 ? y0 : y1;
      vbar(px, py, py - sy * arm, lw, c);
      hbar(px, px - sx * arm, py, lw, c);
    }
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i], { it: true }));
  } else if (fx === 'block_lines') {
    const bw = mw + pad * 2, bh = H + fs * 0.3;
    const lw = Math.max(2, fs * 0.05);
    hbar(cx - bw / 2 - fs * 0.4, cx + bw / 2 + fs * 0.4, top - fs * 0.35 - lw / 2, lw, W_);
    hbar(cx - bw / 2 - fs * 0.4, cx + bw / 2 + fs * 0.4, bot + fs * 0.35 + lw / 2, lw, W_);
    rrect(cx, cy, bw, bh, fs * 0.1, red);
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: W_, stroke: null }));
  } else {
    const ys = stackY(lines, cy);
    lines.forEach((l, i) => line(l, cx, ys[i], { fill: grad(), stroke: K_, lw: Math.max(4, fs * 0.16) }));
  }
  ctx.restore();
}

function edtSlotSync() {
  for (const [which, imgId, btnId, nameId, dflt] of [
    ['top', 'edt-slot-top-img', 'edt-slot-top-x', 'edt-slot-top-name', 'Wajah Atas'],
    ['bottom', 'edt-slot-bot-img', 'edt-slot-bot-x', 'edt-slot-bot-name', 'Wajah Bawah']]) {
    const f = EDT.th[which];
    const img = $(imgId);
    const btn = $(btnId);
    const nm = $(nameId);
    if (img) {
      if (f && f.img) { img.src = f.thumb || ''; img.classList.remove('hidden'); }
      else { img.removeAttribute('src'); img.classList.add('hidden'); }
    }
    if (nm) nm.textContent = f && f.name ? f.name : dflt;
    if (btn) btn.classList.toggle('hidden', !(f && f.img));
  }
  edtThDraw();
  scheduleEditSave();
}

function edtThDraw(cv) {
  cv = cv || $('edt-th-canvas');
  if (!cv) return;
  const ctx = cv.getContext('2d');
  const W = cv.width, H = cv.height;
  ctx.fillStyle = '#0B0F17';
  ctx.fillRect(0, 0, W, H);
  const seam = H * 0.5;
  const F = H * 0.08; // setengah bandwidth feather (~76px pada kanvas 960)
  const f1 = EDT.th.top;
  const f2 = EDT.th.bottom;
  const p1 = EDT.thPos.top || { x: 0, y: 0 };
  const p2 = EDT.thPos.bottom || { x: 0, y: 0 };
  const mkLayer = (fn) => {
    const c = document.createElement('canvas');
    c.width = W; c.height = H;
    fn(c.getContext('2d'));
    return c;
  };
  const feather = (c, a0, a1) => {
    const g = c.getContext('2d');
    g.globalCompositeOperation = 'destination-in';
    const gr = g.createLinearGradient(0, seam - F, 0, seam + F);
    gr.addColorStop(0, `rgba(0,0,0,${a0})`);
    gr.addColorStop(1, `rgba(0,0,0,${a1})`);
    g.fillStyle = gr;
    g.fillRect(0, 0, W, H);
    g.globalCompositeOperation = 'source-over';
  };
  // lapisan atas: solid -> fade-out melintasi pita feather di sekitar seam
  const topC = mkLayer((g) => {
    if (f1 && f1.img) faceCoverDraw(g, f1.img, 0, -F * 0.5, W, seam + F * 1.5, p1.x / 100 * W, p1.y / 100 * H);
    else { g.fillStyle = '#111827'; g.fillRect(0, 0, W, seam + F * 1.5); }
  });
  feather(topC, 1, 0);
  // lapisan bawah: fade-in -> solid melintasi pita feather yang sama
  const botC = mkLayer((g) => {
    if (f2 && f2.img) faceCoverDraw(g, f2.img, 0, seam - F, W, H - seam + F * 1.5, p2.x / 100 * W, p2.y / 100 * H);
    else { g.fillStyle = '#111827'; g.fillRect(0, seam - F, W, H - seam + F * 1.5); }
  });
  feather(botC, 0, 1);
  ctx.drawImage(topC, 0, 0);
  ctx.drawImage(botC, 0, 0);
  // label nama artis di dasar tiap zona wajah (otomatis dari nama terdeteksi)
  const drawName = (f, cy) => {
    const nm = (f && f.name || '').trim();
    if (!nm || nm === 'Frame Live') return;
    ensureFont('Poppins');
    const size = Math.round(H * 0.040);
    ctx.save();
    ctx.font = `700 ${size}px "Poppins", sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.lineJoin = 'round';
    ctx.lineWidth = Math.max(3, size * 0.14);
    ctx.strokeStyle = 'rgba(0,0,0,0.85)';
    ctx.fillStyle = '#FFFFFF';
    ctx.strokeText(nm, W / 2, cy);
    ctx.fillText(nm, W / 2, cy);
    ctx.restore();
  };
  drawName(f1, seam - F - H * 0.035);
  drawName(f2, H - H * 0.045);
  const tp = EDT.titlePos || { x: 0, y: 0 };
  const tdx = tp.x / 100 * W, tdy = tp.y / 100 * H;
  const title = EDT.titleOn === false ? '' : edtThTitle();
  if (title) {
    const ffam = (EDT.titleFont || 'Poppins').replace(/["\\]/g, '');
    if (EDT.titleFont) ensureFont(EDT.titleFont); else ensureFont('Poppins');
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    // lebar maksimum = kanvas - 120px (margin aman 60px kiri & kanan)
    const maxW = W - 120;
    const words = title.toUpperCase().split(/\s+/).filter(Boolean);
    // slider Ukuran Judul 40-140 = px pada kanvas referensi 1920px tinggi
    let size = Math.max(16, Math.round(((EDT.titleSize || 90) * H) / 1920));
    let lines = [];
    const wrapAt = (sz) => {
      ctx.font = `800 ${sz}px "${ffam}", sans-serif`;
      const ls = [];
      let cur = '', mw = 0;
      for (const w of words) {
        const t = cur ? `${cur} ${w}` : w;
        if (!cur || ctx.measureText(t).width <= maxW) cur = t;
        else { ls.push(cur); cur = w; }
      }
      if (cur) ls.push(cur);
      ls.forEach((l) => { mw = Math.max(mw, ctx.measureText(l).width); });
      return { ls, mw };
    };
    // auto-fit: perkecil proporsional sampai baris terlebar + tebal stroke muat
    for (; size >= 16; size = Math.max(16, Math.round(size * 0.92))) {
      const r = wrapAt(size);
      lines = r.ls;
      if ((r.mw + size * 0.2 <= maxW && r.ls.length <= 4) || size <= 16) break;
    }
    edtThTitleFx(ctx, lines, size, W / 2 + tdx, seam + tdy, EDT.titleFx);
  }
}

function edtThOnClip() {
  const c = edtActive();
  EDT.th.top = null;
  EDT.th.bottom = null;
  EDT.thPos.top = { x: 0, y: 0 };
  EDT.thPos.bottom = { x: 0, y: 0 };
  EDT.titlePos = { x: 0, y: 0 };
  EDT.genTitle = null;
  EDT.titleHistory = [];
  edtProgHide();
  // faceCands berisi wajah level-sesi — jangan dikosongkan saat ganti klip
  // (edtFacesLoad menganggap facesDone=true dan tidak fetch ulang),
  // tapi tetap kosongkan bila sesi berubah.
  if (EDT.facesSid !== EDT.sid) EDT.faceCands = [];
  EDT.facesKey = '';
  const mt = $('edt-manual-title');
  if (mt) mt.value = c ? (c.manual_title || '') : '';
  const ai = $('edt-ai-title');
  if (ai) {
    ai.textContent = c ? (c.hook_title || '—') : '—';
    ai.title = c && c.hook_title ? `Judul AI — klik untuk memakai: ${c.hook_title}` : '';
  }
  const TRANS = ['none', 'fade', 'wipeleft', 'slideup', 'zoomin'];
  const SND = ['none', 'pop', 'ding', 'whoosh', 'riser'];
  const hk = $('edt-hook-sec');
  if (hk && c) {
    const hs = c.hook_seconds;
    const hsn = hs == null || hs === '' ? NaN : Math.round(Number(hs));
    hk.value = ['0', '1', '2', '3', '5'].includes(String(hsn)) ? String(hsn) : '3';
  }
  const tr = $('edt-trans');
  if (tr) tr.value = c && TRANS.includes(c.hook_transition) ? c.hook_transition : 'fade';
  const sd = $('edt-sound');
  if (sd) sd.value = c && SND.includes(c.hook_sound) ? c.hook_sound : 'none';
  EDT.hookSec = hk ? (parseFloat(hk.value) || 0) : 3;
  EDT.trans = tr ? tr.value : 'fade';
  EDT.sound = sd ? sd.value : 'none';
  edtSlotSync();
  edtFacesRender();
}

async function edtFacesLoad() {
  const c = edtActive();
  if (!edtClipReady(c)) { EDT.faceCands = []; edtFacesRender(); return; }
  // Semua klip dalam satu sesi berasal dari video sumber yang sama — daftar
  // wajah artis tidak berubah saat berpindah antar klip, jadi cache per sesi.
  if (EDT.facesSid === EDT.sid && EDT.facesDone) { edtFacesRender(); return; }
  if (EDT.facesSid !== EDT.sid) {
    EDT.facesSid = EDT.sid;
    EDT.faceCands = [];
    EDT.facesDone = false;
    EDT.facesAutoDone = false;
  }
  EDT.facesDone = true;
  try {
    const r = await api(`/clips/${c.id}/artists`);
    EDT.faceCands = r.artists || r.faces || [];
  } catch { EDT.faceCands = []; }
  if (!EDT.faceCands.length) {
    // klip tanpa metadata wajah (mis. hasil scan folder) -> deteksi otomatis
    EDT.facesBusy = true;
    edtFacesRender();
    try {
      const r2 = await api('/api/edit/detect-faces', {
        method: 'POST',
        body: {
          clip_id: c.id,
          video_path: c.output_path || '',
          group_title: (EDT.session && EDT.session.title) || c.hook_title || '',
        },
      });
      EDT.faceCands = r2.faces || [];
    } catch { /* biarkan kosong */ }
    EDT.facesBusy = false;
  }
  // isi otomatis slot Atas/Bawah dari 2 wajah terbaik (tetap bisa ditukar manual)
  if (EDT.faceCands.length && !EDT.facesAutoDone) {
    EDT.facesAutoDone = true;
    const taken = (w) => EDT.th[w] && EDT.th[w].t != null ? EDT.th[w].t : null;
    const free = EDT.faceCands.filter((f) => f.t !== taken('top') && f.t !== taken('bottom'));
    if (!EDT.th.top && free[0]) edtSetFace('top', free[0]);
    const still = EDT.faceCands.filter((f) => f.t !== taken('top') && f.t !== taken('bottom'));
    if (!EDT.th.bottom && (still[0] || free[0])) edtSetFace('bottom', still[0] || free[0]);
  }
  edtFacesRender();
  edtArtistRender();
}

function edtArtistRender() {
  const box = $('edt-artist-list');
  if (!box) return;
  box.innerHTML = '';
  const cands = (EDT.faceCands || []).slice(0, 5);
  if (!cands.length) {
    box.append(el('p', { class: 'hint' }, 'Deteksi wajah berjalan — nama artis muncul di sini.'));
    return;
  }
  cands.forEach((f, i) => {
    const row = el('div', { class: 'edt-artist-row' });
    row.append(el('img', { src: edtFaceImgUrl(f), alt: '' }));
    const inp = el('input', {
      type: 'text', value: f.name || '', maxlength: '40',
      placeholder: `Nama artis ${i + 1} (klik untuk edit)`,
    });
    inp.addEventListener('input', () => {
      f.name = inp.value.trim();
      edtPreviewSync();
      scheduleEditSave();
    });
    row.append(inp);
    row.append(el('button', {
      class: 'ghost sm', type: 'button',
      title: 'Simpan foto + nama artis ini ke Library artis (Pengaturan)',
      onclick: () => edtSaveArtist(f, inp),
    }, 'Simpan'));
    box.append(row);
  });
}

// Crop wajah ketat dari crop deteksi longgar (±3x lebar / ±4.2x tinggi wajah)
// — dipakai agar foto yang disimpan & dibandingkan fokus ke wajah, bukan latar.
function edtTightCrop(crop) {
  if (!Array.isArray(crop) || crop.length !== 4) return null;
  const v = crop.map(Number);
  if (!v.every(isFinite) || v[2] <= 0 || v[3] <= 0) return null;
  const [x, y, w, h] = v;
  const fw = w / 3, fh = h / 4.2;
  const cx = x + w / 2, cy = y + h / 2;
  const tw = Math.min(0.6, Math.max(0.05, fw * 2.0));
  const th = Math.min(0.6, Math.max(0.05, fh * 2.4));
  const tx = Math.max(0, Math.min(1 - tw, cx - tw / 2));
  const ty = Math.max(0, Math.min(1 - th, cy - th / 2));
  return [tx, ty, tw, th].map((n) => n.toFixed(4)).join(',');
}

async function edtArtistFrameUrl(f) {
  const c = edtActive();
  if (!c || !f) return null;
  const t = Math.max(0, +f.t || 0);
  const tc = edtTightCrop(f.crop);
  const q = tc ? `&crop=${tc}` : (Array.isArray(f.crop) && f.crop.length === 4 ? `&crop=${f.crop.join(',')}` : '');
  return `/clips/${c.id}/thumb-frame?at=${t.toFixed(2)}${q}`;
}

async function edtSaveArtist(f, inp) {
  const name = (((inp && inp.value) || f.name) || '').trim().slice(0, 60);
  if (!name) return toast('Isi nama artis dulu.', true);
  f.name = name;
  try {
    const url = await edtArtistFrameUrl(f);
    if (!url) throw new Error('Klip belum siap');
    const blob = await (await fetch(media(url))).blob();
    if (!blob || !blob.size) throw new Error('Frame wajah gagal diambil');
    const dataUrl = await new Promise((res, rej) => {
      const fr = new FileReader();
      fr.onload = () => res(String(fr.result || ''));
      fr.onerror = () => rej(new Error('Gagal membaca gambar'));
      fr.readAsDataURL(blob);
    });
    await api('/artists', { method: 'POST', body: { name, image: dataUrl } });
    toast(`"${name}" disimpan ke Library artis.`);
    edtFacesRender();
    edtArtistRender();
    scheduleEditSave();
  } catch (e) { toast(e.message, true); }
}

function edtFaceImgUrl(f) {
  const c = edtActive();
  if (!c) return '';
  const t = Number.isFinite(+f.t) ? Math.max(0, +f.t) : 0;
  let url = `/clips/${c.id}/thumb-frame?at=${t.toFixed(2)}`;
  if (Array.isArray(f.crop) && f.crop.length === 4) url += `&crop=${f.crop.join(',')}`;
  return media(url);
}

function edtFacesRender() {
  const box = $('edt-faces');
  if (!box) return;
  box.innerHTML = '';
  const c = edtActive();
  if (!edtClipReady(c)) {
    box.append(el('p', { class: 'hint' }, 'Pilih klip selesai untuk memuat wajah terdeteksi.'));
    return;
  }
  EDT.faceCands.forEach((f, i) => {
    const card = el('div', { class: 'edt-face-card', role: 'button', tabindex: '0',
      title: `${f.name || 'Artis'} — klik untuk slot Atas`,
      onclick: () => edtSetFace('top', f),
      onkeydown: (ev) => { if (ev.key === 'Enter') edtSetFace('top', f); } },
      el('div', { class: 'fz' },
        el('img', { src: edtFaceImgUrl(f), alt: f.name || '', loading: 'lazy' })),
      el('span', { class: 'edt-face-lbl', role: 'button', tabindex: '0',
        title: 'Klik untuk mengedit nama artis',
        onclick: (ev) => { ev.stopPropagation(); edtRenameFace(f); },
        onkeydown: (ev) => { if (ev.key === 'Enter') { ev.stopPropagation(); edtRenameFace(f); } } },
        f.name || `Wajah ${i + 1}`),
      el('div', { class: 'row gap-s' },
        el('button', { class: 'fz-at', type: 'button', onclick: (ev) => { ev.stopPropagation(); edtSetFace('top', f); } }, 'Atas'),
        el('button', { class: 'fz-bt', type: 'button', onclick: (ev) => { ev.stopPropagation(); edtSetFace('bottom', f); } }, 'Bawah')));
    box.append(card);
  });
  if (!EDT.faceCands.length) {
    box.append(el('p', { class: 'hint' }, EDT.facesBusy
      ? 'Mendeteksi wajah dalam klip...'
      : 'Tidak ada wajah terdeteksi di klip ini — thumbnail otomatis akan memakai frame tengah paling tajam tanpa wajah. Kamu tetap bisa mengisi manual dengan "Ambil frame saat ini".'));
  }
}

function edtRenameFace(f) {
  const cur = f.name || '';
  const nm = prompt('Nama artis/tokoh:', cur);
  if (nm === null) return;
  f.name = nm.trim().slice(0, 40);
  for (const w of ['top', 'bottom']) {
    const s = EDT.th[w];
    if (s && s.t === f.t) s.name = f.name;
  }
  edtFacesRender();
  edtSlotSync();
}

async function edtSetFace(which, f) {
  if (which !== 'top' && which !== 'bottom') return;
  const c = edtActive();
  if (!c || !f) return;
  const t = Number.isFinite(+f.t) ? Math.max(0, +f.t) : 0;
  const cropQ = Array.isArray(f.crop) && f.crop.length === 4 ? `&crop=${f.crop.join(',')}` : '';
  const urls = [
    `/clips/${c.id}/thumb-frame?at=${t.toFixed(2)}${cropQ}`,
    `/clips/${c.id}/thumb-frame?at=${t.toFixed(2)}`,
    `/clips/${c.id}/thumb`,
  ];
  for (const u of urls) {
    try {
      const blob = await (await fetch(media(u))).blob();
      if (!blob || !blob.size) continue;
      const img = await createImageBitmap(blob);
      EDT.th[which] = { img, thumb: media(u), t, crop: f.crop || null, name: f.name || '' };
      edtSlotSync();
      return;
    } catch { /* coba URL cadangan berikutnya */ }
  }
  toast('Frame artis gagal dimuat.', true);
}

async function edtCaptureNow() {
  const v = $('edt-video');
  const c = edtActive();
  if (!edtClipReady(c)) return toast('Pilih klip selesai dulu.', true);
  if (!v.videoWidth) return toast('Video belum siap — tunggu beberapa detik.', true);
  try {
    const cv = document.createElement('canvas');
    cv.width = v.videoWidth; cv.height = v.videoHeight;
    cv.getContext('2d').drawImage(v, 0, 0);
    const bmp = await createImageBitmap(cv);
    const slot = !EDT.th.top ? 'top' : !EDT.th.bottom ? 'bottom' : 'top';
    EDT.th[slot] = { img: bmp, thumb: cv.toDataURL('image/jpeg', 0.85), t: v.currentTime || 0, live: true, name: 'Frame Live' };
    edtSlotSync();
    // daftarkan frame capture sebagai kandidat wajah artis — muncul di
    // daftar "Artis terdeteksi" untuk dinamai & disimpan ke Library.
    const tcap = v.currentTime || 0;
    const dup = (EDT.faceCands || []).some((f) => Math.abs((+f.t || 0) - tcap) < 0.5);
    if (!dup) {
      EDT.faceCands = [{ t: tcap, crop: null, name: '', live: true },
                       ...(EDT.faceCands || [])];
      edtFacesRender();
      edtArtistRender();
    }
    if (EDT.sound && EDT.sound !== 'none') edtPlaySound(EDT.sound);
    toast(`Frame saat ini dimasukkan ke slot ${slot === 'top' ? 'Atas' : 'Bawah'} (wajah artis thumbnail).`);
  } catch (e) { toast(e.message, true); }
}
$('edt-th-now').onclick = edtCaptureNow;
{ const cap = $('edt-capture'); if (cap) cap.onclick = edtCaptureNow; }

$('edt-slot-top-x').onclick = () => { EDT.th.top = null; edtSlotSync(); };
$('edt-slot-bot-x').onclick = () => { EDT.th.bottom = null; edtSlotSync(); };
$('edt-manual-title').addEventListener('input', () => edtThDraw());
$('edt-manual-title').addEventListener('change', async () => {
  const c = edtActive();
  if (!c) return;
  const v = ($('edt-manual-title').value || '').trim();
  c.manual_title = v || null;
  try { await api(`/clips/${c.id}`, { method: 'PATCH', body: { manual_title: v } }); }
  catch (e) { toast(e.message, true); }
  renderClipPanels();
});
$('edt-ai-title').onclick = () => {
  const c = edtActive();
  const mt = $('edt-manual-title');
  if (!c || !c.hook_title || !mt) return;
  mt.value = c.hook_title;
  edtThDraw();
};
// Ganti AI: pakai judul dari AI (hasil Generate terbaru, fallback judul AI klip)
// -> mengisi Judul Manual supaya langsung tampil di kanvas.
$('edt-title-ganti-ai').onclick = () => {
  const c = edtActive();
  const mt = $('edt-manual-title');
  if (!mt) return;
  const t = String(EDT.genTitle || (c && c.hook_title) || '').trim();
  if (!t) return toast('Belum ada judul AI untuk klip ini.', true);
  mt.value = t;
  mt.dispatchEvent(new Event('change'));
  edtThDraw();
  toast('Judul diganti dengan judul AI.');
};
// Ganti: kunci judul yang sedang tampil di kanvas menjadi Judul Manual.
$('edt-title-ganti').onclick = () => {
  const mt = $('edt-manual-title');
  if (!mt) return;
  const t = edtThTitle();
  if (!t) return toast('Belum ada judul untuk dijadikan manual.', true);
  mt.value = t;
  mt.dispatchEvent(new Event('change'));
  edtThDraw();
  toast('Judul yang tampil dikunci sebagai judul manual.');
};

const EDT_NAME_STOP = new Set(('video klip full live ep episode part resmi baru terbaru viral lagu dangdut sinetron film barat indonesia cerita akhir akhirnya rahasia terungkap terkungkap alasan sebenarnya beginic kompilasi' +
  ' dan yang di ke dari untuk pada dalam lewat dengan tanpa bisa akan sedang sudah belum masih juga atau tapi karena kalau saat ketika namun bahkan agar supaya lagi sekali tidak bukan ada apa siapa mengapa bagaimana kapan dimana kenapa' +
  ' ya ia kita mereka saya kamu dia hati shorts reels tiktok youtube facebook drama skandal kejutan adu domba konfrontasi debat ngamuk skakmat duel panas posko pendukung artis tokoh wajah').split(/\s+/));

function edtExtractNames(text, limit = 8) {
  if (!text) return [];
  const toks = String(text).match(/[A-Z][A-Za-z'’.]{2,}/g) || [];
  const out = [], seen = new Set();
  let i = 0;
  while (i < toks.length && out.length < limit) {
    const w = toks[i].replace(/^['’.]+|['’.]+$/g, '');
    const wl = w.toLowerCase();
    if (wl.length < 3 || EDT_NAME_STOP.has(wl)) { i += 1; continue; }
    const nx = i + 1 < toks.length ? toks[i + 1].replace(/^['’.]+|['’.]+$/g, '') : '';
    const nxl = nx.toLowerCase();
    if (nx && nxl.length >= 3 && !EDT_NAME_STOP.has(nxl)) {
      const pair = `${w} ${nx}`;
      if (!seen.has(pair.toLowerCase())) { seen.add(pair.toLowerCase()); out.push(pair); }
      i += 2;
      continue;
    }
    if (!seen.has(wl)) { seen.add(wl); out.push(w); }
    i += 1;
  }
  return out;
}

function edtRealNames() {
  const c = edtActive();
  const names = [];
  const push = (n) => {
    n = String(n || '').trim();
    if (!n || /^(artis|tokoh|wajah|host|tamu|narasumber|pemain|wasit|pelatih|manajer|pemeran|karakter|figur|pembawa acara|narator)\b/i.test(n) || names.some((x) => x.toLowerCase() === n.toLowerCase())) return;
    names.push(n);
  };
  for (const w of ['top', 'bottom']) {
    const s = EDT.th[w];
    if (s && s.img) push(s.name);
  }
  for (const f of EDT.faceCands) push(f.name);
  if (names.length < 2 && c) {
    const text = `${(EDT.session && EDT.session.title) || ''} ${c.hook_title || ''} ${c.reason || ''}`;
    edtExtractNames(text).forEach(push);
  }
  return names;
}

function edtLocalTitle(c, artists, prev) {
  const A = (artists[0] || 'BINTANG UTAMA').toUpperCase();
  const B = (artists[1] || 'LAWAN UTAMA').toUpperCase();
  const pool = [
    () => `${A} SKAKMAT ${B}?!`,
    () => `${A} NGAMUK BONGKAR AIB ${B}?!`,
    () => `DUEL PANAS ${A} VS ${B}!`,
    () => `${B} TERIMA BALAS TELAK DARI ${A}!`,
    () => `${A} BANTAH TELAK TUDUHAN ${B}?`,
    () => `TERNYATA INI ALASAN SEBENARNYA?!`,
    () => `NGGAK NYANGKA ISINYA BEGINI!`,
    () => `DETIK-DETIK SEMUA PANIK!`,
    () => `RAHASIA ${A} BARU TERUNGKAP?!`,
    () => `AKHIRNYA ${A} BIKIN GEGER!`,
    () => `INI YANG TERJADI SAAT ${A} DIAM?`,
    () => `FAKTA ${A} YANG JARANG ORANG TAHU!`,
  ];
  const ok = pool.filter((fn) => !prev.includes(fn()));
  const fn = ok.length ? ok[Math.floor(Math.random() * ok.length)] : pool[Math.floor(Math.random() * pool.length)];
  return fn().slice(0, 60);
}

async function edtGenerateTitle() {
  const btn = $('btn-generate-title');
  const c = edtActive();
  if (!btn || !c) return;
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = '…';
  try {
    const artists = edtRealNames();
    const prev = EDT.titleHistory.slice(-6);
    let title = '';
    try {
      const r = await api('/edit/generate-hook-title', {
        method: 'POST',
        body: {
          clip_id: c.id,
          session_title: (EDT.session && EDT.session.title) || c.hook_title || '',
          artists, previous: prev,
        },
      });
      title = String((r && r.title) || '').trim();
    } catch { /* fallback lokal */ }
    if (!title) title = edtLocalTitle(c, artists, prev);
    let guard = 0;
    while (EDT.titleHistory.includes(title) && guard++ < 10) {
      title = edtLocalTitle(c, artists, [...prev, title]);
    }
    EDT.titleHistory.push(title);
    if (EDT.titleHistory.length > 14) EDT.titleHistory.shift();
    EDT.genTitle = title;
    const ai = $('edt-ai-title');
    if (ai) {
      ai.textContent = title;
      ai.title = `Judul AI — klik untuk memakai: ${title}`;
    }
    const mt = $('edt-manual-title');
    if (!mt || !mt.value.trim()) edtThDraw();
    scheduleEditSave();
    toast('Judul baru dibuat.');
  } finally {
    btn.disabled = false;
    btn.textContent = old || '✨ Generate';
  }
}
$('btn-generate-title').onclick = edtGenerateTitle;
$('edt-hook-sec').addEventListener('change', (ev) => { EDT.hookSec = parseFloat(ev.target.value) || 0; });
$('edt-trans').addEventListener('change', (ev) => { EDT.trans = ev.target.value; edtPreviewTrans(); });
$('edt-sound').addEventListener('change', (ev) => {
  EDT.sound = ev.target.value;
  if (EDT.sound && EDT.sound !== 'none') edtPlaySound(EDT.sound);
});

function edtProgShow() {
  const p = $('edt-prog');
  if (p) p.classList.add('on');
  edtProgSet(0, 'Menyiapkan render…');
}
function edtProgSet(pct, stage) {
  const el = $('edt-prog-pct');
  const f = $('edt-prog-fill');
  const s = $('edt-prog-stage');
  const p = $('edt-prog');
  if (p) p.classList.add('on');  // pastikan overlay tampil saat ada progres
  const v = Math.max(0, Math.min(100, Math.round(pct || 0)));
  if (el) el.textContent = `${v}%`;
  if (f) f.style.width = `${v}%`;
  if (s) s.textContent = stage || 'Memproses…';
}
function edtProgHide() {
  const p = $('edt-prog');
  if (p) {
    p.classList.remove('on');
    p.style.backgroundImage = '';
    p.style.backgroundSize = '';
    p.style.backgroundPosition = '';
  }
}

// ---------- Edit: auto-save & auto-restore sesi ----------
const EDT_SAVE_KEY = 'ku_edit_last_session';
let _edtSaveTimer = null;
let _edtRestoring = false;

function edtSerializeFace(f) {
  if (!f) return null;
  return {
    t: f.t, crop: f.crop || null, name: f.name || '',
    live: !!f.live,
    has_img: !!f.img,
  };
}

function edtCollectState() {
  const c = edtActive();
  const v = $('edt-video');
  const st = {
    v: 2,
    sid: EDT.sid,
    clip_id: EDT.active,
    video_time: v ? Math.round(v.currentTime * 10) / 10 : 0,
    format: EDT.format, face: EDT.face, subs: EDT.subs,
    people: EDT.people, blur_lv: EDT.blurLv, game_swap: EDT.gameSwap,
    single_screen: EDT.singleScreen,
    style_id: EDT.styleId, custom_style_id: EDT.customStyleId, uni_tpl: EDT.uniTpl,
    hook_sec: EDT.hookSec, trans: EDT.trans, sound: EDT.sound,
    manual_title: ($('edt-manual-title') && $('edt-manual-title').value) || '',
    gen_title: EDT.genTitle || '', title_on: EDT.titleOn !== false,
    title_fx: EDT.titleFx || 'normal',
    title_anim: EDT.titleAnim || 'normal',
    title_font: EDT.titleFont || '',
    title_size: EDT.titleSize || 90,
    th: {
      top: edtSerializeFace(EDT.th.top),
      bottom: edtSerializeFace(EDT.th.bottom),
    },
    th_pos: JSON.parse(JSON.stringify(EDT.thPos)),
    title_pos: JSON.parse(JSON.stringify(EDT.titlePos)),
    faces: (EDT.faceCands || []).map((f) => ({ t: f.t, crop: f.crop || null, name: f.name || '' })),
    channels: edtChannelsAll(),
    chan_off: EDT_CHAN_KEYS.filter((k) => EDT.chanOff[k]),
    source_channel: String(EDT.sourceChan || '').trim().slice(0, 80),
    logo_path: EDT.logoPath || '',
    logo_size: EDT.logoSize || 0,
    fc_video: EDT.fcVideo || '',
    fc_audio_top: !!EDT.fcAudioTop,
    result_clip: c && c.status === 'done' ? c.id : null,
  };
  // gambar wajah live (dataURL kanvas) dikirim terpisah agar tersimpan sbg PNG di disk
  for (const [which, key] of [['top', 'top_face_data'], ['bottom', 'bottom_face_data']]) {
    const f = EDT.th[which];
    if (f && f.img && f.thumb && String(f.thumb).startsWith('data:')) st[key] = f.thumb;
  }
  return st;
}

function scheduleEditSave() {
  if (!EDT.sid || _edtRestoring) return;
  clearTimeout(_edtSaveTimer);
  _edtSaveTimer = setTimeout(() => {
    const state = edtCollectState();
    try { localStorage.setItem(EDT_SAVE_KEY, JSON.stringify(state)); } catch { /* abaikan */ }
    api('/edit/save-session', { method: 'POST', body: state }).catch(() => {});
  }, 300);
}

async function edtRestoreFace(which, fd, saved) {
  if (!fd) { if (which === 'top') EDT.th.top = null; else EDT.th.bottom = null; return; }
  if (fd.has_img === false) { if (which === 'top') EDT.th.top = null; else EDT.th.bottom = null; return; }
  try {
    let url = null;
    // 1) gambar PNG hasil simpan sesi (untuk frame live / fallback)
    const pngKey = which === 'top' ? 'top_face_url' : 'bottom_face_url';
    if (saved && saved[pngKey]) url = media(saved[pngKey]);
    // 2) frame artis -> regenerasi thumb-frame dari t+crop
    if (!url && !fd.live && fd.t != null) {
      const c = edtActive();
      if (c) {
        url = `/clips/${c.id}/thumb-frame?at=${Math.max(0, +fd.t || 0).toFixed(2)}`;
        if (Array.isArray(fd.crop) && fd.crop.length === 4) url += `&crop=${fd.crop.join(',')}`;
        url = media(url);
      }
    }
    if (!url) return;
    const blob = await (await fetch(url)).blob();
    const img = await createImageBitmap(blob);
    EDT.th[which] = { img, thumb: url, t: fd.t, crop: fd.crop, name: fd.name || '', live: !!fd.live };
  } catch { /* abaikan */ }
}

let _edtRestoreTried = false;
async function edtMaybeRestore() {
  if (_edtRestoreTried || EDT.sid) return;
  // localStorage = metadata cepat; backend = sumber utama (gambar PNG ada di disk)
  let meta = null;
  try { meta = JSON.parse(localStorage.getItem(EDT_SAVE_KEY) || 'null'); } catch { meta = null; }
  let srv = null;
  try { srv = await api('/edit/load-session'); } catch { srv = null; }
  const d = (srv && srv.sid) ? srv : meta;
  if (!d || !d.sid) return;
  // pakai metadata lokal sebagai pelengkap (bisa lebih baru) + URL gambar dari server
  const merged = { ...(meta || {}), ...(d || {}) };
  if (meta && !srv) merged.top_face_url = meta.top_face_url;
  _edtRestoreTried = true;
  _edtRestoring = true;
  try {
    const s = await api(`/sessions/${d.sid}`);
    if (!s || !s.id) return;
    const clips = (s.clips || []).filter((x) => x.status === 'done' || (x.status === 'failed' && x.output_path));
    if (!clips.length) return;
    // muat ulang sesi seperti buka biasa
    await openEdit(d.sid);
    // terapkan state tersimpan
    if (d.clip_id && clips.some((x) => x.id === d.clip_id)) {
      EDT.active = d.clip_id;
      edtHeadSync();
      renderEditStrip();
      edtLoadVideo();
      edtPreviewSync();
      const vv = $('edt-video');
      if (vv && d.video_time > 0) {
        vv.addEventListener('loadedmetadata', () => { try { vv.currentTime = d.video_time; } catch { /* abaikan */ } }, { once: true });
      }
    }
    if (d.format) EDT.format = d.format;
    if (typeof d.face === 'boolean') EDT.face = d.face;
    EDT.subs = d.subs !== false;
    if (d.people === 'auto' || [2, 3, 4].includes(+d.people)) EDT.people = d.people === 'auto' ? 'auto' : +d.people;
    if (+d.blur_lv > 0) EDT.blurLv = +d.blur_lv;
    if (typeof d.game_swap === 'boolean') EDT.gameSwap = d.game_swap;
    if (typeof d.single_screen === 'boolean') EDT.singleScreen = d.single_screen;
    if (typeof d.title_on === 'boolean') EDT.titleOn = d.title_on;
    if (d.title_fx) EDT.titleFx = d.title_fx;
    if (d.title_anim) EDT.titleAnim = d.title_anim;
    if (typeof d.title_font === 'string') EDT.titleFont = d.title_font;
    if (d.title_size != null) {
      EDT.titleSize = Math.max(40, Math.min(140, +d.title_size || 90));
      const ts = $('edt-title-size');
      if (ts) { ts.value = String(EDT.titleSize); const tv = $('edt-title-size-val'); if (tv) tv.textContent = ts.value; }
    }
    if (d.style_id) EDT.styleId = d.style_id;
    if (d.custom_style_id) EDT.customStyleId = d.custom_style_id;
    if (d.uni_tpl) EDT.uniTpl = d.uni_tpl;
    edtControlsSync();
    if (d.hook_sec != null) { EDT.hookSec = d.hook_sec; const hk = $('edt-hook-sec'); if (hk) hk.value = String(d.hook_sec); }
    if (d.trans) { EDT.trans = d.trans; const tr = $('edt-trans'); if (tr) tr.value = d.trans; }
    if (d.sound) { EDT.sound = d.sound; const sd = $('edt-sound'); if (sd) sd.value = d.sound; }
    const mt = $('edt-manual-title');
    if (mt && d.manual_title) mt.value = d.manual_title;
    if (d.channels && typeof d.channels === 'object') edtChannelsFill(d.channels);
    const sc = $('edt-ch-source');
    if (sc && d.source_channel != null) sc.value = d.source_channel;
    if (Array.isArray(d.chan_off)) {
      EDT.chanOff = {};
      d.chan_off.forEach((k) => { if (EDT_CHAN_KEYS.includes(k)) EDT.chanOff[k] = true; });
    }
    document.querySelectorAll('.edt-ch-on').forEach((cb) => { cb.checked = !EDT.chanOff[cb.dataset.k]; });
    if (d.logo_path) edtLogoApply(d.logo_path, d.logo_size || EDT.logoSize);
    if (d.fc_video != null) { EDT.fcVideo = d.fc_video || ''; edtFcVideoSyncUI(); }
    if (d.fc_audio_top != null) { EDT.fcAudioTop = !!d.fc_audio_top; const at = $('edt-fcaudio-top'); if (at) at.checked = EDT.fcAudioTop; }
    edtChannelSync();
    EDT.genTitle = d.gen_title || null;
    if (d.th_pos) EDT.thPos = d.th_pos;
    if (d.title_pos) EDT.titlePos = d.title_pos;
    EDT.titleHistory = [];
    if (Array.isArray(d.faces) && d.faces.length) {
      EDT.faceCands = d.faces.map((f) => ({ t: f.t, crop: f.crop, name: f.name || '' }));
      const c = edtActive();
      if (c) EDT.facesKey = `${c.id}:${c.updated_at || ''}`; // pakai cache, jangan refetch
    }
    await edtRestoreFace('top', merged.th && merged.th.top, merged);
    await edtRestoreFace('bottom', merged.th && merged.th.bottom, merged);
    edtSlotSync();
    edtFacesRender();
    edtThDraw();
    const ai = $('edt-ai-title');
    if (ai && EDT.genTitle) { ai.textContent = EDT.genTitle; ai.title = `Judul AI — klik untuk memakai: ${EDT.genTitle}`; }
    if (d.result_clip && d.result_clip === EDT.active) {
      const v = $('edt-result');
      const rc = clips.find((x) => x.id === d.result_clip);
      if (v && rc) { v.src = `${media(`/clips/${d.result_clip}/video`)}&v=${encodeURIComponent(rc.updated_at || '')}`; EDT.resultPath = rc.output_path || ''; edtResultFileSync(); }
    }
    toast('Sesi edit terakhir dipulihkan.');
  } catch { /* abaikan */ }
  _edtRestoring = false;
  scheduleEditSave();
}

async function edtRenderCombined() {
  const c = edtActive();
  if (!edtClipReady(c)) return toast('Pilih klip selesai dulu.', true);
  const btn = $('btn-edit-render-combined');
  btn.disabled = true;
  const btnLbl = btn.querySelector('span');
  if (btnLbl) btnLbl.textContent = 'Merender…';
  edtProgShow();
  try {
    // 1) render kanvas thumbnail -> PNG 1080x1920 (identik dgn layar) -> thumb_intro klip
    edtThDraw();
    const off = document.createElement('canvas');
    off.width = 1080; off.height = 1920;
    edtThDraw(off);
    const pngBlob = await new Promise((res) => off.toBlob(res, 'image/png'));
    if (!pngBlob) throw new Error('Kanvas thumbnail kosong');
    // Thumbnail terbaru langsung tampil sebagai latar overlay progres —
    // terlihat sejak render dimulai, tidak menunggu tahap 45%.
    {
      const pg = $('edt-prog');
      if (pg) {
        pg.style.backgroundImage =
          `linear-gradient(rgba(5,8,14,.45),rgba(5,8,14,.45)), url(${URL.createObjectURL(pngBlob)})`;
        pg.style.backgroundSize = 'cover';
        pg.style.backgroundPosition = 'center';
      }
    }
    await edtPutThumb(pngBlob);
    // 2) simpan pengaturan format/subtitle + hook ke klip aktif
    const styleId = await edtResolveStyleId();
    if (!styleId) throw new Error('Gaya subtitle tidak valid');
    const fmt = EDT.format;
    let fo = {};
    try { fo = JSON.parse(c.format_options || '{}'); } catch { fo = {}; }
    const cur = { ...(fo[fmt] || {}) };
    if (fmt === 'template916' || fmt === 'square') {
      cur.template_id = null; cur.preset_id = null;
      if (EDT.uniTpl) cur.uni_template = EDT.uniTpl; else delete cur.uni_template;
    } else {
      delete cur.uni_template; delete cur.template_id; delete cur.preset_id;
    }
    if (fmt === 'face916') {
      cur.people = EDT.people; cur.split_screen = !EDT.singleScreen;
      // nama artis terdeteksi -> label nama di video 9:16 (per-shot, panel orangnya)
      const an = (EDT.faceCands || [])
        .filter((f) => (f.name || '').trim())
        .map((f) => ({ name: String(f.name).trim().slice(0, 40), t: +f.t || 0, crop: f.crop || null }))
        .slice(0, 10);
      if (an.length) cur.artist_names = an; else delete cur.artist_names;
    }
    if (fmt === 'blurbg916') cur.blur = EDT.blurLv;
    if (fmt === 'gaming916') {
      const _isImg = /\.(png|jpe?g|webp|bmp|gif)$/i.test(EDT.fcVideo || '');
      if (EDT.fcVideo && _isImg) { cur.facecam_image = EDT.fcVideo; delete cur.facecam_video; }
      else if (EDT.fcVideo) { cur.facecam_video = EDT.fcVideo; delete cur.facecam_image; }
      else { delete cur.facecam_video; delete cur.facecam_image; }
      if (EDT.fcVideo) cur.audio_top = !!EDT.fcAudioTop; else delete cur.audio_top;
    }
    edtFoApplyLogo(cur);
    const ch = edtChannelsAll();
    const choff = EDT_CHAN_KEYS.filter((k) => EDT.chanOff[k]);
    for (const k of Object.keys(fo)) {
      const o = { ...(fo[k] || {}) };
      if (Object.keys(ch).length) o.channels = ch; else delete o.channels;
      if (choff.length) o.channels_off = choff.slice(); else delete o.channels_off;
      edtFoApplyLogo(o);
      fo[k] = o;
    }
    fo[fmt] = { ...(fo[fmt] || {}), ...cur,
      ...(Object.keys(ch).length ? { channels: ch } : {}),
      ...(choff.length ? { channels_off: choff.slice() } : {}) };
    if (!Object.keys(ch).length) delete fo[fmt].channels;
    if (!choff.length) delete fo[fmt].channels_off;
    if (EDT.titleOn === false) fo[fmt].title_off = true; else delete fo[fmt].title_off;
    {
      const _fxv = String(EDT.titleFx || 'normal');
      if (_fxv !== 'normal' && !_fxv.startsWith('cc:')) { fo[fmt].fx = _fxv; delete fo[fmt].capcut; }
      else {
        delete fo[fmt].fx;
        const _cc = _fxv.startsWith('cc:') ? edtCcParams(_fxv.slice(3)) : null;
        if (_cc) fo[fmt].capcut = _cc; else delete fo[fmt].capcut;
      }
      if (EDT.titleAnim && EDT.titleAnim !== 'normal') fo[fmt].title_anim = EDT.titleAnim;
      else delete fo[fmt].title_anim;
      if (EDT.titleFont) fo[fmt].title_font = EDT.titleFont; else delete fo[fmt].title_font;
    }
    // hook: ikut dropdown; Nonaktif tapi kanvas berisi -> default 1.5 dtk
    const hasThumb = !!((EDT.th.top && EDT.th.top.img) || (EDT.th.bottom && EDT.th.bottom.img) || edtThTitle());
    const hookSec = hasThumb ? (Number(EDT.hookSec) > 0 ? Number(EDT.hookSec) : 1.5) : 0;
    const body = {
      format: fmt, face_tracking: ['face916', 'square', 'gaming916'].includes(fmt) ? true : EDT.face, subtitle_on: EDT.subs,
      caption_style_id: styleId, format_options: fo,
      hook_seconds: hookSec, hook_transition: EDT.trans, hook_sound: EDT.sound,
      source_channel: String(EDT.sourceChan || '').trim().slice(0, 80),
    };
    if (fmt === 'gaming916') {
      let gc = {};
      try { gc = JSON.parse(c.gaming_crop || '{}'); } catch { gc = {}; }
      gc.swap = EDT.gameSwap;
      body.gaming_crop = gc;
    }
    await api(`/clips/${c.id}`, { method: 'PATCH', body });
    // 3) render gabungan langsung ke file video klip: thumbnail 1080x1920 + transisi + suara
    const videoPath = c.output_path || '';
    const mergeBase = 5;
    // lepaskan file video lama agar Windows tidak menolak overwrite (WinError 5)
    const rv = $('edt-result');
    if (rv) { try { rv.pause(); rv.removeAttribute('src'); rv.load(); } catch { /* abaikan */ } }
    const b64 = await new Promise((res, rej) => {
      const fr = new FileReader();
      fr.onload = () => res(String(fr.result || '').split(',')[1] || '');
      fr.onerror = () => rej(new Error('Gagal membaca kanvas thumbnail'));
      fr.readAsDataURL(pngBlob);
    });
    edtProgSet(mergeBase, 'Menyiapkan render gabungan…');
    // polling progres ffmpeg merge (backend update /api/edit/render-progress)
    const mergeTimer = setInterval(() => {
      api(`/api/edit/render-progress?clip_id=${encodeURIComponent(c.id)}`)
        .then((p) => {
          const f = Math.max(0, Math.min(1, (Number(p && p.pct) || 0) / 100));
          const mp = Math.round(f * 100);
          edtProgSet(mergeBase + f * (100 - mergeBase),
            `Merender gabungan… ${mp}%`);
        }).catch(() => {});
    }, 500);
    let r;
    try {
      r = await api('/api/edit/render', {
        method: 'POST',
        body: {
          clip_id: c.id,
          video_path: videoPath,
          thumbnail_png_base64: b64,
          hook_duration: hookSec,
          transition_effect: EDT.trans,
          transition_sound: EDT.sound,
        },
      });
    } finally {
      clearInterval(mergeTimer);
    }
    edtProgSet(100, 'Selesai!');
    setTimeout(edtProgHide, 500);
    const v = $('edt-result');
    if (v && r.url) {
      // 't' = token backend (wajib untuk <video> tanpa header), 'v' = cache-buster
      v.src = `${B.url}${r.url}&t=${B.token}&v=${Date.now()}`;
      try { v.load(); } catch { /* abaikan */ }
    }
    EDT.resultPath = r.path || '';
    edtResultFileSync();
    if (r.merged) {
      toast(`Render gabungan selesai — hook ${hookSec} dtk + ${EDT.trans}/${EDT.sound}.` +
            (r.log_path ? ` Log: ${r.log_path}` : ''));
      renderEditStrip();
    } else {
      toast('Video dimuat tanpa intro thumbnail.');
    }
    scheduleEditSave();
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    if (btnLbl) btnLbl.textContent = 'Render';
  }
}
$('btn-edit-render-combined').onclick = edtRenderCombined;

// Tombol "Buka file" di samping video hasil render — muncul setelah ada hasil.
function edtResultFileSync() {
  const b = $('edt-open-file');
  const s = $('edt-show-file');
  if (!b && !s) return;
  // fallback: file hasil render klip aktif walau video preview belum dimuat
  const p = EDT.resultPath || ((edtActive() || {}).output_path || '');
  for (const n of [b, s]) {
    if (!n) continue;
    n.classList.toggle('hidden', !p || isWeb);
    n.dataset.path = p;
  }
}
{
  const ofb = $('edt-open-file');
  if (ofb) ofb.onclick = () => {
    const p = ofb.dataset.path || '';
    if (!p) return toast('Render dulu untuk menghasilkan file.', true);
    if (isWeb) return;
    K.openPath(p);
  };
  const sfb = $('edt-show-file');
  if (sfb) sfb.onclick = () => {
    const p = sfb.dataset.path || '';
    if (!p) return toast('Render dulu untuk menghasilkan file.', true);
    if (isWeb) return;
    K.showItem(p);
  };
}

async function edtPollRender(cid, tries = 0) {
  try {
    const r = await api(`/clips/${cid}/render-status`);
    const pct = Number(r.percent) || 0;
    const stageTxt = r.detail || r.stage || '';
    edtProgSet(pct, stageTxt || 'Merender…');
    if (r.status === 'done' && r.output_path) {
      edtProgSet(100, 'Selesai!');
      setTimeout(edtProgHide, 500);
      const v = $('edt-result');
      v.src = `${media(`/clips/${cid}/video`)}&v=${Date.now()}`;
      EDT.resultPath = r.output_path || '';
      edtResultFileSync();
      if (r.error) toast(`Render selesai, namun: ${r.error}`, true);
      else toast('Render gabungan selesai.');
      const idx = EDT.clips.findIndex((x) => x.id === cid);
      if (idx >= 0) { EDT.clips[idx].status = 'done'; EDT.clips[idx].output_path = r.output_path; renderEditStrip(); }
      scheduleEditSave();
      return;
    }
    if (r.status === 'failed' || r.status === 'cancelled') {
      edtProgHide();
      toast(`Render gagal: ${r.error || r.status}`, true);
      return;
    }
  } catch { /* coba lagi */ }
  if (tries > 240) { edtProgHide(); edtPollResult(cid); return; }
  setTimeout(() => edtPollRender(cid, tries + 1), 500);
}

async function edtPollResult(cid, tries = 0) {
  const hint = $('edt-result-hint');
  try {
    const s = await api(`/sessions/${EDT.sid}`);
    const c = (s.clips || []).find((x) => x.id === cid);
    if (c && c.status === 'done' && c.output_path) {
      const v = $('edt-result');
      v.src = `${media(`/clips/${cid}/video`)}&v=${encodeURIComponent(c.updated_at || '')}&t=${Date.now()}`;
      EDT.resultPath = c.output_path || '';
      edtResultFileSync();
      if (hint) hint.textContent = `Klip #${c.rank} selesai — hook ${EDT.hookSec} dtk + ${EDT.trans}/${EDT.sound}.`;
      toast('Render gabungan selesai.');
      const idx = EDT.clips.findIndex((x) => x.id === cid);
      if (idx >= 0) EDT.clips[idx] = c;
      renderEditStrip();
      return;
    }
    if (c && (c.status === 'failed' || c.status === 'cancelled')) {
      if (hint) hint.textContent = `Render gagal: ${c.error || c.status}`;
      toast(`Render klip gagal: ${c.error || ''}`, true);
      return;
    }
  } catch { /* coba lagi */ }
  if (tries > 120) { if (hint) hint.textContent = 'Render masih berjalan — cek halaman Proses.'; return; }
  if (hint) hint.textContent = `Merender… ${Math.round(tries / 4)} dtk`;
  setTimeout(() => edtPollResult(cid, tries + 1), 3000);
}

async function edtResolveStyleId() {
  const st = STYLES.find((x) => x.id === EDT.styleId);
  const f = $('edt-sub-font').value;
  const s = parseInt($('edt-sub-size').value, 10);
  const c = ($('edt-sub-color').value || '').toLowerCase();
  const p = parseInt(($('edt-sub-pos') || {}).value, 10);
  const base = st || STYLES[0];
  const posY = Number.isFinite(p) ? p / 100 : (base.position_y ?? 0.7);
  const animEl = $('edt-anim');
  const anim = animEl ? animEl.value : null;
  const lsEl = $('edt-sub-lspace');
  const lsRaw = lsEl ? String(lsEl.value).trim() : '';
  const lspEff = lsRaw === '' ? (base.letter_spacing || 0)
    : Math.min(60, Math.max(0, parseInt(lsRaw, 10) || 0));
  const npEl = $('edt-sub-nopunct');
  const npEff = npEl ? (npEl.checked ? 1 : 0) : (base.strip_punct || 0);
  const emEl = $('edt-sub-emph');
  const emEff = (emEl && emEl.value.trim()) || (base.emphasis_words || '');
  const ecEl = $('edt-sub-emphc');
  const ecEff = ((ecEl && ecEl.value) || base.emphasis_color || '#FFD500').toLowerCase();
  const hlEl = $('edt-sub-hl');
  const hlOn = !hlEl || hlEl.checked;
  const hiEff = hlOn ? (base.highlight_color || '#FFD34D') : (c || base.color || '#FFFFFF');
  const ckEl = $('edt-sub-chunk');
  const ckEff = (ckEl && ckEl.value) || base.chunk_mode || 'auto';
  const dirty = (f && f !== base.font_family) || (s && s !== base.font_size) ||
    (c && c !== String(base.color).toLowerCase()) ||
    Math.abs(posY - (base.position_y ?? 0.7)) > 0.005 ||
    (anim != null && anim !== (base.template || '')) ||
    ckEff !== (base.chunk_mode || 'auto') ||
    lspEff !== (base.letter_spacing || 0) ||
    npEff !== (base.strip_punct || 0) ||
    String(emEff).toLowerCase() !== String(base.emphasis_words || '').toLowerCase() ||
    ecEff !== String(base.emphasis_color || '').toLowerCase() ||
    hiEff.toLowerCase() !== String(base.highlight_color || '').toLowerCase();
  if (!dirty) return base ? base.id : null;
  // Nama otomatis "Edit HH:MM:SS" — unik per detik agar POST tidak ditolak
  // karena nama duplikat (backend menolak nama yang sudah dipakai).
  const _n = new Date();
  const _p2 = (x) => String(x).padStart(2, '0');
  const genName = `Edit ${_p2(_n.getHours())}:${_p2(_n.getMinutes())}:${_p2(_n.getSeconds())}`;
  const body = {
    name: genName,
    font_family: f || base.font_family,
    font_size: Math.min(200, Math.max(20, s || base.font_size)),
    color: c || base.color,
    highlight_color: hiEff,
    outline_color: base.outline_color,
    outline_px: base.outline_px,
    bold: base.bold || 0, uppercase: base.uppercase ?? 1, box: base.box || 0,
    words_per_line: base.words_per_line || 3, position_y: posY,
    template: anim != null ? anim : (base.template || ''),
    letter_spacing: lspEff, strip_punct: npEff,
    emphasis_words: emEff, emphasis_color: ecEff,
    chunk_mode: ckEff,
    glow_color: base.glow_color || '', glow_px: base.glow_px || 0,
    allow_box: base.allow_box || 0,
  };
  if (EDT.customStyleId) {
    const cur = STYLES.find((x) => x.id === EDT.customStyleId);
    try {
      // Pertahankan nama lama — nama baru bisa bertabrakan dengan preset lain.
      await api(`/caption-styles/${EDT.customStyleId}`, { method: 'PUT', body: { ...body, name: cur ? cur.name : body.name } });
      return EDT.customStyleId;
    } catch { EDT.customStyleId = null; }
  }
  // Pakai ulang preset otomatis "Edit ..." yang sudah ada — jangan menumpuk kotak baru.
  const auto = [...STYLES].reverse().find((x) => /^Edit \d{1,2}[:.]\d{2}/.test(x.name || ''));
  if (auto) {
    try {
      await api(`/caption-styles/${auto.id}`, { method: 'PUT', body: { ...body, name: auto.name } });
      EDT.customStyleId = auto.id;
      return auto.id;
    } catch { /* lanjut buat baru */ }
  }
  const r = await api('/caption-styles', { method: 'POST', body });
  EDT.customStyleId = r.id;
  await loadStyles();
  return r.id;
}

async function edtSave(render) {
  if (!EDT.sid) return;
  const clips = EDT.clips.filter((c) => c.status === 'done');
  if (!clips.length) return toast('Tidak ada klip selesai untuk disimpan.', true);
  const styleId = await edtResolveStyleId().catch((e) => { toast(e.message, true); return null; });
  if (!styleId) return;
  const fmt = EDT.format;
  const is916 = fmt === 'template916';
  let ok = 0;
  for (const c of clips) {
    let fo = {};
    try { fo = JSON.parse(c.format_options || '{}'); } catch { fo = {}; }
    const cur = { ...(fo[fmt] || {}) };
    if (is916) {
      cur.template_id = null;
      cur.preset_id = null;
      if (EDT.uniTpl) cur.uni_template = EDT.uniTpl; else delete cur.uni_template;
    } else if (fmt === 'square') {
      if (EDT.uniTpl) cur.uni_template = EDT.uniTpl; else delete cur.uni_template;
      delete cur.template_id; delete cur.preset_id;
    } else {
      delete cur.uni_template; delete cur.template_id; delete cur.preset_id;
    }
    if (fmt === 'face916') {
      cur.people = EDT.people; cur.split_screen = !EDT.singleScreen;
      // nama artis terdeteksi -> label nama di video 9:16 (per-shot, panel orangnya)
      const an = (EDT.faceCands || [])
        .filter((f) => (f.name || '').trim())
        .map((f) => ({ name: String(f.name).trim().slice(0, 40), t: +f.t || 0, crop: f.crop || null }))
        .slice(0, 10);
      if (an.length) cur.artist_names = an; else delete cur.artist_names;
    }
    if (fmt === 'blurbg916') cur.blur = EDT.blurLv;
    if (fmt === 'gaming916') {
      const _isImg = /\.(png|jpe?g|webp|bmp|gif)$/i.test(EDT.fcVideo || '');
      if (EDT.fcVideo && _isImg) { cur.facecam_image = EDT.fcVideo; delete cur.facecam_video; }
      else if (EDT.fcVideo) { cur.facecam_video = EDT.fcVideo; delete cur.facecam_image; }
      else { delete cur.facecam_video; delete cur.facecam_image; }
      if (EDT.fcVideo) cur.audio_top = !!EDT.fcAudioTop; else delete cur.audio_top;
    }
    edtFoApplyLogo(cur);
    fo[fmt] = cur;
    if (EDT.titleOn === false) fo[fmt].title_off = true; else delete fo[fmt].title_off;
    {
      const _fxv = String(EDT.titleFx || 'normal');
      if (_fxv !== 'normal' && !_fxv.startsWith('cc:')) { fo[fmt].fx = _fxv; delete fo[fmt].capcut; }
      else {
        delete fo[fmt].fx;
        const _cc = _fxv.startsWith('cc:') ? edtCcParams(_fxv.slice(3)) : null;
        if (_cc) fo[fmt].capcut = _cc; else delete fo[fmt].capcut;
      }
      if (EDT.titleAnim && EDT.titleAnim !== 'normal') fo[fmt].title_anim = EDT.titleAnim;
      else delete fo[fmt].title_anim;
      if (EDT.titleFont) fo[fmt].title_font = EDT.titleFont; else delete fo[fmt].title_font;
    }
    const body = { format: fmt, face_tracking: ['face916', 'square', 'gaming916'].includes(fmt) ? true : EDT.face, subtitle_on: EDT.subs,
                   caption_style_id: styleId, format_options: fo };
    if (fmt === 'gaming916') {
      let gc = {};
      try { gc = JSON.parse(c.gaming_crop || '{}'); } catch { gc = {}; }
      gc.swap = EDT.gameSwap;
      body.gaming_crop = gc;
    }
    try {
      await api(`/clips/${c.id}`, { method: 'PATCH', body });
      ok++;
    } catch (e) { toast(`Klip #${c.rank}: ${e.message}`, true); }
  }
  toast(`${ok} klip diperbarui.`);
  const lang = $('edt-tr-on').checked ? ($('edt-sub-lang').value || '') : '';
  if (lang) {
    for (const c of clips) {
      try { await api(`/clips/${c.id}/translate`, { method: 'POST', body: { target_lang: lang, translate_title: true } }); }
      catch { /* lanjut */ }
    }
    toast('Subtitle diterjemahkan.');
  }
  if (render) {
    try {
      await api(`/sessions/${EDT.sid}/render-all`, { method: 'POST' });
      toast('Semua klip masuk antrian render ulang (video + cover).');
      pollActive();
    } catch (e) { toast(e.message, true); }
  }
  loadHistory();
  openEdit(EDT.sid);
}
// ---------- pengaturan ----------

async function metaTest() {
  const line = $('meta-status-line'), det = $('meta-status-detail');
  if (!line) return;
  line.textContent = 'Status: mengecek…';
  try {
    const r = await api('/upload/meta-status');
    const parts = [];
    if (r.configured) parts.push(`token ${r.token_masked || ''} (len ${r.token_length})`);
    if (r.facebook) parts.push(`Facebook: ${r.facebook.ok ? 'terhubung — ' + r.facebook.name : 'gagal — ' + r.facebook.error}`);
    if (r.instagram) parts.push(`Instagram: ${r.instagram.ok ? 'terhubung — ' + r.instagram.name : 'gagal — ' + r.instagram.error}`);
    if (!r.configured) parts.push(r.error || 'token belum diisi');
    line.textContent = 'Status: ' + (parts.length ? parts.join('  •  ') : 'token belum diisi');
    if (det) det.textContent = '';
  } catch (e) {
    line.textContent = 'Status: error — ' + e.message;
  }
}

async function loadSettings() {
  let st;
  try { st = await api('/settings'); } catch (e) { return toast(e.message, true); }
  settingsCache = st;
  fillTranscribe(st.settings);
  fillCookies(st.settings);
  renderCustomFonts();
  if (st.settings.theme) applyTheme(st.settings.theme, false);
  $('app-ver-status').textContent = 'Crazy Upload Custom Edition';
  if (!isWeb) loadYtdlp();
  const prov = $('provider');
  prov.innerHTML = '';
  for (const [k, p] of Object.entries(st.providers)) prov.append(el('option', { value: k, selected: k === st.settings.provider }, p.label));
  $('model').value = st.settings.model;
  fillModels(st.settings.provider);
  fillGmodel();
  renderGroqOrder(st.settings.groq_model_order);
  const tex = $('title-examples');
  if (tex) {
    tex.value = st.settings.title_examples || '';
    $('save-title-examples').onclick = async () => {
      try {
        await api('/settings', { method: 'PUT', body: { title_examples: tex.value } });
        toast('Contoh judul disimpan — dipakai AI untuk judul berikutnya.');
      } catch (e) { toast(e.message, true); }
    };
  }
  // ---- Tab Media Sosial: kredensial Meta Graph API default ----
  const meta = st.settings.meta || {};
  const mpid = $('meta-page-id'), mig = $('meta-ig-id'), mtok = $('meta-token');
  if (mpid) {
    mpid.value = meta.page_id || '';
    mig.value = meta.ig_id || '';
    mtok.value = meta.access_token || '';
    $('meta-save').onclick = async () => {
      try {
        await api('/settings', { method: 'PUT', body: { meta: {
          page_id: mpid.value.trim(), ig_id: mig.value.trim(),
          access_token: mtok.value.trim() } } });
        toast('Kredensial Meta disimpan. Akun tanpa field sendiri akan memakainya.');
        metaTest();
      } catch (e) { toast(e.message, true); }
    };
    $('meta-test').onclick = metaTest;
    metaTest();
  }
  stLoadArtists();
  if (st.keys[st.settings.provider] && !DYNAMIC_MODELS[st.settings.provider]) {
    fetchProviderModels(st.settings.provider, true);
  }
  $('outdir').textContent = st.settings.output_dir_effective;
  $('outdir').title = st.settings.output_dir_effective || '';

  const keys = $('keys');
  keys.innerHTML = '';
  for (const [k, p] of Object.entries(st.providers)) {
    const inp = el('input', { type: 'password', placeholder: st.keys[k] ? 'tersimpan (isi untuk mengganti)' : 'tempel API key', autocomplete: 'off' });
    const stat = el('span', { class: `st ${st.keys[k] ? 'ok' : 'hint'}` }, st.keys[k] ? 'tersimpan' : 'kosong');
    keys.append(el('div', { class: 'keyrow' },
      el('span', {}, p.label, ' ', el('a', { href: '#', class: 'hint', onclick: (ev) => { ev.preventDefault(); K.openExternal(p.key_url); } }, 'ambil key')),
      inp,
      el('button', { class: 'ghost sm', onclick: async () => {
        try {
          const val = inp.value.trim();
          await api(`/settings/keys/${k}`, { method: 'PUT', body: { key: val } });
          delete DYNAMIC_MODELS[k];
          let autoSwitched = false;
          if (val && st.settings.provider !== k && !st.keys[st.settings.provider]) {
            const defModel = (st.providers[k] && st.providers[k].models[0]) || '';
            await api('/settings', { method: 'PUT', body: { provider: k, model: defModel } });
            autoSwitched = true;
          }
          if (!val) toast(`Key ${p.label} dihapus.`);
          else if (autoSwitched) toast(`Key ${p.label} disimpan & dipilih sebagai AI aktif.`);
          else toast(`Key ${p.label} disimpan.`);
          await loadSettings();
          refreshRunNote();
        } catch (e) { toast(e.message, true); }
      } }, 'Simpan'),
      el('button', { class: 'ghost sm', onclick: async () => {
        stat.textContent = 'mengecek…';
        const r = await api(`/settings/test-key/${k}`, { method: 'POST' });
        stat.textContent = r.message; stat.className = `st ${r.ok ? 'ok' : 'bad'}`;
        if (r.ok && $('provider').value === k) fetchProviderModels(k, true);
      } }, 'Tes'),
      stat));
  }
}

const DYNAMIC_MODELS = {};

function syncModelChips() {
  const cur = $('model').value.trim();
  document.querySelectorAll('#model-chips button').forEach((b) => b.classList.toggle('on', b.dataset.m === cur));
}

function fillModels(provider) {
  const dl = $('models');
  const chips = $('model-chips');
  const stEl = $('model-status');
  dl.innerHTML = '';
  if (chips) chips.innerHTML = '';
  const dyn = DYNAMIC_MODELS[provider];
  const list = (dyn && dyn.models) || (settingsCache && settingsCache.providers[provider] && settingsCache.providers[provider].models) || [];
  if (stEl) stEl.textContent = dyn && dyn.fromApi ? `(${list.length} model dari API key)` : '';
  list.forEach((m, idx) => {
    dl.append(el('option', { value: m }));
    if (chips && idx < 18) {
      chips.append(el('button', {
        type: 'button', 'data-m': m, class: $('model').value.trim() === m ? 'on' : '',
        onclick: async () => {
          $('model').value = m;
          syncModelChips();
          await api('/settings', { method: 'PUT', body: { model: m } });
          toast(`Model ${m} dipilih.`);
          refreshRunNote();
        },
      }, m));
    }
  });
  if (chips && list.length > 18) {
    chips.append(el('span', { class: 'hint', style: 'align-self:center;font-size:11.5px' }, `+${list.length - 18} lainnya (ketik di kotak)`));
  }
  syncModelChips();
}

async function fetchProviderModels(provider, silent = false) {
  const btn = $('refresh-models');
  const stEl = $('model-status');
  if (btn) btn.disabled = true;
  if (stEl) stEl.textContent = 'memuat…';
  try {
    const r = await api(`/settings/models/${provider}`);
    if (r.ok && Array.isArray(r.models) && r.models.length) {
      DYNAMIC_MODELS[provider] = { models: r.models, fromApi: true };
      if ($('provider').value === provider) fillModels(provider);
      if (provider === 'groq') fillGmodel();
      if (!silent) toast(`${r.models.length} model dimuat dari API key ${settingsCache.providers[provider].label}.`);
    } else {
      if (stEl) stEl.textContent = '';
      if (!silent) toast(r.message || 'Gagal memuat daftar model dari API key.', true);
    }
  } catch (e) {
    if (stEl) stEl.textContent = '';
    if (!silent) toast(e.message, true);
  }
  if (btn) btn.disabled = false;
}

$('refresh-models').onclick = () => fetchProviderModels($('provider').value, false);

$('provider').addEventListener('change', async () => {
  const p = $('provider').value;
  const cached = DYNAMIC_MODELS[p] && DYNAMIC_MODELS[p].models;
  const model = (cached && cached[0]) || settingsCache.providers[p].models[0];
  $('model').value = model;
  fillModels(p);
  await api('/settings', { method: 'PUT', body: { provider: p, model } });
  toast('Provider diganti.');
  refreshRunNote();
  if (settingsCache && settingsCache.keys[p] && !DYNAMIC_MODELS[p]) {
    fetchProviderModels(p, true);
  }
});
$('model').addEventListener('change', async () => {
  const m = $('model').value.trim();
  if (!m) return;
  syncModelChips();
  await api('/settings', { method: 'PUT', body: { model: m } });
  toast('Model disimpan.');
  refreshRunNote();
});

// ---------- Model AI Groq (Cari Momen) ----------
function fillGmodel() {
  const sel = $('gmodel');
  if (!sel) return;
  const dyn = (DYNAMIC_MODELS.groq && DYNAMIC_MODELS.groq.models) ||
    (settingsCache && settingsCache.providers && settingsCache.providers.groq &&
     settingsCache.providers.groq.models) || [];
  const cur = (settingsCache && settingsCache.settings && settingsCache.settings.model) || '';
  const label = (m) => {
    const low = m.toLowerCase();
    if (low.includes('8b') || low.includes('20b') || low.includes('instant')) return `Hemat kuota · ${m}`;
    if (low.includes('70b') || low.includes('27b') || low.includes('32b') || low.includes('maverick')) return `Lebih pintar · ${m}`;
    return m;
  };
  sel.innerHTML = '';
  dyn.forEach((m) => sel.append(el('option', { value: m, selected: m === cur }, label(m))));
  if (cur && !dyn.includes(cur)) sel.append(el('option', { value: cur, selected: true }, `${label(cur)} (tersimpan)`));
  if (!sel.value && dyn.length) sel.value = dyn[0];
}

$('check-groq-models').onclick = async () => {
  const btn = $('check-groq-models');
  btn.disabled = true;
  btn.textContent = 'Mengecek…';
  try {
    const r = await api('/settings/models/groq');
    if (r.ok && Array.isArray(r.models) && r.models.length) {
      DYNAMIC_MODELS.groq = { models: r.models, fromApi: true };
      fillGmodel();
      toast(`${r.models.length} model Groq tersedia di akunmu.`);
    } else {
      toast(r.message || 'Gagal memuat model Groq.', true);
    }
  } catch (e) {
    toast(e.message, true);
  }
  btn.disabled = false;
  btn.textContent = 'Cek Model Tersedia';
};

// ---------- Urutan model cadangan Groq (naik/turun) ----------
const GROQ_ORDER_DEFAULT = ['qwen/qwen3.8-27b', 'openai/gpt-oss-120b', 'openai/gpt-oss-20b', 'allam-2-7b'];
let groqOrderDraft = [];

function renderGroqOrder(saved) {
  const box = $('groq-order');
  if (!box) return;
  groqOrderDraft = (Array.isArray(saved) && saved.length ? saved : GROQ_ORDER_DEFAULT).slice();
  box.innerHTML = '';
  groqOrderDraft.forEach((m, i) => {
    const row = el('div', { class: 'groq-order-row' });
    row.append(el('span', { class: 'groq-order-num' }, `${i + 1}.`));
    row.append(el('span', { class: 'groq-order-name' },
      m.toLowerCase().includes('allam') ? `${m} — kualitas lebih rendah` : m));
    const up = el('button', { class: 'ghost xs', type: 'button', title: 'Naik' }, '▲');
    const dn = el('button', { class: 'ghost xs', type: 'button', title: 'Turun' }, '▼');
    up.disabled = i === 0;
    dn.disabled = i === groqOrderDraft.length - 1;
    up.onclick = () => { [groqOrderDraft[i - 1], groqOrderDraft[i]] = [groqOrderDraft[i], groqOrderDraft[i - 1]]; renderGroqOrder(groqOrderDraft); };
    dn.onclick = () => { [groqOrderDraft[i + 1], groqOrderDraft[i]] = [groqOrderDraft[i], groqOrderDraft[i + 1]]; renderGroqOrder(groqOrderDraft); };
    row.append(up, dn);
    box.append(row);
  });
}

$('save-groq-order').onclick = async () => {
  const order = groqOrderDraft.filter(Boolean);
  if (!order.length) { toast('Urutan model kosong.', true); return; }
  try {
    const r = await api('/settings', { method: 'PUT', body: { groq_model_order: order, provider: 'groq', model: order[0] } });
    if (r && r.settings) {
      settingsCache.settings = r.settings;
      $('model').value = order[0];
      fillGmodel();
    }
    toast('Urutan model cadangan disimpan.');
  } catch (e) {
    toast(e.message, true);
  }
};

$('gmodel').addEventListener('change', async () => {
  const m = $('gmodel').value;
  if (!m) return;
  await api('/settings', { method: 'PUT', body: { provider: 'groq', model: m } });
  $('model').value = m;
  syncModelChips();
  toast('Model AI Groq disimpan.');
  refreshRunNote();
});
$('pick-out').onclick = async () => {
  const p = await K.pickFolder();
  if (!p) return;
  try {
    await api('/settings', { method: 'PUT', body: { output_dir: p } });
    try { localStorage.setItem('klipku_output_dir', p); } catch { /* abaikan */ }
    const ob = $('outdir');
    if (ob) { ob.textContent = p; ob.title = p; }
    loadSettings(); toast('Folder hasil diganti.');
  } catch (e) { toast(e.message, true); }
};


$('selftest').onclick = async () => {
  const b = $('selftest');
  b.disabled = true; b.textContent = 'Menguji…';
  const t = $('selftest-out');
  t.innerHTML = '';
  try {
    const r = await api('/selftest', { method: 'POST' });
    for (const x of r.results) t.append(el('tr', {}, el('td', { class: x.ok ? 'ok' : 'bad' }, x.ok ? '✓' : '✗'), el('td', {}, x.test, el('div', { class: 'hint' }, x.detail))));
    t.append(el('tr', {}, el('td', { class: r.ok ? 'ok' : 'bad' }, r.ok ? '✓' : '✗'), el('td', {}, r.ok ? 'Semua lulus' : 'Ada yang gagal')));
  } catch (e) { toast(e.message, true); }
  b.disabled = false; b.textContent = 'Jalankan tes';
};

// ---------- preset caption & font ----------

let STYLES = [];
let FONTS = [];
const FONT_FILE = {
  'Poppins ExtraBold': 'Poppins-ExtraBold.ttf', 'Poppins SemiBold': 'Poppins-SemiBold.ttf',
  Anton: 'Anton-Regular.ttf', 'Bebas Neue': 'BebasNeue-Regular.ttf', 'Archivo Black': 'ArchivoBlack-Regular.ttf',
  Inter: 'Inter-ExtraBold.ttf', 'Montserrat ExtraBold': 'Montserrat-ExtraBold.ttf',
  Bangers: 'Bangers-Regular.ttf',
  'TikTok Sans': 'TikTokSans-Black.ttf', 'Montserrat Black': 'Montserrat-Black.ttf',
  'Poppins Black': 'Poppins-Black.ttf',
};
let FONT_URL = {}; // family -> '/fonts/...' atau '/fonts/custom/...' (dari backend)
const loadedFonts = new Set();
function ensureFont(family) {
  if (loadedFonts.has(family)) return;
  const builtin = FONT_FILE[family];
  const custom = FONT_URL[family];
  const url = builtin ? `/fonts/${builtin}` : custom;
  if (!url) return;
  loadedFonts.add(family);
  // nama file font bisa mengandung spasi/kurung — wajib quoted + encoded
  // agar FontFace benar-benar memuat (kalau gagal, canvas fallback = "font tidak berubah")
  const f = new FontFace(family, `url("${encodeURI(media(url)).replace(/#/g, '%23')}")`);
  f.load().then((ff) => { document.fonts.add(ff); drawOverlay(); thDraw(); try { edtSubPreview(); } catch { /* editor belum dibuka */ } }).catch(() => loadedFonts.delete(family));
}

async function loadStyles() {
  try {
    const r = await api('/caption-styles');
    STYLES = r.styles;
    FONTS = r.fonts;
    FONT_URL = r.font_files || {};
    STYLES.forEach((x) => ensureFont(x.font_family));
    ensureFont('Poppins ExtraBold');
    if ($('th-font')) thFillFonts();
    fillFontSelects();
    enhanceFontSelects();
    if (!createStyleId || !STYLES.some((x) => x.id === createStyleId)) createStyleId = r.default;
    renderCreatePresets();
  } catch { /* belum siap */ }
}

// ---------- font judul untuk Template Universal ----------

function fillFontSelects() {
  ['tpl-font', 'sub-font'].forEach((id) => {
    const sel = $(id);
    if (!sel) return;
    const cur = sel.value;
    sel.innerHTML = '';
    sel.append(el('option', { value: '' }, id === 'tpl-font' ? '— Default —' : '— Ikuti preset —'));
    FONTS.forEach((n) => sel.append(el('option', { value: n }, n)));
    sel.value = cur;
  });
}

// ---------- dropdown font kustom: tiap item dirender dengan font-nya ----------
// <select>/<option> native mengabaikan font-family per item, jadi font
// diganti div button + panel scrollable. <select> asli disembunyikan dan
// tetap jadi sumber kebenaran nilai — semua listener .value/'change' lama
// tetap berfungsi karena kita dispatch event yang sama.
const _fdd = new Map(); // select -> {sel,wrap,btn,btnT,panel,filter,list,last}

function _fddSync(dd) {
  const sel = dd.sel;
  const cur = sel.value;
  const opt = sel.options[sel.selectedIndex];
  dd.btnT.textContent = cur || (opt ? opt.text : '');
  dd.btnT.style.fontFamily = cur ? `"${cur}", sans-serif` : '';
  dd.last = cur;
}
function _fddClose(dd) { dd.panel.classList.add('hidden'); }
function _fddCloseAll() { _fdd.forEach(_fddClose); }
function _fddRebuild(dd, q) {
  const sel = dd.sel;
  dd.list.innerHTML = '';
  q = (q || '').toLowerCase();
  [...sel.options].forEach((opt) => {
    if (q && !(opt.text || '').toLowerCase().includes(q)) return;
    const on = opt.value === sel.value;
    const nm = el('span', { class: 'fdd-name' }, opt.text || '—');
    if (opt.value) { nm.style.fontFamily = `"${opt.value}", sans-serif`; ensureFont(opt.value); }
    const it = el('div', { class: 'fdd-item' + (on ? ' on' : ''), role: 'option' },
      el('span', { class: 'fdd-check' }, on ? '✓' : ''), nm);
    it.onclick = () => {
      if (sel.value !== opt.value) {
        sel.value = opt.value;
        sel.dispatchEvent(new Event('input', { bubbles: true }));
        sel.dispatchEvent(new Event('change', { bubbles: true }));
      }
      _fddSync(dd);
      _fddClose(dd);
      if (opt.value) ensureFont(opt.value);
    };
    dd.list.append(it);
  });
  if (!dd.list.children.length) dd.list.append(el('div', { class: 'fdd-empty' }, 'Tidak ada font'));
}
function _fddOpen(dd) {
  dd.filter.value = '';
  _fddRebuild(dd, '');
  const r = dd.btn.getBoundingClientRect();
  dd.panel.style.left = Math.max(8, Math.min(r.left, window.innerWidth - 250)) + 'px';
  dd.panel.style.top = (r.bottom + 4) + 'px';
  dd.panel.style.width = Math.max(r.width, 230) + 'px';
  dd.panel.classList.remove('hidden');
  setTimeout(() => dd.filter.focus(), 0);
}
function enhanceFontSelect(id) {
  const sel = $(id);
  if (!sel || _fdd.has(sel)) return;
  const wrap = el('div', { class: 'fdd ' + sel.className });
  const btnT = el('span', { class: 'fdd-btn-t' });
  const btn = el('button', { type: 'button', class: 'fdd-btn', 'aria-haspopup': 'listbox' },
    btnT, el('span', { class: 'fdd-chev' }, '▾'));
  const filter = el('input', { class: 'fdd-filter', type: 'text', placeholder: 'Cari font…' });
  const list = el('div', { class: 'fdd-list', role: 'listbox' });
  const panel = el('div', { class: 'fdd-panel hidden' }, filter, list);
  wrap.append(btn);
  document.body.append(panel); // fixed di body — tak terpotong overflow/transform parent
  sel.insertAdjacentElement('afterend', wrap);
  sel.classList.add('fdd-hide');
  const dd = { sel, wrap, btn, btnT, panel, filter, list, last: '' };
  _fdd.set(sel, dd);
  btn.onclick = (e) => { e.stopPropagation(); dd.panel.classList.contains('hidden') ? _fddOpen(dd) : _fddClose(dd); };
  filter.oninput = () => _fddRebuild(dd, filter.value);
  panel.onclick = (e) => e.stopPropagation();
  _fddSync(dd);
}
function enhanceFontSelects() {
  ['tpl-font', 'sub-font', 'edt-sub-font', 'ed-tpl-font', 'cs-font', 'th-font', 'edt-title-font']
    .forEach(enhanceFontSelect);
}
document.addEventListener('click', (e) => {
  // klik sintetis dari label activation pada <select> tersembunyi — abaikan
  if (e.target.classList && e.target.classList.contains('fdd-hide')) return;
  _fdd.forEach((dd) => { if (!dd.wrap.contains(e.target) && !dd.panel.contains(e.target)) _fddClose(dd); });
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') _fddCloseAll(); });
window.addEventListener('resize', _fddCloseAll);
window.addEventListener('scroll', _fddCloseAll, true);
// sinkron tombol bila .value diubah programmatic (preset, sinkron style, dll)
setInterval(() => _fdd.forEach((dd) => {
  if (dd.sel.value !== dd.last) { _fddSync(dd); if (dd.sel.value) ensureFont(dd.sel.value); }
}), 400);
enhanceFontSelects(); // script di akhir body — DOM sudah siap

// ---------- Live preview Template Judul ----------

['tpl-font'].forEach((id) => {
  const n = $(id);
  if (n) n.addEventListener('input', () => {
    drawUniPreview();
  });
});

// ---------- Template Universal: pratinjau 9:16 & pengaturan ----------

const UNI = { template: '', logoPath: '', fx: 'normal', templates: [],
  brandColor: '', brandSize: '' };
// 16 template bingkai tipografi judul (kunci = backend render.py _fx_title_items)
const UNI_FX = [
  ['normal', 'Normal', '<span class="tf tf-normal tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['box', 'Box Garis Tipis', '<span class="tf tf-box tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['lines_tb', 'Garis Atas-Bawah', '<span class="tf tf-lines_tb tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['hollow', 'Hollow + Solid', '<span class="tf tf-hollow tf-dark"><span class="tf-a"><span class="tf-l">AJE</span></span><span class="tf-b"><span class="tf-l">G</span></span></span>'],
  ['brackets', 'Kurung Siku Lebar', '<span class="tf tf-brackets tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['corner', 'Corner Frame', '<span class="tf tf-corner tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['dash', 'Garis Pendek Tengah', '<span class="tf tf-dash tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['yellow_box', 'Blok Kuning + Box', '<span class="tf tf-yellow_box tf-dark"><span class="tf-a"><span class="tf-l">AJE</span></span><span class="tf-b"><span class="tf-l">G</span></span></span>'],
  ['tiltbox', 'Kotak Miring', '<span class="tf tf-tiltbox tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['brackets_bold', 'Kurung Siku Tebal', '<span class="tf tf-brackets_bold tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['search', 'Search Bar Merah', '<span class="tf tf-search tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['left_bracket', 'Siku Kiri', '<span class="tf tf-left_bracket tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['subbar', 'Modern Sub-Bar', '<span class="tf tf-subbar tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['twotone', 'Miring Dua Nada', '<span class="tf tf-twotone tf-dark"><span class="tf-a"><span class="tf-l">AJE</span></span><span class="tf-b"><span class="tf-l">G</span></span></span>'],
  ['lowerthird', 'Lower Third Merah', '<span class="tf tf-lowerthird tf-dark"><span class="tf-a"><span class="tf-l">AJE</span></span><span class="tf-b"><span class="tf-l">G</span></span></span>'],
  ['corners', 'Frame Sudut Miring', '<span class="tf tf-corners tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['block_lines', 'Blok Warna + Garis', '<span class="tf tf-block_lines tf-dark"><span class="tf-l">AJE G</span></span>'],
  ['vblock', 'Viral Block Kuning', '<span class="tf tf-vblock"><span class="tf-l">AJE G</span></span>'],
  ['hotred', 'Hook Merah Panas', '<span class="tf tf-hotred"><span class="tf-a"><span class="tf-l">AJE</span></span><span class="tf-b"><span class="tf-l">G</span></span></span>'],
  ['komedi', 'Komedi Bold', '<span class="tf tf-komedi"><span class="tf-l">AJE G</span></span>'],
  ['cleanshadow', 'Clean Shadow', '<span class="tf tf-cleanshadow"><span class="tf-l">AJE G</span></span>'],
  ['splitaccent', 'Split Accent', '<span class="tf tf-splitaccent"><span class="tf-a"><span class="tf-l">AJE</span></span><span class="tf-b"><span class="tf-l">G</span></span></span>'],
  ['newsticker', 'News Ticker', '<span class="tf tf-newsticker"><span class="tf-l">AJE G</span></span>'],
  ['hormozi', 'Hormozi Hijau', '<span class="tf tf-hormozi"><span class="tf-a"><span class="tf-l">AJE</span></span><span class="tf-b"><span class="tf-l">G</span></span></span>'],
  ['tiktokpink', 'TikTok Pink', '<span class="tf tf-tiktokpink"><span class="tf-a"><span class="tf-l">AJE</span></span><span class="tf-b"><span class="tf-l">G</span></span></span>'],
  ['cyberneon', 'Cyber Neon', '<span class="tf tf-cyberneon"><span class="tf-l">AJE G</span></span>'],
  ['darkpill', 'Dark Pill', '<span class="tf tf-darkpill"><span class="tf-l">AJE G</span></span>'],
  ['goldpill', 'Gold Pill', '<span class="tf tf-goldpill"><span class="tf-l">AJE G</span></span>'],
  ['vkom1', 'Viral Komedi MPK', '<span class="tf tf-vkom1"><span class="tf-a"><span class="tf-l">KAYA</span></span><span class="tf-b"><span class="tf-l">VIA</span></span><span class="tf-c"><span class="tf-l">VIRAL</span></span></span>'],
  ['vkom2', 'Viral Komedi MKP', '<span class="tf tf-vkom2"><span class="tf-a"><span class="tf-l">KAYA</span></span><span class="tf-b"><span class="tf-l">VIA</span></span><span class="tf-c"><span class="tf-l">VIRAL</span></span></span>'],
  ['vpop', 'Viral Pop KPM', '<span class="tf tf-vpop"><span class="tf-a"><span class="tf-l">KAYA</span></span><span class="tf-b"><span class="tf-l">VIA</span></span><span class="tf-c"><span class="tf-l">VIRAL</span></span></span>'],
];
const UNI_CHAN_KEYS = ['youtube', 'facebook', 'instagram', 'tiktok'];
// posisi px kanvas 1080×1920: baris1 Y=1345, baris2 Y=1485
const UNI_SOC_POS = { youtube: [165, 1345], facebook: [630, 1345], instagram: [165, 1485], tiktok: [630, 1485] };
// overlay viral: grid 2 kolom × 2 baris di area aman bawah (Y 1660–1780)
const VF_SOC = [
  ['youtube', 'YT', '#FF0000', 85, 1610],
  ['facebook', 'f', '#1877F2', 590, 1610],
  ['instagram', 'Ig', '#C13584', 85, 1710],
  ['tiktok', 'Tt', '#010101', 590, 1710],
];
// mode Blur BG: channel kreator di area blur bawah (tepat di bawah video 16:9)
const VF_SOC_BLUR = [
  ['youtube', 'YT', '#FF0000', 85, 1300],
  ['facebook', 'f', '#1877F2', 590, 1300],
  ['instagram', 'Ig', '#C13584', 85, 1400],
  ['tiktok', 'Tt', '#010101', 590, 1400],
];

function uniChannelNames() {
  const o = {};
  UNI_CHAN_KEYS.forEach((k) => {
    const v = ($(`uni-ch-${k}`) && $(`uni-ch-${k}`).value || '').trim();
    if (v) o[k] = v;
  });
  return o;
}
function uniChanProfiles() {
  try { return JSON.parse(localStorage.getItem('cu_chan_profiles') || '[]'); } catch { return []; }
}
function uniFillChannels() {
  const profs = uniChanProfiles();
  const last = profs[profs.length - 1] || {};
  UNI_CHAN_KEYS.forEach((k) => {
    const inp = $(`uni-ch-${k}`);
    if (!inp) return;
    if (!inp.value) inp.value = last[k] || '';
    const dl = $(`uni-dl-${k}`);
    if (dl) {
      dl.innerHTML = '';
      [...new Set(profs.map((p) => p[k]).filter(Boolean))].forEach((v) => dl.append(el('option', { value: v })));
    }
    inp.oninput = drawUniPreview;
  });
}

async function loadUniversal() {
  const grid = $('uni-template-grid');
  UNI.templates = [];
  try {
    const r = await api('/templates/universal');
    UNI.templates = r.templates || [];
  } catch { /* endpoint belum siap */ }
  if (grid) {
    grid.innerHTML = '';
    const mk = (id, name, img) => {
      const b = el('button', { class: 'uni-tpl', type: 'button', title: name || id,
        role: 'radio', 'aria-checked': 'false' });
      b.dataset.tpl = id || '';
      if (img) b.append(el('img', { src: img, alt: name || id, loading: 'lazy' }));
      b.append(el('span', {}, (name || id || '').slice(0, 18)));
      b.onclick = () => {
        UNI.template = id || '';
        localStorage.setItem('cu_uni_template', UNI.template);
        [...grid.children].forEach((c) => c.setAttribute('aria-checked', String(c === b)));
        grid.querySelectorAll('.uni-tpl').forEach((c) => c.classList.toggle('on', c === b));
        drawUniPreview();
      };
      return b;
    };
    grid.append(mk('', 'Tanpa template', null));
    UNI.templates.forEach((t) =>
      grid.append(mk(t.id, t.name, media(`/templates/universal/${encodeURIComponent(t.id)}/file`))));
  }
  UNI.template = localStorage.getItem('cu_uni_template') || '';
  if (!UNI.template || !UNI.templates.some((t) => t.id === UNI.template)) UNI.template = '';
  if (grid) {
    [...grid.children].forEach((c) => {
      const on = (c.dataset.tpl || '') === UNI.template;
      c.classList.toggle('on', on);
      c.setAttribute('aria-checked', String(on));
    });
  }
  UNI.logoPath = localStorage.getItem('cu_creator_logo') || '';
  const ln = $('uni-logo-name');
  if (ln) ln.textContent = UNI.logoPath ? UNI.logoPath.split(/[\\/]/).pop() : 'belum ada';
  const _lsz = $('uni-logo-size');
  if (_lsz) {
    const sv = parseInt(localStorage.getItem('cu_logo_size') || '60', 10);
    _lsz.value = String(Math.max(5, Math.min(100, Number.isFinite(sv) ? sv : 60)));
    const lv = $('uni-logo-size-val');
    if (lv) lv.textContent = `${_lsz.value}%`;
    const dy = $('uni-logo-dirty');
    if (dy) dy.classList.add('hidden');
  }
  UNI.fx = localStorage.getItem('cu_title_fx') || 'normal';
  if (!UNI_FX.some(([id]) => id === UNI.fx)) UNI.fx = 'normal';
  const fxGrid = $('uni-fx');
  if (fxGrid && !fxGrid.children.length) {
    UNI_FX.forEach(([id, name, sample]) => {
      const b = el('button', { class: `fx-card fx-${id}`, type: 'button', role: 'radio',
        'aria-checked': 'false', title: name },
        el('span', { class: 'fx-thumb' }),
        el('span', {}, name));
      b.querySelector('.fx-thumb').innerHTML = sample;
      b.onclick = () => {
        UNI.fx = id;
        localStorage.setItem('cu_title_fx', id);
        [...fxGrid.children].forEach((c) => {
          c.classList.toggle('on', c === b);
          c.setAttribute('aria-checked', String(c === b));
        });
        drawUniPreview();
      };
      fxGrid.append(b);
    });
  }
  if (fxGrid) {
    [...fxGrid.children].forEach((c, i) => {
      const on = UNI_FX[i] && UNI_FX[i][0] === UNI.fx;
      c.classList.toggle('on', on);
      c.setAttribute('aria-checked', String(on));
    });
  }
  uniFillChannels();
  const bc = $('uni-brand-color'), bs = $('uni-brand-size');
  if (bc) {
    UNI.brandColor = localStorage.getItem('cu_brand_color') || '';
    bc.value = UNI.brandColor;
    bc.onchange = () => {
      UNI.brandColor = bc.value;
      localStorage.setItem('cu_brand_color', UNI.brandColor);
      drawUniPreview();
    };
  }
  if (bs) {
    UNI.brandSize = localStorage.getItem('cu_brand_size') || '';
    bs.value = UNI.brandSize;
    bs.onchange = () => {
      UNI.brandSize = bs.value;
      localStorage.setItem('cu_brand_size', UNI.brandSize);
      drawUniPreview();
    };
  }
  drawUniPreview();
}

// ---------- Variasi Bentuk Font Judul (preview) ----------

const _escHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// wrap teks ke baris — estimasi sama dengan _wrap_text di backend/render.py (0.52em/karakter)
function _tfWrap(text, fsPx, maxWPx) {
  const cpl = Math.max(4, Math.floor(maxWPx / (fsPx * 0.52)));
  const words = String(text || '').split(/\s+/).filter(Boolean);
  const lines = [];
  let cur = '';
  for (const w of words) {
    const t = `${cur} ${w}`.trim();
    if (cur && t.length > cpl) { lines.push(cur); cur = w; } else { cur = t; }
  }
  if (cur) lines.push(cur);
  return lines.length ? lines : [''];
}
// bagi kata jadi dua grup seimbang — sama dengan _split_two di backend
function _tfSplit2(text) {
  const words = String(text || '').split(/\s+/).filter(Boolean);
  if (words.length <= 1) return [text || '', ''];
  const h = Math.ceil(words.length / 2);
  return [words.slice(0, h).join(' '), words.slice(h).join(' ')];
}

// Gaya 2-baris: hollow, yellow_box, twotone, lowerthird (sama dengan backend)
const TF_TWO = new Set(['hollow', 'yellow_box', 'twotone', 'lowerthird', 'splitaccent', 'hormozi', 'tiktokpink']);
// Gaya 3-baris viral: baris1 = 1-2 kata hook, sisa seimbang ke baris 2-3
const TF_THREE = new Set(['vkom1', 'vkom2', 'vpop']);
function _tfSplit3(text) {
  const words = String(text || '').split(/\s+/).filter(Boolean);
  if (words.length < 3) return [text || '', '', ''];
  const n1 = words.length >= 6 ? 2 : 1;
  const rest = words.slice(n1);
  const n2 = Math.ceil(rest.length / 2);
  return [words.slice(0, n1).join(' '), rest.slice(0, n2).join(' '), rest.slice(n2).join(' ')];
}

function setFrameTitle(elm, text, frame, fsPx, maxWPx, light) {
  frame = frame || 'normal';
  const L = (t) => `<span class="tf-l">${_escHtml(t)}</span>`;
  let inner;
  if (TF_THREE.has(frame)) {
    const [a, b, c] = _tfSplit3(text);
    inner = `<span class="tf-a">${_tfWrap(a, fsPx, maxWPx).map(L).join('')}</span>`
      + `<span class="tf-b">${_tfWrap(b, fsPx, maxWPx).map(L).join('')}</span>`
      + (c ? `<span class="tf-c">${_tfWrap(c, fsPx, maxWPx).map(L).join('')}</span>` : '');
  } else if (TF_TWO.has(frame)) {
    const [a, b] = _tfSplit2(text);
    inner = `<span class="tf-a">${_tfWrap(a, fsPx, maxWPx).map(L).join('')}</span>`;
    if (b) inner += `<span class="tf-b">${_tfWrap(b, fsPx, maxWPx).map(L).join('')}</span>`;
  } else {
    inner = _tfWrap(text, fsPx, maxWPx).map(L).join('');
  }
  elm.innerHTML = `<span class="tf tf-${frame} ${light ? 'tf-light' : 'tf-dark'}">${inner}</span>`;
}

// ---------- Kontras otomatis teks channel thd latar (sampling canvas) ----------
const _lumaCv = document.createElement('canvas');
_lumaCv.width = _lumaCv.height = 48;
let _lumaCtx = null;

// Rata-rata luminance (0..255) area `er` (screen px) pada `img` (object-fit: cover
// di dalam box `ir`). Mengembalikan null bila gambar belum siap / CORS.
function imgLuma(img, er, ir) {
  try {
    if (!img || !img.complete || !img.naturalWidth || !img.naturalHeight || !ir.width) return null;
    const ctx = _lumaCtx || (_lumaCtx = _lumaCv.getContext('2d', { willReadFrequently: true }));
    const iw = img.naturalWidth, ih = img.naturalHeight;
    const s = Math.max(ir.width / iw, ir.height / ih);           // object-fit: cover
    const dw = iw * s, dh = ih * s;
    const ox = ir.left + (ir.width - dw) / 2, oy = ir.top + (ir.height - dh) / 2;
    let sx = (er.left - ox) / s, sy = (er.top - oy) / s;
    let sw = er.width / s, sh = er.height / s;
    sx = Math.max(0, Math.min(iw - 1, sx)); sy = Math.max(0, Math.min(ih - 1, sy));
    sw = Math.min(sw, iw - sx); sh = Math.min(sh, ih - sy);
    if (sw < 2 || sh < 2) return null;
    ctx.clearRect(0, 0, 48, 48);
    ctx.drawImage(img, sx, sy, sw, sh, 0, 0, 48, 48);
    const d = ctx.getImageData(0, 0, 48, 48).data;
    let t = 0, n = 0;
    for (let i = 0; i < d.length; i += 16) {
      t += 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2]; n++;
    }
    return n ? t / n : null;
  } catch { return null; }
}

// Terapkan kelas kontras ke elemen teks: gelap → putih+outline hitam,
// terang → hitam #111 + outline putih. null (tak terbaca) → putih aman.
// ukuran font nama channel — mirror _brand_fs di backend/render.py
function brandFs(text, availW, dh, fy, baseFs) {
  const m = Number(UNI.brandSize) || 0;
  if (m > 0) return Math.max(10, Math.round(m * fy));
  const norm = 1920 / Math.max(1, dh);
  const fit = (availW * norm) / Math.max(1, (text || 'x').length) / 0.55;
  const hi = Math.max(baseFs * 1.8, 57.6);
  return Math.max(10, Math.round(Math.min(hi, fit) * fy));
}

// badge ikon platform: warna kontras latar (atau warna manual), huruf lawannya
function applyBadgeContrast(badgeEl, imgEl) {
  if (!badgeEl || !imgEl) return;
  const mc = (UNI.brandColor || '').trim();
  let bg, fg;
  if (mc) {
    bg = mc;
    const r = parseInt(mc.slice(1, 3), 16), g = parseInt(mc.slice(3, 5), 16), b = parseInt(mc.slice(5, 7), 16);
    fg = (0.299 * r + 0.587 * g + 0.114 * b) / 255 < 0.5 ? '#111' : '#fff';
  } else {
    const l = imgLuma(imgEl, badgeEl.getBoundingClientRect(), imgEl.getBoundingClientRect());
    const light = l !== null && l >= 140;
    bg = light ? '#111111' : '#FFFFFF';
    fg = light ? '#FFFFFF' : '#111111';
  }
  badgeEl.style.background = bg;
  badgeEl.style.color = fg;
}

function applyChanContrast(textEl, imgEl) {
  if (!textEl || !imgEl) return;
  const mc = (UNI.brandColor || '').trim();
  textEl.classList.remove('ct-light', 'ct-dark', 'ct-manual');
  textEl.style.color = '';
  if (mc) {
    // override manual: stroke dipilih dari luminance warna itu
    const r = parseInt(mc.slice(1, 3), 16), g = parseInt(mc.slice(3, 5), 16), b = parseInt(mc.slice(5, 7), 16);
    const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
    textEl.classList.add('ct-manual', lum < 0.5 ? 'cm-d' : 'cm-l');
    textEl.style.color = mc;
    return;
  }
  const l = imgLuma(imgEl, textEl.getBoundingClientRect(), imgEl.getBoundingClientRect());
  const light = l !== null && l >= 140;
  textEl.classList.toggle('ct-light', light);
  textEl.classList.toggle('ct-dark', !light);
}

function drawUniPreview() {
  const stage = $('uni-stage');
  if (!stage) return;
  // kanvas virtual per format: Landscape 1920×1080 (16:9), lainnya 1080×1920 (9:16)
  const isLand = fmtChoice.get() === 'landscape';
  const DW = isLand ? 1920 : 1080;
  const DH = isLand ? 1080 : 1920;
  stage.style.width = isLand ? '320px' : '240px';
  stage.style.aspectRatio = isLand ? '16 / 9' : '9 / 16';
  const cv = $('uni-canvas');
  if (cv) {
    cv.style.width = `${DW}px`;
    cv.style.height = `${DH}px`;
    cv.style.transform = `scale(${(stage.clientWidth / DW).toFixed(4)})`;
  }
  // mode viral (Face 9:16 / Blur BG / Landscape): video full + overlay, tanpa template
  const isTpl = ['template916', 'square'].includes(fmtChoice.get());
  if (cv) cv.classList.toggle('viral', !isTpl);
  const vl = $('vf-layer');
  if (vl) vl.hidden = isTpl;
  // mode viral: grid template disembunyikan, grid Variasi Bentuk Font naik ke atas
  const tw = $('uni-tpl-wrap');
  if (tw) tw.classList.toggle('hidden', !isTpl);
  const uc = document.querySelector('.uni-controls');
  if (uc) uc.classList.toggle('viral-mode', !isTpl);
  if (!isTpl) { drawViralPreview(); return; }
  const bg = $('uni-bg');
  if (UNI.template) {
    const src = media(`/templates/universal/${encodeURIComponent(UNI.template)}/file`);
    if (bg.getAttribute('src') !== src) bg.src = src;
    bg.onload = () => drawUniPreview(); // sampling kecerahan butuh gambar termuat
    bg.hidden = false;
  } else {
    bg.hidden = true;
    bg.removeAttribute('src');
  }
  const isSq = fmtChoice.get() === 'square';
  $('uni-video').classList.toggle('square', isSq);
  const chan = (($('pv-channel') && $('pv-channel').textContent) || '').trim();
  $('uni-chan').textContent = chan || '';
  const pvTitle = (($('pv-title') && $('pv-title').textContent) || '').trim();
  const tt = $('uni-titletext');
  const ttText = (pvTitle && !/^\(tanpa judul\)$/i.test(pvTitle)) ? pvTitle : 'Judul video sumber';
  const font = ($('tpl-font') && $('tpl-font').value) || '';
  const size = parseInt($('tpl-size') && $('tpl-size').value, 10) || 162;
  const color = ($('tpl-color') && $('tpl-color').value) || '#111111';
  if (font) { ensureFont(font); tt.style.fontFamily = `"${font}", sans-serif`; }
  else tt.style.fontFamily = '';
  tt.style.color = color || '#111111';
  // ukuran font = px pada kanvas 1920px tinggi; auto-fit agar muat di kotak 890×230
  const box = $('uni-titlebox');
  tt.textContent = ttText;
  let px = size;
  tt.style.fontSize = `${px}px`;
  for (let i = 0; i < 30 && box && tt.scrollHeight > box.clientHeight - 8 && px > 18; i++) {
    px = Math.max(18, px - 3);
    tt.style.fontSize = `${px}px`;
  }
  // template bingkai tipografi: kotak putih → dekorasi gelap (tf-light)
  setFrameTitle(tt, ttText, UNI.fx, px, 810, true);
  const pvImg = $('pv-img'), vi = $('uni-video-img');
  if (pvImg && !pvImg.classList.contains('hidden') && pvImg.src) {
    if (vi.getAttribute('src') !== pvImg.src) vi.src = pvImg.src;
    vi.hidden = false;
    vi.onerror = () => { vi.hidden = true; };
  } else {
    vi.hidden = true;
    vi.removeAttribute('src');
  }
  const lg = $('uni-logo');
  if (UNI.logoPath) {
    const src = media(`/img-file?path=${encodeURIComponent(UNI.logoPath)}`);
    if (lg.getAttribute('src') !== src) lg.src = src;
    lg.hidden = false;
    // slider % → px kanvas 1080 (100% = 480px → 1% = 4.8px)
    lg.style.width = `${((Number($('uni-logo-size').value || 60)) * 4.8).toFixed(1)}px`;
    lg.onerror = () => { lg.hidden = true; };
  } else {
    lg.hidden = true;
    lg.removeAttribute('src');
  }
  const soc = $('uni-soc');
  soc.innerHTML = '';
  const bgImg = $('uni-bg');
  UNI_CHAN_KEYS.forEach((k) => {
    const v = ($(`uni-ch-${k}`) && $(`uni-ch-${k}`).value || '').trim();
    if (!v) return;
    const [dx, dy] = UNI_SOC_POS[k];
    const sp = el('span', { style: `left:${dx}px;top:${dy}px;` }, v);
    soc.append(sp);
    applyChanContrast(sp, bgImg);
    sp.style.fontSize = `${brandFs(v, 390, DH, DH / 1920, 28)}px`;
  });
  const chEl = $('uni-chan');
  if (chEl) chEl.style.fontSize = `${brandFs(chan, 620, DH, DH / 1920, 32)}px`;
  applyChanContrast(chEl, bgImg);
}

// ---------- Overlay viral (Face 9:16 / Blur BG / Landscape) ----------

function drawViralPreview() {
  const vl = $('vf-layer');
  if (!vl) return;
  const fmt = fmtChoice.get();
  const isBlur = fmt === 'blurbg916';
  const isLand = fmt === 'landscape';
  const isGaming = fmt === 'gaming916';
  vl.classList.toggle('vf-blur', isBlur);
  vl.classList.toggle('vf-land', isLand);
  vl.classList.toggle('vf-gaming', isGaming);
  const pvImg = $('pv-img'), vi = $('vf-img');
  const pvSrc = (pvImg && !pvImg.classList.contains('hidden') && pvImg.src) ? pvImg.src : '';
  if (pvSrc) {
    if (vi.getAttribute('src') !== pvSrc) vi.src = pvSrc;
    vi.onload = () => drawViralPreview(); // sampling kecerahan butuh gambar termuat
    vi.hidden = false;
    vi.onerror = () => { vi.hidden = true; };
    // latar blur = sumber gambar yang sama, hanya tampil di mode Blur BG
    const vb = $('vf-bgblur');
    if (vb) {
      if (vb.getAttribute('src') !== pvSrc) vb.src = pvSrc;
      vb.onload = () => drawViralPreview();
      vb.hidden = !isBlur;
      vb.onerror = () => { vb.hidden = true; };
    }
    // mode Gaming: panel gameplay = sumber yang sama di paruh bawah
    const vg = $('vf-game');
    if (vg) {
      if (vg.getAttribute('src') !== pvSrc) vg.src = pvSrc;
      vg.onload = () => drawViralPreview();
      vg.hidden = false;
      vg.onerror = () => { vg.hidden = true; };
    }
  } else {
    vi.hidden = true;
    const vb = $('vf-bgblur');
    if (vb) { vb.hidden = true; vb.removeAttribute('src'); }
    const vg = $('vf-game');
    if (vg) { vg.hidden = true; vg.removeAttribute('src'); }
  }
  // tinggi panel facecam mengikuti slider "Tinggi bagian facecam"
  if (isGaming) {
    const sp = Number(($('split') && $('split').value) || 50);
    vl.style.setProperty('--fc', `${Math.max(25, Math.min(60, sp))}%`);
  } else {
    vl.style.removeProperty('--fc');
  }
  const chan = (($('pv-channel') && $('pv-channel').textContent) || '').trim();
  $('vf-chan').textContent = chan.toUpperCase();
  const pvTitle = (($('pv-title') && $('pv-title').textContent) || '').trim();
  const tt = $('vf-title');
  const ttText = (pvTitle && !/^\(tanpa judul\)$/i.test(pvTitle)) ? pvTitle.toUpperCase() : 'JUDUL HOOK VIRAL';
  tt.textContent = ttText;
  tt.style.fontFamily = isBlur ? '"Montserrat ExtraBold", sans-serif' : '"Anton", sans-serif'; // judul viral: Google Font (Blur BG = Montserrat ExtraBold)
  tt.style.color = '#FFFFFF';
  const size = parseInt($('tpl-size') && $('tpl-size').value, 10) || 162;
  // Landscape: kanvas 1920×1080 → skala font mengikuti tinggi desain (×0.5625)
  const fsScale = isLand ? 0.5625 : 1;
  let px = Math.min(260, size) * fsScale;
  tt.style.fontSize = `${px}px`;
  for (let i = 0; i < 30 && tt.scrollHeight > tt.clientHeight - 12 && px > 40; i++) {
    px -= 3;
    tt.style.fontSize = `${px}px`;
  }
  setFrameTitle(tt, ttText, UNI.fx, px, isLand ? 1450 : 960, false);
  const lg = $('vf-logo');
  if (UNI.logoPath) {
    const src = media(`/img-file?path=${encodeURIComponent(UNI.logoPath)}`);
    if (lg.getAttribute('src') !== src) lg.src = src;
    lg.hidden = false;
    lg.style.width = `${Math.round((isLand ? 1920 : 1080) * 0.2 * (720 / 1080))}px`; // logo permanen 20%
    lg.onerror = () => { lg.hidden = true; };
  } else {
    lg.hidden = true;
    lg.removeAttribute('src');
  }
  const soc = $('vf-soc');
  soc.innerHTML = '';
  const creditBg = isBlur ? $('vf-bgblur') : $('vf-img');
  const socBg = isBlur ? $('vf-bgblur') : (isGaming ? $('vf-game') : $('vf-img'));
  const chanUp = ($('vf-chan').textContent || '').trim();
  const cvH = isLand ? 1080 : 1920;
  const fyV = cvH / 1920;
  $('vf-chan').style.fontSize = `${brandFs(chanUp, isLand ? 1100 : 560, cvH, fyV, 30)}px`;
  applyChanContrast(document.querySelector('.vf-credit-t i'), creditBg);
  applyChanContrast($('vf-chan'), creditBg);
  (isBlur ? VF_SOC_BLUR : VF_SOC).forEach(([k, badge, bcol, x, y]) => {
    void x; void y; // Landscape: posisi diatur CSS flex (static), lainnya inline
    const v = ($(`uni-ch-${k}`) && $(`uni-ch-${k}`).value || '').trim();
    const item = el('div', { class: 'vs-item', style: `left:${x}px;top:${y}px;` },
      el('span', { class: 'vs-badge' }, badge));
    if (v) {
      const nm = el('span', { class: 'vs-name' }, v);
      nm.style.fontSize = `${brandFs(v, 320, cvH, fyV, 26)}px`;
      item.append(nm);
      soc.append(item);
      applyChanContrast(nm, socBg);
      applyBadgeContrast(item.querySelector('.vs-badge'), socBg);
      return;
    }
    soc.append(item);
    applyBadgeContrast(item.querySelector('.vs-badge'), socBg);
  });
}

if ($('uni-logo-pick')) {
  $('uni-logo-pick').onclick = async () => {
    try {
      let p = null;
      if (isWeb) {
        const f = await pickBrowserFile('.png,.jpg,.jpeg,.webp');
        if (f) p = (await uploadFile('asset', f)).path;
      } else {
        p = await K.pickImage();
      }
      if (!p) return;
      UNI.logoPath = p;
      localStorage.setItem('cu_creator_logo', p);
      $('uni-logo-name').textContent = p.split(/[\\/]/).pop();
      drawUniPreview();
    } catch (e) { toast(e.message, true); }
  };
  $('uni-logo-size').addEventListener('input', () => {
    $('uni-logo-size-val').textContent = `${$('uni-logo-size').value}%`;
    const dy = $('uni-logo-dirty');
    if (dy) dy.classList.remove('hidden');
    drawUniPreview();
  });
  $('uni-logo-save').onclick = () => {
    const v = Math.max(5, Math.min(100, parseInt($('uni-logo-size').value, 10) || 60));
    localStorage.setItem('cu_logo_size', String(v));
    const dy = $('uni-logo-dirty');
    if (dy) dy.classList.add('hidden');
    toast(`Ukuran logo ${v}% tersimpan.`);
  };
  $('uni-chan-save').onclick = () => {
    const p = uniChannelNames();
    if (!Object.keys(p).length) return toast('Isi minimal satu nama channel dulu.', true);
    const profs = uniChanProfiles().filter((x) => JSON.stringify(x) !== JSON.stringify(p));
    profs.push(p);
    localStorage.setItem('cu_chan_profiles', JSON.stringify(profs.slice(-10)));
    uniFillChannels();
    toast('Profil channel tersimpan.');
  };
}

// ---------- Caption Editor ----------

const ED = {
  clip: null, words: [], overrides: {}, styleId: null, session: null, raf: 0, trLang: null,
  source: { width: 1920, height: 1080, duration_s: 0 }, facecam: null, heatmap: [],
  gamingCrop: { mode: 'auto', facecam: null, gameplay: null },
  start_s: 0, end_s: 30, segments: [], curSeg: 0, timeline: [], peak: null, wordsVersion: 0, wordsTimer: null,
};

function groupWords(ws, maxWords, maxChars = 64) {
  const groups = [];
  let cur = [];
  let curLen = 0;
  ws.forEach((w, i) => {
    curLen += w.t.length + (cur.length ? 1 : 0);
    cur.push(w);
    const nxt = ws[i + 1];
    if (cur.length >= maxWords || curLen > maxChars || /[.,?!…;:]$/.test(w.t) || (nxt && nxt.s - w.e > 0.5) || !nxt) {
      groups.push(cur);
      cur = [];
      curLen = 0;
    }
  });
  return groups;
}

// Samakan backend/captions.py::_caption_breaks — maks 2 baris ±32 huruf.
function capBreaks(texts) {
  const total = texts.reduce((a, t) => a + t.length, 0) + Math.max(0, texts.length - 1);
  const cpl = total <= 64 ? 32 : Math.max(32, Math.ceil(total / 2));
  const breaks = new Set();
  let lineLen = 0, lines = 1;
  texts.forEach((t, i) => {
    const need = t.length + (lineLen ? 1 : 0);
    if (lineLen && lineLen + need > cpl && lines < 2) { breaks.add(i); lines++; lineLen = t.length; }
    else lineLen += need;
  });
  return breaks;
}

function edStyle() { return STYLES.find((x) => x.id === ED.styleId) || STYLES[0]; }
function edActiveWords() {
  return ED.words
    .map((w) => ({ ...w, t: (ED.overrides[w.i] ?? w.orig).trim() }))
    .filter((w) => w.t);
}

// ---------- Gaming Manual Crop ----------

function gcSourceAR() {
  const v = $('ed-video');
  const w = (v && v.videoWidth) || ED.source.width || 1920;
  const h = (v && v.videoHeight) || ED.source.height || 1080;
  return w / Math.max(1, h);
}
function gcSplit() { return Math.max(0.25, Math.min(0.60, Number($('ed-split').value || 40) / 100)); }
function gcNormRatio(which) {
  const split = gcSplit();
  const outAR = 9 / 16;
  const targetPixelRatio = which === 'facecam' ? (outAR / split) : (outAR / (1 - split));
  return targetPixelRatio / gcSourceAR();
}
function gcFitBox(box, which) {
  const nr = gcNormRatio(which);
  let [x, y, w, h] = box;
  const cx = x + w / 2;
  const cy = y + h / 2;
  h = Math.max(0.08, Math.min(1, h));
  w = h * nr;
  if (w > 1) { w = 1; h = w / nr; }
  if (w < 0.08) { w = 0.08; h = Math.min(1, w / nr); w = h * nr; }
  x = Math.max(0, Math.min(1 - w, cx - w / 2));
  y = Math.max(0, Math.min(1 - h, cy - h / 2));
  return [x, y, w, h];
}
function gcDefaultBoxes() {
  const nrFc = gcNormRatio('facecam');
  const nrGp = gcNormRatio('gameplay');
  let fc;
  if (ED.facecam && ED.facecam.rect && ED.facecam.rect.length === 4) {
    const [x0, y0, x1, y1] = ED.facecam.rect;
    fc = gcFitBox([x0, y0, Math.max(0.12, x1 - x0), Math.max(0.12, y1 - y0)], 'facecam');
  } else if (ED.facecam && typeof ED.facecam.cx === 'number') {
    const h = Math.max(0.22, Math.min(0.45, (ED.facecam.h || 0.12) * 2.5));
    const w = Math.min(0.9, h * nrFc);
    fc = gcFitBox([ED.facecam.cx - w / 2, ED.facecam.cy - h * 0.45, w, h], 'facecam');
  } else {
    const h = 0.30;
    const w = Math.min(0.5, h * nrFc);
    fc = gcFitBox([0.03, 0.04, w, h], 'facecam');
  }
  const gpH = Math.min(1, 1 / Math.max(nrGp, 1));
  const gpW = gpH * nrGp;
  const gp = gcFitBox([(1 - gpW) / 2, (1 - gpH) / 2, gpW, gpH], 'gameplay');
  return { facecam: fc, gameplay: gp };
}
function gcEnsureBoxes() {
  const defs = gcDefaultBoxes();
  if (!Array.isArray(ED.gamingCrop.facecam) || ED.gamingCrop.facecam.length !== 4) ED.gamingCrop.facecam = defs.facecam;
  else ED.gamingCrop.facecam = gcFitBox(ED.gamingCrop.facecam, 'facecam');
  if (!Array.isArray(ED.gamingCrop.gameplay) || ED.gamingCrop.gameplay.length !== 4) ED.gamingCrop.gameplay = defs.gameplay;
  else ED.gamingCrop.gameplay = gcFitBox(ED.gamingCrop.gameplay, 'gameplay');
}
function gcIsManual() { return ED.format === 'gaming916' && ED.gamingCrop.mode === 'manual'; }

function gcRenderBoxes() {
  if (!gcIsManual()) return;
  gcEnsureBoxes();
  $('gc-board').style.aspectRatio = String(gcSourceAR());
  for (const [key, id] of [['facecam', 'gc-box-fc'], ['gameplay', 'gc-box-gp']]) {
    const [x, y, w, h] = ED.gamingCrop[key];
    const b = $(id);
    b.style.left = `${x * 100}%`;
    b.style.top = `${y * 100}%`;
    b.style.width = `${w * 100}%`;
    b.style.height = `${h * 100}%`;
  }
}

let layoutRequest = 0;
let layoutTimer;
let currentLayout;

function refreshLayout() {
  closeRenderedFrame();
  const revision = ++layoutRequest;
  clearTimeout(layoutTimer);
  currentLayout = null;
  if (!ED.clip || gcIsManual()) return;
  const cid = ED.clip.id;
  const body = {
    format: ED.format, face_tracking: $('ed-face').checked, gaming_split: gcSplit(), gaming_crop: ED.gamingCrop,
    start_s: ED.start_s, end_s: ED.end_s, segments: ED.segments,
    hook_clip_on: $('ed-hook-clip').checked, peak_s: ED.peak, format_options: ED.formatOptions,
  };
  $('ed-stage-hint').textContent = 'Memuat framing…';
  layoutTimer = setTimeout(async () => {
    try {
      const layout = await api(`/clips/${cid}/layout`, { method: 'POST', body });
      if (revision !== layoutRequest) return;
      currentLayout = layout;
      $('ed-stage-hint').textContent = layout.provisional
        ? 'Framing sementara. Render akan menganalisis wajah untuk potongan ini.'
        : 'Preview mengikuti susunan panel dan area crop ekspor.';
      drawOverlay();
    } catch (err) {
      if (revision === layoutRequest) $('ed-stage-hint').textContent = `Framing belum tersedia. ${err.message}`;
    }
  }, 80);
}

function currentShot() {
  if (!currentLayout) return null;
  const t = edRel();
  return currentLayout.shots.find((s) => s.e > t) || currentLayout.shots.at(-1);
}

function drawLayoutFrame(canvas, video) {
  const layout = currentLayout;
  const shot = currentShot();
  if (!shot || video.readyState < 2) return;
  const stage = $('ed-stage');
  const w = Math.max(2, Math.round(stage.clientWidth * devicePixelRatio));
  const h = Math.max(2, Math.round(stage.clientHeight * devicePixelRatio));
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const ctx = canvas.getContext('2d');
  const vw = video.videoWidth, vh = video.videoHeight;
  ctx.fillStyle = shot.color || 'black';
  ctx.fillRect(0, 0, w, h);
  if (shot.kind === 'template') {
    drawTemplateFrame(ctx, video, shot, w, h);
    return;
  }
  if (shot.boxes) {
    const sx = vw / layout.source_width, sy = vh / layout.source_height;
    const top = shot.boxes.length === 1 ? h : Math.round(h * (shot.top || layout.height / 2) / layout.height);
    shot.boxes.forEach((box, i) => {
      if (!box) {
        drawVideoFit(ctx, video, w, i ? h - top : top, i ? top : 0);
        return;
      }
      const [bw, bh, x, y] = box;
      ctx.drawImage(video, x * sx, y * sy, bw * sx, bh * sy, 0, i ? top : 0, w, i ? h - top : top);
    });
    return;
  }
  if (shot.kind === 'blur') {
    const fill = Math.max(w / vw, h / vh);
    ctx.save();
    ctx.filter = `blur(${Math.max(1, shot.blur * w / layout.width)}px) brightness(${1 - shot.dim})`;
    ctx.drawImage(video, (w - vw * fill) / 2, (h - vh * fill) / 2, vw * fill, vh * fill);
    ctx.restore();
  }
  const fit = Math.min(w / vw, h / vh);
  ctx.drawImage(video, (w - vw * fit) / 2, (h - vh * fit) * (shot.y ?? 0.5), vw * fit, vh * fit);
}

// ---------- Template Frame 9:16: template background & preset branding ----------

ED.brand = { templates: [], presets: [], loaded: false };
const brandImgs = {};

function brandImg(url) {
  if (!url) return null;
  if (!brandImgs[url]) {
    const img = new Image();
    img.src = url;
    img.onload = () => { if ($('view-editor')?.classList.contains('on')) drawOverlay(); };
    brandImgs[url] = img;
  }
  const im = brandImgs[url];
  return im.complete && im.naturalWidth ? im : null;
}

async function pickAssetPath() {
  const p = await K.pickImage();
  if (!p) return null;
  if (isWeb) return { path: (await uploadFile('asset', p)).path, name: p.name };
  return { path: p, name: String(p).split(/[\\/]/).pop() };
}

async function pickAssetPaths() {
  const picked = isWeb ? await K.pickImages() : (await K.pickImages() || []);
  const out = [];
  for (const p of picked || []) {
    if (isWeb) out.push({ path: (await uploadFile('asset', p)).path, name: p.name || 'template' });
    else out.push({ path: p, name: String(p).split(/[\\/]/).pop() });
  }
  return out;
}

function tplOpts() {
  return ED.formatOptions?.template916 || {};
}

function saveTplOpts(patch) {
  ED.formatOptions.template916 = { ...tplOpts(), ...patch };
}

// Samakan backend render.py::_src_text — selalu 'Source : X', anti dobel prefix.
function srcText(raw) {
  const t = (raw || '').replace(/^\s*(source|sumber)\s*:\s*/i, '').trim();
  return t ? `Source : ${t}` : '';
}

// Samakan backend render.py::_contrast_color — luminance kotak → warna font.
function contrastColor(hex) {
  const h = (hex || '#ffffff').replace('#', '');
  const r = parseInt(h.slice(0, 2), 16), g = parseInt(h.slice(2, 4), 16), b = parseInt(h.slice(4, 6), 16);
  if ([r, g, b].some(Number.isNaN)) return '#111111';
  return (0.299 * r + 0.587 * g + 0.114 * b) / 255 > 0.6 ? '#111111' : '#ffffff';
}

async function loadBrand() {
  fillBrandUi();
  if (ED.brand.loaded) return;
  try {
    const [t, p] = await Promise.all([api('/brand/templates'), api('/brand/presets')]);
    ED.brand.templates = t.templates || [];
    ED.brand.presets = p.presets || [];
    ED.brand.loaded = true;
  } catch (e) { toast(e.message, true); }
  fillBrandUi();
}

function fillBrandUi() {
  const opts = tplOpts();
  const sel = $('ed-tpl');
  sel.replaceChildren(el('option', { value: '' }, '— Tanpa template (latar gelap) —'),
    ...ED.brand.templates.map((t) => el('option', { value: t.id }, t.name)));
  sel.value = ED.brand.templates.some((t) => t.id === opts.template_id) ? opts.template_id : '';
  const psel = $('ed-preset');
  psel.replaceChildren(el('option', { value: '' }, '— Tanpa preset —'),
    ...ED.brand.presets.map((p) => el('option', { value: p.id }, p.name)));
  psel.value = ED.brand.presets.some((p) => p.id === opts.preset_id) ? opts.preset_id : '';
  $('ed-tpl-y').value = opts.y ?? 0.235;
  $('ed-tpl-title').value = opts.title || '';
  $('ed-tpl-source').value = opts.source || '';
  const fsel = $('ed-tpl-font');
  if (fsel && !fsel.options.length) {
    fsel.append(el('option', { value: '' }, '— Default (Poppins ExtraBold) —'));
    FONTS.forEach((n) => fsel.append(el('option', { value: n }, n)));
  }
  if (fsel) fsel.value = opts.title_font || '';
  const boxColor = opts.box_color || '#ffffff';
  $('ed-tpl-tcolor').value = opts.title_color || contrastColor(boxColor);
  $('ed-tpl-bcolor').value = boxColor;
  syncPresetForm();
}

function syncPresetForm() {
  const p = ED.brand.presets.find((x) => x.id === $('ed-preset').value);
  $('ed-preset-name').value = p?.channel_name || '';
  $('ed-preset-source').value = p?.source_text || '';
  $('ed-preset-st').textContent = p ? '' : 'Pilih preset atau buat baru.';
}

// Mirror backend pngbox.fit_title: estimasi lebar + wrap per kata +
// perkecil font sampai <=3 baris & kotak muat (min_size = batas terbaca).
function tplEstW(text, fs) {
  let caps = 0;
  for (const ch of text) {
    if (!/[A-Za-z]/.test(ch) || (ch >= 'A' && ch <= 'Z')) caps++;
  }
  return text.length * fs * 0.52 + caps * fs * 0.06;
}
function tplWrapEst(txt, fs, maxW) {
  const words = (txt || '').trim().split(/\s+/).filter(Boolean);
  const lines = [];
  let cur = '';
  for (const w of words) {
    const t = cur ? `${cur} ${w}` : w;
    if (cur && tplEstW(t, fs) > maxW) { lines.push(cur); cur = w; }
    else cur = t;
  }
  if (cur) lines.push(cur);
  return lines.length ? lines : [txt || ''];
}
function tplFitTitle(title, width, fs0, maxLines = 3, minSize = 38, maxBoxH = 653) {
  const txt = (title || '').trim();
  let fs = Math.max(Math.round(fs0), minSize);
  let padX, padY, lineH, lines, boxH, innerW;
  for (;;) {
    padX = Math.round(fs * 1.0); padY = Math.round(fs * 0.75); lineH = Math.round(fs * 1.30);
    innerW = Math.max(40, width - 2 * padX);
    lines = tplWrapEst(txt, fs, innerW);
    boxH = lines.length * lineH + 2 * padY;
    if ((lines.length <= maxLines && boxH <= maxBoxH) || fs <= minSize) break;
    fs = Math.max(minSize, Math.trunc(fs * 0.92));
  }
  if (lines.length > maxLines) {
    lines = lines.slice(0, maxLines);
    let last = lines[lines.length - 1];
    while (last && tplEstW(last + ' …', fs) > innerW) {
      const i = last.lastIndexOf(' ');
      if (i < 0) break;
      last = last.slice(0, i);
    }
    lines[lines.length - 1] = `${last} …`.trim();
    boxH = lines.length * lineH + 2 * padY;
  }
  return { tsize: fs, lines, lineH, boxH, padX, padY };
}

// Susunannya otomatis: Source di puncak → kotak putih judul → video 16:9 →
// nama channel samar di dalam video (selaras dengan backend render.py).
function drawTemplateFrame(ctx, video, shot, w, h) {
  // Mirror backend render.py::_tpl_layout — semua hitungan dalam ruang 1080x1920
  // lalu diskalakan k = h/1920 ke piksel canvas.
  ctx.fillStyle = '#0B0F17';
  ctx.fillRect(0, 0, w, h);
  const opts = tplOpts();
  const tpl = ED.brand.templates.find((t) => t.id === (shot.template_id ?? opts.template_id));
  const tplImg = tpl ? brandImg(media(`/brand/templates/${tpl.id}/file`)) : null;
  if (tplImg) {
    const s = Math.max(w / tplImg.naturalWidth, h / tplImg.naturalHeight);
    const dw = tplImg.naturalWidth * s, dh = tplImg.naturalHeight * s;
    ctx.drawImage(tplImg, (w - dw) / 2, (h - dh) / 2, dw, dh);
  }
  const vw = video.videoWidth, vh0 = video.videoHeight;
  const vh_f = 1080 * vh0 / vw;                    // tinggi video ruang-frame
  const vh = vh_f * (h / 1920);
  const k = h / 1920;
  const clip = ED.clip || {};
  const preset = ED.brand.presets.find((p) => p.id === (shot.preset_id ?? opts.preset_id));
  const chan = (clip.source_channel || '').trim();
  const source = srcText(opts.source || preset?.source_text || chan);
  const name = (preset?.channel_name || '').trim();
  const title = (opts.title || '').trim() || (clip.hook_title || '').trim();

  // --- metrik kotak judul: font menyusut agar <=3 baris muat (mirror backend fit_title) ---
  const usz = parseInt(opts.title_size, 10) || 0;
  const tsize0 = usz ? Math.max(24, Math.min(200, usz))
                     : Math.round(Math.min(162, Math.max(44, vh_f * 0.30)));
  const fit = title ? tplFitTitle(title, 1080, tsize0) : null;
  const tsize = fit ? fit.tsize : tsize0;
  const padX = fit ? fit.padX : tsize, padY = fit ? fit.padY : tsize * 0.75;
  const lineH = fit ? fit.lineH : tsize * 1.30;
  const titleLines = fit ? fit.lines : [];
  const boxH_f = titleLines.length ? fit.boxH : 0;
  const gap_f = 58;                                // H*0.03
  // posisi video: didorong ke bawah bila kotak judul tinggi (area aman);
  // default digeser ±3–4% ke atas, subtitle ikut naik (lihat drawOverlay)
  let y = Number(shot.y ?? opts.y ?? 0.235);
  y = Math.max(0, Math.min(1, y));
  const vy_y = (1920 - vh_f) * y;
  const top_zone = boxH_f ? 0.19 * 1920 : 0.12 * 1920;
  const vy_min = top_zone + boxH_f + gap_f;
  const vy_f = Math.max(vy_min, Math.min(vy_y, 1920 - vh_f));
  const box_top_f = vy_f - gap_f - boxH_f;
  const src_y_f = Math.max(0.10 * 1920, box_top_f - 52);
  const vy = vy_f * k, box_top = box_top_f * k, boxH = boxH_f * k;

  ctx.drawImage(video, 0, vy, w, vh);

  // --- Posisi 3: teks Source rata tengah tepat di atas kotak judul ---
  ctx.textAlign = 'center';
  ctx.lineJoin = 'round';
  if (source) {
    ctx.save();
    ctx.globalAlpha = 0.85;
    ctx.font = `600 ${Math.round(36 * k)}px "Poppins", sans-serif`;
    ctx.lineWidth = Math.max(1, 36 * k * 0.14);
    ctx.strokeStyle = 'rgba(0,0,0,0.9)';
    ctx.fillStyle = '#fff';
    ctx.shadowColor = 'rgba(0,0,0,0.55)';
    ctx.shadowBlur = 36 * k * 0.22;
    ctx.shadowOffsetY = 36 * k * 0.1;
    ctx.textBaseline = 'top';
    ctx.strokeText(source, w / 2, src_y_f * k);
    ctx.fillText(source, w / 2, src_y_f * k);
    ctx.restore();
  }

  // --- Posisi 2: kotak solid + judul di atas tepi video ---
  if (title && boxH > 0) {
    const bcolor = opts.box_color || '#ffffff';
    const tcolor = opts.title_color || contrastColor(bcolor);
    const tfont = opts.title_font || 'Poppins ExtraBold';
    ensureFont(tfont);   // muat FontFace bila font kustom (nama family internal)
    ctx.save();
    ctx.globalAlpha = 0.97;
    ctx.fillStyle = bcolor;
    const r = Math.max(4, tsize * 0.42 * k);
    ctx.beginPath();
    ctx.roundRect(0, box_top, w, boxH, r);
    ctx.fill();
    ctx.restore();
    // judul: baris hasil fit_title (sudah dipecah per kata, <=3 baris),
    // blok di tengah vertikal kotak — sama dengan baris Dialogue backend
    ctx.save();
    ctx.fillStyle = tcolor;
    ctx.font = `800 ${Math.round(tsize * k)}px "${tfont}", sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const lh = lineH * k;
    const y0 = box_top + boxH / 2 - (titleLines.length - 1) * lh / 2;
    titleLines.forEach((ln, i) => ctx.fillText(ln, w / 2, y0 + i * lh));
    ctx.restore();
  }

  // --- Posisi 4: nama channel samar di pojok kiri atas DI DALAM video ---
  if (name) {
    ctx.save();
    ctx.globalAlpha = 0.4;
    ctx.fillStyle = '#fff';
    ctx.font = `600 ${Math.round(42 * k)}px "Poppins", sans-serif`;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'top';
    ctx.lineWidth = Math.max(1, 42 * k * 0.05);
    ctx.strokeStyle = 'rgba(0,0,0,0.55)';
    ctx.strokeText(name, w * 0.045, vy + 1920 * 0.024 * k);
    ctx.fillText(name, w * 0.045, vy + 1920 * 0.024 * k);
    ctx.restore();
  }
}

function drawVideoFit(ctx, video, w, h, y) {
  const vw = video.videoWidth, vh = video.videoHeight;
  const fit = Math.min(w / vw, h / vh);
  ctx.drawImage(video, (w - vw * fit) / 2, y + (h - vh * fit) / 2, vw * fit, vh * fit);
}

function gcDrawCanvases() {
  const manual = gcIsManual();
  const prev = $('ed-gaming-preview');
  prev.classList.toggle('hidden', !manual && !currentLayout);
  if (!manual) {
    if (currentLayout) drawLayoutFrame(prev, $('ed-video'));
    return;
  }
  gcEnsureBoxes();
  const v = $('ed-video');
  const hasVideo = v && v.readyState >= 2 && v.videoWidth > 0 && v.videoHeight > 0;

  // 1. Papan crop (video sumber penuh)
  const board = $('gc-board');
  const c1 = $('gc-canvas');
  const bw = Math.max(2, Math.round(board.clientWidth * (window.devicePixelRatio || 1)));
  const bh = Math.max(2, Math.round(board.clientHeight * (window.devicePixelRatio || 1)));
  if (c1.width !== bw || c1.height !== bh) { c1.width = bw; c1.height = bh; }
  const ctx1 = c1.getContext('2d');
  ctx1.clearRect(0, 0, bw, bh);
  if (hasVideo) {
    ctx1.drawImage(v, 0, 0, bw, bh);
    // sedikit redupkan keseluruhan supaya kotak crop makin jelas terbaca
    ctx1.fillStyle = 'rgba(5, 8, 15, 0.34)';
    ctx1.fillRect(0, 0, bw, bh);
    // tampilkan area crop dengan kecerahan penuh
    for (const key of ['gameplay', 'facecam']) {
      const [x, y, w, h] = ED.gamingCrop[key];
      ctx1.drawImage(v, x * v.videoWidth, y * v.videoHeight, w * v.videoWidth, h * v.videoHeight,
        x * bw, y * bh, w * bw, h * bh);
    }
  }

  // 2. Preview 9:16 langsung (atas Facecam, bawah Gameplay)
  const stage = $('ed-stage');
  const pw = Math.max(2, Math.round(stage.clientWidth * (window.devicePixelRatio || 1)));
  const ph = Math.max(2, Math.round(stage.clientHeight * (window.devicePixelRatio || 1)));
  if (prev.width !== pw || prev.height !== ph) { prev.width = pw; prev.height = ph; }
  const ctx2 = prev.getContext('2d');
  ctx2.fillStyle = '#06090f';
  ctx2.fillRect(0, 0, pw, ph);
  if (hasVideo) {
    const faceH = Math.round(ph * gcSplit());
    const gameplayH = ph - faceH;
    const faceY = ED.gamingCrop.swap ? gameplayH : 0;
    const gameplayY = ED.gamingCrop.swap ? 0 : faceH;
    for (const [key, y, h] of [['facecam', faceY, faceH], ['gameplay', gameplayY, gameplayH]]) {
      if (key === 'gameplay' && ED.gamingCrop.gameplay_fit) {
        drawVideoFit(ctx2, v, pw, h, y);
        continue;
      }
      const [x, sy, sw, sh] = ED.gamingCrop[key];
      ctx2.drawImage(v, x * v.videoWidth, sy * v.videoHeight, sw * v.videoWidth, sh * v.videoHeight, 0, y, pw, h);
    }
  }
}

function gcSetupInteractions() {
  const board = $('gc-board');
  let drag = null;
  board.addEventListener('pointerdown', (ev) => {
    const boxEl = ev.target.closest('.crop-box');
    if (!boxEl) return;
    ev.preventDefault();
    const which = boxEl.dataset.box;
    const handle = ev.target.dataset.h || 'move';
    board.querySelectorAll('.crop-box').forEach((b) => b.classList.toggle('active', b === boxEl));
    const rect = board.getBoundingClientRect();
    drag = {
      which, handle, rect,
      startX: ev.clientX, startY: ev.clientY,
      orig: [...ED.gamingCrop[which]],
      nr: gcNormRatio(which),
    };
    boxEl.setPointerCapture(ev.pointerId);
  });
  board.addEventListener('pointermove', (ev) => {
    if (!drag) return;
    const { which, handle, rect, startX, startY, orig, nr } = drag;
    const [ox, oy, ow, oh] = orig;
    const dx = (ev.clientX - startX) / Math.max(1, rect.width);
    const dy = (ev.clientY - startY) / Math.max(1, rect.height);
    if (handle === 'move') {
      const nx = Math.max(0, Math.min(1 - ow, ox + dx));
      const ny = Math.max(0, Math.min(1 - oh, oy + dy));
      ED.gamingCrop[which] = [nx, ny, ow, oh];
    } else {
      const ax = handle.includes('w') ? ox + ow : ox;
      const ay = handle.includes('n') ? oy + oh : oy;
      const maxW = handle.includes('w') ? ax : 1 - ax;
      const maxH = handle.includes('n') ? ay : 1 - ay;
      const px = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      const py = Math.max(0, Math.min(1, (ev.clientY - rect.top) / Math.max(1, rect.height)));
      const candW = handle.includes('w') ? ax - px : px - ax;
      const candH = handle.includes('n') ? ay - py : py - ay;
      let nh = Math.max(candH, candW / nr);
      const minH = Math.max(0.08, 0.08 / nr);
      const capH = Math.min(maxH, maxW / nr);
      nh = Math.max(Math.min(minH, capH), Math.min(capH, nh));
      const nw = nh * nr;
      const nx = handle.includes('w') ? ax - nw : ax;
      const ny = handle.includes('n') ? ay - nh : ay;
      ED.gamingCrop[which] = [Math.max(0, nx), Math.max(0, ny), nw, nh];
    }
    gcRenderBoxes();
    gcDrawCanvases();
  });
  const endDrag = () => { drag = null; };
  board.addEventListener('pointerup', endDrag);
  board.addEventListener('pointercancel', endDrag);

  document.querySelectorAll('[data-fc-corner]').forEach((btn) => {
    btn.addEventListener('click', () => {
      gcEnsureBoxes();
      const [, , w, h] = ED.gamingCrop.facecam;
      const m = 0.02;
      const c = btn.dataset.fcCorner;
      const x = c.includes('r') ? Math.max(0, 1 - w - m) : m;
      const y = c.includes('b') ? Math.max(0, 1 - h - m) : m;
      ED.gamingCrop.facecam = [x, y, w, h];
      gcRenderBoxes();
      gcDrawCanvases();
    });
  });
  $('gc-reset').onclick = () => {
    const defs = gcDefaultBoxes();
    ED.gamingCrop.facecam = defs.facecam;
    ED.gamingCrop.gameplay = defs.gameplay;
    gcRenderBoxes();
    gcDrawCanvases();
  };
  $('gc-apply-all').onclick = async () => {
    if (!ED.clip) return;
    gcEnsureBoxes();
    const b = $('gc-apply-all');
    b.disabled = true;
    try {
      const r = await api(`/sessions/${ED.clip.session_id}/gaming-crop`, {
        method: 'PUT',
        body: { gaming_crop: ED.gamingCrop, gaming_split: gcSplit(), set_format: true },
      });
      toast(`Crop Gaming diterapkan ke semua ${r.updated} klip di sesi ini.`);
    } catch (e) { toast(e.message, true); }
    b.disabled = false;
  };
}
gcSetupInteractions();

function fmtDurDec(s) {
  if (!Number.isFinite(s)) return '0:00.0';
  s = Math.max(0, s);
  const whole = Math.floor(s);
  const tenths = Math.floor((s - whole) * 10 + 1e-6);
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const sec = String(whole % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${sec}.${tenths}` : `${m}:${sec}.${tenths}`;
}

function edIsCompiled() { return Array.isArray(ED.segments) && ED.segments.length > 0; }
function edSourceDur() {
  const v = $('ed-video');
  const vd = v && Number.isFinite(v.duration) && v.duration > 0 ? v.duration : 0;
  return Math.max(vd, Number(ED.source.duration_s) || 0, ED.end_s || 0, 10);
}
function edTotalDur() {
  const last = ED.timeline.at(-1);
  return last ? last.offset + (last.e - last.s) : 0;
}
function edMapRelToSrc(relT) {
  const idx = ED.timeline.findIndex((sg, i) => i + 1 === ED.timeline.length || relT < ED.timeline[i + 1].offset);
  if (idx < 0) return null;
  const sg = ED.timeline[idx];
  return {srcT: Math.max(sg.s, Math.min(sg.e, sg.s + (relT - sg.offset))), segIdx: idx};
}
function edRel() {
  const sg = ED.timeline[ED.curSeg];
  return sg ? sg.offset + Math.max(0, Math.min(sg.e - sg.s, $('ed-video').currentTime - sg.s)) : 0;
}
function edSegmentIndex(idx) {
  return idx + ED.timeline.length - ED.segments.length;
}
function edSyncPeakBounds() {
  const peak = $('ed-peak');
  peak.min = 0;
  peak.max = edSourceDur();
  peak.step = 'any';
  peak.value = ED.peak ?? (ED.start_s + (ED.end_s - ED.start_s) * 0.65);
}

function edRefreshWords(segmentIndex = null, sourceTime = null) {
  clearTimeout(ED.wordsTimer);
  const version = ++ED.wordsVersion;
  const video = $('ed-video');
  video.pause();
  ED.timeline = [];
  ED.words = [];
  renderWords();
  edRenderDurUi();
  drawOverlay();
  ED.wordsTimer = setTimeout(async () => {
    try {
      const q = new URLSearchParams({
        start_s: ED.start_s, end_s: ED.end_s, segments: JSON.stringify(ED.segments),
        hook_clip_on: $('ed-hook-clip').checked,
      });
      if (ED.peak != null) q.set('peak_s', ED.peak);
      const r = await api(`/clips/${ED.clip.id}/words?${q}`);
      if (version !== ED.wordsVersion) return;
      ED.timeline = r.timeline;
      ED.words = r.words;
      ED.curSeg = segmentIndex == null ? 0 : edSegmentIndex(segmentIndex);
      const sg = ED.timeline[ED.curSeg] || ED.timeline[0];
      video.currentTime = sourceTime != null && sourceTime >= sg.s && sourceTime < sg.e ? sourceTime : sg.s;
      edRenderDurUi();
      renderWords();
      drawOverlay();
    } catch (e) { if (version === ED.wordsVersion) toast(e.message, true); }
  }, 150);
}

function edRenderDurUi() {
  if (!ED.clip) return;
  const compiled = edIsCompiled();
  $('ed-trim-box').classList.toggle('hidden', compiled);
  $('ed-segs-box').classList.toggle('hidden', !compiled);
  const tot = edTotalDur();
  const srcD = edSourceDur();
  if (!compiled) {
    $('ed-dur-badge').textContent = `${tot.toFixed(1)} dtk · sumber ${fmtDur(srcD)}`;
    $('ed-start-val').textContent = fmtDurDec(ED.start_s);
    $('ed-end-val').textContent = fmtDurDec(ED.end_s);
  } else {
    $('ed-dur-badge').textContent = `${ED.segments.length} potongan · total ${tot.toFixed(1)} dtk`;
    const box = $('ed-segs-list');
    box.innerHTML = '';
    ED.segments.forEach((sg, idx) => {
      const d = Math.max(0.5, sg.e - sg.s);
      const adjust = (edge, delta) => {
        const lim = edSourceDur();
        if (edge === 's') {
          const ns = Math.max(0, Math.min(sg.e - 0.8, sg.s + delta));
          sg.s = Math.round(ns * 100) / 100;
        } else {
          const ne = Math.min(lim, Math.max(sg.s + 0.8, sg.e + delta));
          sg.e = Math.round(ne * 100) / 100;
        }
        edOnRangeUpdated(idx, edge === 's' ? sg.s : Math.max(sg.s, sg.e - 1.5));
      };
      box.append(el('div', { class: `seg-item${edSegmentIndex(idx) === ED.curSeg ? ' now' : ''}`, 'data-seg': String(idx) },
        el('span', { class: 'seg-idx tnum' }, `#${idx + 1}`),
        el('div', { class: 'seg-meta' },
          el('span', { class: 'seg-time tnum' }, `${fmtDurDec(sg.s)} – ${fmtDurDec(sg.e)} (${d.toFixed(1)} dtk)`),
          sg.note ? el('span', { class: 'seg-note', title: sg.note }, sg.note) : null),
        el('div', { class: 'seg-acts' },
          el('button', { type: 'button', class: 'ghost xs', title: 'Putar potongan ini', onclick: () => {
            if (!ED.timeline.length) return;
            ED.curSeg = edSegmentIndex(idx);
            const v = $('ed-video');
            v.currentTime = sg.s;
            v.play().catch(() => {});
            edRenderDurUi();
          } }, '▶'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Mundurkan awal 2 detik', onclick: () => adjust('s', -2) }, 'Awal −2s'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Majukan awal 2 detik', onclick: () => adjust('s', 2) }, '+2s'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Pendekkan akhir 2 detik', onclick: () => adjust('e', -2) }, 'Akhir −2s'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Perpanjang akhir 2 detik', onclick: () => adjust('e', 2) }, '+2s'),
          el('button', { type: 'button', class: 'ghost xs', title: 'Hapus potongan ini', disabled: ED.segments.length <= 1, onclick: () => {
            if (ED.segments.length <= 1) return;
            ED.segments.splice(idx, 1);
            edOnRangeUpdated(Math.min(idx, ED.segments.length - 1));
          } }, '×'))));
    });
  }
  $('ed-seek').max = tot.toFixed(2);
  edSyncPeakBounds();
  edHookUi();
  if (typeof tlRender === 'function') tlRender(!TL.drag);
}

function edOnRangeUpdated(segmentIndex = null, sourceTime = null) {
  if (edIsCompiled()) {
    ED.start_s = Math.min(...ED.segments.map((x) => x.s));
    ED.end_s = Math.max(...ED.segments.map((x) => x.e));
  }
  refreshLayout();
  edRefreshWords(segmentIndex, sourceTime);
}

// ---------- v2.1: Visual Timeline Edit Video (Mini CapCut) ----------

const TL = {
  zoom: 1,
  winStart: 0,
  winEnd: 60,
  selSeg: 0,
  drag: null,
};

function tlCalcWindow() {
  const srcD = edSourceDur();
  let cMin = ED.start_s;
  let cMax = ED.end_s;
  if (edIsCompiled()) {
    cMin = Math.min(...ED.segments.map((x) => x.s));
    cMax = Math.max(...ED.segments.map((x) => x.e));
  }
  if ($('ed-hook-clip').checked && ED.peak != null) {
    cMin = Math.min(cMin, ED.peak);
    cMax = Math.max(cMax, Math.min(srcD, ED.peak + 5));
  }
  const span = Math.max(10, cMax - cMin);
  const pad = Math.max(15, Math.min(90, span * 0.45));
  const ws = Math.max(0, cMin - pad);
  const we = Math.min(srcD, Math.max(ws + 10, cMax + pad));
  return { ws, we };
}

function tlTimeToPct(t) {
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  return Math.max(0, Math.min(100, ((t - TL.winStart) / span) * 100));
}

function tlClientXToTime(clientX) {
  const track = $('tl-track');
  const rect = track.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
  return TL.winStart + ratio * (TL.winEnd - TL.winStart);
}

function tlSeekToSource(srcT) {
  const lim = edSourceDur();
  const t = Math.max(0, Math.min(lim, srcT));
  const v = $('ed-video');
  const tlIdx = ED.timeline.findIndex((sg) => t >= sg.s - 0.02 && t <= sg.e + 0.02);
  if (tlIdx >= 0) {
    ED.curSeg = tlIdx;
    if (edIsCompiled()) {
      const base = ED.timeline.length - ED.segments.length;
      if (tlIdx >= base) TL.selSeg = tlIdx - base;
    }
  }
  if (Number.isFinite(t)) v.currentTime = t;
  tlUpdatePlayhead();
  drawOverlay();
}

function tlDrawHeatmap() {
  const cvs = $('tl-heat');
  if (!cvs) return;
  const lane = $('tl-video-lane');
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(2, Math.round(lane.clientWidth * dpr));
  const h = Math.max(2, Math.round(lane.clientHeight * dpr));
  if (cvs.width !== w || cvs.height !== h) { cvs.width = w; cvs.height = h; }
  const ctx = cvs.getContext('2d');
  ctx.clearRect(0, 0, w, h);
  const hm = ED.heatmap;
  if (!Array.isArray(hm) || !hm.length) return;
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  const pts = [];
  for (const pt of hm) {
    const s = Number(pt.s ?? pt.start_time ?? 0);
    const e = Number(pt.e ?? pt.end_time ?? s);
    const val = Math.max(0, Math.min(1, Number(pt.v ?? pt.value ?? 0)));
    if (e < TL.winStart || s > TL.winEnd) continue;
    const mid = (s + e) * 0.5;
    const x = ((mid - TL.winStart) / span) * w;
    const y = h - val * (h * 0.78) - 2 * dpr;
    pts.push([x, y]);
  }
  if (pts.length < 2) return;
  ctx.beginPath();
  ctx.moveTo(pts[0][0], h);
  for (const [x, y] of pts) ctx.lineTo(x, y);
  ctx.lineTo(pts[pts.length - 1][0], h);
  ctx.closePath();
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, 'rgba(245, 179, 1, 0.34)');
  grad.addColorStop(1, 'rgba(245, 179, 1, 0.03)');
  ctx.fillStyle = grad;
  ctx.fill();
  ctx.beginPath();
  pts.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
  ctx.strokeStyle = 'rgba(245, 179, 1, 0.52)';
  ctx.lineWidth = 1.5 * dpr;
  ctx.stroke();
}

function tlRenderRuler() {
  const ruler = $('tl-ruler');
  if (!ruler) return;
  ruler.innerHTML = '';
  const span = Math.max(1, TL.winEnd - TL.winStart);
  const pxW = Math.max(300, $('tl-track').clientWidth || 600);
  const targetSteps = Math.max(4, Math.floor(pxW / 86));
  const raw = span / targetSteps;
  const nice = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
  const step = nice.find((n) => n >= raw) || Math.ceil(raw / 60) * 60;
  const minor = step >= 10 ? step / 2 : (step >= 2 ? 1 : 0.5);
  const first = Math.ceil(TL.winStart / minor) * minor;
  for (let t = first; t <= TL.winEnd + 0.001; t += minor) {
    const isMajor = Math.abs((t / step) - Math.round(t / step)) < 0.02;
    const pct = ((t - TL.winStart) / span) * 100;
    if (pct < 0 || pct > 99.5) continue;
    ruler.append(el('span', {
      class: isMajor ? 'tl-tick tnum' : 'tl-tick minor',
      style: `left:${pct.toFixed(3)}%`,
    }, isMajor ? fmtDur(t) : ''));
  }
}

function tlRenderCaps() {
  const lane = $('tl-cap-lane');
  if (!lane) return;
  lane.innerHTML = '';
  const active = edActiveWords();
  if (!active.length) return;
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  // Kelompokkan kata per frasa agar mudah dibaca di zoom 1x maupun 2x/4x
  const phrases = [];
  let cur = null;
  for (const w of active) {
    const ws = Number(w.src_s);
    const we = ws + Math.max(0.15, Number(w.e) - Number(w.s));
    if (!cur || cur.words.length >= 7 || (ws - cur.e > 1.25) || (we - cur.s > 6.5) || ws < cur.s) {
      cur = { s: ws, e: we, words: [w.t], seg: w.seg };
      phrases.push(cur);
    } else {
      cur.e = Math.max(cur.e, we);
      cur.words.push(w.t);
    }
  }
  for (const ph of phrases) {
    if (ph.e < TL.winStart || ph.s > TL.winEnd) continue;
    const left = Math.max(0, ((ph.s - TL.winStart) / span) * 100);
    const right = Math.min(100, ((ph.e - TL.winStart) / span) * 100);
    const width = Math.max(1.2, right - left);
    const txt = ph.words.join(' ');
    const chip = el('div', {
      class: 'tl-cap-chip',
      style: `left:${left.toFixed(3)}%;width:${width.toFixed(3)}%`,
      title: `${fmtDurDec(ph.s)} · ${txt}`,
      onclick: (ev) => {
        ev.stopPropagation();
        if (ph.seg != null) ED.curSeg = ph.seg;
        tlSeekToSource(ph.s);
      },
    }, txt);
    lane.append(chip);
  }
}

function tlRenderHook() {
  const hook = $('tl-hook');
  if (!hook) return;
  const on = $('ed-hook-clip').checked && ED.peak != null;
  hook.classList.toggle('hidden', !on);
  if (!on) return;
  const srcD = edSourceDur();
  const s = Math.max(0, Math.min(srcD, Number(ED.peak)));
  const e = Math.min(srcD, s + 5);
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  const left = ((s - TL.winStart) / span) * 100;
  const width = Math.max(2.2, ((e - s) / span) * 100);
  hook.style.left = `${Math.max(0, Math.min(97, left)).toFixed(3)}%`;
  hook.style.width = `${Math.min(100 - Math.max(0, left), width).toFixed(3)}%`;
  hook.title = `Hook 5 detik: ${fmtDurDec(s)} – ${fmtDurDec(e)} (geser untuk pindah)`;
}

function tlRenderSegs() {
  const box = $('tl-segs');
  if (!box) return;
  box.innerHTML = '';
  const compiled = edIsCompiled();
  const list = compiled
    ? ED.segments.map((sg, i) => ({ s: sg.s, e: sg.e, idx: i, label: `#${i + 1} · ${(sg.e - sg.s).toFixed(1)}d` }))
    : [{ s: ED.start_s, e: ED.end_s, idx: -1, label: `Klip · ${Math.max(0, ED.end_s - ED.start_s).toFixed(1)} dtk` }];
  const span = Math.max(0.1, TL.winEnd - TL.winStart);
  for (const item of list) {
    const left = ((item.s - TL.winStart) / span) * 100;
    const width = ((item.e - item.s) / span) * 100;
    const isActive = compiled ? item.idx === TL.selSeg : true;
    const segEl = el('div', {
      class: `tl-seg${isActive ? ' active' : ''}`,
      'data-idx': String(item.idx),
      style: `left:${left.toFixed(3)}%;width:${Math.max(1.2, width).toFixed(3)}%`,
      title: `${fmtDurDec(item.s)} – ${fmtDurDec(item.e)} (${(item.e - item.s).toFixed(1)} dtk)`,
    },
    el('span', { class: 'tl-h l', 'data-edge': 'l', title: 'Tarik tepi kiri untuk potong/perpanjang awal' }),
    el('span', { class: 'tl-seg-lbl tnum' }, item.label),
    el('span', { class: 'tl-h r', 'data-edge': 'r', title: 'Tarik tepi kanan untuk potong/perpanjang akhir' }));
    box.append(segEl);
  }
  const delBtn = $('tl-del-seg');
  const rstBtn = $('tl-reset-segs');
  if (delBtn) delBtn.classList.toggle('hidden', !compiled || ED.segments.length <= 1);
  if (rstBtn) rstBtn.classList.toggle('hidden', !compiled);
}

function tlUpdatePlayhead() {
  const ph = $('tl-playhead');
  if (!ph || !ED.clip) return;
  const v = $('ed-video');
  const fallback = (ED.timeline[ED.curSeg] && ED.timeline[ED.curSeg].s) ?? ED.start_s;
  const srcT = (v.readyState >= 1 && Number.isFinite(v.currentTime)) ? v.currentTime : fallback;
  const pct = tlTimeToPct(srcT);
  ph.style.left = `${pct.toFixed(3)}%`;
  const tc = $('tl-timecode');
  if (tc) {
    const rel = edRel();
    const tot = edTotalDur();
    tc.textContent = `${fmtDurDec(rel)} / ${fmtDurDec(tot)} · Sumber ${fmtDurDec(srcT)}`;
  }
}

function tlRender(recalcWindow = false) {
  if (!ED.clip || !$('ed-timeline')) return;
  if (recalcWindow || TL.winEnd <= TL.winStart) {
    const { ws, we } = tlCalcWindow();
    TL.winStart = ws;
    TL.winEnd = we;
  }
  const track = $('tl-track');
  track.style.width = `${TL.zoom * 100}%`;
  tlRenderRuler();
  tlRenderSegs();
  tlRenderHook();
  tlRenderCaps();
  tlDrawHeatmap();
  tlUpdatePlayhead();
}

function tlSplitAtPlayhead() {
  if (!ED.clip) return;
  const v = $('ed-video');
  const srcT = Math.round((Number(v.currentTime) || 0) * 100) / 100;
  if (!edIsCompiled()) {
    if (srcT < ED.start_s + 0.8 || srcT > ED.end_s - 0.8) {
      return toast('Pindahkan garis merah (playhead) ke dalam klip (min. 0.8 dtk dari tepi) untuk memotong.', true);
    }
    ED.segments = [
      { s: ED.start_s, e: srcT, note: 'Bagian 1' },
      { s: srcT, e: ED.end_s, note: 'Bagian 2' },
    ];
    TL.selSeg = 1;
    edOnRangeUpdated(1, srcT);
    toast('Klip dipotong menjadi 2 segmen! Klik segmen lalu "Hapus segmen" untuk membuang bagian yang tidak perlu.');
    return;
  }
  if (ED.segments.length >= 30) return toast('Maksimal 30 potongan segmen.', true);
  const idx = ED.segments.findIndex((sg) => srcT >= sg.s + 0.8 && srcT <= sg.e - 0.8);
  if (idx < 0) {
    return toast('Pindahkan garis merah (playhead) ke dalam salah satu segmen (min. 0.8 dtk dari tepi) untuk memotong.', true);
  }
  const orig = ED.segments[idx];
  const leftSeg = { s: orig.s, e: srcT, note: orig.note || `Bagian ${idx + 1}` };
  const rightSeg = { s: srcT, e: orig.e, note: `Bagian ${idx + 2}` };
  ED.segments.splice(idx, 1, leftSeg, rightSeg);
  TL.selSeg = idx + 1;
  edOnRangeUpdated(idx + 1, srcT);
  toast(`Segmen #${idx + 1} dipotong di ${fmtDurDec(srcT)}.`);
}

function tlDeleteSelectedSeg() {
  if (!ED.clip || !edIsCompiled() || ED.segments.length <= 1) return;
  const idx = Math.max(0, Math.min(ED.segments.length - 1, TL.selSeg));
  const remDur = ED.segments.reduce((acc, sg, i) => (i === idx ? acc : acc + (sg.e - sg.s)), 0);
  if (remDur < 1.5) return toast('Total durasi potongan minimal 1.5 detik.', true);
  ED.segments.splice(idx, 1);
  TL.selSeg = Math.min(idx, ED.segments.length - 1);
  edOnRangeUpdated(TL.selSeg);
  toast(`Segmen #${idx + 1} dihapus.`);
}

function tlResetSegments() {
  if (!ED.clip || !edIsCompiled()) return;
  const lim = edSourceDur();
  let s = Math.min(...ED.segments.map((x) => x.s));
  let e = Math.max(...ED.segments.map((x) => x.e));
  if (e - s < 3.0) {
    e = Math.min(lim, s + 3.0);
    if (e - s < 3.0) s = Math.max(0, e - 3.0);
  }
  ED.segments = [];
  ED.start_s = Math.round(s * 100) / 100;
  ED.end_s = Math.round(e * 100) / 100;
  TL.selSeg = 0;
  edOnRangeUpdated(null, ED.start_s);
  toast('Semua potongan digabung kembali menjadi 1 klip utuh.');
}

function tlSetupInteractions() {
  const track = $('tl-track');
  if (!track) return;

  $('tl-play').onclick = () => $('ed-play').click();
  $('tl-split').onclick = tlSplitAtPlayhead;
  $('tl-del-seg').onclick = tlDeleteSelectedSeg;
  $('tl-reset-segs').onclick = tlResetSegments;

  document.querySelectorAll('#tl-zoom button').forEach((btn) => {
    btn.addEventListener('click', () => {
      TL.zoom = Number(btn.dataset.z) || 1;
      document.querySelectorAll('#tl-zoom button').forEach((b) => b.classList.toggle('on', b === btn));
      tlRender(false);
    });
  });

  track.addEventListener('pointerdown', (ev) => {
    if (!ED.clip) return;
    const handle = ev.target.closest('.tl-h');
    const hookEl = ev.target.closest('#tl-hook');
    const segEl = ev.target.closest('.tl-seg');
    const capEl = ev.target.closest('.tl-cap-chip');
    if (capEl) return; // ditangani onclick chip caption

    ev.preventDefault();
    const v = $('ed-video');
    v.pause();

    if (handle && segEl) {
      const idx = Number(segEl.dataset.idx);
      const edge = handle.dataset.edge;
      if (idx >= 0) TL.selSeg = idx;
      handle.classList.add('dragging');
      TL.drag = { type: edge === 'l' ? 'trim-l' : 'trim-r', idx, handleEl: handle, segEl, moved: false };
      track.setPointerCapture(ev.pointerId);
      return;
    }

    if (hookEl) {
      const startT = tlClientXToTime(ev.clientX);
      TL.drag = { type: 'hook', startT, origPeak: Number(ED.peak ?? ED.start_s), moved: false };
      track.setPointerCapture(ev.pointerId);
      return;
    }

    if (segEl) {
      const idx = Number(segEl.dataset.idx);
      if (idx >= 0 && idx !== TL.selSeg) {
        TL.selSeg = idx;
        tlRenderSegs();
      }
    }

    // Scrub playhead di ruler / area video / segmen
    TL.drag = { type: 'scrub', moved: false };
    track.setPointerCapture(ev.pointerId);
    tlSeekToSource(tlClientXToTime(ev.clientX));
  });

  track.addEventListener('pointermove', (ev) => {
    if (!TL.drag || !ED.clip) return;
    const d = TL.drag;
    d.moved = true;
    const srcD = edSourceDur();
    const t = tlClientXToTime(ev.clientX);

    if (d.type === 'scrub') {
      tlSeekToSource(t);
      return;
    }

    if (d.type === 'hook') {
      const dt = t - d.startT;
      const np = Math.round(Math.max(0, Math.min(Math.max(0, srcD - 1), d.origPeak + dt)) * 100) / 100;
      ED.peak = np;
      $('ed-peak').value = np;
      $('ed-peak-val').textContent = fmtDur(np);
      tlRenderHook();
      $('ed-video').currentTime = np;
      tlUpdatePlayhead();
      return;
    }

    const r = Math.round(t * 100) / 100;
    if (d.idx < 0) {
      // Single clip trim
      if (d.type === 'trim-l') {
        ED.start_s = Math.max(0, Math.min(ED.end_s - 3.0, r));
        $('ed-video').currentTime = ED.start_s;
      } else {
        ED.end_s = Math.min(srcD, Math.max(ED.start_s + 3.0, r));
        $('ed-video').currentTime = ED.end_s;
      }
      $('ed-start-val').textContent = fmtDurDec(ED.start_s);
      $('ed-end-val').textContent = fmtDurDec(ED.end_s);
      $('ed-dur-badge').textContent = `${(ED.end_s - ED.start_s).toFixed(1)} dtk · sumber ${fmtDur(srcD)}`;
    } else {
      // Multi-segment trim
      const sg = ED.segments[d.idx];
      if (!sg) return;
      const prev = ED.segments[d.idx - 1];
      const next = ED.segments[d.idx + 1];
      const minBound = prev ? prev.e : 0;
      const maxBound = next ? next.s : srcD;
      if (d.type === 'trim-l') {
        sg.s = Math.max(minBound, Math.min(sg.e - 0.8, r));
        $('ed-video').currentTime = sg.s;
      } else {
        sg.e = Math.min(maxBound, Math.max(sg.s + 0.8, r));
        $('ed-video').currentTime = sg.e;
      }
      const tot = ED.segments.reduce((acc, x) => acc + (x.e - x.s), 0);
      $('ed-dur-badge').textContent = `${ED.segments.length} potongan · total ${tot.toFixed(1)} dtk`;
    }
    tlRenderSegs();
    tlUpdatePlayhead();
  });

  const finishDrag = () => {
    if (!TL.drag) return;
    const d = TL.drag;
    TL.drag = null;
    if (d.handleEl) d.handleEl.classList.remove('dragging');
    if (!d.moved) return;
    if (d.type === 'trim-l' || d.type === 'trim-r') {
      const edgeT = d.idx < 0
        ? (d.type === 'trim-l' ? ED.start_s : Math.max(ED.start_s, ED.end_s - 1.5))
        : (d.type === 'trim-l' ? ED.segments[d.idx].s : Math.max(ED.segments[d.idx].s, ED.segments[d.idx].e - 1.5));
      edOnRangeUpdated(d.idx >= 0 ? d.idx : null, edgeT);
      tlRender(true);
    } else if (d.type === 'hook') {
      refreshLayout();
      edRefreshWords();
      tlRender(true);
    }
  };
  track.addEventListener('pointerup', finishDrag);
  track.addEventListener('pointercancel', finishDrag);

  // Shortcut keyboard di Editor: Spasi untuk Putar/Jeda, panah kiri/kanan di timeline untuk geser ±1 dtk
  window.addEventListener('keydown', (ev) => {
    if (!$('view-editor').classList.contains('on') || !ED.clip) return;
    if (!$('welcome-modal').classList.contains('hidden')) return;
    const ae = document.activeElement;
    const isInput = ae && (['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(ae.tagName) || ae.isContentEditable);
    if (ev.code === 'Space' && !isInput) {
      ev.preventDefault();
      $('ed-play').click();
    } else if ((ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') && ae === $('ed-timeline')) {
      ev.preventDefault();
      const delta = ev.key === 'ArrowRight' ? 1 : -1;
      tlSeekToSource(($('ed-video').currentTime || 0) + delta);
    }
  });
}
tlSetupInteractions();

document.querySelectorAll('[data-trim]').forEach((btn) => {
  btn.addEventListener('click', () => {
    if (!ED.clip || edIsCompiled()) return;
    const edge = btn.dataset.trim;
    const delta = Number(btn.dataset.delta);
    const lim = edSourceDur();
    if (edge === 'start') {
      const ns = Math.max(0, Math.min(ED.end_s - 3, ED.start_s + delta));
      if (Math.abs(ns - ED.start_s) < 0.05) return toast(delta > 0 ? 'Durasi minimal 3 detik.' : 'Sudah di awal video.', true);
      ED.start_s = Math.round(ns * 100) / 100;
      $('ed-video').currentTime = ED.start_s;
    } else {
      const ne = Math.min(lim, Math.max(ED.start_s + 3, ED.end_s + delta));
      if (Math.abs(ne - ED.end_s) < 0.05) return toast(delta < 0 ? 'Durasi minimal 3 detik.' : 'Sudah di akhir video.', true);
      ED.end_s = Math.round(ne * 100) / 100;
      $('ed-video').currentTime = Math.max(ED.start_s, ED.end_s - 2.0);
    }
    edOnRangeUpdated(null, $('ed-video').currentTime);
  });
});

$('ed-set-start').onclick = () => {
  if (!ED.clip || edIsCompiled()) return;
  const ct = $('ed-video').currentTime;
  const ns = Math.max(0, Math.min(ED.end_s - 3, ct));
  ED.start_s = Math.round(ns * 100) / 100;
  edOnRangeUpdated(null, ct);
  toast(`Awal klip diatur ke ${fmtDurDec(ED.start_s)}.`);
};
$('ed-set-end').onclick = () => {
  if (!ED.clip || edIsCompiled()) return;
  const ct = $('ed-video').currentTime;
  const lim = edSourceDur();
  const ne = Math.min(lim, Math.max(ED.start_s + 3, ct));
  ED.end_s = Math.round(ne * 100) / 100;
  edOnRangeUpdated(null, ct);
  toast(`Akhir klip diatur ke ${fmtDurDec(ED.end_s)}.`);
};
$('ed-seg-add').onclick = () => {
  if (!ED.clip || !edIsCompiled()) return;
  const lim = edSourceDur();
  const s = Math.max(0, Math.min(lim - 1.5, $('ed-video').currentTime || 0));
  const e = Math.min(lim, s + 5.0);
  if (ED.segments.length >= 30) return toast('Maksimal 30 potongan.', true);
  const added = { s: Math.round(s * 100) / 100, e: Math.round(e * 100) / 100, note: 'Potongan tambahan' };
  ED.segments.push(added);
  ED.segments.sort((a, b) => a.s - b.s);
  edOnRangeUpdated(ED.segments.indexOf(added));
  toast('Potongan 5 detik ditambahkan.');
};

async function openEditor(cid) {
  clearTimeout(ED.wordsTimer);
  const version = ++ED.wordsVersion;
  let r;
  try { r = await api(`/clips/${cid}/words`); } catch (e) { return toast(e.message, true); }
  if (version !== ED.wordsVersion) return;
  ED.timeline = r.timeline;
  ED.peak = r.clip.peak_s;
  ED.clip = r.clip;
  ED.formatOptions = JSON.parse(r.clip.format_options || '{}');
  ED.words = r.words;
  ED.overrides = JSON.parse(r.clip.caption_overrides || '{}');
  ED.trLang = r.clip.sub_lang || null;
  ED.styleId = r.clip.caption_style_id || (r.style && r.style.id);
  ED.source = r.source || { width: 1920, height: 1080, duration_s: r.clip.end_s };
  ED.facecam = r.facecam || null;
  ED.heatmap = Array.isArray(r.heatmap) ? r.heatmap : [];
  ED.start_s = Number(r.clip.start_s);
  ED.end_s = Number(r.clip.end_s);
  ED.segments = clipSegs(r.clip).map((x) => ({ s: Number(x.s), e: Number(x.e), note: x.note || '' }));
  ED.curSeg = 0;
  TL.zoom = 1;
  TL.selSeg = 0;
  document.querySelectorAll('#tl-zoom button').forEach((b) => b.classList.toggle('on', b.dataset.z === '1'));
  let gc = {};
  try { gc = JSON.parse(r.clip.gaming_crop || '{}'); } catch { gc = {}; }
  ED.gamingCrop = {
    ...gc,
    mode: gc.mode === 'manual' ? 'manual' : 'auto',
    facecam: Array.isArray(gc.facecam) ? gc.facecam : null,
    gameplay: Array.isArray(gc.gameplay) ? gc.gameplay : null,
  };
  ED.titles = [];
  if (!STYLES.length) await loadStyles();
  show('editor');
  const c = ED.clip;
  $('ed-head').textContent = `Edit klip #${c.rank}`;
  initExports(c);
  ED.format = c.format;
  edFmt.set(c.format);
  edGmode.set(ED.gamingCrop.mode);
  $('ed-face').checked = !!c.face_tracking;
  $('ed-split').value = Math.round((c.gaming_split || 0.4) * 100);
  $('ed-hook-clip').checked = !!c.hook_clip_on;
  edRenderDurUi();
  edFormatUi();
  $('ed-title').value = c.hook_title;
  $('ed-title-ov').checked = !!c.title_overlay;
  $('ed-subs').checked = !!c.subtitle_on;
  const edTitles = $('ed-titles');
  edTitles.innerHTML = '';
  // alternatif judul dari AI (terbaik sudah terpasang di ed-title)
  let tOpts = [];
  try { tOpts = JSON.parse(c.title_options || '[]'); } catch { tOpts = []; }
  if (!Array.isArray(tOpts)) tOpts = [];
  tOpts.filter((t) => t && t !== c.hook_title).slice(0, 2).forEach((t) =>
    edTitles.append(el('button', { class: 'sm', type: 'button',
      onclick: () => { $('ed-title').value = t; drawOverlay(); } }, t)));
  edStageShape();
  const v = $('ed-video');
  v.src = media(`/sessions/${c.session_id}/source`);
  v.onloadedmetadata = () => {
    if (Number.isFinite(v.duration) && v.duration > 0 && !ED.source.duration_s) ED.source.duration_s = v.duration;
    if (ED.timeline.length) v.currentTime = ED.timeline[0].s;
    edRenderDurUi();
    gcRenderBoxes();
    tlRender(true);
    drawOverlay();
  };
  v.onloadeddata = () => { gcRenderBoxes(); drawOverlay(); };
  v.onerror = () => toast('Video sumber tidak bisa diputar (mungkin sudah dihapus). Caption tetap bisa diedit.', true);
  renderPresets();
  renderWords();
  fillCustomForm(edStyle());
  thInit();
  tlRender(true);
  drawOverlay();
}

const edFmt = choice('ed-format', (v) => { ED.format = v; edFormatUi(); });
const edGmode = choice('ed-gmode', (v) => {
  ED.gamingCrop.mode = v === 'manual' ? 'manual' : 'auto';
  if (ED.gamingCrop.mode === 'manual') gcEnsureBoxes();
  edFormatUi();
});
function edStageShape() {
  const f = ED.format;
  $('ed-stage').className = 'stage' + (f === 'square' ? ' square' : f === 'landscape' ? ' landscape' : f === 'blurbg916' ? ' blur' : '');
}
function edHookUi() {
  const c = ED.clip;
  if (!c) return;
  const on = $('ed-hook-clip').checked;
  $('ed-peak-box').classList.toggle('hidden', !on);
  if (!on) return;
  $('ed-peak-val').textContent = fmtDur(Number($('ed-peak').value));
  $('ed-peak-info').textContent = ED.timeline.map(sg => `${fmtDurDec(sg.s)}–${fmtDurDec(sg.e)}`).join(' → ');

}
const FRAMING_FIELDS = ['mode', 'x', 'y', 'zoom', 'background', 'color', 'blur', 'dim'];

function framingSettings() {
  const background = ED.formatOptions?.[ED.format]?.background;
  return {
    mode: 'auto', x: 0.5, y: 0.5, zoom: 1, blur: 24, dim: 0.08, color: '#000000', split_screen: true,
    ...(ED.formatOptions?.[ED.format] || {}),
    background: background === 'black' ? 'solid' : background || (ED.format === 'blurbg916' ? 'blur' : 'solid'),
  };
}

function showShotFraming() {
  const shot = currentShot();
  const options = framingSettings();
  const panel = $('ed-shot-framing');
  const visible = ED.format === 'face916' && options.mode === 'auto' && shot?.e > shot?.s;
  panel.classList.toggle('hidden', !visible);
  if (!visible) { delete panel.dataset.range; return; }
  const range = `${shot.s}-${shot.e}`;
  if (panel.dataset.range === range) return;
  panel.dataset.range = range;
  const saved = options.shots?.find((item) => item.s === shot.s && item.e === shot.e);
  $('ed-shot-range').textContent = `Shot ${fmtDur(shot.s)}–${fmtDur(shot.e)}`;
  for (const key of ['x', 'y', 'zoom']) $(`ed-shot-${key}`).value = saved?.[key] ?? (key === 'zoom' ? 1 : 0.5);
}

function setShotFraming(reset) {
  const shot = currentShot();
  if (!shot || shot.e <= shot.s) return;
  const options = framingSettings();
  const shots = (options.shots || []).filter((item) => item.s !== shot.s || item.e !== shot.e);
  if (!reset && shots.length >= 150) return toast('Maksimal 150 override shot.', true);
  if (!reset) shots.push({ s: shot.s, e: shot.e, x: Number($('ed-shot-x').value),
    y: Number($('ed-shot-y').value), zoom: Number($('ed-shot-zoom').value) });
  ED.formatOptions.face916 = { ...options, shots };
  delete $('ed-shot-framing').dataset.range;
  refreshLayout();
}
$('ed-shot-apply').onclick = () => setShotFraming(false);
$('ed-shot-reset').onclick = () => setShotFraming(true);

function showFraming() {
  const blurPreset = ED.format === 'blurbg916';
  const options = framingSettings();
  const fit = blurPreset || options.mode === 'fit' || (ED.format === 'landscape' && options.mode === 'auto');
  const fill = !blurPreset && options.mode === 'fill';
  const visible = { mode: !blurPreset, x: fill, y: fill || fit, zoom: fill,
    background: fit, color: fit && options.background === 'solid', blur: fit && options.background === 'blur', dim: fit && options.background === 'blur' };
  $('ed-framing').classList.toggle('hidden', ['gaming916', 'template916'].includes(ED.format));
  for (const key of FRAMING_FIELDS) {
    $(`ed-framing-${key}`).value = options[key];
    $(`ed-framing-${key}-label`).classList.toggle('hidden', !visible[key]);
  }
}

for (const key of FRAMING_FIELDS) {
  $(`ed-framing-${key}`).addEventListener('input', (event) => {
    if (!ED.clip) return;
    const input = event.target;
    const value = input.type === 'range' ? Number(input.value) : input.value;
    ED.formatOptions[ED.format] = { ...framingSettings(), [key]: value };
    if (input.tagName === 'SELECT') showFraming();
    refreshLayout();
  });
}

function edFormatUi() {
  const f = ED.format;
  const isGaming = f === 'gaming916';
  const manual = gcIsManual();
  $('ed-split-box').classList.toggle('hidden', !isGaming);
  $('ed-gmode-box').classList.toggle('hidden', !isGaming);
  $('ed-gaming-layout').classList.toggle('hidden', !isGaming);
  $('ed-gameplay-fit').checked = !!ED.gamingCrop.gameplay_fit;
  $('ed-gaming-swap').checked = !!ED.gamingCrop.swap;
  $('ed-no-facecam').checked = ED.gamingCrop.no_facecam === 'fit';
  $('ed-no-facecam').disabled = manual;
  $('ed-crop-box').classList.toggle('hidden', !manual);
  $('ed-split-val').textContent = `${$('ed-split').value}%`;
  $('ed-template-panel').classList.toggle('hidden', f !== 'template916');
  if (f === 'template916') loadBrand();
  $('ed-face').disabled = !['face916', 'square', 'gaming916'].includes(f) || manual;
  const isFace = f === 'face916';
  $('ed-split-screen-row').classList.toggle('hidden', !isFace);
  $('ed-split-screen-hint').classList.toggle('hidden', !isFace);
  $('ed-split-screen').checked = framingSettings().split_screen !== false;
  $('ed-stage-hint').textContent = manual
    ? 'Preview langsung sesuai area Facecam (atas) dan Gameplay (bawah) yang kamu pilih.'
    : 'Preview memakai video sumber dengan crop tengah. Posisi wajah dan layout 2 orang terlihat di hasil render.';
  edStageShape();
  showFraming();
  refreshLayout();
  edHookUi();
  if (manual) gcRenderBoxes();
  drawOverlay();
}
$('ed-split').addEventListener('input', edFormatUi);
$('ed-face').addEventListener('change', edFormatUi);
$('ed-split-screen').addEventListener('change', () => {
  if (!ED.clip || ED.format !== 'face916') return;
  ED.formatOptions.face916 = { ...framingSettings(), split_screen: $('ed-split-screen').checked };
  refreshLayout();
});

// ---------- Template Frame: kontrol panel ----------

$('ed-tpl').addEventListener('change', () => {
  saveTplOpts({ template_id: $('ed-tpl').value || null });
  refreshLayout();
});
$('ed-tpl-y').addEventListener('input', () => {
  saveTplOpts({ y: Number($('ed-tpl-y').value) });
  refreshLayout();
});
$('ed-tpl-upload').onclick = async () => {
  try {
    const picked = await pickAssetPath();
    if (!picked) return;
    const r = await api('/brand/templates', { method: 'POST', body: { path: picked.path, name: picked.name } });
    ED.brand.loaded = false;
    await loadBrand();
    saveTplOpts({ template_id: r.template.id });
    refreshLayout();
    toast('Template background disimpan.');
  } catch (e) { toast(e.message, true); }
};
$('ed-tpl-del').onclick = async () => {
  const id = $('ed-tpl').value;
  if (!id) return toast('Pilih template dulu.', true);
  const row = ED.brand.templates.find((t) => t.id === id);
  if (row?.builtin) return toast('Template bawaan tidak bisa dihapus.', true);
  try {
    await api(`/brand/templates/${id}`, { method: 'DELETE' });
    ED.brand.loaded = false;
    saveTplOpts({ template_id: null });
    await loadBrand();
    refreshLayout();
    toast('Template dihapus.');
  } catch (e) { toast(e.message, true); }
};
$('ed-preset').addEventListener('change', () => {
  saveTplOpts({ preset_id: $('ed-preset').value || null });
  syncPresetForm();
  refreshLayout();
});
$('ed-preset-new').onclick = async () => {
  try {
    const r = await api('/brand/presets', { method: 'POST', body: {} });
    ED.brand.loaded = false;
    await loadBrand();
    saveTplOpts({ preset_id: r.preset.id });
    fillBrandUi();
    $('ed-preset-name').focus();
    toast('Preset baru dibuat — isi lalu Simpan Preset.');
  } catch (e) { toast(e.message, true); }
};
$('ed-preset-del').onclick = async () => {
  const id = $('ed-preset').value;
  if (!id) return toast('Pilih preset dulu.', true);
  try {
    await api(`/brand/presets/${id}`, { method: 'DELETE' });
    ED.brand.loaded = false;
    saveTplOpts({ preset_id: null });
    await loadBrand();
    refreshLayout();
    toast('Preset dihapus.');
  } catch (e) { toast(e.message, true); }
};
$('ed-preset-save').onclick = async () => {
  const id = $('ed-preset').value;
  const channel = $('ed-preset-name').value.trim();
  const cur = ED.brand.presets.find((p) => p.id === id);
  const body = { name: channel || cur?.name || '', channel_name: channel,
    source_text: $('ed-preset-source').value };
  try {
    if (!id) return toast('Buat preset dulu dengan "+ Tambah Baru".', true);
    await api(`/brand/presets/${id}`, { method: 'PUT', body });
    ED.brand.loaded = false;
    await loadBrand();
    refreshLayout();
    $('ed-preset-st').textContent = 'Preset tersimpan.';
    toast('Preset channel tersimpan.');
  } catch (e) { toast(e.message, true); }
};
$('ed-tpl-title').addEventListener('input', (e) => {
  saveTplOpts({ title: e.target.value });
  refreshLayout();
});
$('ed-tpl-source').addEventListener('input', (e) => {
  saveTplOpts({ source: e.target.value });
  refreshLayout();
});
$('ed-tpl-font').addEventListener('change', (e) => {
  saveTplOpts({ title_font: e.target.value });
  refreshLayout();
});
$('ed-tpl-tcolor').addEventListener('input', (e) => {
  saveTplOpts({ title_color: e.target.value });
  refreshLayout();
});
$('ed-tpl-bcolor').addEventListener('input', (e) => {
  const box = e.target.value;
  const tc = contrastColor(box);               // auto-kontras luminance
  $('ed-tpl-tcolor').value = tc;
  saveTplOpts({ box_color: box, title_color: tc });
  refreshLayout();
});
for (const [id, key] of [['ed-gameplay-fit', 'gameplay_fit'], ['ed-gaming-swap', 'swap'], ['ed-no-facecam', 'no_facecam']]) {
  $(id).addEventListener('change', () => {
    ED.gamingCrop[key] = $(id).checked ? (key === 'no_facecam' ? 'fit' : true) : false;
    edFormatUi();
  });
}
$('ed-hook-clip').addEventListener('change', () => { refreshLayout(); edRefreshWords(); });
$('ed-peak').addEventListener('input', () => {
  ED.peak = Number($('ed-peak').value);
  refreshLayout();
  edRefreshWords();
});

function drawOverlay() {
  if (!ED.clip || !$('view-editor').classList.contains('on')) return;
  gcDrawCanvases();
  showShotFraming();
  const st = edStyle();
  if (!st) return;
  const t = edRel();
  const dur = edTotalDur();
  const stage = $('ed-stage');
  const H = stage.clientHeight;
  const land = ED.format === 'landscape';
  const px = st.font_size * (land ? 0.75 * H / 1080 : H / 1920);
  const cap = $('ed-ov-cap');
  cap.innerHTML = '';
  let y = st.position_y;
  if (ED.format === 'template916') y = Math.max(0.45, y - 0.04);  // samakan backend: subtitle naik ±4%
  if (currentShot()?.kind === 'dual') y = 0.5;
  if (ED.format === 'gaming916') {
    const shot = currentShot();
    if (gcIsManual()) y = ED.gamingCrop.swap ? 1 - gcSplit() : gcSplit();
    else if (shot?.kind === 'gaming') y = shot.top / currentLayout.height;
  }
  cap.style.top = `${y * 100}%`;
  if ($('ed-subs').checked) {
    const groups = groupWords(edActiveWords().filter(w => w.seg === ED.curSeg),
      Math.max(3, Math.min(6, st.words_per_line || 4)), 64);
    const stageW = stage.clientWidth || 1;
    for (let gi = 0; gi < groups.length; gi++) {
      const g = groups[gi];
      const nxt = gi + 1 < groups.length ? groups[gi + 1][0].s : (ED.timeline[ED.curSeg + 1]?.offset ?? dur);
      const hold = Math.min(nxt, g[g.length - 1].e + 0.4);
      if (t < g[0].s || t >= hold) continue;
      let active = 0;
      for (let k = 0; k < g.length; k++) if (t >= g[k].s) active = k;
      const tpl = st.template || '';
      const texts = g.map((w) => st.uppercase ? w.t.toUpperCase() : w.t);
      const breaks = capBreaks(texts);
      // font menyusut otomatis bila baris terpanjang > 84% lebar (sama dgn backend)
      const lens = [];
      let curLen = 0;
      texts.forEach((tx, i) => {
        if (breaks.has(i)) { lens.push(curLen); curLen = 0; }
        curLen += tx.length + (curLen ? 1 : 0);
      });
      lens.push(curLen);
      const maxlen = Math.max(...lens, 1);
      const estW = maxlen * px * 0.55;
      const avail = stageW * 0.84;
      const fscale = estW <= avail ? 1 : Math.max(0.55, avail / estW);
      const effPx = px * fscale;
      const lineOf = [];
      let li = 0;
      texts.forEach((tx, i) => { if (breaks.has(i)) li++; lineOf.push(li); });
      const nLines = Math.max(...lineOf) + 1;
      const o = Math.max(0, st.outline_px * (land ? 0.75 * H / 1080 : H / 1920));
      for (let L = 0; L < nLines; L++) {
        const line = el('div');
        Object.assign(line.style, {
          fontFamily: `"${st.font_family}"`, fontSize: `${effPx}px`, fontWeight: st.bold ? '700' : '400',
          color: st.color, textAlign: 'center',
        });
        if (st.box) {
          const bg = tpl === 'berita' ? 'rgba(0,0,0,0.8)' : st.outline_color;
          Object.assign(line.style, { background: bg, padding: `${o * 0.6}px ${o}px`, boxDecorationBreak: 'clone', display: 'inline-block' });
        } else if (o > 0) {
          line.style.webkitTextStroke = `${o * 2}px ${st.outline_color}`;
          line.style.paintOrder = 'stroke fill';
        }
        g.forEach((w, k) => {
          if (lineOf[k] !== L) return;
          // karaoke: semua kata yang sudah "ternyanyi" berwarna sorotan (\k sweep)
          const sung = tpl === 'karaoke' ? k <= active : k === active;
          const sp = el('span', { style: `color:${sung ? st.highlight_color : st.color}` }, texts[k]);
          if (k === active && tpl === 'bounce') {
            Object.assign(sp.style, { display: 'inline-block', transform: 'scale(1.3)', transition: 'transform .08s' });
          } else if (k === active && tpl === 'comic') {
            Object.assign(sp.style, { display: 'inline-block', transform: 'rotate(-4deg) scale(1.12)', transition: 'transform .08s' });
          }
          line.append(sp, k < g.length - 1 && lineOf[k + 1] === L ? ' ' : '');
        });
        cap.append(line);
      }
      break;
    }
  }
  const ti = $('ed-ov-title');
  const showTitle = $('ed-title-ov').checked && t < 3 && $('ed-title').value.trim();
  ti.classList.toggle('hidden', !showTitle);
  if (showTitle) {
    ti.innerHTML = '';
    ti.style.top = `${(ED.format === 'gaming916' ? 0.06 : 0.10) * 100}%`;
    const sp = el('span', {}, $('ed-title').value.trim());
    sp.style.fontSize = `${76 * (land ? 0.75 * H / 1080 : H / 1920)}px`;
    ti.append(sp);
  }
  $('ed-seek').value = t.toFixed(2);
  $('ed-time').textContent = `${fmtDur(t)} / ${fmtDur(dur)}`;
  tlUpdatePlayhead();
  document.querySelectorAll('#ed-words input').forEach((inp) => {
    inp.classList.toggle('now', t >= Number(inp.dataset.s) && t < Number(inp.dataset.e));
  });
  if (edIsCompiled()) {
    document.querySelectorAll('#ed-segs-list .seg-item').forEach((row, i) => {
      row.classList.toggle('now', edSegmentIndex(i) === ED.curSeg);
    });
  }
}

function edLoop() {
  const v = $('ed-video');
  const sg = ED.timeline[ED.curSeg];
  if (sg && !v.seeking && v.currentTime >= sg.e) edAdvance();
  drawOverlay();
  if (!v.paused) ED.raf = requestAnimationFrame(edLoop);
}

function edAdvance() {
  const v = $('ed-video');
  const next = ED.curSeg + 1;
  const finished = next >= ED.timeline.length;
  if (finished) v.pause();
  ED.curSeg = finished ? 0 : next;
  v.currentTime = ED.timeline[ED.curSeg].s;
  if (!finished && v.paused) v.play().catch(() => {});
}

$('ed-video').addEventListener('ended', () => {
  if (ED.timeline.length && $('ed-video').ended) edAdvance();
});
$('ed-play').onclick = () => {
  const v = $('ed-video');
  const sg = ED.timeline[ED.curSeg];
  if (!sg) return;
  if (v.paused) {
    if (v.currentTime < sg.s || v.currentTime >= sg.e) v.currentTime = sg.s;
    v.play().catch(() => {});
  } else v.pause();
};
$('ed-video').addEventListener('play', () => {
  $('ed-play').textContent = 'Jeda';
  if ($('tl-play')) $('tl-play').textContent = '⏸ Jeda';
  ED.raf = requestAnimationFrame(edLoop);
});
$('ed-video').addEventListener('pause', () => {
  $('ed-play').textContent = 'Putar';
  if ($('tl-play')) $('tl-play').textContent = '▶ Putar';
  cancelAnimationFrame(ED.raf);
  drawOverlay();
});
$('ed-video').addEventListener('seeked', drawOverlay);
$('ed-seek').addEventListener('input', () => {
  const m = edMapRelToSrc(Number($('ed-seek').value));
  if (!m) return;
  ED.curSeg = m.segIdx;
  $('ed-video').currentTime = m.srcT;
});
['ed-title', 'ed-title-ov', 'ed-subs'].forEach((id) => $(id).addEventListener('input', drawOverlay));
window.addEventListener('resize', () => { gcRenderBoxes(); tlRender(false); drawOverlay(); drawUniPreview(); });

function renderWords() {
  const box = $('ed-words');
  box.innerHTML = '';
  for (const w of ED.words) {
    const val = ED.overrides[w.i] ?? w.orig;
    const inp = el('input', { value: val, placeholder: w.orig, 'data-i': w.i, 'data-s': w.s, 'data-e': w.e, 'aria-label': `Kata ${w.orig}`, title: `Asli: ${w.orig}` });
    const fit = () => { inp.style.width = `calc(${Math.max(3, (inp.value || w.orig).length + 1)}ch + 14px)`; };
    const mark = () => {
      const v = inp.value;
      inp.classList.toggle('edited', v.trim() !== '' && v !== w.orig);
      inp.classList.toggle('deleted', v.trim() === '');
    };
    inp.addEventListener('focus', () => {
      if (w.seg != null) ED.curSeg = w.seg;
      $('ed-video').currentTime = w.src_s;
    });
    inp.addEventListener('input', () => {
      if (inp.value === w.orig) delete ED.overrides[w.i];
      else ED.overrides[w.i] = inp.value;
      fit(); mark();
      for (const copy of box.querySelectorAll(`input[data-i="${w.i}"]`)) {
        copy.value = inp.value;
        copy.style.width = inp.style.width;
        copy.classList.toggle('edited', inp.classList.contains('edited'));
        copy.classList.toggle('deleted', inp.classList.contains('deleted'));
      }
      tlRenderCaps();
      drawOverlay();
    });
    fit(); mark();
    box.append(inp);
  }
  tlRenderCaps();
}
$('ed-reset').onclick = () => { ED.overrides = {}; renderWords(); drawOverlay(); };
$('ed-tr-btn').onclick = async () => {
  if (!ED.clip) return;
  const lang = $('ed-tr-lang').value;
  const langName = $('ed-tr-lang').selectedOptions[0].textContent;
  const b = $('ed-tr-btn');
  b.disabled = true;
  b.textContent = 'Menerjemahkan…';
  try {
    const body = { target_lang: lang, translate_title: true };
    if (edIsCompiled()) body.segments = ED.segments;
    else { body.start_s = ED.start_s; body.end_s = ED.end_s; }
    const r = await api(`/clips/${ED.clip.id}/translate`, { method: 'POST', body });
    ED.trLang = lang;
    const ov = r.overrides || {};
    for (const [k, v] of Object.entries(ov)) ED.overrides[k] = v;
    if (r.hook_title) $('ed-title').value = r.hook_title;
    renderWords();
    drawOverlay();
    toast(`Subtitle diterjemahkan ke ${langName}. Cek teks lalu klik Simpan & render.`);
  } catch (e) {
    toast(e.message, true);
  }
  b.disabled = false;
  b.textContent = 'Terjemahkan AI';
};

// Preview visual tiap preset subtitle (16 gaya ala CapCut Dasar)
const SUB_PREVIEW = {
  'builtin-sinema': '<span class="spv"><b class="sp-sn">The quick brown</b></span>',
  'builtin-sorotkata': '<span class="spv"><b class="sp-sk">the <i>quick</i> brown</b></span>',
  'builtin-kotak': '<span class="spv"><b class="sp-kb">The quick brown</b></span>',
  'builtin-tebalkontras': '<span class="spv"><b class="sp-tk">The quick brown</b></span>',
  'builtin-piramide': '<span class="spv"><i>THE QUICK</i><b>BROWN FOX</b></span>',
  'builtin-rounded': '<span class="spv"><b class="sp-rd">Rubah</b></span>',
  'builtin-stikerpop': '<span class="spv"><b class="sp-pop">YANG</b></span>',
  'builtin-klasik': '<span class="spv"><b class="sp-kl">BROWN FOX</b></span>',
  'builtin-kuning': '<span class="spv"><b class="sp-kn">THE QUICK BROWN</b></span>',
  'builtin-duabaris': '<span class="spv"><i>THE QUICK</i><b>BROWN FOX</b></span>',
  'builtin-narasi': '<span class="spv"><i class="sp-nr">The quick brown fox</i></span>',
  'builtin-miring': '<span class="spv"><b class="sp-mr">THE QUICK BROWN</b></span>',
  'builtin-sorot': '<span class="spv"><i class="sp-sr">the <u>quick</u> brown</i></span>',
  'builtin-miringtebal': '<span class="spv"><b class="sp-mt">THE QUICK</b></span>',
  'builtin-stikerhitam': '<span class="spv"><b class="sp-sh">QUICK</b></span>',
  'builtin-hollow': '<span class="spv"><b class="sp-ho">BROWN FOX</b></span>',
  'builtin-miringoutline': '<span class="spv"><b class="sp-mo">THE QUICK</b></span>',
  'builtin-sentence': '<span class="spv"><i class="sp-se">The quick brown fox</i></span>',
  'builtin-poster': '<span class="spv"><b class="sp-pt1">THE QUICK</b><b class="sp-pt2">BROWN FOX</b></span>',
  'builtin-kapsul': '<span class="spv"><b class="sp-kp">THE QUICK</b></span>',
};

function presetButton(st, on, onPick) {
  let sample;
  if (SUB_PREVIEW[st.id]) {
    sample = el('span', { class: 'spv-wrap' });
    sample.innerHTML = SUB_PREVIEW[st.id];
  } else {
    sample = el('span', {}, st.uppercase ? 'KATA ' : 'Kata ', el('span', { style: `color:${st.highlight_color}` }, st.uppercase ? 'AKTIF' : 'aktif'));
    ensureFont(st.font_family);
    Object.assign(sample.style, { fontFamily: `"${st.font_family}"`, fontSize: '17px', color: st.color });
    if (st.glow_color) {
      // halo glow ala preset CapCut (Putih Glow / Neon Cyan)
      sample.style.textShadow = `0 0 4px ${st.glow_color}, 0 0 8px ${st.glow_color}`;
    }
    if (st.box) {
      // template 'berita' = kotak hitam semi-transparan (sama dgn BorderStyle 3 backend)
      const bg = st.template === 'berita' ? 'rgba(0,0,0,.78)' : st.outline_color;
      Object.assign(sample.style, { background: bg, padding: '2px 6px', borderRadius: '4px' });
    } else {
      sample.style.webkitTextStroke = `3px ${st.outline_color}`;
      sample.style.paintOrder = 'stroke fill';
    }
  }
  return el('button', { class: on ? 'on' : '', role: 'radio', 'aria-checked': String(on), onclick: onPick },
    sample, el('span', { class: 'nm' }, st.name));
}

function renderCreatePresets() {
  const box = $('create-presets');
  box.innerHTML = '';
  for (const st of STYLES.filter((x) => x.id !== '__draft' && !/^Edit \d{1,2}[:.]\d{2}/.test(x.name || ''))) {
    box.append(presetButton(st, st.id === createStyleId, () => { createStyleId = st.id; renderCreatePresets(); }));
  }
}

function renderPresets() {
  const box = $('ed-presets');
  box.innerHTML = '';
  for (const st of STYLES.filter((x) => x.id !== '__draft' && !/^Edit \d{1,2}[:.]\d{2}/.test(x.name || ''))) {
    const b = presetButton(st, st.id === ED.styleId, () => { ED.styleId = st.id; renderPresets(); fillCustomForm(st); drawOverlay(); });
    if (!st.builtin) {
      b.append(el('span', {
        class: 'del', title: 'Hapus preset', role: 'button',
        onclick: async (ev) => {
          ev.stopPropagation();
          if (!confirm(`Hapus preset "${st.name}"?`)) return;
          try { await api(`/caption-styles/${st.id}`, { method: 'DELETE' }); await loadStyles(); if (ED.styleId === st.id) ED.styleId = STYLES[0].id; renderPresets(); drawOverlay(); } catch (e) { toast(e.message, true); }
        },
      }, '×'));
    }
    box.append(b);
  }
}

function fillCustomForm(st) {
  if (!st) return;
  const f = $('cs-font');
  f.innerHTML = '';
  FONTS.forEach((n) => f.append(el('option', { value: n, selected: n === st.font_family }, n)));
  $('cs-size').value = st.font_size;
  $('cs-color').value = st.color.toLowerCase();
  $('cs-hi').value = st.highlight_color.toLowerCase();
  $('cs-outline').value = st.outline_color.toLowerCase();
  $('cs-opx').value = st.outline_px;
  $('cs-wpl').value = st.words_per_line;
  $('cs-pos').value = Math.round(st.position_y * 100);
  $('cs-upper').checked = !!st.uppercase;
  $('cs-box').checked = !!st.box;
  $('cs-name').value = '';
}

function customFromForm() {
  return {
    font_family: $('cs-font').value, font_size: Number($('cs-size').value),
    color: $('cs-color').value.toUpperCase(), highlight_color: $('cs-hi').value.toUpperCase(),
    outline_color: $('cs-outline').value.toUpperCase(), outline_px: Number($('cs-opx').value),
    words_per_line: Number($('cs-wpl').value), position_y: Number($('cs-pos').value) / 100,
    uppercase: $('cs-upper').checked ? 1 : 0, box: $('cs-box').checked ? 1 : 0, bold: 0,
    template: edStyle().template || '',
  };
}
// edit form = preview langsung (sementara, belum disimpan)
['cs-font', 'cs-size', 'cs-color', 'cs-hi', 'cs-outline', 'cs-opx', 'cs-wpl', 'cs-pos', 'cs-upper', 'cs-box'].forEach((id) =>
  $(id).addEventListener('input', () => {
    const tmp = { ...edStyle(), ...customFromForm(), id: '__draft', name: 'draft' };
    ensureFont(tmp.font_family);
    STYLES = STYLES.filter((x) => x.id !== '__draft').concat(tmp);
    ED.prevStyle = ED.styleId === '__draft' ? ED.prevStyle : ED.styleId;
    ED.styleId = '__draft';
    drawOverlay();
  }));
$('cs-save').onclick = async () => {
  const name = $('cs-name').value.trim();
  if (!name) return toast('Isi nama preset dulu.', true);
  try {
    const st = await api('/caption-styles', { method: 'POST', body: { name, ...customFromForm() } });
    await loadStyles();
    ED.styleId = st.id;
    renderPresets();
    drawOverlay();
    toast(`Preset "${name}" disimpan.`);
  } catch (e) { toast(e.message, true); }
};

$('ed-regen').onclick = async () => {
  const b = $('ed-regen');
  b.disabled = true; b.textContent = 'Membuat…';
  try {
    const r = await api(`/clips/${ED.clip.id}/regenerate-title`, { method: 'POST', body: {} });
    const box = $('ed-titles');
    box.innerHTML = '';
    r.titles.forEach((t) => box.append(el('button', { class: 'sm', onclick: () => { $('ed-title').value = t; drawOverlay(); } }, t)));
  } catch (e) { toast(e.message, true); }
  b.disabled = false; b.textContent = 'Buat ulang dengan AI';
};

let frameRevision = 0;

function closeRenderedFrame() {
  frameRevision++;
  const img = $('ed-frame');
  if (img.getAttribute('src')) URL.revokeObjectURL(img.src);
  img.removeAttribute('src');
  $('ed-frame-result').classList.add('hidden');
  $('ed-close-frame').classList.add('hidden');
}
$('ed-close-frame').onclick = closeRenderedFrame;
// Simulasi UI Reels/Shorts/TikTok — HANYA di live preview (DOM overlay,
// tidak pernah ikut ter-render ke file video FFmpeg).
const SAFE_SVG = {
  heart: '<svg viewBox="0 0 24 24"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg>',
  chat: '<svg viewBox="0 0 24 24"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>',
  share: '<svg viewBox="0 0 24 24"><path d="M22 2L11 13"/><path d="M22 2l-7 20-4-9-9-4 20-7z"/></svg>',
  save: '<svg viewBox="0 0 24 24"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>',
};
function ensureSafeUi() {
  const box = $('ed-safe-area');
  if (!box || box.dataset.built) return;
  box.dataset.built = '1';
  const item = (icon, count) =>
    `<div class="sui-item">${SAFE_SVG[icon]}<span>${count}</span></div>`;
  box.innerHTML = `
    <div class="safeui-guide safe"></div>
    <div class="safeui-guide botline"></div>
    <div class="safeui-rail">
      ${item('heart', '12,4rb')}${item('chat', '318')}${item('share', '1,2rb')}${item('save', '9,8rb')}
    </div>
    <div class="safeui-meta">
      <div class="sui-avatar">K</div>
      <div class="sui-user">@namakamu</div>
      <div class="sui-cap">Caption video kamu tampil di sini — dua baris teks abu-abu khas reels.</div>
      <div class="sui-cap2">…lagu asli · audio</div>
      <div class="sui-comment">Tambahkan komentar...</div>
    </div>`;
}
$('ed-show-safe-area').addEventListener('change', (event) => {
  if (event.target.checked) ensureSafeUi();
  $('ed-safe-area').classList.toggle('hidden', !event.target.checked);
});
$('view-editor').addEventListener('input', closeRenderedFrame);

$('ed-check-frame').onclick = async () => {
  if (!ED.clip || ED.styleId === '__draft') return toast('Pilih preset caption yang tersimpan.', true);
  closeRenderedFrame();
  const revision = frameRevision;
  const button = $('ed-check-frame');
  const draft = edPayload();
  button.disabled = true;
  try {
    const result = await fetch(B.url + `/clips/${ED.clip.id}/preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Klipku-Token': B.token },
      body: JSON.stringify({ ...draft, timestamp: edRel() }),
    });
    if (!result.ok) throw new Error((await result.json()).detail);
    const image = await result.blob();
    if (revision !== frameRevision) return;
    $('ed-frame').src = URL.createObjectURL(image);
    $('ed-frame-msg').textContent = result.headers.get('X-Klipku-Provisional') === 'true'
      ? 'Framing sementara. Analisis wajah belum tersedia untuk potongan ini.'
      : 'Frame FFmpeg dengan caption dan watermark.';
    $('ed-frame-result').classList.remove('hidden');
    $('ed-close-frame').classList.remove('hidden');
  } catch (err) {
    if (revision === frameRevision) toast(err.message, true);
  } finally {
    button.disabled = false;
  }
};

function edPayload() {
  if (gcIsManual()) gcEnsureBoxes();
  return {
    hook_title: $('ed-title').value, title_overlay: $('ed-title-ov').checked, subtitle_on: $('ed-subs').checked,
    caption_style_id: ED.styleId, caption_overrides: ED.overrides, sub_lang: ED.trLang || null,
    format: ED.format, face_tracking: $('ed-face').checked, gaming_split: gcSplit(), gaming_crop: ED.gamingCrop,
    hook_clip_on: $('ed-hook-clip').checked, peak_s: ED.peak, format_options: ED.formatOptions,
    start_s: ED.start_s, end_s: ED.end_s,
    segments: edIsCompiled() ? ED.segments : [],
  };
}

async function edSave(render) {
  if (ED.styleId === '__draft') return toast('Simpan preset baru dulu, atau pilih salah satu preset.', true);
  const payload = edPayload();
  try {
    await api(`/clips/${ED.clip.id}`, { method: 'PATCH', body: payload });
    if (render) {
      await api(`/clips/${ED.clip.id}/render`, { method: 'POST' });
      toast(`Klip #${ED.clip.rank} masuk antrian render.`);
      pollActive();
      openSession(ED.clip.session_id);
    } else if (render === false) toast('Tersimpan.');
    return true;
  } catch (e) { toast(e.message, true); }
}
$('ed-save').onclick = () => edSave(false);
$('ed-render').onclick = () => edSave(true);
$('ed-back').onclick = () => openSession(ED.clip.session_id);

// ---------- Pengaturan: transkrip offline ----------

let modelTimer = null;
function fillTranscribe(st) {
  $('tr-mode').value = ['groq', 'offline'].includes(st.transcribe_mode) ? st.transcribe_mode : 'groq';
  const sel = $('tr-model');
  sel.innerHTML = '';
  Object.entries(st.whisper).forEach(([k, m]) => sel.append(el('option', { value: k, selected: k === st.whisper_model }, m.label)));
  renderModels(st.whisper);
}

function renderModels(ws) {
  const box = $('tr-models');
  box.innerHTML = '';
  let busy = false;
  for (const [k, m] of Object.entries(ws)) {
    let right;
    if (m.installed) {
      right = el('span', { class: 'row' }, el('span', { class: 'ok' }, 'terpasang'),
        el('button', { class: 'ghost sm', onclick: async () => {
          if (!confirm(`Hapus model ${m.label}?`)) return;
          renderModels(await api(`/models/whisper/${k}`, { method: 'DELETE' }));
        } }, 'Hapus'));
    } else if (m.downloading) {
      busy = true;
      const bar = el('span', { class: 'meter' }, el('span', { style: `width:${m.pct}%` }));
      right = el('span', { class: 'row' }, bar, el('span', { class: 'hint' }, `${m.pct}%`));
    } else {
      right = el('span', { class: 'row' }, m.error ? el('span', { class: 'bad hint' }, m.error) : null,
        el('button', { class: 'ghost sm', onclick: async () => {
          renderModels(await api(`/models/whisper/${k}/download`, { method: 'POST' }));
        } }, 'Unduh'));
    }
    box.append(el('div', { class: 'model' }, el('span', { class: 'nm' }, m.label), right));
  }
  clearTimeout(modelTimer);
  if (busy) modelTimer = setTimeout(async () => renderModels(await api('/models/whisper')), 1500);
}

$('tr-mode').addEventListener('change', async () => {
  const mode = $('tr-mode').value;
  const st = await api('/settings', { method: 'PUT', body: { transcribe_mode: mode } });
  let warn = null;
  if (mode === 'offline' && !st.settings.whisper[st.settings.whisper_model].installed) {
    warn = 'Mode offline aktif. Unduh modelnya dulu sebelum Run pipeline.';
  } else if (mode === 'groq' && !st.keys.groq) {
    warn = 'API key Groq belum diisi — isi dulu di bagian API key di atas.';
  }
  toast(warn || 'Mode transkrip disimpan.');
  refreshRunNote();
});
$('tr-model').addEventListener('change', async () => {
  await api('/settings', { method: 'PUT', body: { whisper_model: $('tr-model').value } });
  toast('Model offline dipilih.');
  refreshRunNote();
});

// ---------- Font kustom (custom_fonts/) ----------

async function pickFontFiles() {
  if (isWeb) {
    const files = await pickBrowserFiles('.ttf,.otf');
    const paths = [];
    for (const f of files) paths.push((await uploadFile('font', f)).path);
    return paths;
  }
  return (await K.pickFonts()) || [];
}

async function uploadFonts(paths) {
  if (!paths.length) return;
  const r = await api('/fonts/custom', { method: 'POST', body: { paths } });
  if (r.errors?.length) toast(r.errors.join(' · '), true);
  await loadStyles();
  if ($('view-editor')?.classList.contains('on') && edStyle()) fillCustomForm(edStyle());
  renderCustomFonts();
  toast(`${r.imported.length} font ditambahkan — langsung muncul di pilihan font.`);
}

async function renderCustomFonts() {
  const box = $('set-font-list');
  if (!box) return;
  try {
    const r = await api('/fonts/custom');
    box.replaceChildren(...(r.fonts || []).map((f) => el('div', { class: 'font-row' },
      el('span', { class: 'font-name' }, f.family),
      el('span', { class: 'hint' }, f.file),
      el('button', { class: 'ghost xs', 'data-del-font': f.file, onclick: async (ev) => {
        try {
          await api(`/fonts/custom/${encodeURIComponent(ev.target.dataset.delFont)}`, { method: 'DELETE' });
          await loadStyles();
          if ($('view-editor')?.classList.contains('on') && edStyle()) fillCustomForm(edStyle());
          renderCustomFonts();
          toast('Font dihapus.');
        } catch (e) { toast(e.message, true); }
      } }, 'Hapus'))));
    if (!(r.fonts || []).length) box.replaceChildren(el('span', { class: 'hint' }, 'Belum ada font kustom.'));
  } catch (e) { box.replaceChildren(el('span', { class: 'hint' }, e.message)); }
}

$('set-font-add').onclick = async () => {
  try {
    const paths = await pickFontFiles();
    if (!paths.length) return;
    await uploadFonts(paths);
  } catch (e) { toast(e.message, true); }
};
$('cs-font-add').onclick = async () => {
  try {
    const paths = await pickFontFiles();
    if (!paths.length) return;
    await uploadFonts(paths);
  } catch (e) { toast(e.message, true); }
};

// ---------- Pengaturan: Cookies YouTube ----------

function renderCookiesFileStatus(cf) {
  const info = cf || { exists: false, entries: 0, yt_entries: 0 };
  const st = $('ck-file-st');
  const del = $('ck-del');
  if (info.exists) {
    st.textContent = info.yt_entries
      ? `Tersimpan (${info.yt_entries} cookies YouTube/Google)`
      : `Tersimpan (${info.entries} baris · belum ada youtube.com)`;
    st.className = info.yt_entries ? 'ok' : 'warn';
    del.classList.remove('hidden');
  } else {
    st.textContent = 'Belum ada file';
    st.className = 'hint';
    del.classList.add('hidden');
  }
}

function ckUi() {
  const mode = $('ck-mode').value;
  document.querySelectorAll('.ck-file').forEach((e) => e.classList.toggle('hidden', mode !== 'file'));
  document.querySelectorAll('.ck-browser').forEach((e) => e.classList.toggle('hidden', mode !== 'browser'));
}

function fillCookies(st) {
  $('ck-mode').value = st.cookies_mode || 'off';
  $('ck-browser').value = st.cookies_browser || 'firefox';
  renderCookiesFileStatus(st.cookies_file);
  $('ck-test-st').textContent = '';
  $('ck-test-st').className = 'hint';
  ckUi();
}

$('ck-mode').addEventListener('change', async () => {
  ckUi();
  const mode = $('ck-mode').value;
  try {
    await api('/settings', { method: 'PUT', body: { cookies_mode: mode } });
    $('ck-test-st').textContent = '';
    toast(mode === 'off' ? 'Cookies YouTube dimatikan.' : 'Mode Cookies YouTube disimpan.');
  } catch (e) { toast(e.message, true); }
});

$('ck-browser').addEventListener('change', async () => {
  try {
    await api('/settings', { method: 'PUT', body: { cookies_browser: $('ck-browser').value } });
    $('ck-test-st').textContent = '';
    toast(`Browser cookies diatur ke ${$('ck-browser').selectedOptions[0].textContent}.`);
  } catch (e) { toast(e.message, true); }
});

$('ck-pick').onclick = () => {
  $('ck-file-inp').value = '';
  $('ck-file-inp').click();
};

$('ck-file-inp').addEventListener('change', async (ev) => {
  const f = ev.target.files && ev.target.files[0];
  if (!f) return;
  try {
    const content = await f.text();
    const r = await api('/settings/cookies', { method: 'PUT', body: { content } });
    $('ck-mode').value = 'file';
    ckUi();
    renderCookiesFileStatus(r.cookies_file);
    $('ck-test-st').textContent = r.message || 'Tersimpan.';
    $('ck-test-st').className = r.yt_entries > 0 ? 'ok' : 'warn';
    toast(r.yt_entries > 0 ? 'cookies.txt berhasil disimpan.' : (r.message || 'cookies.txt disimpan.'), r.yt_entries === 0);
  } catch (e) {
    toast(e.message, true);
  }
});

$('ck-del').onclick = async () => {
  if (!confirm('Hapus file cookies.txt yang tersimpan?')) return;
  try {
    const r = await api('/settings/cookies', { method: 'DELETE' });
    $('ck-mode').value = 'off';
    ckUi();
    renderCookiesFileStatus(r.cookies_file);
    $('ck-test-st').textContent = '';
    toast('File cookies.txt dihapus.');
  } catch (e) { toast(e.message, true); }
};

$('ck-test').onclick = async () => {
  const b = $('ck-test');
  const st = $('ck-test-st');
  b.disabled = true;
  st.textContent = 'Mengecek…';
  st.className = 'hint';
  try {
    const r = await api('/settings/test-cookies', { method: 'POST' });
    st.textContent = r.message || (r.ok ? 'OK' : 'Gagal');
    st.className = r.ok ? 'ok' : 'bad';
  } catch (e) {
    st.textContent = e.message;
    st.className = 'bad';
  }
  b.disabled = false;
};

// ---------- Pengaturan: yt-dlp ----------

async function loadYtdlp() {
  $('yt-ver').textContent = 'Mengecek versi…';
  try {
    const r = await api('/engine/ytdlp');
    $('yt-ver').textContent = r.latest
      ? (r.active === r.latest ? `Versi ${r.active} (terbaru)` : `Versi ${r.active}, terbaru ${r.latest}`)
      : `Versi ${r.active} (tidak bisa cek versi terbaru)`;
  } catch { $('yt-ver').textContent = 'Versi tidak diketahui'; }
}
$('yt-update').onclick = async () => {
  const b = $('yt-update');
  b.disabled = true; b.textContent = 'Mengupdate…';
  try {
    const r = await api('/engine/update-ytdlp', { method: 'POST' });
    if (!r.updated) toast(`yt-dlp sudah versi terbaru (${r.latest}).`);
    else if (confirm(`yt-dlp ${r.latest} terpasang. Buka ulang Crazy Upload sekarang supaya dipakai?`)) K.relaunch();
    else toast('Update berlaku setelah Crazy Upload dibuka ulang.');
  } catch (e) { toast(e.message, true); }
  b.disabled = false; b.textContent = 'Update yt-dlp';
  loadYtdlp();
};

// ---------- v2.0: 3 Tema (Obsidian Dark · Liquid Glass · Studio Light) & Tab Studio ----------

function applyTheme(theme, persist = false) {
  let valid = ['dark', 'glass', 'midnight', 'emerald', 'cobalt', 'crimson'].includes(theme) ? theme : 'dark';
  if (theme === 'light' || theme === 'liquid') valid = 'midnight'; // migrasi tema lama → Midnight Gold
  document.documentElement.dataset.theme = valid;
  try { localStorage.setItem('klipku_theme', valid); } catch { /* abaikan */ }
  document.querySelectorAll('#theme-switcher button, #theme-cards button').forEach((b) => {
    const on = b.dataset.theme === valid;
    b.classList.toggle('on', on);
    if (b.getAttribute('role') === 'radio') b.setAttribute('aria-checked', String(on));
  });
  if (persist && B) {
    api('/settings', { method: 'PUT', body: { theme: valid } }).catch(() => {});
  }
}

(() => {
  let saved = 'dark';
  try { saved = localStorage.getItem('klipku_theme') || 'dark'; } catch { saved = 'dark'; }
  applyTheme(saved, false);
})();

document.querySelectorAll('#theme-switcher button, #theme-cards button').forEach((btn) => {
  btn.addEventListener('click', () => {
    const t = btn.dataset.theme;
    applyTheme(t, true);
    const lbl = { dark: 'Obsidian Dark', glass: 'Glass', midnight: 'Midnight Gold', emerald: 'Emerald Slate', cobalt: 'Cyber Cobalt', crimson: 'Crimson Noir' }[t] || t;
    toast(`Tema diganti ke ${lbl}.`);
  });
});

// ---------- Generator Thumbnail ----------

const TH = { img: null, imgKey: '', seq: 0, preset: 'custom', frameT: 0 };
const TH_PRESETS = {
  podcast: { font: 'Poppins ExtraBold', size: 84, color: '#FFFFFF', hi: '#FFD400', outline: '#000000',
             opx: 7, shadow: '#000000', blur: 0, posx: 50, posy: 80, upper: 1, wpl: 4, keybox: '#E02424' },
  news: { font: 'Poppins ExtraBold', size: 76, color: '#FFFFFF', hi: '#FFD400', outline: '#000000',
          opx: 6, shadow: '#000000', blur: 8, posx: 50, posy: 80, upper: 1, wpl: 5, keybox: null },
  gaming: { font: 'Anton', size: 108, color: '#FFFFFF', hi: '#00E5FF', outline: '#140B2E',
            opx: 8, shadow: '#00E5FF', blur: 20, posx: 50, posy: 78, upper: 1, wpl: 4, keybox: null },
  minimal: { font: 'Poppins SemiBold', size: 54, color: '#F5F5F5', hi: '#FFFFFF', outline: '#000000',
             opx: 3, shadow: '#000000', blur: 0, posx: 50, posy: 68, upper: 0, wpl: 6, keybox: null },
  custom: { font: 'Poppins ExtraBold', size: 72, color: '#FFFFFF', hi: '#FFD400', outline: '#000000',
            opx: 6, shadow: '#000000', blur: 0, posx: 50, posy: 78, upper: 1, wpl: 5, keybox: null },
};
const TH_STOP = new Set(('yang dan di ke dari untuk dengan ini itu adalah pada sebagai oleh karena jika saat sudah belum tidak ada juga lebih sangat bisa akan kami kita mereka dia ia the a an to of in on for and or is are was were be been it its this that with as at by from'.split(' ')));

function thParams() {
  return {
    font: $('th-font').value || 'Poppins ExtraBold',
    size: Number($('th-size').value) || 72,
    color: ($('th-color').value || '#FFFFFF').toUpperCase(),
    hi: ($('th-hi').value || '#FFD400').toUpperCase(),
    outline: ($('th-outline').value || '#000000').toUpperCase(),
    shadow: ($('th-shadow').value || '#000000').toUpperCase(),
    opx: Number($('th-opx').value) || 0,
    blur: Number($('th-blur').value) || 0,
    posx: Number($('th-posx').value) || 50,
    posy: Number($('th-posy').value) || 78,
    upper: $('th-upper').checked,
    wpl: Number($('th-wpl').value) || 5,
    title: ($('th-title').value || '').trim(),
    keys: $('th-keys').value || '',
  };
}

function thFillFonts() {
  const f = $('th-font');
  if (!f) return;
  const cur = f.value;
  f.innerHTML = '';
  FONTS.forEach((n) => f.append(el('option', { value: n, selected: n === cur }, n)));
}

function thPresetFill(key) {
  const p = TH_PRESETS[key] || TH_PRESETS.custom;
  TH.preset = key;
  $('th-font').value = p.font;
  $('th-size').value = p.size;
  $('th-color').value = p.color.toLowerCase();
  $('th-hi').value = p.hi.toLowerCase();
  $('th-outline').value = p.outline.toLowerCase();
  $('th-shadow').value = p.shadow.toLowerCase();
  $('th-opx').value = p.opx;
  $('th-blur').value = p.blur;
  $('th-posx').value = p.posx;
  $('th-posy').value = p.posy;
  $('th-upper').checked = !!p.upper;
  $('th-wpl').value = p.wpl;
  thDraw();
}

function thClipDur() { return Math.max(0.5, edTotalDur()); }
function thClipTime() { return (Number($('th-frame').value) / 1000) * thClipDur(); }

let thFrameTimer = null;
function thFrameInput() {
  const t = thClipTime();
  $('th-frame-val').textContent = fmtDurDec(t);
  clearTimeout(thFrameTimer);
  thFrameTimer = setTimeout(thLoadFrame, 120);
}

async function thLoadFrame() {
  if (!ED.clip) return;
  const dur = thClipDur();
  const at = Math.max(0, Math.min(dur - 0.05, thClipTime()));
  const contrast = (Number($('th-contrast').value) / 100).toFixed(2);
  const sharp = (Number($('th-sharp').value) / 100).toFixed(2);
  const key = `${ED.clip.id}|${at.toFixed(2)}|${contrast}|${sharp}`;
  if (key === TH.imgKey && TH.img) { thDraw(); return; }
  const seq = ++TH.seq;
  try {
    const url = media(`/clips/${ED.clip.id}/thumb-frame?at=${at.toFixed(2)}&contrast=${contrast}&sharp=${sharp}`);
    const blob = await (await fetch(url)).blob();
    if (seq !== TH.seq) return;
    TH.img = await createImageBitmap(blob);
    TH.imgKey = key;
    thDraw();
  } catch (e) {
    if (seq === TH.seq) $('th-st').textContent = 'Frame gagal dimuat.';
  }
}

const TH_KEY_RE = /[^\p{L}\p{N}]+/gu;
function thKeywords(title, keysStr) {
  const manual = (keysStr || '').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
  if (manual.length) return new Set(manual);
  // otomatis: pilih maks 2 kata terpanjang yang bukan kata umum
  const words = title.split(/\s+/).map((w) => w.replace(TH_KEY_RE, '').toLowerCase()).filter((w) => w.length >= 4 && !TH_STOP.has(w));
  const uniq = [...new Set(words)].sort((a, b) => b.length - a.length).slice(0, 2);
  return new Set(uniq);
}

function thWrapLines(tokens, ctx, maxW, wpl) {
  const lines = [];
  let cur = [], curW = 0;
  const spW = ctx.measureText(' ').width;
  for (const tk of tokens) {
    const w = ctx.measureText(tk.text).width;
    const add = cur.length ? spW + w : w;
    if (cur.length && (curW + add > maxW || cur.length >= wpl)) {
      lines.push(cur); cur = [tk]; curW = w;
    } else { cur.push(tk); curW += add; }
  }
  if (cur.length) lines.push(cur);
  return lines;
}

function thLayout(p, ctx) {
  const W = 1280, maxW = W * 0.88;
  const title = p.upper ? p.title.toUpperCase() : p.title;
  const keys = thKeywords(title, p.keys);
  const weight = /black|bold|extrabold/i.test(p.font) ? 700 : 600;
  let size = p.size;
  let lines = null;
  const wpl = Math.max(2, p.wpl);
  for (; size >= 22; size -= 2) {
    ctx.font = `${weight} ${size}px "${p.font}"`;
    const tokens = title.split(/\s+/).filter(Boolean).map((t) => ({
      text: t, key: keys.has(t.replace(TH_KEY_RE, '').toLowerCase()),
    }));
    lines = thWrapLines(tokens, ctx, maxW, wpl);
    const widest = Math.max(...lines.map((ln) => {
      let w = 0;
      ln.forEach((tk, i) => { w += ctx.measureText(tk.text).width + (i ? ctx.measureText(' ').width : 0); });
      return w;
    }));
    if (widest <= maxW || size <= 24) break;
  }
  return { lines, size, weight };
}

// ---------- Thumbnail: rasio & layout 9:16 3-baris ----------

const TH_RATIOS = { '916': [1080, 1920], '169': [1280, 720], '11': [1080, 1080], '45': [1080, 1350] };
TH.ratio = '916';
TH.faces = { top: null, bottom: null };
TH.faceCands = [];
TH.enhance = 0;

function thSetRatio(v) {
  const dim = TH_RATIOS[v] || TH_RATIOS['916'];
  TH.ratio = TH_RATIOS[v] ? v : '916';
  const cv = $('th-canvas');
  if (cv) { cv.width = dim[0]; cv.height = dim[1]; }
  thDraw();
}

function coverDraw(ctx, img, x, y, w, h) {
  const s = Math.max(w / img.width, h / img.height);
  const dw = img.width * s, dh = img.height * s;
  ctx.drawImage(img, x + (w - dw) / 2, y + (h - dh) / 2, dw, dh);
}

function coverDrawOff(ctx, img, x, y, w, h, ox, oy) {
  const s = Math.max(w / img.width, h / img.height) * 1.12;
  const dw = img.width * s, dh = img.height * s;
  ctx.drawImage(img, x + (w - dw) / 2 + (ox || 0), y + (h - dh) / 2 + (oy || 0), dw, dh);
}

// Foto artis cover penuh (tanpa blur): gambar memenuhi zona, wajah tetap di
// tengah; zoom ekstra kecil (1.06) hanya untuk ruang geser, dan offset
// digeser clamp ke bleed nyata supaya tepi gambar tidak pernah terlihat.
function faceCoverDraw(ctx, img, x, y, w, h, ox, oy) {
  const s = Math.max(w / img.width, h / img.height) * 1.06;
  const dw = img.width * s, dh = img.height * s;
  const mx = Math.max(0, (dw - w) / 2), my = Math.max(0, (dh - h) / 2);
  const cx = Math.max(-mx, Math.min(mx, ox || 0));
  const cy = Math.max(-my, Math.min(my, oy || 0));
  ctx.drawImage(img, x + (w - dw) / 2 + cx, y + (h - dh) / 2 + cy, dw, dh);
}

function edtDirMove(what, dx, dy, rst) {
  const clamp = (v) => Math.max(-40, Math.min(40, v));
  if (what === 'subpos') {
    // posisi subtitle: hanya vertikal (▲▼), horizontal selalu tengah;
    // nilai = persen tinggi frame, clamp 10–92%
    const hid = $('edt-sub-pos');
    if (!hid) return;
    if (rst) {
      const st = STYLES.find((x) => x.id === EDT.styleId) || STYLES[0];
      hid.value = String(Math.round(((st && st.position_y) ?? 0.7) * 100));
    } else {
      hid.value = String(Math.max(10, Math.min(92, (parseInt(hid.value, 10) || 70) + dy * 2)));
    }
    edtSubPosLabel();
    edtSubPreview(); edtPreviewSync(); edtSubOptsPersist();
    return;
  }
  if (rst) {
    if (what === 'title') EDT.titlePos = { x: 0, y: 0 };
    else if (EDT.thPos[what]) EDT.thPos[what] = { x: 0, y: 0 };
  } else if (what === 'title') {
    EDT.titlePos.x = clamp(EDT.titlePos.x + dx * 4);
    EDT.titlePos.y = clamp(EDT.titlePos.y + dy * 4);
  } else if (EDT.thPos[what]) {
    EDT.thPos[what].x = clamp(EDT.thPos[what].x + dx * 4);
    EDT.thPos[what].y = clamp(EDT.thPos[what].y + dy * 4);
  } else {
    return;
  }
  edtThDraw();
  scheduleEditSave();
}

document.querySelectorAll('.ez-dirpad').forEach((pad) => {
  const what = pad.dataset.what;
  pad.querySelectorAll('button').forEach((b) => {
    const dx = Number(b.dataset.dx) || 0;
    const dy = Number(b.dataset.dy) || 0;
    const rst = b.hasAttribute('data-reset');
    let iv = null;
    const apply = () => edtDirMove(what, dx, dy, rst);
    const stop = () => { if (iv) { clearInterval(iv); iv = null; } };
    b.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      apply();
      stop();
      iv = setInterval(apply, 110);
    });
    ['pointerup', 'pointerleave', 'pointercancel', 'blur'].forEach((ev) =>
      b.addEventListener(ev, stop));
    b.addEventListener('click', (ev) => { if (ev.detail === 0) apply(); });
  });
});

async function thLoadFaces() {
  if (!ED.clip) return;
  try {
    const r = await api(`/clips/${ED.clip.id}/faces`);
    TH.faceCands = r.faces || [];
    TH.faces = { top: null, bottom: null };
    if (TH.faceCands.length) {
      await thPickFaces();
    } else {
      // fallback: pakai frame tengah untuk kedua kolom
      TH.faces.top = { t: thClipDur() * 0.3, crop: null };
      TH.faces.bottom = { t: thClipDur() * 0.7, crop: null };
      await thLoadFace('top'); await thLoadFace('bottom');
    }
    thDraw();
  } catch { /* abaikan */ }
}

async function thPickFaces() {
  const c = TH.faceCands;
  if (!c.length) return;
  // pilih 2 kandidat berbeda waktu
  const i1 = Math.floor(Math.random() * c.length);
  let i2 = (i1 + 1 + Math.floor(Math.random() * Math.max(1, c.length - 1))) % c.length;
  TH.faces.top = { ...c[i1] };
  TH.faces.bottom = { ...c[i2] };
  await Promise.all([thLoadFace('top'), thLoadFace('bottom')]);
}

async function thLoadFace(which) {
  const f = TH.faces[which];
  if (!f || !ED.clip) return;
  const at = Math.max(0, Math.min(thClipDur() - 0.05, f.t));
  let url = `/clips/${ED.clip.id}/thumb-frame?at=${at.toFixed(2)}`;
  if (f.crop) url += `&crop=${f.crop.join(',')}`;
  if (TH.enhance) url += `&enhance=1`;
  try {
    const blob = await (await fetch(media(url))).blob();
    f.img = await createImageBitmap(blob);
    thDraw();
  } catch { /* abaikan */ }
}

function thDraw916(ctx, W, H) {
  const p = thParams();
  // kolom atas 38% — wajah 1
  ctx.fillStyle = '#0B0F17'; ctx.fillRect(0, 0, W, H);
  const topH = Math.round(H * 0.38), midY = topH, midH = Math.round(H * 0.24), botY = midY + midH;
  const f1 = TH.faces.top && TH.faces.top.img;
  const f2 = TH.faces.bottom && TH.faces.bottom.img;
  if (TH.img && !f1) coverDraw(ctx, TH.img, 0, 0, W, topH);
  else if (f1) coverDraw(ctx, f1, 0, 0, W, topH);
  else ctx.fillStyle = '#111827', ctx.fillRect(0, 0, W, topH);
  // kolom tengah 24% — blok judul
  const bg = ($('th-bg') && $('th-bg').value) || '#0B0F19';
  ctx.fillStyle = bg;
  ctx.fillRect(0, midY, W, midH);
  ctx.save();
  ctx.beginPath(); ctx.rect(0, midY, W, midH); ctx.clip();
  if (p.title) {
    ensureFont(p.font);
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.lineJoin = 'round';
    // ukuran font proporsional terhadap lebar blok
    let size = Math.min(p.size * (W / 1280), midH * 0.62);
    const maxW = W * 0.9;
    const weight = /black|bold|extrabold/i.test(p.font) ? 700 : 600;
    const title = p.upper ? p.title.toUpperCase() : p.title;
    const keys = thKeywords(title, p.keys);
    let lines = null;
    for (; size >= 18; size -= 2) {
      ctx.font = `${weight} ${size}px "${p.font}"`;
      const tokens = title.split(/\s+/).filter(Boolean).map((t) => ({
        text: t, key: keys.has(t.replace(TH_KEY_RE, '').toLowerCase()),
      }));
      lines = thWrapLines(tokens, ctx, maxW, Math.max(2, Math.min(6, p.wpl)));
      const widest = Math.max(...lines.map((ln) => {
        let w = 0;
        ln.forEach((tk, i) => { w += ctx.measureText(tk.text).width + (i ? ctx.measureText(' ').width : 0); });
        return w;
      }));
      if (widest <= maxW || size <= 20) break;
    }
    const lineH = size * 1.15;
    const blockH = lines.length * lineH;
    let y = midY + (midH - blockH) / 2 + lineH / 2;
    ctx.shadowColor = p.shadow; ctx.shadowBlur = p.blur; ctx.shadowOffsetY = p.blur * 0.2;
    for (const ln of lines) {
      let total = 0;
      ln.forEach((tk, i) => { total += ctx.measureText(tk.text).width + (i ? ctx.measureText(' ').width : 0); });
      let x = W / 2 - total / 2;
      ln.forEach((tk, i) => {
        const tw = ctx.measureText(tk.text).width;
        if (p.opx > 0) {
          ctx.lineWidth = p.opx * 2; ctx.strokeStyle = p.outline;
          ctx.strokeText(tk.text, x, y);
        }
        ctx.fillStyle = tk.key ? p.hi : p.color;
        ctx.fillText(tk.text, x, y);
        x += tw + (i < ln.length - 1 ? ctx.measureText(' ').width : 0);
      });
      y += lineH;
    }
    ctx.shadowBlur = 0;
  }
  ctx.restore();
  // kolom bawah 38% — wajah 2
  const botH = H - botY;
  if (f2) coverDraw(ctx, f2, 0, botY, W, botH);
  else if (TH.img) coverDraw(ctx, TH.img, 0, botY, W, botH);
  else ctx.fillStyle = '#111827', ctx.fillRect(0, botY, W, botH);
}

function thDraw() {
  const cv = $('th-canvas');
  if (!cv || !ED.clip) return;
  // Selalu sinkronkan dimensi kanvas dengan rasio terpilih — tanpa ini
  // kanvas bisa tertinggal 1280x720 (default HTML) sehingga gambar 9:16
  // tergambar gepeng/lebar.
  const _dim = TH_RATIOS[TH.ratio] || TH_RATIOS['916'];
  if (cv.width !== _dim[0] || cv.height !== _dim[1]) { cv.width = _dim[0]; cv.height = _dim[1]; }
  const ctx = cv.getContext('2d');
  const W = cv.width, H = cv.height;
  ctx.clearRect(0, 0, W, H);
  if (TH.ratio === '916') { thDraw916(ctx, W, H); return; }
  ctx.fillStyle = '#0B0F17';
  ctx.fillRect(0, 0, W, H);
  if (TH.img) {
    const s = Math.max(W / TH.img.width, H / TH.img.height);
    const dw = TH.img.width * s, dh = TH.img.height * s;
    ctx.drawImage(TH.img, (W - dw) / 2, (H - dh) / 2, dw, dh);
  }
  const p = thParams();
  if (!p.title) return;
  ensureFont(p.font);
  const { lines, size, weight } = thLayout(p, ctx);
  if (!lines || !lines.length) return;
  const lineH = size * 1.18;
  const blockH = lines.length * lineH;
  const cx = (p.posx / 100) * W;
  const top = (p.posy / 100) * H - blockH / 2;
  const keybox = TH_PRESETS[TH.preset] ? TH_PRESETS[TH.preset].keybox : null;
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  ctx.shadowColor = p.shadow;
  ctx.shadowBlur = p.blur;
  ctx.shadowOffsetY = p.blur * 0.2;
  lines.forEach((ln, li) => {
    const y = top + li * lineH + lineH / 2;
    // lebar baris untuk centering
    let total = 0;
    ln.forEach((tk, i) => { total += ctx.measureText(tk.text).width + (i ? ctx.measureText(' ').width : 0); });
    let x = cx - total / 2;
    ln.forEach((tk, i) => {
      const tw = ctx.measureText(tk.text).width;
      const pad = size * 0.18;
      if (tk.key && keybox) {
        const bh = size * 1.12;
        ctx.save();
        ctx.shadowBlur = 0;
        ctx.fillStyle = keybox;
        ctx.beginPath();
        ctx.roundRect(x - pad * 0.7, y - bh / 2, tw + pad * 1.4, bh, size * 0.18);
        ctx.fill();
        ctx.restore();
      }
      ctx.font = `${weight} ${size}px "${p.font}"`;
      if (p.opx > 0) {
        ctx.lineWidth = p.opx * 2;
        ctx.strokeStyle = p.outline;
        ctx.strokeText(tk.text, x, y);
      }
      ctx.fillStyle = tk.key ? p.hi : p.color;
      ctx.fillText(tk.text, x, y);
      x += tw + (i < ln.length - 1 ? ctx.measureText(' ').width : 0);
    });
  });
  ctx.shadowBlur = 0;
}

function thDownload(ext) {
  if (!ED.clip) return;
  thDraw();
  const cv = $('th-canvas');
  cv.toBlob((b) => {
    if (!b) return;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(b);
    a.download = `thumbnail-${ED.clip.id.slice(0, 6)}-${Date.now()}.${ext}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    $('th-st').textContent = `Thumbnail ${ext.toUpperCase()} diunduh.`;
  }, ext === 'jpg' ? 'image/jpeg' : 'image/png', 0.92);
}

function thInit() {
  if (!ED.clip || !$('th-canvas')) return;
  TH.img = null; TH.imgKey = ''; TH.seq++;
  TH.faces = { top: null, bottom: null }; TH.faceCands = []; TH.enhance = 0;
  thSetRatio('916');
  thFillFonts();
  $('th-title').value = ED.clip.hook_title || '';
  $('th-keys').value = '';
  $('th-frame').value = 500;
  TH.preset = 'custom';
  thPresetFill('custom');
  $('th-st').textContent = '';
  thFrameInput();
  thLoadFaces();
  thLoadAutoThumbs();
}

async function thLoadAutoThumbs() {
  const box = $('th-auto-alts');
  if (!box || !ED.clip) return;
  box.innerHTML = '<span class="hint">memuat…</span>';
  try {
    const r = await fetch(`${B.url}/clips/${ED.clip.id}/thumb-alts`, { headers: { 'X-Klipku-Token': B.token } });
    const d = await r.json().catch(() => ({}));
    const files = [...(d.alts || []), ...(d.best ? [d.best] : [])];
    if (!files.length) { box.innerHTML = '<span class="hint">Belum ada — klik "Buat Otomatis".</span>'; return; }
    box.innerHTML = '';
    files.forEach((p, i) => {
      const isBest = d.best && p === d.best;
      const w = document.createElement('div');
      w.style.cssText = 'width:120px;text-align:center;cursor:pointer';
      const img = document.createElement('img');
      img.src = media(`/img-file?path=${encodeURIComponent(p)}`);
      img.style.cssText = 'width:100%;border-radius:8px;border:2px solid ' + (isBest ? '#e8b64c' : '#333');
      const lb = document.createElement('div');
      lb.className = 'hint';
      lb.textContent = isBest ? 'Terbaik' : `Alternatif ${i + 1}`;
      w.appendChild(img); w.appendChild(lb);
      w.onclick = () => thUseAuto(p);
      box.appendChild(w);
    });
  } catch (e) { box.innerHTML = `<span class="hint">${e.message}</span>`; }
}

async function thUseAuto(path) {
  if (!ED.clip) return;
  try {
    const r = await fetch(media(`/img-file?path=${encodeURIComponent(path)}`));
    const b = await r.blob();
    const res = await fetch(`${B.url}/clips/${ED.clip.id}/thumbnail`, {
      method: 'PUT',
      headers: { 'X-Klipku-Token': B.token, 'Content-Type': 'image/jpeg' },
      body: b,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    toast('Thumbnail otomatis dipakai.');
    $('th-st').textContent = 'Thumbnail otomatis diterapkan ke klip.';
  } catch (e) { toast(e.message, true); }
}

$('th-preset').addEventListener('change', () => thPresetFill($('th-preset').value));
$('th-font').addEventListener('change', () => { ensureFont($('th-font').value); thDraw(); });
$('th-font-add').onclick = async () => {
  try {
    const paths = await pickFontFiles();
    if (paths && paths.length) { await uploadFonts(paths); thFillFonts(); }
  } catch (e) { toast(e.message, true); }
};
['th-size', 'th-wpl', 'th-color', 'th-hi', 'th-outline', 'th-shadow', 'th-opx', 'th-blur', 'th-posx', 'th-posy', 'th-upper']
  .forEach((id) => $(id).addEventListener('input', () => { if (id === 'th-font') return; thDraw(); }));
['th-title', 'th-keys'].forEach((id) => $(id).addEventListener('input', thDraw));
$('th-dl-jpg').onclick = () => thDownload('jpg');
$('th-dl-png').onclick = () => thDownload('png');

// rasio thumbnail
const thRatioChoice = choice('th-ratio', (v) => thSetRatio(v));
// acak frame wajah / percantik AI / simpan ke klip
$('th-shuffle') && ($('th-shuffle').onclick = async () => {
  if (TH.faceCands.length > 1) { await thPickFaces(); }
  else { TH.faces.top = { t: Math.random() * thClipDur(), crop: null }; TH.faces.bottom = { t: Math.random() * thClipDur(), crop: null }; await Promise.all([thLoadFace('top'), thLoadFace('bottom')]); }
  $('th-st').textContent = 'Frame wajah diacak.';
});
$('th-ai') && ($('th-ai').onclick = async () => {
  TH.enhance = TH.enhance ? 0 : 1;
  $('th-st').textContent = TH.enhance ? 'Mode percantik AI aktif — memuat ulang frame…' : 'Mode percantik nonaktif.';
  TH.imgKey = '';
  thLoadFrame();
  for (const k of ['top', 'bottom']) if (TH.faces[k]) { TH.faces[k].img = null; thLoadFace(k); }
});
$('th-save') && ($('th-save').onclick = async () => {
  if (!ED.clip) return;
  thDraw();
  const cv = $('th-canvas');
  cv.toBlob(async (b) => {
    if (!b) return toast('Gagal membuat gambar thumbnail.', true);
    try {
      const res = await fetch(`${B.url}/clips/${ED.clip.id}/thumbnail`, {
        method: 'PUT',
        headers: { 'X-Klipku-Token': B.token, 'Content-Type': 'application/octet-stream' },
        body: b,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      toast('Thumbnail disimpan ke klip.');
      $('th-st').textContent = 'Tersimpan sebagai thumbnail klip.';
    } catch (e) { toast(e.message, true); }
  }, 'image/jpeg', 0.92);
});
$('th-bg') && $('th-bg').addEventListener('input', thDraw);
$('th-auto-gen') && ($('th-auto-gen').onclick = async () => {
  if (!ED.clip) return;
  $('th-auto-gen').disabled = true;
  $('th-st').textContent = 'Membuat thumbnail otomatis (memilih frame terbaik)…';
  try {
    const res = await fetch(`${B.url}/clips/${ED.clip.id}/auto-thumbnail`, {
      method: 'POST', headers: { 'X-Klipku-Token': B.token },
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    toast('Thumbnail otomatis dibuat — klik salah satu untuk memakai.');
    thLoadAutoThumbs();
  } catch (e) { toast(e.message, true); $('th-st').textContent = ''; }
  $('th-auto-gen').disabled = false;
});

function setEditorTab(tab) {
  document.querySelectorAll('#ed-tabs .tab-btn').forEach((b) => {
    const on = b.dataset.edtab === tab;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('[data-edpane]').forEach((p) => {
    p.classList.toggle('on', p.dataset.edpane === tab);
  });
  if (tab === 'framing' && ED.clip) {
    gcRenderBoxes();
    drawOverlay();
  }
}
document.querySelectorAll('#ed-tabs .tab-btn').forEach((b) => {
  b.addEventListener('click', () => setEditorTab(b.dataset.edtab));
});

function setSettingsTab(tab) {
  document.querySelectorAll('#st-tabs .tab-btn').forEach((b) => {
    const on = b.dataset.sttab === tab;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('[data-stpane]').forEach((p) => {
    p.classList.toggle('on', p.dataset.stpane === tab);
  });
}
document.querySelectorAll('#st-tabs .tab-btn').forEach((b) => {
  b.addEventListener('click', () => setSettingsTab(b.dataset.sttab));
});

// ---------- Pengaturan: Library artis ----------
let ST_ARTISTS = [];

async function stLoadArtists() {
  const grid = $('st-artists');
  if (!grid) return;
  try {
    const r = await api('/artists');
    ST_ARTISTS = r.artists || [];
  } catch { ST_ARTISTS = []; }
  stRenderArtists();
}

function stRenderArtists() {
  const grid = $('st-artists');
  if (!grid) return;
  grid.innerHTML = '';
  if (!ST_ARTISTS.length) {
    grid.append(el('p', { class: 'hint' }, 'Belum ada artis tersimpan — tambah manual di atas, atau simpan dari wajah terdeteksi di halaman Edit.'));
    return;
  }
  const sorted = [...ST_ARTISTS].sort((x, y) =>
    String(x.name || '').localeCompare(String(y.name || ''), 'id', { sensitivity: 'base' }));
  for (const a of sorted) {
    const card = el('div', { class: 'st-art-card' },
      el('img', { src: media(a.img), alt: a.name, loading: 'lazy',
        title: 'Klik untuk memperbesar',
        onclick: () => stArtLightbox(a) }),
      el('span', { class: 'st-art-name', title: a.name }, a.name),
      el('button', { class: 'st-art-del', type: 'button', title: 'Hapus artis',
        onclick: async (ev) => {
          ev.stopPropagation();
          if (!confirm(`Hapus "${a.name}" dari library?`)) return;
          try { await api(`/artists/${a.id}`, { method: 'DELETE' }); stLoadArtists(); }
          catch (e) { toast(e.message, true); }
        } }, '×'));
    grid.append(card);
  }
}

function stArtLightbox(a) {
  const lb = $('art-lightbox');
  if (!lb || !a) return;
  $('art-lightbox-img').src = media(a.img);
  $('art-lightbox-name').textContent = a.name || '';
  lb.classList.remove('hidden');
}

(function initArtLightbox() {
  const lb = $('art-lightbox');
  if (!lb) return;
  const close = () => lb.classList.add('hidden');
  lb.addEventListener('click', (ev) => { if (ev.target === lb || ev.target.closest('.art-lightbox-x')) close(); });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') close(); });
})();

(function initArtistSettings() {
  const pick = $('st-art-pick'), inp = $('st-art-file'), nameInp = $('st-art-name');
  const fnLbl = $('st-art-file-name'), addBtn = $('st-art-add');
  if (!pick || !inp || !addBtn) return;
  pick.onclick = () => inp.click();
  inp.onchange = () => {
    const f = inp.files && inp.files[0];
    if (fnLbl) fnLbl.textContent = f ? f.name : '';
  };
  addBtn.onclick = async () => {
    const name = (nameInp.value || '').trim();
    const f = inp.files && inp.files[0];
    if (!name) return toast('Isi nama artis dulu.', true);
    if (!f) return toast('Pilih foto artis dulu.', true);
    addBtn.disabled = true;
    try {
      const dataUrl = await new Promise((res, rej) => {
        const fr = new FileReader();
        fr.onload = () => res(String(fr.result || ''));
        fr.onerror = () => rej(new Error('Gagal membaca foto'));
        fr.readAsDataURL(f);
      });
      await api('/artists', { method: 'POST', body: { name, image: dataUrl } });
      nameInp.value = ''; inp.value = ''; if (fnLbl) fnLbl.textContent = '';
      toast(`Artis "${name}" disimpan.`);
      stLoadArtists();
    } catch (e) { toast(e.message, true); }
    addBtn.disabled = false;
  };
})();

// ---------- Layar sambutan ----------

function openWelcome() {
  $('welcome-modal').classList.remove('hidden');
}

async function finishWelcome() {
  $('welcome-modal').classList.add('hidden');
  try { localStorage.setItem('klipku_welcome_seen', '1'); } catch { /* abaikan */ }
  try { await api('/settings', { method: 'PUT', body: { welcome_seen: true } }); } catch { /* abaikan */ }
}

$('wl-enter').onclick = finishWelcome;
$('welcome-modal').addEventListener('click', (ev) => {
  if (ev.target === $('welcome-modal')) finishWelcome();
});
window.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && !$('welcome-modal').classList.contains('hidden')) finishWelcome();
});

async function checkWelcome() {
  let seen = false;
  try { seen = localStorage.getItem('klipku_welcome_seen') === '1'; } catch { /* abaikan */ }
  try {
    const st = settingsCache || await api('/settings');
    settingsCache = st;
    if (st.settings && st.settings.welcome_seen) seen = true;
  } catch { /* abaikan */ }
  if (!seen) openWelcome();
}

// ---------- start ----------

async function loadOutdir() {
  const box = $('outdir');
  if (!box) return;
  // isi segera dari localStorage agar tidak tampil '…', lalu konfirmasi ke server
  let p = '';
  try { p = localStorage.getItem('klipku_output_dir') || ''; } catch { /* abaikan */ }
  try {
    const st = await api('/settings');
    const eff = st && st.settings && st.settings.output_dir_effective;
    if (eff) p = eff;
  } catch { /* backend belum siap — pakai cache lokal */ }
  if (p) {
    box.textContent = p;
    box.title = p;
    try { localStorage.setItem('klipku_output_dir', p); } catch { /* abaikan */ }
  }
  // sinkronkan ulang folder hasil video secara instan
  try { await api('/api/history/resync', { method: 'POST' }); } catch { /* abaikan */ }
}

// Hanya 1 media yang boleh berbunyi: saat satu video/audio diputar,
// semua media lain langsung dijeda.
document.addEventListener('play', (e) => {
  document.querySelectorAll('video, audio').forEach((m) => {
    if (m !== e.target && !m.paused) m.pause();
  });
}, true);

async function init() {
  if (isWeb) {
    document.querySelectorAll('.desktop-only').forEach((node) => node.classList.add('hidden'));
    $('web-keys-note').classList.remove('hidden');
  }
  if (IS_APK) {
    B = { url: '', token: '' };
    APP_VERSION = 'APK';
    $('ver').textContent = 'Android';
    loadStyles(); loadRecentLinks(); loadUniversal(); loadOutdir();
    updateMoreSummary(); pollActive(); checkWelcome();
    window.__apkBoot?.();
    return;
  }
  try { B = await K.backendInfo(); } catch (e) { toast(e.message, true); return; }
  if (!B) { toast('Mesin app gagal start. Tutup lalu buka lagi Crazy Upload.', true); return; }
  for (let i = 0; i < 60; i++) {
    try {
      const h = await api('/health');
      APP_VERSION = h.app;
      $('ver').textContent = 'Custom Edition';
      try {
        const prev = localStorage.getItem('klipku_last_seen_ver');
        if (prev && prev !== h.app) {
          toast(`Crazy Upload v${h.app} aktif.`);
        }
        localStorage.setItem('klipku_last_seen_ver', h.app);
      } catch { /* abaikan */ }
      await refreshRunNote();
      loadStyles();
      loadRecentLinks();
      loadUniversal();
      loadOutdir();
      updateMoreSummary();
      pollActive();
      checkWelcome();
      return;
    } catch { await new Promise((r) => setTimeout(r, 500)); }
  }
  toast('Mesin app tidak merespons. Buka Pengaturan > Tes mesin.', true);
}
init();


// ---------- Jadwal & Auto Upload ----------

const UP_PLATFORMS = {
  youtube: {
    label: 'YouTube Shorts',
    creds: [['client_id', 'Client ID (Google Cloud)'], ['client_secret', 'Client Secret'], ['refresh_token', 'Refresh Token OAuth2']],
    hint: 'Buat project di Google Cloud, aktifkan YouTube Data API v3, lalu buat OAuth consent + refresh token. Simpan Client ID/Secret/Refresh Token di sini.',
  },
  tiktok: {
    label: 'TikTok',
    creds: [['client_key', 'Client Key (TikTok app)'], ['client_secret', 'Client Secret'], ['access_token', 'Access Token (opsional — diisi otomatis oleh OAuth)']],
    hint: 'Isi Client Key & Client Secret app TikTok for Developers (Login Kit + Content Posting API), lalu klik "Hubungkan TikTok (OAuth Login Kit)". Video diupload sebagai Draft/Inbox untuk diverifikasi di aplikasi TikTok. Catatan: API TikTok tidak mendukung remote schedule — video diupload aplikasi tepat saat jadwal tiba.',
  },
  instagram: {
    label: 'Instagram Reels',
    creds: [['access_token', 'Access Token (long-lived Meta)'], ['ig_user_id', 'Instagram User ID']],
    hint: 'Butuh Meta app dengan Instagram Graph API (Reels butuh akun profesional). Simpan long-lived token + IG User ID. Catatan: Meta tidak mendukung remote schedule untuk Reels — video diupload aplikasi tepat saat jadwal tiba.',
  },
  facebook: {
    label: 'Facebook Reels',
    creds: [['access_token', 'Page Access Token'], ['page_id', 'Facebook Page ID']],
    hint: 'Butuh Meta app dengan permission pages_manage_posts & pages_read_engagement. Simpan Page Access Token + Page ID. Reels dicoba dijadwalkan di server Meta (scheduled_publish_time).',
  },
};
const UP_STATUS = { scheduled: 'Menunggu Diproses', remote_scheduled: 'Terjadwal di Server', quota_wait: 'Menunggu Reset Kuota', uploading: 'Sedang Upload', done: 'Berhasil', failed: 'Gagal', cancelled: 'Dibatalkan' };
let UP = { accounts: [], clips: [], editing: null };

function upEsc(s) { return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
function upUnesc(s) {
  // Decode semua HTML entity (iteratif untuk double-escape) via textarea.
  const d = document.createElement('textarea');
  let t = String(s ?? ''), p;
  do { p = t; d.innerHTML = t; t = d.value; } while (t !== p);
  return t;
}
function upTd(row, html) { const td = el('td'); td.innerHTML = html; row.append(td); return td; }

async function loadSchedule() {
  await Promise.all([upLoadAccounts(), upLoadClips(), upLoadQueue(), upLoadLogs(), upLoadQuotaInfo(), upLoadSlots()]);
}

// ---------- Preset Jam Tayang (tersimpan di settings.schedule_presets) ----------
let UP_SLOTS = [];
let UP_NOW = false; // mode "Upload Sekarang" — start=now, bypass cek 15 mnt

async function upLoadSlots() {
  try {
    const r = await api('/settings');
    UP_SLOTS = r.settings?.schedule_presets || [];
  } catch { UP_SLOTS = []; }
  upRenderSlots();
}

async function upSaveSlots() {
  try {
    await api('/settings', { method: 'PUT', body: { schedule_presets: UP_SLOTS } });
  } catch (e) { toast(e.message, true); }
}

function upSlotTimes(p) { return String(p.times || '').split(',').map((t) => t.trim()).filter(Boolean); }

function upRenderSlots() {
  const box = $('up-slots-list');
  if (!box) return;
  box.innerHTML = '';
  const slotsCb = $('upb-slots');
  if (slotsCb) slotsCb.disabled = !UP_SLOTS.length;
  if (!UP_SLOTS.length) {
    box.append(el('span', { class: 'hint' }, 'Belum ada preset — isi nama + jam di bawah lalu Simpan.'));
    return;
  }
  for (const p of UP_SLOTS) {
    const times = upSlotTimes(p);
    const chip = el('button', { class: 'ghost xs up-slot-chip', type: 'button',
      title: `Pakai jam ${times.join(', ')}` }, `${p.name} · ${times.join(', ')}`);
    chip.onclick = () => upApplySlot(p);
    const ed = el('button', { class: 'ghost xs', type: 'button', title: 'Edit preset' }, '✎');
    ed.onclick = async () => {
      const name = prompt('Nama preset:', p.name);
      if (name === null) return;
      const tt = prompt('Jam tayang (HH:MM, pisahkan koma):', p.times);
      if (tt === null) return;
      p.name = name.trim() || p.name;
      p.times = tt.trim();
      await upSaveSlots(); upRenderSlots();
    };
    const del = el('button', { class: 'ghost xs danger', type: 'button', title: 'Hapus preset' }, '×');
    del.onclick = async () => {
      UP_SLOTS = UP_SLOTS.filter((x) => x.id !== p.id);
      await upSaveSlots(); upRenderSlots(); upSummaryUpdate(
        document.querySelectorAll('#up-clips input[data-clip]:checked').length,
        document.querySelectorAll('#up-acc-pick input[data-acc]:checked').length);
    };
    const wrap = el('span', { class: 'up-slot-item' }, chip, ed, del);
    box.append(wrap);
  }
}

function upApplySlot(p) {
  const times = upSlotTimes(p);
  if (!times.length) return;
  const start = $('upb-start');
  if (!start) return;
  // Jam berikutnya dari daftar times: hari ini bila belum lewat, else besok.
  const now = new Date();
  const cands = [];
  for (const t of times) {
    const [hh, mm] = t.split(':').map(Number);
    const d = new Date(now); d.setHours(hh, mm, 0, 0);
    if (d.getTime() <= now.getTime()) d.setDate(d.getDate() + 1);
    cands.push(d);
  }
  cands.sort((a, b) => a - b);
  const val = cands[0];
  const pad = (n) => String(n).padStart(2, '0');
  start.value = `${val.getFullYear()}-${pad(val.getMonth() + 1)}-${pad(val.getDate())}T${pad(val.getHours())}:${pad(val.getMinutes())}`;
  start.dispatchEvent(new Event('input'));
  toast(`Jam mulai diisi ${times[0]} (${p.name}) → ${start.value.replace('T', ' ')}`);
}

function upAllSlotTimes() {
  const set = new Set();
  for (const p of UP_SLOTS) for (const t of upSlotTimes(p)) set.add(t);
  return [...set].sort();
}

async function upLoadQuotaInfo() {
  const box = $('up-quota-info');
  if (!box) return;
  try {
    const r = await api('/upload/quota');
    const parts = (r.quota || [])
      .filter((q) => q.platform === 'youtube')
      .map((q) => `Kuota API YouTube ${q.name}: ${q.used_today}/${q.limit} — Reset ${q.reset || '15:00 WIB'}`);
    box.textContent = parts.length ? parts.join('  •  ') : '';
  } catch { box.textContent = ''; }
}

const UP_LS_KEY = 'crazyupload_social_accounts';
function upLsRead() { try { return JSON.parse(localStorage.getItem(UP_LS_KEY) || '[]'); } catch { return []; } }
function upLsWrite(rows) { try { localStorage.setItem(UP_LS_KEY, JSON.stringify(rows.slice(0, 200))); } catch { /* abaikan */ } }

async function upLoadAccounts() {
  // render cache lokal dulu agar akun langsung muncul walau server lambat
  const cached = upLsRead();
  if (cached.length && !UP.accounts.length) {
    UP.accounts = cached;
    renderUpAccounts(); renderUpAccPick();
  }
  try {
    const r = await api('/api/social-accounts');
    UP.accounts = r.accounts || [];
    upLsWrite(UP.accounts);
    renderUpAccounts();
    renderUpAccPick();
  } catch (e) {
    if (!UP.accounts.length && cached.length) { UP.accounts = cached; renderUpAccounts(); renderUpAccPick(); }
    else toast(e.message, true);
  }
}

function renderUpAccounts() {
  const t = $('up-accounts');
  t.innerHTML = '';
  const head = el('tr');
  ['Platform', 'Nama', 'Kuota hari ini', 'Status', 'Aksi'].forEach((h) => head.append(el('th', {}, h)));
  t.append(head);
  if (!UP.accounts.length) {
    const tr = el('tr'); const td = el('td', { colspan: '5' });
    td.append(el('span', { class: 'hint' }, 'Belum ada akun. Klik "+ Tambah Akun" untuk menambah.'));
    tr.append(td); t.append(tr); return;
  }
  for (const a of UP.accounts) {
    const tr = el('tr');
    const pf = upTd(tr, '');
    pf.append(upEsc((UP_PLATFORMS[a.platform] || {}).label || a.platform));
    if (['tiktok', 'instagram'].includes(a.platform)) {
      pf.append(el('div', { class: 'hint', style: 'font-size:10px' }, 'jadwal via aplikasi'));
    }
    upTd(tr, upEsc(a.name));
    upTd(tr, `${a.used_today || 0} / ${a.daily_quota}`);
    upTd(tr, a.enabled ? (a.connected ? 'Terhubung' : 'Belum diautentikasi') : 'Nonaktif');
    const act = upTd(tr, '');
    act.append(
      el('button', { class: 'ghost xs', onclick: () => upEditAccount(a) }, 'API / OAuth'),
      ' ',
      el('button', { class: 'ghost xs', onclick: async () => {
        try {
          const r = await api(`/api/social-accounts/${a.id}/detect-name`, { method: 'POST', body: {} });
          if (r.ok && r.name) { toast(`Nama akun diperbarui: ${r.name}`); await upLoadAccounts(); }
          else toast('Nama asli belum terdeteksi — sesi browser mungkin belum login.', true);
        } catch (e) { toast(e.message, true); }
      } }, 'Deteksi'),
      ' ',
      el('button', { class: 'ghost xs danger', onclick: async () => {
        if (!confirm(`Hapus akun "${a.name}" beserta seluruh antreannya?`)) return;
        try { await api(`/api/social-accounts/${a.id}`, { method: 'DELETE' }); await upLoadAccounts(); await upLoadQueue(); }
        catch (e) { toast(e.message, true); }
      } }, 'Hapus'));
    t.append(tr);
  }
}

function upCredFields(platform) {
  const box = $('upa-creds');
  box.innerHTML = '';
  const spec = UP_PLATFORMS[platform] || UP_PLATFORMS.youtube;
  const isYt = platform === 'youtube';
  const fields = spec.creds || [];
  box.classList.toggle('hidden', fields.length === 0);
  for (const [key, label] of fields) {
    const wrap = el('div');
    wrap.append(el('label', { class: 'lbl', for: `upa-${key}` }, label));
    const inp = el('input', { id: `upa-${key}`, type: 'password', autocomplete: 'off', placeholder: 'kosongkan = tetap lama' });
    // Tombol Tempel/Salin di ujung kanan input kredensial.
    const iw = el('div', { class: 'cred-wrap' });
    iw.append(inp);
    const btns = el('span', { class: 'cred-btns' });
    const flash = (b, txt) => {
      const old = b.textContent;
      b.textContent = txt;
      b.disabled = true;
      setTimeout(() => { b.textContent = old; b.disabled = false; }, 900);
    };
    const bp = el('button', { class: 'ghost xs cred-btn', type: 'button', title: 'Tempel dari clipboard' }, 'Tempel');
    bp.onclick = async () => {
      try {
        const t = await navigator.clipboard.readText();
        inp.value = String(t || '').trim();
        inp.dispatchEvent(new Event('input', { bubbles: true }));
        flash(bp, 'Ditempel');
      } catch { toast('Clipboard tidak bisa dibaca — gunakan Ctrl+V manual.', true); }
    };
    const bc = el('button', { class: 'ghost xs cred-btn', type: 'button', title: 'Salin isi kolom ke clipboard' }, 'Salin');
    bc.onclick = async () => {
      try {
        await navigator.clipboard.writeText(inp.value || '');
        flash(bc, 'Tersalin');
      } catch { toast('Gagal menyalin ke clipboard.', true); }
    };
    btns.append(bp, bc);
    iw.append(btns);
    wrap.append(iw);
    box.append(wrap);
  }
  $('upa-creds-hint').textContent = spec.hint || '';
  $('upa-yt-oauth').classList.toggle('hidden', !isYt);
  $('upa-tt-oauth')?.classList.toggle('hidden', platform !== 'tiktok');
  // Login browser Playwright dinonaktifkan — semua platform via API token/OAuth.
  $('upa-browser-login')?.classList.add('hidden');
}

$('upa-yt-oauth').onclick = async () => {
  if (!UP.editing) { $('upa-save').click(); await new Promise((r) => setTimeout(r, 600)); }
  if (!UP.editing) return toast('Simpan akun dulu.', true);
  $('up-acc-form').classList.remove('hidden');
  const st = $('upa-connect-st');
  st.textContent = 'Membuka browser untuk login Google…';
  try {
    const cid = $('upa-client_id')?.value.trim() || '';
    const csec = $('upa-client_secret')?.value.trim() || '';
    const r = await api(`/upload/accounts/${UP.editing}/youtube-oauth`, {
      method: 'POST', body: { client_id: cid, client_secret: csec } });
    st.textContent = r.ok ? 'Refresh token tersimpan otomatis.' : 'Gagal.';
    if (r.ok) { await upLoadAccounts(); toast('YouTube terhubung via OAuth.'); }
  } catch (e) { st.textContent = ''; toast(e.message, true); }
};

$('upa-tt-oauth').onclick = async () => {
  if (!UP.editing) { $('upa-save').click(); await new Promise((r) => setTimeout(r, 600)); }
  if (!UP.editing) return toast('Simpan akun dulu.', true);
  $('up-acc-form').classList.remove('hidden');
  const st = $('upa-connect-st');
  st.textContent = 'Membuka browser untuk login TikTok…';
  try {
    const ck = $('upa-client_key')?.value.trim() || '';
    const cs = $('upa-client_secret')?.value.trim() || '';
    const r = await api(`/upload/accounts/${UP.editing}/tiktok-oauth`, {
      method: 'POST', body: { client_id: ck, client_secret: cs } });
    st.textContent = r.ok ? `TikTok terhubung${r.username ? ' — @' + r.username : ''}. Redirect URI: ${r.redirect_uri}` : 'Gagal.';
    if (r.ok) { await upLoadAccounts(); toast('TikTok terhubung via OAuth Login Kit.'); }
  } catch (e) { st.textContent = ''; toast(e.message, true); }
};

$('upa-browser-login').onclick = async () => {
  if (!UP.editing) { $('upa-save').click(); await new Promise((r) => setTimeout(r, 600)); }
  if (!UP.editing) return toast('Simpan akun dulu.', true);
  $('up-acc-form').classList.remove('hidden');
  const st = $('upa-connect-st');
  st.textContent = 'Membuka browser login… (login lalu tutup browser)';
  try {
    const r = await api(`/upload/accounts/${UP.editing}/browser-login`, { method: 'POST', body: {} });
    st.textContent = r.already ? 'Browser login sedang berjalan.' : 'Browser dibuka — login lalu tutup untuk menyimpan sesi.';
  } catch (e) { st.textContent = ''; toast(e.message, true); }
};

$('upa-platform').addEventListener('change', () => upCredFields($('upa-platform').value));
function upResetForm() {
  UP.editing = null;
  $('upa-name').value = '';
  $('upa-quota').value = 20;
  $('upa-platform').value = 'youtube';
  document.querySelectorAll('#upa-creds input').forEach((i) => { i.value = ''; });
  $('upa-connect-st').textContent = '';
  $('upa-title').textContent = 'Tambah Akun Baru';
  upCredFields('youtube');
}
$('up-acc-new').onclick = () => { upCmOpen(); };
$('upa-cancel').onclick = () => {
  upResetForm();
  $('up-acc-form').classList.add('hidden');
};

function upEditAccount(a) {
  UP.editing = a.id;
  $('upa-title').textContent = 'Edit Akun: ' + (a.name || '');
  $('up-acc-form').classList.remove('hidden');
  $('upa-name').scrollIntoView({ behavior: 'smooth', block: 'center' });
  setTimeout(() => $('upa-name').focus(), 80);
  $('upa-platform').value = a.platform;
  $('upa-name').value = a.name;
  $('upa-quota').value = a.daily_quota;
  upCredFields(a.platform);
}

$('upa-save').onclick = async () => {
  const platform = $('upa-platform').value;
  const spec = UP_PLATFORMS[platform];
  const name = $('upa-name').value.trim();
  if (!name) return toast('Nama akun wajib diisi.', true);
  const credentials = {};
  for (const [key] of (spec.creds || [])) {
    const v = $(`upa-${key}`)?.value.trim();
    if (v) credentials[key] = v;
  }
  const body = {
    platform, name,
    credentials, daily_quota: Number($('upa-quota').value) || 20, enabled: true,
  };
  const prev = upLsRead();
  try {
    let r;
    if (UP.editing) r = await api(`/api/social-accounts/${UP.editing}`, { method: 'PUT', body });
    else r = await api('/api/social-accounts', { method: 'POST', body });
    // cadangan lokalStorage agar akun langsung tampil walau server lambat
    const saved = { ...(r || {}), used_today: 0, connected: !!Object.keys(credentials).length };
    const rows = prev.filter((x) => x.id !== saved.id);
    rows.push(saved);
    upLsWrite(rows);
    UP.editing = (r && r.id) || UP.editing;
    UP.accounts = rows.map((x) => ({ ...x, credentials: x.credentials || {} }));
    renderUpAccounts(); renderUpAccPick();
    $('up-acc-form').classList.add('hidden');
    toast('Akun berhasil disimpan!', false);
    upLoadAccounts();
  } catch (e) { toast('Gagal menyimpan akun: ' + e.message, true); }
};

async function upLoadClips() {
  try {
    const r = await api('/upload/clips');
    UP.clips = r.clips || [];
    renderUpClips();
  } catch (e) { /* abaikan */ }
}

function upSelCounts() {
  const clips = document.querySelectorAll('#up-clips input[data-clip]:checked').length;
  const accs = document.querySelectorAll('#up-acc-pick input[data-acc]:checked').length;
  const cc = $('upc-count'); if (cc) cc.textContent = `${clips} klip dipilih`;
  const ac = $('upa-count'); if (ac) ac.textContent = `${accs} akun dipilih`;
  upSummaryUpdate(clips, accs);
}

function upSummaryUpdate(clips, accs) {
  const sum = $('upb-summary');
  const btn = $('upb-go');
  if (!sum || !btn) return;
  const total = clips * accs;
  btn.textContent = `Jadwalkan ${total} Upload Sekarang`;
  const start = $('upb-start')?.value;
  if (!total || !start) { sum.classList.add('hidden'); sum.innerHTML = ''; return; }
  const interval = Number($('upb-interval')?.value) || 120;
  const jitter = $('upb-jitter')?.checked ? 6.5 : 0; // rata-rata jeda acak
  const t0 = new Date(start);
  let t1;
  if ($('upb-slots')?.checked) {
    const n = upAllSlotTimes().length || 1;
    const days = Math.ceil(Math.max(0, total - 1) / n);
    t1 = new Date(t0.getTime() + days * 86400000 + (n - 1) * 3600000);
    sum.classList.remove('hidden');
    sum.innerHTML = `Mode <b>slot jam preset</b>: <b>${clips} klip</b> ke <b>${accs} akun</b> ` +
      `(Total <b>${total} postingan</b>, ${n} slot/hari) • Mulai: <b>${t0.toLocaleString('id-ID', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}</b>`;
    return;
  }
  t1 = new Date(t0.getTime() + Math.max(0, total - 1) * (interval + jitter) * 60000);
  const fmt = (d) => d.toLocaleString('id-ID', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  sum.classList.remove('hidden');
  sum.innerHTML = `Siap menjadwalkan <b>${clips} klip</b> ke <b>${accs} akun</b> ` +
    `(Total <b>${total} postingan</b>) • Tayang perdana: <b>${fmt(t0)}</b> s/d <b>${fmt(t1)}</b>`;
}

let _upStep3Bound = false;
function upBindStep3() {
  if (_upStep3Bound) {
    const ca = $('upc-all');
    if (ca && !ca._bound) { ca._bound = true; ca.onclick = () => {
      const boxes = [...document.querySelectorAll('#up-clips input[data-clip]')];
      const on = boxes.some((c) => !c.checked);
      boxes.forEach((c) => { c.checked = on; });
      upSelCounts();
    }; }
    const cr = $('upc-reset');
    if (cr && !cr._bound) { cr._bound = true; cr.onclick = () => {
      document.querySelectorAll('#up-clips input[data-clip]').forEach((c) => { c.checked = false; });
      upSelCounts();
    }; }
    const aa = $('upa-all');
    if (aa && !aa._bound) { aa._bound = true; aa.onclick = () => {
      const boxes = [...document.querySelectorAll('#up-acc-pick input[data-acc]')];
      const on = boxes.some((c) => !c.checked);
      boxes.forEach((c) => { c.checked = on; c.closest('.up-acc-card')?.classList.toggle('on', on); });
      upSelCounts();
    }; }
    return;
  }
  _upStep3Bound = true;
  const recount = () => upSummaryUpdate(
    document.querySelectorAll('#up-clips input[data-clip]:checked').length,
    document.querySelectorAll('#up-acc-pick input[data-acc]:checked').length);
  const start = $('upb-start');
  if (start) start.addEventListener('input', recount);
  const iv = $('upb-interval');
  if (iv) iv.addEventListener('change', recount);
  const jt = $('upb-jitter');
  if (jt) jt.addEventListener('change', recount);
  document.querySelectorAll('.up-presets [data-preset]').forEach((b) => {
    b.onclick = () => {
      UP_NOW = false;
      const now = new Date();
      const d = new Date(now);
      let val = '';
      if (b.dataset.preset === '20m') {
        d.setMinutes(d.getMinutes() + 20);
        val = d;
      } else {
        const hh = b.dataset.preset === 'tm8' ? 8 : b.dataset.preset === 'tm12' ? 12 : 19;
        d.setDate(d.getDate() + 1);
        d.setHours(hh, 0, 0, 0);
        val = d;
      }
      const pad = (n) => String(n).padStart(2, '0');
      if (start) start.value = `${val.getFullYear()}-${pad(val.getMonth() + 1)}-${pad(val.getDate())}T${pad(val.getHours())}:${pad(val.getMinutes())}`;
      start?.dispatchEvent(new Event('input'));
    };
  });
  const nowBtn = $('up-preset-now');
  if (nowBtn && !nowBtn._bound) { nowBtn._bound = true; nowBtn.onclick = () => {
    UP_NOW = true;
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    if (start) {
      start.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
      start.dispatchEvent(new Event('input'));
    }
    toast('Mode Upload Sekarang — klik "Jadwalkan X Upload" untuk langsung mengupload.');
  }; }
  const slotAdd = $('up-slot-add');
  if (slotAdd && !slotAdd._bound) { slotAdd._bound = true; slotAdd.onclick = async () => {
    const name = ($('up-slot-name')?.value || '').trim();
    const times = ($('up-slot-times')?.value || '').trim();
    if (!name) return toast('Isi nama preset dulu.', true);
    const valid = times.split(/[,\s]+/).filter((t) => /^\d{1,2}:\d{2}$/.test(t));
    if (!valid.length) return toast('Isi minimal satu jam format HH:MM (mis. 08:00, 12:00).', true);
    UP_SLOTS.push({ id: 'sp' + Date.now().toString(36), name, times: valid.join(',') });
    await upSaveSlots(); upRenderSlots();
    $('up-slot-name').value = ''; $('up-slot-times').value = '';
    toast(`Preset "${name}" disimpan.`);
  }; }
  const slotsCb = $('upb-slots');
  if (slotsCb && !slotsCb._bound) { slotsCb._bound = true; slotsCb.addEventListener('change', recount); }
  const ca = $('upc-all');
  if (ca && !ca._bound) { ca._bound = true; ca.onclick = () => {
    const boxes = [...document.querySelectorAll('#up-clips input[data-clip]')];
    const on = boxes.some((c) => !c.checked);
    boxes.forEach((c) => { c.checked = on; });
    upSelCounts();
  }; }
  const cr = $('upc-reset');
  if (cr && !cr._bound) { cr._bound = true; cr.onclick = () => {
    document.querySelectorAll('#up-clips input[data-clip]').forEach((c) => { c.checked = false; });
    upSelCounts();
  }; }
  const aa = $('upa-all');
  if (aa && !aa._bound) { aa._bound = true; aa.onclick = () => {
    const boxes = [...document.querySelectorAll('#up-acc-pick input[data-acc]')];
    const on = boxes.some((c) => !c.checked);
    boxes.forEach((c) => { c.checked = on; c.closest('.up-acc-card')?.classList.toggle('on', on); });
    upSelCounts();
  }; }
}

// Riwayat hashtag untuk chip + autocomplete (dari backend).
const UP_TAGS = { list: [], loaded: false };
async function upTagsLoad() {
  if (UP_TAGS.loaded) return UP_TAGS.list;
  try {
    const r = await api('/upload/hashtag-suggest');
    UP_TAGS.list = r.tags || [];
  } catch { UP_TAGS.list = []; }
  UP_TAGS.loaded = true;
  return UP_TAGS.list;
}
let _upDatalist = null;
function upDatalistEnsure() {
  if (_upDatalist) return _upDatalist;
  _upDatalist = el('datalist', { id: 'up-tag-list' });
  document.body.append(_upDatalist);
  return _upDatalist;
}
async function upTagSuggestFill(input) {
  const q = (input.value || '').split(/\s+/).pop() || '';
  try {
    const r = await api(`/upload/hashtag-suggest?q=${encodeURIComponent(q.replace(/^#/, ''))}`);
    const dl = upDatalistEnsure();
    dl.innerHTML = '';
    for (const t of (r.tags || []).slice(0, 30)) dl.append(el('option', { value: t }));
  } catch { /* abaikan */ }
}

function upClipEditor(c, rowWrap) {
  const box = el('div', { class: 'up-clip-edit hidden' });
  const defTitle = c.hook_title || c.session_title || '';
  const mk = (labelTxt, key, ph, rows) => {
    const w = el('div');
    w.append(el('label', { class: 'lbl' }, labelTxt));
    const inp = el(rows ? 'textarea' : 'input', {
      class: 'up-ce-inp', maxlength: key === 'tags' ? 300 : key === 'desc' ? 2000 : 100,
      placeholder: ph, rows: rows || undefined,
    });
    inp.value = c[key] || '';
    if (key === 'tags') {
      inp.setAttribute('list', 'up-tag-list');
      let _t;
      inp.addEventListener('input', () => { clearTimeout(_t); _t = setTimeout(() => upTagSuggestFill(inp), 250); });
    }
    w.append(inp);
    return { w, inp };
  };
  const t = mk('Judul upload', 'upload_title', `kosongkan = ${defTitle}`);
  const d = mk('Deskripsi (opsional)', 'upload_desc', 'kosongkan = ikut judul', 2);
  const g = mk('Hashtag', 'upload_tags', '#fyp #Shorts…', 1);
  box.append(t.w, d.w, g.w);

  // Chip riwayat hashtag sekali klik.
  const chips = el('div', { class: 'up-tag-chips' });
  const fillChips = (tags) => {
    chips.innerHTML = '';
    for (const tag of (tags || []).slice(0, 14)) {
      chips.append(el('button', {
        class: 'ghost xs up-tag-chip', type: 'button', title: `Tambah ${tag}`,
        onclick: () => {
          const cur = g.inp.value.trim();
          const toks = cur ? cur.split(/\s+/) : [];
          if (!toks.includes(tag)) { toks.push(tag); g.inp.value = toks.join(' '); }
          g.inp.focus();
        },
      }, tag));
    }
  };
  upTagsLoad().then(fillChips);
  box.append(chips);

  const row = el('div', { class: 'row wrap gap-s', style: 'margin-top:6px' });
  const applyAll = el('button', { class: 'ghost xs', type: 'button' }, 'Salin hashtag ke klip tercentang');
  applyAll.onclick = async () => {
    const tags = g.inp.value.trim();
    if (!tags) return toast('Isi hashtag dulu.', true);
    const ids = [...document.querySelectorAll('#up-clips input[data-clip]:checked')].map((x) => x.dataset.clip);
    if (!ids.length) return toast('Centang klip tujuan dulu.', true);
    let ok = 0;
    for (const id of ids) {
      const cc = UP.clips.find((x) => x.id === id);
      try {
        await api(`/clips/${id}`, { method: 'PATCH', body: { upload_tags: tags } });
        if (cc) cc.upload_tags = tags;
        ok++;
      } catch { /* lanjut */ }
    }
    toast(`Hashtag disalin ke ${ok} klip.`);
  };
  const save = el('button', { class: 'primary xs', type: 'button' }, 'Simpan');
  save.onclick = async () => {
    save.disabled = true;
    try {
      await api(`/clips/${c.id}`, { method: 'PATCH', body: {
        upload_title: t.inp.value, upload_desc: d.inp.value, upload_tags: g.inp.value,
      } });
      c.upload_title = t.inp.value.trim() || null;
      c.upload_desc = d.inp.value.trim() || null;
      c.upload_tags = g.inp.value.trim() || null;
      toast('Judul/deskripsi/hashtag klip disimpan.');
      box.classList.add('hidden');
    } catch (e) { toast(e.message, true); }
    save.disabled = false;
  };
  const cancel = el('button', { class: 'ghost xs', type: 'button' }, 'Tutup');
  cancel.onclick = () => box.classList.add('hidden');
  row.append(applyAll, save, cancel);
  box.append(row);
  return box;
}

function renderUpClips() {
  const box = $('up-clips');
  box.innerHTML = '';
  upBindStep3();
  upDatalistEnsure();
  if (!UP.clips.length) { box.append(el('span', { class: 'hint' }, 'Belum ada klip yang sudah dirender.')); upSelCounts(); return; }
  for (const c of UP.clips.slice(0, 100)) {
    const wrap = el('div', { class: 'up-clip-item' });
    const row = el('label', { class: 'pick-row' });
    const cb = el('input', { type: 'checkbox', 'data-clip': c.id });
    cb.addEventListener('change', upSelCounts);
    row.append(cb, ' ',
      el('span', {}, `#${c.rank ?? ''} ${c.hook_title || c.session_title || 'Klipping'}`));
    if (c.format) row.append(el('span', { class: 'badge pick-badge' }, c.format));
    const hasMeta = c.upload_title || c.upload_desc || c.upload_tags;
    if (hasMeta) row.append(el('span', { class: 'badge pick-badge', title: 'Punya metadata upload' }, '✎'));
    wrap.append(row);
    const edBtn = el('button', { class: 'ghost xs up-clip-edbtn', type: 'button' }, 'Edit judul/desc/tag');
    const editor = upClipEditor(c);
    edBtn.onclick = () => {
      const open = editor.classList.contains('hidden');
      document.querySelectorAll('#up-clips .up-clip-edit').forEach((x) => x.classList.add('hidden'));
      if (open) editor.classList.remove('hidden');
    };
    wrap.append(edBtn, editor);
    box.append(wrap);
  }
  if (UP.clips.length > 100) box.append(el('span', { class: 'hint' }, `…dan ${UP.clips.length - 100} klip lainnya.`));
  upSelCounts();
}

const UP_PLAT_ICO = { youtube: 'YT', tiktok: 'TT', instagram: 'IG', facebook: 'FB' };
// Logo brand inline SVG (tanpa CDN — aman offline di app desktop).
const UP_PLAT_SVG = {
  youtube: '<svg viewBox="0 0 32 32" width="30" height="30" aria-hidden="true"><rect width="32" height="32" rx="8" fill="#FF0000"/><path d="M13.2 9.8v12.4L23 16z" fill="#fff"/></svg>',
  facebook: '<svg viewBox="0 0 32 32" width="30" height="30" aria-hidden="true"><circle cx="16" cy="16" r="16" fill="#1877F2"/><path fill="#fff" d="M19.9 25.2h-3.5v-8.4h-2.4v-3.3h2.4v-1.7c0-2.4 1.4-3.7 3.6-3.7 1 0 1.9.1 2.2.1v2.5h-1.5c-1.2 0-1.4.6-1.4 1.4v1.4h3.9l-.5 3.3h-3.4v8.4z"/></svg>',
  instagram: '<svg viewBox="0 0 32 32" width="30" height="30" aria-hidden="true"><defs><linearGradient id="upig" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="#FEDA75"/><stop offset=".25" stop-color="#FA7E1E"/><stop offset=".5" stop-color="#D62976"/><stop offset=".75" stop-color="#962FBF"/><stop offset="1" stop-color="#4F5BD5"/></linearGradient></defs><rect width="32" height="32" rx="9" fill="url(#upig)"/><rect x="8" y="8" width="16" height="16" rx="5" fill="none" stroke="#fff" stroke-width="2"/><circle cx="16" cy="16" r="3.8" fill="none" stroke="#fff" stroke-width="2"/><circle cx="21.6" cy="10.4" r="1.4" fill="#fff"/></svg>',
  tiktok: '<svg viewBox="0 0 32 32" width="30" height="30" aria-hidden="true"><rect width="32" height="32" rx="8" fill="#010101"/><g transform="translate(.7,-.3)"><path fill="#25F4EE" d="M20.2 9.2c.4 2.4 2 3.9 4.4 4.2v3.2c-1.6 0-3.1-.5-4.4-1.5v6.9c0 4.3-3.1 7-6.5 7-3.4 0-6-2.5-6-5.9 0-3.6 2.9-6.2 6.5-6v3.3c-1.7-.3-3.2.7-3.2 2.5 0 1.6 1.1 2.6 2.7 2.6 1.7 0 2.8-1.2 2.8-3.2V9.2h3.7z"/><path fill="#FE2C55" d="M20.2 9.2c.4 2.4 2 3.9 4.4 4.2v3.2c-1.6 0-3.1-.5-4.4-1.5v6.9c0 4.3-3.1 7-6.5 7-3.4 0-6-2.5-6-5.9 0-3.6 2.9-6.2 6.5-6v3.3c-1.7-.3-3.2.7-3.2 2.5 0 1.6 1.1 2.6 2.7 2.6 1.7 0 2.8-1.2 2.8-3.2V9.2h3.7z" transform="translate(-.7,.3)"/></g></svg>',
};

function renderUpAccPick() {
  const box = $('up-acc-pick');
  box.innerHTML = '';
  upBindStep3();
  const aktif = UP.accounts.filter((a) => a.enabled);
  if (!aktif.length) { box.append(el('span', { class: 'hint' }, 'Belum ada akun aktif.')); upSelCounts(); return; }
  for (const a of aktif) {
    const card = el('div', { class: 'up-acc-card' });
    const cb = el('input', { type: 'checkbox', 'data-acc': a.id });
    cb.style.display = 'none';
    cb.addEventListener('change', () => {
      card.classList.toggle('on', cb.checked);
      upSelCounts();
    });
    const ico = el('span', { class: `up-acc-ico up-ico-${a.platform}` });
    ico.innerHTML = UP_PLAT_SVG[a.platform] || UP_PLAT_ICO[a.platform] || '?';
    const txt = el('span', { style: 'min-width:0' });
    txt.append(
      el('div', { class: 'up-acc-name' },
        `${(UP_PLATFORMS[a.platform] || {}).label || a.platform} - ${a.name}`),
      el('div', { class: 'up-acc-sub' },
        `${a.used_today || 0}/${a.daily_quota} hari ini` +
        (['tiktok', 'instagram'].includes(a.platform) ? ' · ⏰ upload saat jadwal (app aktif)' : ' · ☁ terjadwal di server')));
    card.append(cb, ico, txt);
    card.onclick = () => { cb.checked = !cb.checked; cb.dispatchEvent(new Event('change')); };
    box.append(card);
  }
  upSelCounts();
}

$('upb-go').onclick = async () => {
  const clipIds = [...document.querySelectorAll('#up-clips input[data-clip]:checked')].map((c) => c.dataset.clip);
  const accIds = [...document.querySelectorAll('#up-acc-pick input[data-acc]:checked')].map((c) => c.dataset.acc);
  const start = $('upb-start').value;
  if (!clipIds.length) return toast('Pilih minimal 1 klip.', true);
  if (!accIds.length) return toast('Pilih minimal 1 akun tujuan.', true);
  if (!start) return toast('Isi tanggal & jam mulai dulu.', true);
  const isNow = UP_NOW;
  if (!isNow && new Date(start).getTime() < Date.now() + 15 * 60000) {
    return toast('Jadwal minimal 15 menit dari sekarang (batas platform).', true);
  }
  const body = {
    clip_ids: clipIds, account_ids: accIds, start_at: start,
    interval_min: Number($('upb-interval').value) || 120,
    delay_min: $('upb-jitter')?.checked ? 3 : 0,
    delay_max: $('upb-jitter')?.checked ? 10 : 0,
  };
  if ($('upb-slots')?.checked && !isNow) {
    const st = upAllSlotTimes();
    if (!st.length) return toast('Belum ada preset jam — simpan dulu di "Preset Jam Tayang".', true);
    body.slot_times = st;
  }
  if (isNow) { body.now = true; UP_NOW = false; }
  if (body.delay_max < body.delay_min) return toast('Jeda acak maks harus >= min.', true);
  upSummaryUpdate(clipIds.length, accIds.length);
  const b = $('upb-go');
  b.disabled = true;
  try {
    const r = await api('/upload/queue/bulk', { method: 'POST', body });
    $('upb-st').textContent = `${r.created} antrean dibuat, mulai ${String(r.first_at).replace('T', ' ')}.`;
    toast(`${r.created} video dijadwalkan.`);
    await upLoadQueue();
  } catch (e) { toast(e.message, true); }
  b.disabled = false;
};

async function upLoadQueue() {
  try {
    const st = $('upq-filter').value;
    const r = await api(`/upload/queue${st ? `?status=${st}` : ''}`);
    renderUpQueue(r.jobs || []);
  } catch (e) { toast(e.message, true); }
}

let _upLiveT = null;
function upQueueLive() {
  clearTimeout(_upLiveT);
  _upLiveT = setTimeout(() => { upLoadQueue().catch(() => {}); }, 1000);
}

function renderUpQueue(jobs) {
  UP.jobs = jobs || [];
  const live = UP.jobs.some((j) => j.status === 'uploading');
  if (live) upQueueLive(); else { clearTimeout(_upLiveT); _upLiveT = null; }
  const t = $('up-queue');
  t.innerHTML = '';
  const head = el('tr');
  ['Jadwal', 'Platform / Akun', 'Judul', 'Status', 'Link / Error', 'Aksi'].forEach((h) => head.append(el('th', {}, h)));
  t.append(head);
  if (!jobs.length) {
    const tr = el('tr'); const td = el('td', { colspan: '6' });
    td.append(el('span', { class: 'hint' }, 'Antrean kosong.'));
    tr.append(td); t.append(tr); return;
  }
  for (const j of jobs) {
    const tr = el('tr');
    const schedTd = upTd(tr, '');
    if (j.scheduled_at) {
      const [dPart, tPart] = String(j.scheduled_at).replace('T', ' ').split(' ');
      schedTd.append(el('div', {}, dPart || '-'), el('div', { class: 'hint' }, (tPart || '').slice(0, 5)));
    } else schedTd.append(el('span', { class: 'hint' }, '-'));
    upTd(tr, `${(UP_PLATFORMS[j.platform] || {}).label || j.platform}<br><span class="hint">${upEsc(j.account_name)}</span>`);
    const jt = upTd(tr, upEsc(j.title));
    jt.title = j.title || '';
    const st = upTd(tr, '');
    st.append(el('span', { class: `badge st-${j.status}` }, UP_STATUS[j.status] || j.status));
    const pctOf = (j) => (typeof j.progress === 'number' ? Math.max(0, Math.min(100, j.progress)) : null);
    if (j.status === 'uploading') {
      const p = pctOf(j) ?? 0;
      const bar = el('div', { class: 'up-prog', title: j.progress_label || `Upload ${p}%` });
      bar.append(el('div', { class: 'up-prog-fill', style: `width:${p}%` }));
      st.append(bar);
      st.append(el('div', {}, el('span', { class: 'hint' }, ` ${p}%`),
        j.progress_label ? el('span', { class: 'hint', style: 'display:block;font-size:10px' }, upEsc(j.progress_label)) : null));
    } else if (j.status === 'done' || j.status === 'remote_scheduled') {
      st.append(el('span', { class: 'hint', style: 'color:#6ee7b7' }, ' 100%'));
    } else if (j.status === 'scheduled' || j.status === 'quota_wait') {
      st.append(el('span', { class: 'hint', style: 'opacity:.6' }, ' 0%'));
    }
    if (j.attempts > 0) st.append(el('span', { class: 'hint' }, ` · ${j.attempts}x`));
    if (j.last_error && j.status !== 'done' && j.status !== 'remote_scheduled') {
      const eTxt = upUnesc(j.last_error);
      st.append(el('div', { class: 'hint', title: eTxt,
        style: 'color:#f87171;font-size:10px;display:block;max-width:132px;word-break:break-word;margin-top:2px' },
        eTxt.slice(0, 140) + (eTxt.length > 140 ? '…' : '')));
    }
    const le = upTd(tr, '');
    if ((j.status === 'done' || j.status === 'remote_scheduled') && j.video_url) {
      le.append(el('a', { href: j.video_url, target: '_blank', rel: 'noopener' }, 'Buka video ↗'));
    } else if (j.last_error) {
      const errTxt = upUnesc(j.last_error);
      le.append(el('span', { class: 'hint', title: errTxt }, errTxt.slice(0, 220) + (errTxt.length > 220 ? '…' : '')));
    } else le.append(el('span', { class: 'hint' }, '-'));
    const act = upTd(tr, '');
    const actBox = el('div', { class: 'up-act' });
    act.append(actBox);
    if (j.status === 'scheduled') {
      actBox.append(el('button', { class: 'ghost xs', onclick: async () => {
        try { await api(`/upload/queue/${j.id}/run-now`, { method: 'POST' }); await upLoadQueue(); }
        catch (e) { toast(e.message, true); }
      } }, 'Upload Sekarang'));
    }
    if (j.status === 'failed' || j.status === 'cancelled') {
      actBox.append(el('button', { class: 'ghost xs', onclick: async () => {
        try { await api(`/upload/queue/${j.id}/retry`, { method: 'POST' }); await upLoadQueue(); }
        catch (e) { toast(e.message, true); }
      } }, 'Retry'));
    }
    if (['scheduled', 'quota_wait', 'failed', 'cancelled'].includes(j.status)) {
      actBox.append(el('button', { class: 'ghost xs danger', onclick: async () => {
        if (!confirm('Hapus antrean ini?')) return;
        try { await api(`/upload/queue/${j.id}`, { method: 'DELETE' }); await upLoadQueue(); }
        catch (e) { toast(e.message, true); }
      } }, 'Hapus'));
    }
    t.append(tr);
  }
}

async function upLoadLogs() {
  try {
    const r = await api('/upload/logs?limit=100');
    const t = $('up-logs');
    t.innerHTML = '';
    const head = el('tr');
    ['Waktu', 'Level', 'Akun', 'Pesan'].forEach((h) => head.append(el('th', {}, h)));
    t.append(head);
    const logs = r.logs || [];
    if (!logs.length) {
      const tr = el('tr'); const td = el('td', { colspan: '4' });
      td.append(el('span', { class: 'hint' }, 'Belum ada log.')); tr.append(td); t.append(tr);
    }
    for (const l of logs.slice(0, 100)) {
      const tr = el('tr');
      upTd(tr, (l.created_at || '').replace('T', ' ').slice(5, 16));
      upTd(tr, `<span class="badge lv-${l.level}">${upEsc(l.level)}</span>`);
      upTd(tr, upEsc(l.account_name || '-'));
      upTd(tr, upEsc(l.message));
      t.append(tr);
    }
  } catch (e) { /* abaikan */ }
}



// ---------- Popup Hubungkan Akun (4 logo platform -> browser eksternal) ----------
const UP_CONNECT = {
  youtube: {
    label: 'YouTube',
    url: 'https://accounts.google.com/ServiceLogin?service=youtube&continue=https://studio.youtube.com',
    svg: '<svg viewBox="0 0 24 24"><path fill="#FF0000" d="M23.498 6.186a3.016 3.016 0 0 0-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 0 0 .502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 0 0 2.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 0 0 2.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/></svg>',
  },
  facebook: {
    label: 'Facebook',
    url: 'https://www.facebook.com/login',
    svg: '<svg viewBox="0 0 24 24"><path fill="#1877F2" d="M24 12.073c0-6.627-5.373-12-12-12s-12 5.373-12 12c0 5.99 4.388 10.954 10.125 11.854v-8.385H7.078v-3.47h3.047V9.43c0-3.007 1.792-4.669 4.533-4.669 1.312 0 2.686.235 2.686.235v2.953H15.83c-1.491 0-1.956.925-1.956 1.874v2.25h3.328l-.532 3.47h-2.796v8.385C19.612 23.027 24 18.062 24 12.073z"/></svg>',
  },
  instagram: {
    label: 'Instagram',
    url: 'https://www.instagram.com/accounts/login/',
    svg: '<svg viewBox="0 0 24 24"><defs><linearGradient id="ig-g" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="#FEDA75"/><stop offset=".35" stop-color="#FA7E1E"/><stop offset=".6" stop-color="#D62976"/><stop offset=".85" stop-color="#962FBF"/><stop offset="1" stop-color="#4F5BD5"/></linearGradient></defs><rect x="2" y="2" width="20" height="20" rx="6" fill="url(#ig-g)"/><circle cx="12" cy="12" r="4.5" fill="none" stroke="#fff" stroke-width="1.8"/><circle cx="17.2" cy="6.8" r="1.3" fill="#fff"/></svg>',
  },
  tiktok: {
    label: 'TikTok',
    url: 'https://www.tiktok.com/login',
    svg: '<svg viewBox="0 0 24 24"><path fill="#25F4EE" d="M16.6 3c.4 2.3 1.9 3.8 4.4 4v3.1c-1.7 0-3.2-.5-4.4-1.4v6.6a5.9 5.9 0 1 1-5.9-5.9c.3 0 .7 0 1 .1v3.2a2.8 2.8 0 1 0 2 2.6V3h3z"/><path fill="#FE2C55" d="M16.6 3c.4 2.3 1.9 3.8 4.4 4v3.1c-1.7 0-3.2-.5-4.4-1.4v6.6a5.9 5.9 0 1 1-5.9-5.9c.3 0 .7 0 1 .1v3.2a2.8 2.8 0 1 0 2 2.6V3h3z" opacity=".85"/></svg>',
  },
};
let UP_CM = { platform: null, accountId: null, poll: null, pendingName: '' };

function upCmStopPoll() { if (UP_CM.poll) { clearInterval(UP_CM.poll); UP_CM.poll = null; } }

function upCmOpen() {
  UP_CM.platform = null;
  UP_CM.accountId = null;
  UP_CM.pendingName = '';
  UP_CM.profileDir = '';
  const nm2 = $('upcm-name2'); if (nm2) nm2.value = '';
  upCmStopPoll();
  $('upcm-stage1').classList.remove('hidden');
  $('upcm-stage2').classList.add('hidden');
  const grid = $('upcm-grid');
  grid.innerHTML = '';
  for (const [key, p] of Object.entries(UP_CONNECT)) {
    const b = el('button', { class: 'upcm-btn', type: 'button', onclick: () => upCmPick(key) });
    b.innerHTML = p.svg;
    b.append(el('span', {}, p.label), el('small', {}, 'Hubungkan via API / OAuth'));
    grid.append(b);
  }
  $('up-connect-modal').classList.remove('hidden');
}

async function upCmPick(platform) {
  // Metode 2 (Cloud Schedule): langsung buat baris akun lalu buka form
  // kredensial API/OAuth — tanpa login browser / Playwright.
  const p = UP_CONNECT[platform];
  try {
    const r = await api('/api/social-accounts', {
      method: 'POST',
      body: { platform, name: `Akun ${p.label}`, credentials: {}, daily_quota: 20, enabled: true },
    });
    $('up-connect-modal').classList.add('hidden');
    await upLoadAccounts();
    const saved = (UP.accounts || []).find((a) => a.id === (r && r.id)) || r;
    if (saved) upEditAccount(saved);
    toast(`Akun ${p.label} dibuat — isi kredensial API/OAuth lalu Simpan.`, false);
  } catch (e) { toast('Gagal membuat akun: ' + e.message, true); }
}

async function upCmSave() {
  const platform = UP_CM.platform;
  const p = UP_CONNECT[platform];
  const typed = ($('upcm-name2')?.value || '').trim();
  const name = typed || `Akun ${p.label} #${Math.floor(Math.random() * 90 + 10)}`;
  try {
    const r = await api('/api/social-accounts', {
      method: 'POST',
      body: { platform, name,
              credentials: { browser_session: '1', profile_dir: UP_CM.profileDir || `social_${platform}` },
              daily_quota: 20, enabled: true },
    });
    const acc = { ...(r || {}), used_today: 0, connected: true };
    const rows = upLsRead().filter((x) => x.id !== acc.id);
    rows.push(acc);
    upLsWrite(rows);
    UP.accounts = rows;
    renderUpAccounts(); renderUpAccPick();
    $('up-connect-modal').classList.add('hidden');
    toast('Akun berhasil dihubungkan!', false);
    upLoadAccounts();
    // deteksi nama channel/profil asli di latar belakang
    if (acc && acc.id) {
      api(`/api/social-accounts/${acc.id}/detect-name`, { method: 'POST', body: {} })
        .then((r) => { if (r && r.ok && r.name) upLoadAccounts(); })
        .catch(() => {});
    }
  } catch (e) { toast('Gagal menghubungkan akun: ' + e.message, true); }
}

// event dari BrowserWindow login Electron: banner 'Hubungkan Akun Ini'
if (window.klipku && K.onSocialConnected) {
  K.onSocialConnected((d) => {
    if (!d || !d.platform) return;
    UP_CM.platform = d.platform;
    UP_CM.pendingName = d.name || '';
    // langsung simpan akun hasil login browser
    upCmSave();
  });
}

$('upcm-save').onclick = upCmSave;
$('upcm-back').onclick = () => {
  $('upcm-stage2').classList.add('hidden');
  $('upcm-stage1').classList.remove('hidden');
};
$('upcm-close').onclick = () => { upCmStopPoll(); $('up-connect-modal').classList.add('hidden'); };
$('up-connect-modal').addEventListener('click', (e) => {
  if (e.target === $('up-connect-modal')) { upCmStopPoll(); $('up-connect-modal').classList.add('hidden'); }
});

$('upq-filter').addEventListener('change', upLoadQueue);
$('upq-refresh').onclick = () => loadSchedule();

// ---------- Klippan thumbnail: satu panel per klip momen ----------

const CP_FACES = {}; // cache wajah per clip id

function cpFaceUrl(c, f) {
  const t = Number.isFinite(+f.t) ? Math.max(0, +f.t) : 0;
  let u = `/clips/${c.id}/thumb-frame?at=${t.toFixed(2)}`;
  if (Array.isArray(f.crop) && f.crop.length === 4) u += `&crop=${f.crop.join(',')}`;
  return media(u);
}

function edtPreviewTrans() {
  const v = $('edt-video');
  if (!v) return;
  const t = EDT.trans || 'fade';
  if (t === 'none') return;
  const cls = `edt-tr-${t}`;
  v.classList.remove('edt-tr-fade', 'edt-tr-wipeleft', 'edt-tr-slideup', 'edt-tr-zoomin');
  void v.offsetWidth;
  v.classList.add(cls);
  clearTimeout(v._trT);
  v._trT = setTimeout(() => v.classList.remove(cls), 600);
}

function cpPickClip(c) {
  const v = $('edt-video'); if (v) v.pause();
  const rv = $('edt-result'); if (rv) rv.pause();
  if (EDT.sound && EDT.sound !== 'none') edtPlaySound(EDT.sound);
  EDT.active = c.id;
  edtHeadSync();
  edtResultFileSync();
  renderEditStrip();
  edtLoadVideo();
  edtPreviewSync();
  edtThOnClip();
  edtFacesLoad();
  edtPreviewTrans();
}

async function cpGenerate(c, btn, aiEl) {
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = '…';
  try {
    const artists = [];
    for (const f of EDT.faceCands || []) if (f.name) artists.push(f.name);
    let title = '';
    try {
      const r = await api('/edit/generate-hook-title', {
        method: 'POST',
        body: { clip_id: c.id,
                session_title: (EDT.session && EDT.session.title) || '',
                artists, previous: [] },
      });
      title = String((r && r.title) || '').trim();
    } catch { /* fallback lokal */ }
    if (!title) title = edtLocalTitle(c, artists, []);
    await api(`/clips/${c.id}`, { method: 'PATCH', body: { hook_title: title } });
    c.hook_title = title;
    c.title_pending = 0;
    if (aiEl) { aiEl.textContent = title; aiEl.title = title; }
    toast(`Judul AI baru untuk klip #${c.rank}.`);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = old || '✨ AI';
  }
}

function cpPanel(c) {
  const p = el('div', {
    class: `edt-cp${EDT.active === c.id ? ' on' : ''}`, role: 'button', tabindex: '0',
    title: c.hook_title || '',
    onclick: () => cpPickClip(c),
    onkeydown: (ev) => { if (ev.key === 'Enter') cpPickClip(c); },
  });
  p.append(el('div', { class: 'cp-thumb' },
    c.thumb_path || c.status === 'done'
      ? el('img', { src: `${media(`/clips/${c.id}/thumb`)}&v=${encodeURIComponent(c.updated_at || '')}`, alt: '', loading: 'lazy' })
      : el('div', { class: 'ph' }, '…'),
    el('span', { class: 'cp-rank' }, `#${c.rank}`)));
  const face = el('img', { class: 'cp-face', alt: '' });
  p.append(face);
  if (!(c.id in CP_FACES)) {
    CP_FACES[c.id] = null;
    api(`/clips/${c.id}/faces`)
      .then((r) => {
        const f = (r.faces || [])[0];
        CP_FACES[c.id] = f || false;
        if (f && face.isConnected) face.src = cpFaceUrl(c, f);
      })
      .catch(() => { CP_FACES[c.id] = false; });
  } else if (CP_FACES[c.id]) {
    face.src = cpFaceUrl(c, CP_FACES[c.id]);
  }
  const ai = el('div', { class: 'cp-ai', title: c.hook_title || '' }, c.hook_title || '(tanpa judul)');
  const gen = el('button', { class: 'ghost sm cp-gen', type: 'button',
    onclick: (ev) => { ev.stopPropagation(); cpGenerate(c, ev.currentTarget, ai); } }, '✨ AI');
  const man = el('input', {
    class: 'cp-man', type: 'text', maxlength: '100',
    placeholder: 'Judul manual', value: c.manual_title || '',
    onclick: (ev) => ev.stopPropagation(),
  });
  man.addEventListener('change', async () => {
    const v = man.value.trim();
    c.manual_title = v || null;
    try {
      await api(`/clips/${c.id}`, { method: 'PATCH', body: { manual_title: v } });
      toast(v ? 'Judul manual disimpan.' : 'Judul manual dihapus.');
    } catch (e) { toast(e.message, true); }
  });
  p.append(ai, gen, man);
  return p;
}

function renderClipPanels() {
  const box = $('edt-clippanels');
  if (!box) return;
  box.innerHTML = '';
  const clips = (EDT.clips || []).filter(edtClipReady);
  if (!clips.length) {
    box.append(el('p', { class: 'hint' }, 'Belum ada klip siap — kerjakan klip dulu di halaman Proses.'));
    return;
  }
  for (const c of clips) box.append(cpPanel(c));
}
