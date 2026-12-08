// Bridge between the window and the main process (no Node in the page).
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("neos", {
  platform: process.platform,
  info: () => ipcRenderer.invoke("info"),
  pickImage: () => ipcRenderer.invoke("pick-image"),
  pickFile: extensions => ipcRenderer.invoke("pick-file", extensions),
  pickFolder: () => ipcRenderer.invoke("pick-folder"),
  appSettings: () => ipcRenderer.invoke("app-settings"),
  setAppSettings: changes => ipcRenderer.invoke("set-app-settings", changes),
  applyThemeChrome: theme => ipcRenderer.invoke("apply-theme-chrome", theme),
  showItem: p => ipcRenderer.invoke("show-item", p),
  openPath: p => ipcRenderer.invoke("open-path", p),
  copyAgentPrompt: () => ipcRenderer.invoke("copy-agent-prompt"),
  checkUpdates: opts => ipcRenderer.invoke("check-updates", opts),
  openUpdateLink: kind => ipcRenderer.invoke("open-update-link", kind),
  onUpdateStatus: cb => ipcRenderer.on("update-status", (_e, info) => cb(info)),
  firmwareStatus: () => ipcRenderer.invoke("firmware-status"),
  firmwareStart: opts => ipcRenderer.invoke("firmware-start", opts),
  firmwareReply: (id, action) => ipcRenderer.invoke("firmware-reply", { id, action }),
  firmwareCancel: () => ipcRenderer.invoke("firmware-cancel"),
  onFirmwareEvent: cb => ipcRenderer.on("firmware-event", (_e, evt) => cb(evt)),
  openZadig: () => ipcRenderer.invoke("open-zadig"),
  restartService: () => ipcRenderer.invoke("restart-service"),
  onServiceExit: cb => ipcRenderer.on("service-exit", (_e, code) => cb(code)),
  onServiceRestarted: cb => ipcRenderer.on("service-restarted", (_e, info) => cb(info)),
});
