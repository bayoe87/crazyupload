// Sinkronkan ui/ (sumber bersama desktop) → mobile/www (bundle APK).
// Menambahkan modul apk/* (shim + pipeline) dan menyuntik <script> ke index.html.
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..', '..');
const UI = path.join(ROOT, 'ui');
const WWW = path.join(__dirname, '..', 'www');
const APK_DIR = path.join(__dirname, '..', 'apk');

// urutan script — apk-pre harus pertama (shim), pipeline terakhir (memakai sisanya)
const APK_SCRIPTS = ['apk-pre.js', 'captions.js', 'transcribe.js', 'pipeline.js'];

function copyDir(src, dst) {
  fs.mkdirSync(dst, { recursive: true });
  for (const e of fs.readdirSync(src, { withFileTypes: true })) {
    const s = path.join(src, e.name);
    const d = path.join(dst, e.name);
    if (e.isDirectory()) copyDir(s, d);
    else fs.copyFileSync(s, d);
  }
}

// bersihkan www lalu salin ulang (jaga file hasil generate)
fs.rmSync(WWW, { recursive: true, force: true });
fs.mkdirSync(WWW, { recursive: true });
copyDir(UI, WWW);

// aset APK
fs.copyFileSync(path.join(__dirname, '..', 'apk-styles.json'), path.join(WWW, 'apk-styles.json'));
for (const f of APK_SCRIPTS) {
  fs.copyFileSync(path.join(APK_DIR, f), path.join(WWW, f));
}

// suntik script apk/* SEBELUM app.js di index.html
const idxPath = path.join(WWW, 'index.html');
let html = fs.readFileSync(idxPath, 'utf8');
if (!html.includes('apk-pre.js')) {
  const tags = APK_SCRIPTS.map((f) => `<script src="${f}"></script>`).join('\n');
  html = html.replace(
    /<script src="app\.js/,
    tags + '\n<script src="app.js'
  );
  fs.writeFileSync(idxPath, html);
}
console.log('[sync-www] ui/ → www/ + ' + APK_SCRIPTS.join(', ') + ' OK');
