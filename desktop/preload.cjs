const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('pulsepcDesktop', {
  checkUpdate: () => ipcRenderer.invoke('check-update'),
  updateStatus: () => ipcRenderer.invoke('update-status'),
  installUpdate: () => ipcRenderer.invoke('install-update'),
  connect: (url, user) => ipcRenderer.invoke('connect', url, user)
});
