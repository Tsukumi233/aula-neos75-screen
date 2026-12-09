const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function createFakeAutoUpdater() {
  class FakeCancellationToken {
    constructor() {
      this.cancelled = false;
      this._listeners = [];
    }
    onCancel(fn) {
      this._listeners.push(fn);
    }
    cancel() {
      if (this.cancelled) return;
      this.cancelled = true;
      for (const fn of this._listeners) fn();
    }
  }
  const emitter = new EventEmitter();
  const calls = {
    checkForUpdates: 0,
    downloadUpdate: 0,
    quitAndInstall: [],
  };
  const autoUpdater = Object.assign(emitter, {
    autoDownload: true,
    autoInstallOnAppQuit: true,
    autoRunAppAfterInstall: false,
    disableWebInstaller: false,
    allowPrerelease: true,
    allowDowngrade: true,
    logger: null,
    _checkHandler: async () => ({ isUpdateAvailable: false, updateInfo: { version: "1.6.1" } }),
    _downloadHandler: async () => [],
    async checkForUpdates() {
      calls.checkForUpdates += 1;
      return this._checkHandler();
    },
    async downloadUpdate(token) {
      calls.downloadUpdate += 1;
      return this._downloadHandler(token);
    },
    quitAndInstall(isSilent, isForceRunAfter) {
      calls.quitAndInstall.push({ isSilent, isForceRunAfter });
    },
  });
  return { autoUpdater, CancellationToken: FakeCancellationToken, calls };
}

function loadMain({ version = "1.6.1", isPackaged = false, platform = "win32", arch = "x64", httpsGet = null, fakeUpdater = null, env = {} } = {}) {
  const appDir = path.join(__dirname, "../app");
  const handlers = new Map();
  const appListeners = new Map();
  const exited = [];
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), "neos75-upd-test-"));
  const electron = {
    app: {
      isPackaged,
      getVersion: () => version,
      getPath: kind => (kind === "temp" ? tempRoot : tempRoot),
      setPath() {},
      getLoginItemSettings: () => ({ wasOpenedAtLogin: false, openAtLogin: false }),
      setLoginItemSettings() {},
      requestSingleInstanceLock: () => false,
      on: (evt, fn) => appListeners.set(evt, fn),
      quit() {},
      exit: code => exited.push(code),
    },
    ipcMain: { handle: (name, handler) => handlers.set(name, handler) },
    nativeTheme: { shouldUseDarkColors: true, on() {} },
    net: null,
  };
  const httpsMod = httpsGet ? { ...require("node:https"), get: httpsGet } : require("node:https");
  const context = vm.createContext({
    __dirname: appDir,
    URL,
    Buffer,
    AbortController,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    process: {
      platform,
      arch,
      pid: process.pid,
      resourcesPath: path.join(tempRoot, "resources"),
      execPath: platform === "win32" ? path.join(tempRoot, "app", "Neos75Screen.exe") : path.join(tempRoot, "Neos75Screen.app/Contents/MacOS/Neos75Screen"),
      argv: [],
      env: { NEOS75_HOME: path.join(tempRoot, "home"), ...env },
      kill: process.kill.bind(process),
    },
    require: name => {
      if (name === "electron") return electron;
      if (name === "https") return httpsMod;
      if (name === "electron-updater" && fakeUpdater) return fakeUpdater;
      return require(name);
    },
  });
  vm.runInContext(fs.readFileSync(path.join(appDir, "main.js"), "utf8"), context);
  if (fakeUpdater) {
    context.__fakeUpdater = fakeUpdater;
    vm.runInContext("loadAutoUpdaterOverride = () => __fakeUpdater", context);
  }
  return { context, handlers, appListeners, exited, tempRoot };
}

