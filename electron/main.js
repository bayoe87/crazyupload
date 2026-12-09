// Klipku Custom Edition - proses utama Electron.
// Menjalankan backend Python (embeddable / standalone) di 127.0.0.1 dengan port acak + token acak.
const { app, BrowserWindow, ipcMain, shell, dialog, clipboard } = require('electron');
const { spawn } = require('child_process');
const crypto = require('crypto');
const net = require('net');
const path = require('path');
const fs = require('fs');

let backend = null;
let backendInfo = null;
let lastLog = [];
let mainWin = null;

function engineDir() {
  // Saat terpasang: <install>/resources/engine. Saat dev: <repo>/engine.
  return app.isPackaged
    ? path.join(process.resourcesPath, 'engine')
    : path.join(__dirname, '..', 'engine');
}

function pythonBin() {
  // Windows: engine/python/python.exe. macOS: engine/python/bin/python3 (python-build-standalone).
  const eng = engineDir();
  const candidates = [
    path.join(eng, 'python', 'python.exe'),
    path.join(eng, 'python', 'bin', 'python3'),
    path.join(eng, 'python', 'bin', 'python'),
  ];
  return candidates.find((p) => fs.existsSync(p)) || candidates[0];
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function log(line) {
  lastLog.push(line);
  if (lastLog.length > 200) lastLog = lastLog.slice(-200);
}

async function startBackend() {
  const eng = engineDir();
  const py = pythonBin();
  const server = path.join(eng, 'backend', 'server.py');
  if (!fs.existsSync(py)) throw new Error(`Python tidak ditemukan: ${py}`);
  if (!fs.existsSync(server)) throw new Error(`Server backend tidak ditemukan: ${server}`);

  const port = await freePort();
  const token = crypto.randomBytes(24).toString('hex');
  const dataDir = path.join(app.getPath('appData'), 'Klipku');
  const outDir = 'E:\\!!!Clipper\\CRAZY UPLOAD';
  fs.mkdirSync(dataDir, { recursive: true });

  const proc = spawn(py, [server, '--port', String(port)], {
    cwd: path.dirname(server),
    windowsHide: true,
    env: {
      ...process.env,
      KLIPKU_TOKEN: token,
      KLIPKU_ENGINE: eng,
      KLIPKU_DATA: dataDir,
      KLIPKU_OUTPUT: outDir,
      PYTHONUTF8: '1',
      PYTHONDONTWRITEBYTECODE: '1',
    },
  });
  backend = proc;
  proc.stdout.on('data', (d) => log(d.toString()));
  proc.stderr.on('data', (d) => log(d.toString()));
  proc.on('exit', (code) => log(`[backend keluar, kode ${code}]\n`));

  backendInfo = { url: `http://127.0.0.1:${port}`, token };
  return backendInfo;
}

function stopBackend() {
  if (backend && !backend.killed) {
    const p = backend;
    backend = null;
    p.kill();
  }
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1100,
    height: 760,
    title: 'Crazy Upload',
    backgroundColor: '#070b12',
    icon: path.join(__dirname, '..', 'ui', 'assets', 'icon-64.png'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  mainWin = win;
  win.setMenuBarVisibility(false);
  win.loadFile(path.join(__dirname, '..', 'ui', 'index.html'));
}

ipcMain.handle('backend:info', () => backendInfo);
ipcMain.handle('backend:log', () => lastLog.join(''));
ipcMain.handle('shell:openPath', (_e, p) => shell.openPath(p));
ipcMain.handle('shell:showItem', (_e, p) => shell.showItemInFolder(p));
ipcMain.handle('shell:openExternal', (_e, url) => {
  if (/^https:\/\//.test(url)) return shell.openExternal(url);
});
ipcMain.handle('clipboard:readText', () => {
  try { return clipboard.readText(); } catch { return ''; }
});
ipcMain.handle('dialog:pickVideo', async () => {
  const r = await dialog.showOpenDialog({
    properties: ['openFile'],
    filters: [{ name: 'Video', extensions: ['mp4', 'mov', 'mkv', 'webm', 'm4v', 'avi'] }],
  });
  return r.canceled ? null : r.filePaths[0];
});
ipcMain.handle('dialog:pickImage', async () => {
  const r = await dialog.showOpenDialog({
    properties: ['openFile'],
    filters: [{ name: 'Gambar', extensions: ['png', 'jpg', 'jpeg', 'webp'] }],
  });
  return r.canceled ? null : r.filePaths[0];
});
ipcMain.handle('dialog:pickFonts', async () => {
  const r = await dialog.showOpenDialog({
    properties: ['openFile', 'multiSelections'],
    filters: [{ name: 'Font', extensions: ['ttf', 'otf'] }],
  });
  return r.canceled ? [] : r.filePaths;
});
ipcMain.handle('app:relaunch', () => { stopBackend(); app.relaunch(); app.exit(0); });

// ---------- Login sosmed via Chrome/Edge asli (tanpa Playwright, lolos keamanan Google) ----------
const SOCIAL_URLS = {
  youtube: 'https://studio.youtube.com',
  facebook: 'https://www.facebook.com',
  instagram: 'https://www.instagram.com',
  tiktok: 'https://www.tiktok.com/tiktokstudio/upload',
};
const CHROME_CANDIDATES = [
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  process.env.LOCALAPPDATA + '\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
];

ipcMain.handle('social:openLogin', (_e, platform, accountId) => {
  const plat = String(platform || '').toLowerCase();
  const url = SOCIAL_URLS[plat];
  if (!url) return { ok: false, error: 'Platform tidak dikenal.' };
  const exe = CHROME_CANDIDATES.find((p) => p && fs.existsSync(p));
  if (!exe) return { ok: false, error: 'Chrome/Edge tidak ditemukan di instalasi standar.' };
  const profDir = path.join(app.getPath('appData'), 'Klipku', 'browser_profiles', `social_${plat}`);
  fs.mkdirSync(profDir, { recursive: true });
  const child = spawn(exe, [
    `--user-data-dir=${profDir}`,
    '--no-first-run',
    '--no-default-browser-check',
    url,
  ], { detached: true, stdio: 'ignore', windowsHide: false });
  child.unref();
  return { ok: true, profileDir: profDir };
});

ipcMain.handle('dialog:pickFolder', async () => {
  const r = await dialog.showOpenDialog({ properties: ['openDirectory', 'createDirectory'] });
  return r.canceled ? null : r.filePaths[0];
});

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.whenReady().then(async () => {
    try {
      await startBackend();
    } catch (err) {
      log(`[gagal start backend] ${err.message}\n`);
    }
    createWindow();
  });
  app.on('window-all-closed', () => {
    stopBackend();
    app.quit();
  });
  app.on('before-quit', stopBackend);
}
