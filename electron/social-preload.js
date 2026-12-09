const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('crazySocial', {
  connect: (payload) => ipcRenderer.send('social:connected', payload),
});
