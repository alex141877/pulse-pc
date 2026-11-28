const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('pulsepcDesktop', {
  checkUpdate: () => ipcRenderer.invoke('check-update'),
  connect: (url, user) => ipcRenderer.invoke('connect', url, user)
});
