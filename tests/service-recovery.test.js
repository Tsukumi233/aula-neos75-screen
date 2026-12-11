"use strict";

const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const { loadMain } = require("./main-harness");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");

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
  let clears = 0;
  const { context, tempRoot } = loadMain({
    argv: ["--fake"],
    spawnFn: (exe, args, opts) => {
      const proc = new EventEmitter();
      spawned.push({ exe, args, opts, proc });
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
    context.__bridge = { clearPages() { clears++; } };
    vm.runInContext("__runningInfo = null; renderBridge = __bridge;", context);
    const info = await vm.runInContext("ensureService()", context);
    assert.equal(info.port, 51234);
    assert.equal(info.spawned, true);
    assert.equal(spawned.length, 1);
    assert.equal(clears, 1);
    vm.runInContext("crashes.push(...Array(6).fill(Date.now()));", context);
    spawned[0].proc.emit("exit", 1);
    assert.equal(clears, 2);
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
  const viewsOpened = [];
  const sandbox = {
    S: { info: { service: { port: 47575, token: "old-tok" } }, base: "http://127.0.0.1:47575", token: "old-tok", view: "keys", widgets: [{ id: "ok" }], events: null },
    localStorage: { getItem: () => "keys" },
    showView: v => { sandbox.S.view = v; viewsOpened.push(v); },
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

  // 4) Cold start with empty S.base skips bogus relative fetch and recovers directly
  const fetchBefore = fetchCalls;
  sandbox.S.base = "";
  sandbox.S.token = "";
  sandbox.S.view = null;
  fetchMode = "network-then-ok";
  restartResult = { port: 48888, token: "fresh-tok", pid: 779 };
  const r4 = await sandbox.api("GET", "/api/keyboard/via");
  assert.deepEqual(r4, { connection: "wired" });
  assert.equal(fetchCalls, fetchBefore + 1, "must recover before fetching when S.base is empty");
  assert.deepEqual(viewsOpened, ["keys"], "attachService must initialize default view when S.view was null");
});

test("updating.lock blocks older exe, waits for same-version mid-install launch, and clears stale locks", async () => {
  // 1) Older exe launched while a newer installer holds updating.lock -> exits immediately without starting
  const oldApp = loadMain({
    isPackaged: true,
    version: "1.7.4",
    singleInstance: true,
    beforeRun: ({ appDataDir }) => {
      const dir = path.join(appDataDir, "neos75screen");
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, "updating.lock"), JSON.stringify({ pid: process.pid, version: "1.7.5" }));
    },
  });
  try {
    assert.deepEqual(oldApp.exits, [0], "older exe must exit immediately while newer installer is active");
    assert.equal(oldApp.appEvents.has("second-instance"), false);
  } finally {
    fs.rmSync(oldApp.tempRoot, { recursive: true, force: true });
  }

  // 2) Same-version new exe launched mid-install -> waits until updating.lock clears, absorbs --updated, then boots once
  let lockFile;
  const newApp = loadMain({
    isPackaged: true,
    version: "1.7.5",
    singleInstance: true,
    beforeRun: ({ appDataDir }) => {
      const dir = path.join(appDataDir, "neos75screen");
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, "app.json"), JSON.stringify({ autoCheckUpdates: false }));
      lockFile = path.join(dir, "updating.lock");
      fs.writeFileSync(lockFile, JSON.stringify({ pid: process.pid, version: "1.7.5" }));
    },
  });
  try {
    assert.deepEqual(newApp.exits, []);
    let ensureCalls = 0;
    Object.assign(newApp.context, {
      __mockEnsure: async () => {
        ensureCalls += 1;
        return { port: 47575, token: "v175-tok", pid: 8888, spawned: true };
      },
    });
    vm.runInContext("ensureService = __mockEnsure;", newApp.context);

    newApp.resolveReady();
    await new Promise(r => setTimeout(r, 80));
    assert.equal(ensureCalls, 0, "must NOT start python service while updating.lock is active");
    assert.equal(newApp.winActions.length, 0, "must NOT open window before installer finishes");

    // Installer finishes and invokes --updated second-instance right as updating.lock is removed
    newApp.appEvents.get("second-instance")(null, ["Neos75Screen.exe", "--updated"]);
    assert.equal(newApp.winActions.length, 0, "second-instance while waiting must defer window creation");
    fs.unlinkSync(lockFile);

    for (let i = 0; i < 30 && ensureCalls === 0; i++) await new Promise(r => setTimeout(r, 40));
    assert.equal(ensureCalls, 1, "must start service cleanly once installer finishes");
    assert.ok(newApp.winActions.includes("createWindow"));
    assert.ok(newApp.winActions.includes("focus"));
    const info = await newApp.handlers.get("info")();
    assert.equal(info.justUpdated, true, "must preserve --updated notice from installer handoff");
  } finally {
    fs.rmSync(newApp.tempRoot, { recursive: true, force: true });
  }

  // 3) Stale updating.lock with dead PID is cleaned up immediately
  const stale = loadMain({
    isPackaged: true,
    version: "1.7.5",
    singleInstance: false,
    beforeRun: ({ appDataDir }) => {
      const dir = path.join(appDataDir, "neos75screen");
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, "updating.lock"), JSON.stringify({ pid: 999999, version: "9.9.9" }));
    },
  });
  try {
    const stalePath = path.join(stale.appDataDir, "neos75screen", "updating.lock");
    assert.equal(vm.runInContext("readUpdatingLock()", stale.context), null);
    assert.equal(fs.existsSync(stalePath), false, "dead installer lock must be removed");
  } finally {
    fs.rmSync(stale.tempRoot, { recursive: true, force: true });
  }
});

