// Generate PNG logo platform (SVG yang sama dengan UI Edit) untuk overlay render.
// Jalankan: npx electron tools/gen_platform_logos.js
const { app, BrowserWindow } = require('electron');
const fs = require('fs');
const path = require('path');

const LOGOS = {
  youtube: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path fill="#FF0000" d="M23 12s0-3.8-.5-5.6a3 3 0 0 0-2.1-2.1C18.6 4 12 4 12 4s-6.6 0-8.4.3A3 3 0 0 0 1.5 6.4C1 8.2 1 12 1 12s0 3.8.5 5.6a3 3 0 0 0 2.1 2.1c1.8.3 8.4.3 8.4.3s6.6 0 8.4-.3a3 3 0 0 0 2.1-2.1c.5-1.8.5-5.6.5-5.6z"/><path fill="#fff" d="M9.8 15.5v-7l6 3.5z"/></svg>`,
  facebook: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="11" fill="#1877F2"/><path fill="#fff" d="M15.6 8.2h-1.7a1.6 1.6 0 0 0-1.7 1.7v1.3h3l-.5 3h-2.5v6.8h-3v-6.8H7.5v-3h2.2V9.7c0-2.2 1.4-3.4 3.3-3.4 1 0 1.9.1 2.1.1z"/></svg>`,
  instagram: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><defs><linearGradient id="g" x1="0" y1="1" x2="1" y2="0"><stop offset="0" stop-color="#F58529"/><stop offset=".5" stop-color="#DD2A7B"/><stop offset="1" stop-color="#8134AF"/></linearGradient></defs><rect x="1" y="1" width="22" height="22" rx="6" fill="url(#g)"/><circle cx="12" cy="12" r="4.6" fill="none" stroke="#fff" stroke-width="1.8"/><circle cx="17.2" cy="6.8" r="1.2" fill="#fff"/></svg>`,
  tiktok: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path fill="#25F4EE" d="M16.5 3c.4 2 1.8 3.6 3.8 3.9v3c-1.5 0-2.9-.5-3.9-1.3v6.6c0 3.9-2.8 6.3-6.4 6.3-3.4 0-6-2.6-6-6.1 0-3.7 3-6.4 6.8-6.2v3.1c-2-.3-3.7 1.2-3.7 3.1 0 1.8 1.3 3 3 3 1.9 0 3.1-1.3 3.1-3.4V3z"/><path fill="#FE2C55" d="M16.5 3c.4 2 1.8 3.6 3.8 3.9v3c-1.5 0-2.9-.5-3.9-1.3v6.6c0 3.9-2.8 6.3-6.4 6.3-3.4 0-6-2.6-6-6.1 0-3.7 3-6.4 6.8-6.2v3.1c-2-.3-3.7 1.2-3.7 3.1 0 1.8 1.3 3 3 3 1.9 0 3.1-1.3 3.1-3.4V3z" opacity=".85" transform="translate(.6 -.4) scale(.94)"/></svg>`,
};

app.whenReady().then(async () => {
  const out = path.join(__dirname, '..', 'backend', 'assets', 'plat');
  fs.mkdirSync(out, { recursive: true });
  const win = new BrowserWindow({
    show: false, width: 256, height: 256,
    transparent: true, backgroundColor: '#00000000',
    webPreferences: { offscreen: true },
  });
  for (const [k, svg] of Object.entries(LOGOS)) {
    const inner = svg.replace('viewBox="0 0 24 24"', 'width="216" height="216" viewBox="0 0 24 24"');
    const html = `<!doctype html><html><body style="margin:0;width:256px;height:256px;overflow:hidden;display:flex;align-items:center;justify-content:center;background:transparent">${inner}</body></html>`;
    await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html));
    await new Promise(r => setTimeout(r, 200));
    const img = await win.webContents.capturePage();
    fs.writeFileSync(path.join(out, k + '.png'), img.toPNG());
    console.log('wrote', k + '.png');
  }
  app.quit();
});
