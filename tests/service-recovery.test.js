"use strict";

const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");

function loadMain({ argv = [], env = {}, spawnFn = null } = {}) {
  const appDir = path.join(ROOT, "app");
  const handlers = new Map();
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), "neos75-svc-test-"));
  const appDataDir = path.join(tempRoot, "roaming");
  const tempDir = path.join(tempRoot, "temp");
  fs.mkdirSync(appDataDir, { recursive: true });
  fs.mkdirSync(tempDir, { recursive: true });

  const sentEvents = [];
  const mainFrame = { id: 1 };
  const fakeWin = {
    isDestroyed: () => false,
    show() {},
    focus() {},
    webContents: {
      mainFrame,
      send: (ch, payload) => sentEvents.push({ ch, payload }),
    },
  };

  const electron = {
    app: {
      isPackaged: false,
      getVersion: () => "1.7.3",
      getPath: kind => (kind === "temp" ? tempDir : appDataDir),
      setPath() {},
      getLoginItemSettings: () => ({ wasOpenedAtLogin: false, openAtLogin: false }),
      setLoginItemSettings() {},
      requestSingleInstanceLock: () => false,
      on() {},
      whenReady: () => new Promise(() => {}),
      quit() {},
      exit() {},
    },
    BrowserWindow: class {},
    Menu: { buildFromTemplate: items => items },
    Tray: class { setToolTip() {} setContextMenu() {} on() {} },
    ipcMain: { handle: (name, fn) => handlers.set(name, fn) },
    dialog: { showOpenDialog: async () => ({ canceled: true, filePaths: [] }), showErrorBox() {}, showMessageBox() {} },
    nativeImage: { createFromPath: () => ({}) },
    nativeTheme: { shouldUseDarkColors: true, on() {} },
    shell: { showItemInFolder() {}, openPath: async () => "", openExternal: async () => true },
    clipboard: { writeText() {} },
    net: null,
  };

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
      platform: "win32",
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
      if (name === "child_process") return cpMod;
      return require(name);
    },
  });
  vm.runInContext(fs.readFileSync(path.join(appDir, "main.js"), "utf8"), context, { filename: path.join(appDir, "main.js") });
  return { context, handlers, tempRoot, appDataDir, tempDir, fakeWin, sentEvents };
}

test("--shots and --fake isolate dataDir and NEOS75_HOME from the real app", () => {
  const real = loadMain();
  const fake = loadMain({ argv: ["--fake"] });
  const shots = loadMain({ argv: ["--fake", "--shots=screenshots"] });
  try {
    assert.equal(vm.runInContext("dataDir()", real.context), path.join(real.appDataDir, "neos75screen"));
    assert.equal(vm.runInContext("serviceEnv().NEOS75_HOME", real.context), undefined);

    const fakeDir = vm.runInContext("dataDir()", fake.context);
    assert.equal(fakeDir, path.join(fake.tempDir, "neos75-fake-data"));
    assert.equal(vm.runInContext("serviceEnv().NEOS75_HOME", fake.context), fakeDir);

    const shotsDir = vm.runInContext("dataDir()", shots.context);
    assert.equal(shotsDir, path.join(shots.tempDir, "neos75-shots-data"));
    assert.equal(vm.runInContext("serviceEnv().NEOS75_HOME", shots.context), shotsDir);
  } finally {
    for (const h of [real, fake, shots]) fs.rmSync(h.tempRoot, { recursive: true, force: true });
  }
});

