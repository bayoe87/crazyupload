// Sinkronkan ui/ (sumber bersama desktop) → mobile/www (bundle APK).
// Menambahkan apk-pre.js + apk-styles.json dan menyuntik <script> ke index.html.
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..', '..');
const UI = path.join(ROOT, 'ui');
const WWW = path.join(__dirname, '..', 'www');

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
fs.copyFileSync(path.join(__dirname, '..', 'apk', 'apk-pre.js'), path.join(WWW, 'apk-pre.js'));

// suntik apk-pre.js SEBELUM app.js di index.html
const idxPath = path.join(WWW, 'index.html');
let html = fs.readFileSync(idxPath, 'utf8');
if (!html.includes('apk-pre.js')) {
  html = html.replace(
    /<script src="app\.js/,
    '<script src="apk-pre.js"></script>\n<script src="app.js'
  );
  fs.writeFileSync(idxPath, html);
}
console.log('[sync-www] ui/ → www/ + apk-pre.js OK');
