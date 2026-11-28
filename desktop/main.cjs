const { app, BrowserWindow, ipcMain } = require('electron');
const { autoUpdater } = require('electron-updater');
const { existsSync } = require('node:fs');
const { spawn } = require('node:child_process');
const path = require('node:path');

const ui = path.join(__dirname, 'ui', 'index.html');
function openWindow() {
  const win = new BrowserWindow({
    width: 1160, height: 820, minWidth: 400, minHeight: 500, autoHideMenuBar: true,
    backgroundColor: '#101821',
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), sandbox: true, contextIsolation: true }
  });
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', event => event.preventDefault());
  win.loadFile(ui);
}
ipcMain.handle('connect', (event, address, user) => {
  if (!event.senderFrame?.url.startsWith('file:')) throw Error('Origine invalide.');
  const host = new URL(address).hostname;
  if (!/^[a-z0-9][a-z0-9.-]*[a-z0-9]$/i.test(host) || !/^[a-z_][a-z0-9_-]*$/i.test(user)) {
    throw Error('Adresse ou utilisateur SSH invalide.');
  }
  return new Promise((resolve, reject) => {
    const terminal = spawn(process.env.ComSpec || 'cmd.exe',
      ['/d','/s','/c','start','PulsePC SSH','ssh.exe','-tt',user + '@' + host,'su','-'],
      { detached: true, stdio: 'ignore', windowsHide: true });
    terminal.once('error', reject);
    terminal.once('spawn', () => { terminal.unref(); resolve(); });
  });
});
let update = {phase:'idle'};
async function checkUpdate() {
  if (!app.isPackaged) {
    update = {phase:'error',message:'Les mises à jour sont disponibles dans la version installée.'};
  } else if (!['checking','downloading','ready','installing'].includes(update.phase)) {
    update = {phase:'checking'};
    try {
      await autoUpdater.checkForUpdates();
    } catch {
      update = {phase:'error',message:'Impossible de contacter GitHub. Réessaie plus tard.'};
    }
  }
  return update;
}
ipcMain.handle('check-update', checkUpdate);
ipcMain.handle('update-status', () => update);
ipcMain.handle('install-update', () => {
  if (update.phase === 'ready') {
    update = {...update,phase:'installing'};
    setTimeout(()=>autoUpdater.quitAndInstall(false,true),250);
  }
  return update;
});
app.whenReady().then(() => {
  openWindow();
  const tailscale = path.join(process.env.ProgramFiles || 'C:\\Program Files','Tailscale','tailscale.exe');
  if (existsSync(tailscale)) {
    const process = spawn(tailscale,['up'],{windowsHide:true,stdio:'ignore'});
    process.on('error', console.error);
  }
  if (app.isPackaged) {
    autoUpdater.autoInstallOnAppQuit = true;
    autoUpdater.on('error', error => {
      console.warn('PulsePC update',error.message);
      update = {phase:'error',message:'La mise à jour a échoué. Réessaie plus tard.'};
    });
    autoUpdater.on('update-not-available', () => { update = {phase:'current'}; });
    autoUpdater.on('update-available', info => { update = {phase:'downloading',version:info.version}; });
    autoUpdater.on('download-progress', progress => { update = {...update,phase:'downloading',percent:progress.percent}; });
    autoUpdater.on('update-downloaded', info => { update = {phase:'ready',version:info.version}; });
    checkUpdate();
    setInterval(checkUpdate, 4 * 60 * 60 * 1000).unref();
  }
});
app.on('window-all-closed', () => app.quit());