test("--fake refuses to shut down a real service and spawns with --port 0 when isolated", async () => {
  const spawned = [];
  const { context, tempRoot } = loadMain({
    argv: ["--fake"],
    spawnFn: (exe, args, opts) => {
      spawned.push({ exe, args, opts });
      const proc = new EventEmitter();
      proc.pid = 42424;
      proc.kill = () => {};
      setTimeout(() => {
        vm.runInContext("__runningInfo = { port: 51234, token: 'tok', pid: 42424, fake: true }", context);
      }, 20);
      return proc;
    },
  });
  try {
    let shutdownSent = false;
    Object.assign(context, {
      __runningInfo: { port: 47575, token: "real-tok", pid: 9999, fake: false },
      __onRequest: (_p, _m, pathStr) => { if (pathStr === "/api/shutdown") shutdownSent = true; },
    });
    vm.runInContext("findService = async () => __runningInfo; request = async (p, m, pathStr) => { __onRequest(p, m, pathStr); return {}; };", context);

    await assert.rejects(() => vm.runInContext("ensureService()", context), /真机屏幕服务正在运行/);
    assert.equal(shutdownSent, false, "--fake must never shut down a real keyboard service");

    // When no service is running in the isolated dir, --fake spawns with --port 0
    vm.runInContext("__runningInfo = null;", context);
    const info = await vm.runInContext("ensureService()", context);
    assert.equal(info.port, 51234);
    assert.equal(info.spawned, true);
    assert.equal(spawned.length, 1);
    assert.ok(spawned[0].args.includes("--fake"));
    const portIdx = spawned[0].args.indexOf("--port");
    assert.ok(portIdx >= 0 && spawned[0].args[portIdx + 1] === "0", "fake/shots service must use --port 0");
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test("restart-service coalesces concurrent recoveries, resets crashes, and respects busy locks", async () => {
  const { context, handlers, tempRoot, fakeWin, sentEvents } = loadMain();
  try {
    let starts = 0;
    Object.assign(context, {
      __win: fakeWin,
      __mockEnsure: () => {
        starts += 1;
        return new Promise(resolve => setTimeout(() => resolve({ port: 47575, token: "new-tok", pid: 2222, spawned: true }), 25));
      },
    });
    vm.runInContext("win = __win; crashes.push(1, 2, 3, 4, 5, 6); ensureService = __mockEnsure;", context);

    const [a, b, c] = await Promise.all([
      handlers.get("restart-service")(),
      handlers.get("restart-service")(),
      handlers.get("restart-service")(),
    ]);
    assert.equal(starts, 1, "concurrent restart-service calls must coalesce into one ensureService()");
    assert.equal(a.token, "new-tok");
    assert.equal(b.token, "new-tok");
    assert.equal(c.token, "new-tok");
    assert.equal(vm.runInContext("crashes.length", context), 0, "manual/API recovery must reset crash budget");

    // Busy lock: must refuse while firmware flasher is active
    vm.runInContext("flasherState.active = true;", context);
    await assert.rejects(() => handlers.get("restart-service")(), /当前无法重启后台服务/);
    vm.runInContext("flasherState.active = false;", context);

    // showWindow() silently recovers when service died (child === null) and notifies renderer if changed
    vm.runInContext("child = null; ensureService = async () => ({ port: 47575, token: 'healed-tok', pid: 3333, spawned: true });", context);
    vm.runInContext("showWindow()", context);
    await new Promise(r => setTimeout(r, 30));
    assert.equal(vm.runInContext("service.token", context), "healed-tok");
    assert.equal(sentEvents.filter(e => e.ch === "service-restarted").length, 1);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test("renderer api() transparently recovers on network drop and 401 without exposing Failed to fetch", async () => {
  const appJs = fs.readFileSync(path.join(ROOT, "app", "renderer", "app.js"), "utf8");
  const start = appJs.indexOf("// --- API ---");
  const end = appJs.indexOf("const url = (path, params = {}) =>");
  assert.ok(start > 0 && end > start, "must locate API section in app/renderer/app.js");
  const snippet = appJs.slice(start, end);

  let restartCalls = 0;
  let connectCalls = 0;
  let fetchCalls = 0;
  let fetchMode = "network-then-ok";
  let restartResult = { port: 48888, token: "fresh-tok", pid: 777 };

  const eventsOpened = [];
  const sandbox = {
    S: { info: { service: { port: 47575, token: "old-tok" } }, base: "http://127.0.0.1:47575", token: "old-tok", widgets: [{ id: "ok" }], events: null },
    EventSource: { CLOSED: 2 },
    connectEvents: () => {
      connectCalls += 1;
      sandbox.S.events = { readyState: 1, close() { this.readyState = 2; } };
      eventsOpened.push({ base: sandbox.S.base, token: sandbox.S.token });
    },
    loadWidgets: async () => [],
    window: {
      neos: {
        restartService: async () => {
          restartCalls += 1;
          await new Promise(r => setTimeout(r, 15));
          if (restartResult instanceof Error) throw restartResult;
          return restartResult;
        },
      },
    },
    fetch: async (url, init) => {
      fetchCalls += 1;
      if (fetchMode === "network-then-ok") {
        if (url.startsWith("http://127.0.0.1:47575")) throw new TypeError("Failed to fetch");
        assert.equal(url, "http://127.0.0.1:48888/api/keyboard/via");
        assert.equal(init.headers["X-Neos75-Token"], "fresh-tok");
        return { ok: true, status: 200, json: async () => ({ connection: "wired" }) };
      }
      if (fetchMode === "401-then-ok") {
        if (init.headers["X-Neos75-Token"] === "fresh-tok") {
          return { ok: false, status: 401, json: async () => ({ error: "unauthorized" }) };
        }
        assert.equal(init.headers["X-Neos75-Token"], "rotated-tok");
        return { ok: true, status: 200, json: async () => ({ ok: true }) };
      }
      throw new TypeError("Failed to fetch");
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(snippet, sandbox);

  // 1) Two concurrent requests fail with TypeError("Failed to fetch") -> single restart, both succeed seamlessly
  const [r1, r2] = await Promise.all([
    sandbox.api("GET", "/api/keyboard/via"),
    sandbox.api("GET", "/api/keyboard/via"),
  ]);
  assert.deepEqual(r1, { connection: "wired" });
  assert.deepEqual(r2, { connection: "wired" });
  assert.equal(restartCalls, 1, "concurrent failing fetches must share one recovery");
  assert.equal(connectCalls, 1, "SSE must reconnect to the revived service");
  assert.equal(eventsOpened[0].token, "fresh-tok");

  // 2) Stale token (HTTP 401 after silent restart) -> recovers and retries with rotated token
  fetchMode = "401-then-ok";
  restartResult = { port: 48888, token: "rotated-tok", pid: 778 };
  const r3 = await sandbox.api("GET", "/api/status");
  assert.deepEqual(r3, { ok: true });
  assert.equal(restartCalls, 2);
  assert.equal(connectCalls, 2);

  // 3) Recovery fails -> throws clean Chinese message (not raw "Failed to fetch") while preserving cause
  fetchMode = "always-fail";
  restartResult = new Error("spawn failed");
  await assert.rejects(
    () => sandbox.api("GET", "/api/keyboard/via"),
    err => {
      assert.match(err.message, /暂时无法连接/);
      assert.doesNotMatch(err.message, /Failed to fetch/);
      assert.ok(err.cause instanceof TypeError, "original network error must be preserved in Error.cause");
      return true;
    },
  );
  assert.ok(fetchCalls >= 5);
});