test("packaged Windows uses electron-updater for checkForUpdates and sanitizes HTML release notes", async () => {
  const fake = createFakeAutoUpdater();
  fake.autoUpdater._checkHandler = async () => ({
    isUpdateAvailable: true,
    updateInfo: {
      version: "1.7.0",
      tag: "v1.7.0",
      releaseDate: "2026-12-10T08:00:00.000Z",
      releaseNotes: "<h3>更新内容</h3><ul><li>接入 electron-updater 自动更新</li><li>顶栏新增显眼更新提醒 &amp; 开关</li></ul><script>alert(1)</script>",
      files: [{ url: "Neos75Screen-Setup-1.7.0.exe", size: 215000000, sha512: "abc" }],
    },
  });
  const { handlers, tempRoot } = loadMain({ version: "1.6.1", isPackaged: true, platform: "win32", fakeUpdater: fake });
  try {
    const res = await handlers.get("check-updates")(null, { force: true });
    assert.equal(fake.calls.checkForUpdates, 1);
    assert.equal(fake.autoUpdater.autoDownload, false);
    assert.equal(fake.autoUpdater.autoInstallOnAppQuit, false);
    assert.equal(fake.autoUpdater.disableWebInstaller, true);
    assert.equal(fake.autoUpdater.allowPrerelease, false);
    assert.equal(res.error, null);
    assert.equal(res.hasUpdate, true);
    assert.equal(res.latest, "1.7.0");
    assert.equal(res.canAutoUpdate, true);
    assert.equal(res.autoUpdateKind, "electron-updater");
    assert.equal(res.engine, "electron-updater");
    assert.equal(res.assetName, "Neos75Screen-Setup-1.7.0.exe");
    assert.equal(res.assetSize, 215000000);
    assert.equal(res.releaseUrl, "https://github.com/Tsukumi233/aula-neos75-screen/releases/tag/v1.7.0");
    assert.equal(res.downloadUrl, "https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.7.0/Neos75Screen-Setup-1.7.0.exe");
    assert.match(res.notes, /- 接入 electron-updater 自动更新/);
    assert.match(res.notes, /& 开关/);
    assert.doesNotMatch(res.notes, /<script>/i);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("falls back cleanly to GitHub Releases API when latest.yml is missing from a release", async () => {
  const fake = createFakeAutoUpdater();
  fake.autoUpdater._checkHandler = async () => {
    const err = new Error("Cannot find latest.yml in the latest release artifacts");
    err.code = "ERR_UPDATER_CHANNEL_FILE_NOT_FOUND";
    throw err;
  };
  const { context, handlers, tempRoot } = loadMain({ version: "1.6.0", isPackaged: true, platform: "win32", fakeUpdater: fake });
  try {
    context.release = {
      tag_name: "v1.6.1",
      html_url: "https://github.com/Tsukumi233/aula-neos75-screen/releases/tag/v1.6.1",
      body: "- Fallback release note",
      assets: [{
        name: "Neos75Screen-Setup-1.6.1.exe",
        browser_download_url: "https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.6.1/Neos75Screen-Setup-1.6.1.exe",
        size: 216702163,
      }],
    };
    vm.runInContext("fetchJsonHttps = async () => release", context);

    const res = await handlers.get("check-updates")(null, { force: true });
    assert.equal(res.error, null);
    assert.equal(res.hasUpdate, true);
    assert.equal(res.latest, "1.6.1");
    assert.equal(res.engine, "github-api");
    assert.equal(res.canAutoUpdate, false);
    assert.equal(res.assetName, "Neos75Screen-Setup-1.6.1.exe");
    assert.equal(res.downloadUrl, "https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.6.1/Neos75Screen-Setup-1.6.1.exe");
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("startInAppUpdate guards flashing.lock, supports CancellationToken cancel/retry, stops neos75d, and calls quitAndInstall(true, true)", async () => {
  let shutdownHits = 0;
  let shutdownToken = null;
  const srv = http.createServer((req, res) => {
    if (req.method === "GET" && req.url === "/api/health") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true, pid: process.pid }));
      return;
    }
    if (req.method === "POST" && req.url === "/api/shutdown") {
      shutdownHits += 1;
      shutdownToken = req.headers["x-neos75-token"];
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true }));
      return;
    }
    res.writeHead(404);
    res.end();
  });
  await new Promise(resolve => srv.listen(0, "127.0.0.1", resolve));
  const port = srv.address().port;

  const fake = createFakeAutoUpdater();
  fake.autoUpdater._checkHandler = async () => ({
    isUpdateAvailable: true,
    updateInfo: {
      version: "1.7.0",
      tag: "v1.7.0",
      files: [{ url: "Neos75Screen-Setup-1.7.0.exe", size: 100000 }],
    },
  });

  let blockDownload = true;
  fake.autoUpdater._downloadHandler = token => new Promise((resolve, reject) => {
    fake.autoUpdater.emit("download-progress", { percent: 35, transferred: 35000, total: 100000, bytesPerSecond: 2048000 });
    if (blockDownload) {
      token.onCancel(() => {
        const err = new Error("Cancelled");
        err.name = "CancellationError";
        reject(err);
      });
      return;
    }
    setTimeout(() => {
      fake.autoUpdater.emit("download-progress", { percent: 99, transferred: 99000, total: 100000, bytesPerSecond: 4096000 });
      fake.autoUpdater.emit("update-downloaded", { version: "1.7.0" });
      resolve(["Neos75Screen-Setup-1.7.0.exe"]);
    }, 15);
  });

  const { context, handlers, tempRoot } = loadMain({
    version: "1.6.1",
    isPackaged: true,
    platform: "win32",
    fakeUpdater: fake,
  });
  try {
    const home = path.join(tempRoot, "home");
    const previewsDir = path.join(home, "previews");
    fs.mkdirSync(previewsDir, { recursive: true });
    fs.writeFileSync(path.join(previewsDir, "stale.png"), "png", "utf8");
    fs.writeFileSync(
      path.join(home, "service.json"),
      JSON.stringify({ port, token: "tok-test-170", pid: process.pid }),
      "utf8",
    );

    const progressEvents = [];
    const mainFrame = {};
    vm.runInContext("win = __testWin", Object.assign(context, {
      __testWin: {
        isDestroyed: () => false,
        webContents: {
          mainFrame,
          send: (ch, data) => { if (ch === "update-progress") progressEvents.push(data); },
        },
      },
    }));

    // 1. Refuse update while flashing.lock holds an active PID
    const lockFile = path.join(home, "flashing.lock");
    fs.writeFileSync(lockFile, JSON.stringify({ pid: process.pid }), "utf8");
    const locked = await handlers.get("install-update")({ senderFrame: mainFrame });
    assert.equal(locked.ok, false);
    assert.match(locked.error, /正在刷写屏幕固件/);
    fs.rmSync(lockFile, { force: true });

    // 2. Start download, cancel mid-flight via IPC
    const pendingCancel = handlers.get("install-update")({ senderFrame: mainFrame });
    for (let i = 0; i < 30 && !progressEvents.some(e => e.state === "downloading" && e.transferred > 0); i++) {
      await new Promise(r => setTimeout(r, 15));
    }
    const cancelRes = handlers.get("cancel-update")({ senderFrame: mainFrame });
    assert.equal(cancelRes.ok, true);
    const cancelled = await pendingCancel;
    assert.equal(cancelled.ok, false);
    assert.equal(cancelled.cancelled, true);
    assert.equal(progressEvents.at(-1).state, "cancelled");
    assert.equal(fake.calls.quitAndInstall.length, 0);

    // 3. Immediate retry completes download, clears previews, stops neos75d, calls quitAndInstall(true, true)
    progressEvents.length = 0;
    blockDownload = false;
    const ok = await handlers.get("install-update")({ senderFrame: mainFrame });
    assert.equal(ok.ok, true);
    assert.equal(ok.installing, true);
    assert.equal(ok.version, "1.7.0");
    assert.equal(shutdownHits, 1, "neos75d must receive POST /api/shutdown before quitAndInstall");
    assert.equal(shutdownToken, "tok-test-170");
    assert.equal(fs.existsSync(path.join(previewsDir, "stale.png")), false, "cached previews should be cleared");
    assert.deepEqual(fake.calls.quitAndInstall, [{ isSilent: true, isForceRunAfter: true }]);
    assert.equal(vm.runInContext("installingUpdate", context), true);
    const states = progressEvents.map(e => e.state);
    assert.ok(states.includes("downloading"));
    assert.ok(states.includes("verifying"));
    assert.equal(states.at(-1), "installing");
  } finally {
    await new Promise(resolve => srv.close(resolve));
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("macOS ad-hoc build uses GitHub Releases detection without invoking Squirrel.Mac", async () => {
  const fake = createFakeAutoUpdater();
  const { context, handlers, tempRoot } = loadMain({ version: "1.6.1", isPackaged: true, platform: "darwin", arch: "arm64", fakeUpdater: fake });
  try {
    context.release = {
      tag_name: "v1.7.0",
      html_url: "https://github.com/Tsukumi233/aula-neos75-screen/releases/tag/v1.7.0",
      body: "- macOS DMG release",
      assets: [{
        name: "Neos75Screen-1.7.0-arm64.dmg",
        browser_download_url: "https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.7.0/Neos75Screen-1.7.0-arm64.dmg",
        size: 207000000,
      }],
    };
    vm.runInContext("fetchJsonHttps = async () => release", context);

    const res = await handlers.get("check-updates")(null, { force: true });
    assert.equal(fake.calls.checkForUpdates, 0);
    assert.equal(res.hasUpdate, true);
    assert.equal(res.canAutoUpdate, false);
    assert.equal(res.engine, "github-api");
    assert.equal(res.assetName, "Neos75Screen-1.7.0-arm64.dmg");
    assert.equal(res.downloadUrl, "https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.7.0/Neos75Screen-1.7.0-arm64.dmg");
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("autoCheckUpdates defaults to true and persists manual toggle in app.json", () => {
  const { handlers, tempRoot } = loadMain({ version: "1.6.1", isPackaged: true });
  try {
    const initial = handlers.get("app-settings")();
    assert.equal(initial.autoCheckUpdates, true);

    const off = handlers.get("set-app-settings")(null, { autoCheckUpdates: false });
    assert.equal(off.autoCheckUpdates, false);
    assert.equal(handlers.get("app-settings")().autoCheckUpdates, false);

    const saved = JSON.parse(fs.readFileSync(path.join(tempRoot, "home", "app.json"), "utf8"));
    assert.equal(saved.autoCheckUpdates, false);

    const on = handlers.get("set-app-settings")(null, { autoCheckUpdates: true });
    assert.equal(on.autoCheckUpdates, true);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("package config, renderer DOM IDs, and preload bridge match electron-updater contract", () => {
  const appDir = path.join(__dirname, "../app");
  const html = fs.readFileSync(path.join(appDir, "renderer/index.html"), "utf8");
  const preload = fs.readFileSync(path.join(appDir, "preload.js"), "utf8");
  const pkg = JSON.parse(fs.readFileSync(path.join(appDir, "package.json"), "utf8"));

  for (const id of [
    "tb-update",
    "tb-update-text",
    "nav-update-badge",
    "s-auto-check-updates",
    "s-update",
    "s-version",
    "s-update-status",
    "s-check-update",
    "s-install-update",
    "s-cancel-update",
    "s-download-update",
    "s-release-notes",
    "s-update-progress",
    "s-update-bar",
    "s-update-fill",
    "s-update-text",
    "s-update-pct",
    "s-update-notes",
  ]) {
    assert.match(html, new RegExp(`id="${id}"`), `missing #${id} in renderer/index.html`);
  }

  for (const method of ["checkUpdates", "openUpdateLink", "installUpdate", "cancelUpdate", "onUpdateStatus", "onUpdateProgress"]) {
    assert.match(preload, new RegExp(`\\b${method}\\s*:`), `missing window.neos.${method} in preload.js`);
  }

  assert.ok(pkg.dependencies && pkg.dependencies["electron-updater"], "electron-updater must be in app/package.json dependencies");
  assert.equal(pkg.build?.win?.verifyUpdateCodeSignature, false, "unsigned Windows NSIS must set win.verifyUpdateCodeSignature=false");
  assert.ok(Array.isArray(pkg.build?.publish) && pkg.build.publish[0]?.provider === "github", "build.publish must declare GitHub provider");
  assert.ok(Array.isArray(pkg.build?.files) && pkg.build.files.includes("main/**/*"), "build.files must include main/**/*");
  assert.equal(typeof require(path.join(appDir, "main", "updater")).createUpdater, "function");
  assert.equal(typeof require(path.join(appDir, "main", "flasher")).createFlasher, "function");
  const eu = require(path.join(appDir, "node_modules", "electron-updater"));
  assert.equal(typeof eu.NsisUpdater, "function");
  assert.equal(typeof eu.CancellationToken, "function");
});
