"use strict";

const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");

function loadMain({
  argv = [],
  env = {},
  spawnFn = null,
  platform = "win32",
  electronOverrides = {},
  isPackaged = false,
  version = "1.7.4",
  singleInstance = false,
  beforeRun = null,
} = {}) {
  const appDir = path.join(ROOT, "app");
  const handlers = new Map();
  const appEvents = new Map();
  const exits = [];
  const winActions = [];
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), "neos75-svc-test-"));
  const appDataDir = path.join(tempRoot, "roaming");
  const tempDir = path.join(tempRoot, "temp");
  fs.mkdirSync(appDataDir, { recursive: true });
  fs.mkdirSync(tempDir, { recursive: true });

  const sentEvents = [];
  const mainFrame = { id: 1 };
  let minimized = false;
  const fakeWin = {
    isDestroyed: () => false,
    isMinimized: () => minimized,
    setMinimized: v => { minimized = v; },
    restore: () => { minimized = false; winActions.push("restore"); },
    show: () => { winActions.push("show"); },
    moveTop: () => { winActions.push("moveTop"); },
    setAlwaysOnTop: flag => { winActions.push(`alwaysOnTop:${flag}`); },
    focus: () => { winActions.push("focus"); },
    loadFile: () => {},
    on: () => {},
    once: () => {},
    webContents: {
      mainFrame,
      send: (ch, payload) => sentEvents.push({ ch, payload }),
    },
  };

  let resolveReady;
  const readyPromise = new Promise(r => { resolveReady = r; });

  const electron = {
    app: {
      isPackaged,
      getVersion: () => version,
      getPath: kind => (kind === "temp" ? tempDir : appDataDir),
      setPath() {},
      getLoginItemSettings: () => ({ wasOpenedAtLogin: false, openAtLogin: false }),
      setLoginItemSettings() {},
      requestSingleInstanceLock: () => singleInstance,
      on: (ev, fn) => appEvents.set(ev, fn),
      whenReady: () => readyPromise,
      quit: () => exits.push("quit"),
      exit: code => exits.push(code),
    },
    BrowserWindow: class {
      constructor() {
        winActions.push("createWindow");
        return fakeWin;
      }
    },
    Menu: { buildFromTemplate: items => items },
    Tray: class { setToolTip() {} setContextMenu() {} on() {} },
    ipcMain: { handle: (name, fn) => handlers.set(name, fn) },
    dialog: { showOpenDialog: async () => ({ canceled: true, filePaths: [] }), showErrorBox() {}, showMessageBox() {} },
    nativeImage: { createFromPath: () => ({ isEmpty: () => true, resize: () => ({}) }) },
    nativeTheme: { shouldUseDarkColors: true, on() {} },
    shell: { showItemInFolder() {}, openPath: async () => "", openExternal: async () => true },
    clipboard: { writeText() {} },
    net: null,
    powerMonitor: new EventEmitter(),
    ...electronOverrides,
  };

  if (beforeRun) beforeRun({ appDataDir, tempDir, tempRoot });

  const cpMod = spawnFn ? { ...require("node:child_process"), spawn: spawnFn } : require("node:child_process");
  const cleanEnv = { APPDATA: appDataDir, LOCALAPPDATA: path.join(tempRoot, "local"), ...env };
  const context = vm.createContext({
    __dirname: appDir,
    __filename: path.join(appDir, "main.js"),
    URL,
    Buffer,
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    process: {
      platform,
      arch: "x64",
      pid: process.pid,
      resourcesPath: path.join(tempRoot, "resources"),
      execPath: path.join(tempRoot, "Neos75Screen.exe"),
      argv: ["electron", ".", ...argv],
      env: cleanEnv,
      kill: process.kill.bind(process),
    },
    require: name => {
      if (name === "electron") return electron;
      if (name === path.join(appDir, "main", "render")) return { startRenderBridge: async () => null };
      if (name === "child_process") return cpMod;
      return require(name);
    },
  });
  vm.runInContext(fs.readFileSync(path.join(appDir, "main.js"), "utf8"), context, { filename: path.join(appDir, "main.js") });
  return { context, electron, handlers, appEvents, exits, winActions, resolveReady, tempRoot, appDataDir, tempDir, fakeWin, sentEvents };
}

module.exports = { loadMain };
