// Preload bridge for the macOS always-on-top permission companion guide window.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("neosGuide", {
  getState: () => ipcRenderer.invoke("mac-guide:state"),
  startAppDrag: () => ipcRenderer.send("mac-guide:start-drag"),
  openSettings: pane => ipcRenderer.invoke("mac-guide:open-settings", pane),
  revealApp: () => ipcRenderer.invoke("mac-guide:reveal-app"),
  relaunch: () => ipcRenderer.invoke("mac-guide:relaunch"),
  close: () => ipcRenderer.invoke("mac-guide:close"),
  enableSystemMedia: () => ipcRenderer.invoke("mac-guide:enable-system-media"),
  onState: cb => ipcRenderer.on("mac-guide:state", (_e, state) => cb(state)),
});