test("second-instance restores minimized window to foreground and heals even when cold-start service was null", async () => {
  const { context, appEvents, fakeWin, winActions, tempRoot } = loadMain({ singleInstance: true });
  try {
    let ensureCalls = 0;
    Object.assign(context, {
      __win: fakeWin,
      __mockEnsure: async () => {
        ensureCalls += 1;
        return { port: 47575, token: "recovered", pid: 4444, spawned: true };
      },
    });
    vm.runInContext("win = __win; service = null; child = null; ensureService = __mockEnsure;", context);
    fakeWin.setMinimized(true);

    appEvents.get("second-instance")(null, ["Neos75Screen.exe"]);
    await new Promise(r => setTimeout(r, 30));

    assert.deepEqual(winActions, ["restore", "show", "moveTop", "alwaysOnTop:true", "focus", "alwaysOnTop:false"]);
    assert.equal(ensureCalls, 1, "showWindow() must recover service even when initial cold start left service === null");
    assert.equal(vm.runInContext("service.token", context), "recovered");
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
});

test("installer.nsh writes updating.lock before replacing files and deletes it in customInstall", () => {
  const nsh = fs.readFileSync(path.join(ROOT, "app", "installer.nsh"), "utf8");
  assert.match(nsh, /!macro neos75WriteUpdatingLock/);
  assert.match(nsh, /updating\.lock/);
  assert.match(nsh, /!ifndef BUILD_UNINSTALLER[\s\S]*?!insertmacro neos75WriteUpdatingLock[\s\S]*?!endif/);
  assert.match(nsh, /!macro customInstall[\s\S]*?!insertmacro neos75RemoveUpdatingLock[\s\S]*?!macroend/);
});

test("installer.nsh rejects ARM64-only installer on non-ARM64 Windows in customInit", () => {
  const nsh = fs.readFileSync(path.join(ROOT, "app", "installer.nsh"), "utf8");
  assert.match(
    nsh,
    /!ifdef APP_ARM64[\s\S]*?!ifndef APP_64[\s\S]*?!ifndef APP_32[\s\S]*?!macro customInit[\s\S]*?\$\{IfNot\}\s+\$\{IsNativeARM64\}[\s\S]*?\$\{If\}\s+\$\{RunningX64\}[\s\S]*?Neos75Screen-Setup-\$\{VERSION\}-x64\.exe[\s\S]*?\/SD IDOK[\s\S]*?SetErrorLevel 2[\s\S]*?Quit[\s\S]*?!macroend[\s\S]*?!endif[\s\S]*?!endif[\s\S]*?!endif/,
  );
  // Keep CRLF line endings for Windows NSIS scripts per .gitattributes / AGENTS.md
  const raw = fs.readFileSync(path.join(ROOT, "app", "installer.nsh"));
  const lfCount = raw.filter(b => b === 0x0a).length;
  const crlfCount = raw.toString("latin1").split("\r\n").length - 1;
  assert.equal(lfCount, crlfCount, "app/installer.nsh must use CRLF line endings");
});

test("renderTitleStatus does not flash 键盘未连接 before status arrives or while keyboard is loading", () => {
  const appJs = fs.readFileSync(path.join(ROOT, "app", "renderer", "app.js"), "utf8");
  const start = appJs.indexOf("function renderTitleStatus()");
  const end = appJs.indexOf("function refreshMirror(");
  assert.ok(start > 0 && end > start);
  const snippet = appJs.slice(start, end);

  let rendered = [];
  const sandbox = {
    S: { status: null },
    KB: { state: null, loading: Promise.resolve(), error: null },
    LINK: { wired: "有线", "2.4g": "2.4G" },
    el: (tag, cls, text) => ({ tag, cls, text, children: [], append(...xs) { this.children.push(...xs); } }),
    document: { createTextNode: text => text },
    $: () => ({ replaceChildren: (...xs) => { rendered = xs; } }),
  };
  vm.createContext(sandbox);
  vm.runInContext(snippet, sandbox);

  // Startup / loading -> keep pill area empty (no premature 键盘未连接)
  sandbox.renderTitleStatus();
  assert.equal(rendered.length, 0);

  // Status arrived, still reading VIA -> still no premature 键盘未连接
  sandbox.S.status = { service: { fake: false }, keyboard: { reported: false } };
  sandbox.renderTitleStatus();
  assert.equal(rendered.length, 0);

  // VIA finished with error -> now show 键盘未连接
  sandbox.KB.loading = null;
  sandbox.KB.error = "未检测到键盘";
  sandbox.renderTitleStatus();
  assert.equal(rendered.length, 1);
  assert.equal(rendered[0].text, "键盘未连接");
});

test("desktop passes private bridge credentials to a child and deregisters from a reused service on quit", async () => {
  const app = loadMain({ singleInstance: true });
  const requests = [];
  let closed = 0;
  try {
    Object.assign(app.context, {
      __bridge: { url: "http://127.0.0.1:4321", token: "render-only", capabilities: { bgra: true }, clearPages() {}, close() { closed++; } },
      __service: { pid: 1234, port: 47575, token: "service-only", fake: false },
      __request: async (...args) => { requests.push(args); return { ok: true }; },
    });
    vm.runInContext("renderBridge = __bridge; findService = async () => __service; request = __request;", app.context);
    const env = vm.runInContext("serviceEnv()", app.context);
    assert.equal(env.NEOS75_RENDER_BRIDGE_URL, app.context.__bridge.url);
    assert.equal(env.NEOS75_RENDER_BRIDGE_TOKEN, "render-only");
    await vm.runInContext("ensureService().then(info => { service = info; })", app.context);
    const [port, method, route, token, body] = requests[0];
    assert.deepEqual([port, method, route, token], [47575, "POST", "/api/render/bridge", "service-only"]);
    assert.equal(body.token, "render-only");
    assert.ok(body.capabilities.bgra);
    app.appEvents.get("window-all-closed")();
    assert.equal(closed, 0);
    app.appEvents.get("before-quit")({ preventDefault() {} });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(closed, 1);
    assert.deepEqual(requests[1], [47575, "DELETE", "/api/render/bridge", "service-only"]);
    assert.deepEqual(app.exits, [0]);
  } finally {
    fs.rmSync(app.tempRoot, { recursive: true, force: true });
  }
});
