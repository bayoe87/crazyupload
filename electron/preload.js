const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('klipku', {
  backendInfo: () => ipcRenderer.invoke('backend:info'),
  backendLog: () => ipcRenderer.invoke('backend:log'),
  openPath: (p) => ipcRenderer.invoke('shell:openPath', p),
  showItem: (p) => ipcRenderer.invoke('shell:showItem', p),
  openExternal: (url) => ipcRenderer.invoke('shell:openExternal', url),
  pickVideo: () => ipcRenderer.invoke('dialog:pickVideo'),
  pickMedia: () => ipcRenderer.invoke('dialog:pickMedia'),
  readClipboard: () => ipcRenderer.invoke('clipboard:readText'),
  pickFolder: () => ipcRenderer.invoke('dialog:pickFolder'),
  pickImage: () => ipcRenderer.invoke('dialog:pickImage'),
  pickImages: () => ipcRenderer.invoke('dialog:pickImages'),
  pickFonts: () => ipcRenderer.invoke('dialog:pickFonts'),
  relaunch: () => ipcRenderer.invoke('app:relaunch'),
  setPowerSave: (on) => ipcRenderer.invoke(on ? 'power:hold' : 'power:release'),
  notify: (title, body) => ipcRenderer.invoke('notify:show', title, body),
  openSocialLogin: (platform, accountId) => ipcRenderer.invoke('social:openLogin', platform, accountId),
  onSocialConnected: (cb) => ipcRenderer.on('social:connected', (_e, d) => cb(d)),
  // path asli file yang di-drag ke jendela (Electron 32+)
  pathForFile: (file) => webUtils.getPathForFile(file),
});
