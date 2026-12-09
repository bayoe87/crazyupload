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

// ---------- Login sosmed via BrowserWindow Electron (tanpa Playwright) ----------
const SOCIAL_URLS = {
  youtube: 'https://accounts.google.com/ServiceLogin?service=youtube&continue=https://studio.youtube.com',
  facebook: 'https://www.facebook.com/login',
  instagram: 'https://www.instagram.com/accounts/login/',
  tiktok: 'https://www.tiktok.com/login',
};
const socialWins = new Map(); // platform -> BrowserWindow

ipcMain.handle('social:openLogin', (_e, platform) => {
  const plat = String(platform || '').toLowerCase();
  const url = SOCIAL_URLS[plat];
  if (!url) return { ok: false, error: 'Platform tidak dikenal.' };
  const old = socialWins.get(plat);
  if (old && !old.isDestroyed()) { old.focus(); return { ok: true, existing: true }; }
  const { session } = require('electron');
  const ses = session.fromPartition(`persist:social_${plat}`);
  const win = new BrowserWindow({
    width: 1080,
    height: 740,
    title: `Hubungkan Akun ${plat} ke CRAZY UPLOAD`,
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'social-preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      session: ses,
    },
  });
  socialWins.set(plat, win);
  win.webContents.setUserAgent(
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36');
  const injectBanner = () => {
    win.webContents.executeJavaScript(`(() => {
      if (document.getElementById('cu-connect-banner')) return;
      const bar = document.createElement('div');
      bar.id = 'cu-connect-banner';
      bar.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;' +
        'display:flex;align-items:center;justify-content:center;gap:12px;' +
        'padding:10px 16px;background:linear-gradient(135deg,#0f172a,#1e293b);' +
        'color:#fff;font:600 13px/1.4 system-ui,sans-serif;box-shadow:0 4px 20px rgba(0,0,0,.4);';
      bar.innerHTML = '<span>CRAZY UPLOAD — Silakan login ke akun Anda, lalu klik tombol di samping:</span>';
      const btn = document.createElement('button');
      btn.textContent = 'Hubungkan Akun Ini';
      btn.style.cssText = 'border:0;border-radius:8px;padding:8px 16px;cursor:pointer;' +
        'background:#22c55e;color:#04120a;font-weight:800;font-size:13px;';
      btn.onclick = () => {
        let name = '';
        try {
          name = (document.querySelector('ytcp-account-button, #channel-name, [data-username], .username, header h1, h1') || {}).textContent || '';
        } catch (e) {}
        name = (name || document.title || '').trim().slice(0, 80);
        window.crazySocial.connect(JSON.stringify({ platform: '${plat}', name, title: document.title, url: location.href }));
        btn.textContent = 'Tersambung!';
        btn.disabled = true;
      };
      bar.appendChild(btn);
      document.documentElement.appendChild(bar);
    })()`);
  };
  win.webContents.on('did-finish-load', injectBanner);
  win.on('closed', () => socialWins.delete(plat));
  win.loadURL(url);
  return { ok: true };
});

ipcMain.on('social:connected', (_e, payload) => {
  let info = {};
  try { info = typeof payload === 'string' ? JSON.parse(payload) : (payload || {}); } catch { info = {}; }
  const plat = String(info.platform || '').toLowerCase();
  const win = socialWins.get(plat);
  if (win && !win.isDestroyed()) win.close();
  socialWins.delete(plat);
  if (mainWin && !mainWin.isDestroyed()) {
    mainWin.webContents.send('social:connected', {
      platform: plat,
      name: String(info.name || '').trim().slice(0, 80),
      title: String(info.title || '').slice(0, 120),
    });
  }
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
