const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const test = require("node:test");
const vm = require("node:vm");

function loadMain({ version = "1.1.0", isPackaged = false, platform = "win32", arch = "x64", httpsGet = null, env = {} } = {}) {
  const appDir = path.join(__dirname, "../app");
  const handlers = new Map();
  const exited = [];
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), "neos75-upd-test-"));
  const electron = {
    app: {
      isPackaged,
      getVersion: () => version,
      getPath: kind => (kind === "temp" ? tempRoot : tempRoot),
      getLoginItemSettings: () => ({ wasOpenedAtLogin: false }),
      requestSingleInstanceLock: () => false,
      quit() {},
      exit: code => exited.push(code),
    },
    ipcMain: { handle: (name, handler) => handlers.set(name, handler) },
  };
  const httpsMod = httpsGet ? { ...require("node:https"), get: httpsGet } : require("node:https");
  const context = vm.createContext({
    __dirname: appDir,
    URL,
    Buffer,
    setTimeout,
    clearTimeout,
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
      return require(name);
    },
  });
  vm.runInContext(fs.readFileSync(path.join(appDir, "main.js"), "utf8"), context);
  return { context, handlers, exited, tempRoot };
}

test("check-updates matches prerelease installer names case-sensitively and extracts SHA-256", async () => {
  const { context, handlers, tempRoot } = loadMain({ version: "1.1.0", isPackaged: true });
  try {
    const release = { tag_name: "v1.2.0-RC.1", body: "", assets: [] };
    context.release = release;
    vm.runInContext("fetchJsonHttps = async () => release", context);
    const check = () => handlers.get("check-updates")(null, { force: true });
    function asset(version, extra = {}) {
      const name = `Neos75Screen-Setup-${version}.exe`;
      const base = "https://github.com/Tsukumi233/aula-neos75-screen/releases/download";
      return { name, browser_download_url: `${base}/v${version}/${name}`, size: 12345, ...extra };
    }

    release.assets.push(asset("1.2.0-rc.1"));
    const mismatch = await check();
    assert.equal(mismatch.error, null);
    assert.equal(mismatch.hasUpdate, true);
    assert.equal(mismatch.assetName, null);
    assert.equal(mismatch.downloadUrl, null);
    assert.equal(mismatch.canAutoUpdate, false);

    const sha = "67ec8a3e8a97a265d56166ce4b151f9305e755338e55019e3cde37ec29b97e68";
    const exact = asset("1.2.0-RC.1", { digest: `sha256:${sha.toUpperCase()}` });
    release.assets.push(exact);
    const match = await check();
    assert.equal(match.assetName, exact.name);
    assert.equal(match.downloadUrl, exact.browser_download_url);
    assert.equal(match.assetSha256, sha);
    assert.equal(match.assetSize, 12345);
    assert.equal(match.canAutoUpdate, true);
    assert.equal(match.autoUpdateKind, "silent-nsis");

    // Fallback to SHA-256 checksum line in release notes when GitHub API digest is absent
    delete exact.digest;
    release.body = `### SHA-256\n\`\`\`text\n${sha}  ${exact.name}\n\`\`\``;
    const fromBody = await check();
    assert.equal(fromBody.assetSha256, sha);
    assert.equal(fromBody.canAutoUpdate, true);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("downloadVerifiedAsset follows allowed redirects, verifies SHA-256, and rejects tampering or bad hosts", async () => {
  const payload = Buffer.from("neos75-verified-installer-payload-bytes");
  const validSha = crypto.createHash("sha256").update(payload).digest("hex");
  const badSha = "0".repeat(64);
  const dlUrl = "https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.5.0/Neos75Screen-Setup-1.5.0.exe";
  const cdnUrl = "https://objects.githubusercontent.com/github-production-release-asset/12345";

  let redirectTarget = cdnUrl;
  function fakeHttpsGet(url, _opts, cb) {
    const req = new EventEmitter();
    req.destroy = err => { if (err) process.nextTick(() => req.emit("error", err)); };
    process.nextTick(() => {
      const res = new EventEmitter();
      res.pause = () => {};
      res.resume = () => {};
      if (url === dlUrl) {
        res.statusCode = 302;
        res.headers = { location: redirectTarget };
        cb(res);
        return;
      }
      res.statusCode = 200;
      res.headers = { "content-length": String(payload.length) };
      cb(res);
      process.nextTick(() => {
        res.emit("data", payload.subarray(0, 12));
        res.emit("data", payload.subarray(12));
        res.emit("end");
      });
    });
    return req;
  }

  const { context, tempRoot } = loadMain({ version: "1.4.1", isPackaged: true, httpsGet: fakeHttpsGet });
  try {
    const destDir = path.join(tempRoot, "dl");
    const dl = (sha, size = payload.length) =>
      context.downloadVerifiedAsset(dlUrl, destDir, "Neos75Screen-Setup-1.5.0.exe", sha, size);

    // 1. Valid SHA-256 succeeds and saves exact bytes with no leftover .part files
    const saved = await dl(validSha);
    assert.deepEqual(fs.readFileSync(saved), payload);
    assert.deepEqual(fs.readdirSync(destDir).filter(f => f.endsWith(".part")), []);

    // 2. Wrong SHA-256 rejects and deletes .part file
    await assert.rejects(() => dl(badSha), /SHA-256 校验未通过/);
    await new Promise(r => setTimeout(r, 40));
    assert.deepEqual(fs.readdirSync(destDir).filter(f => f.endsWith(".part")), []);

    // 3. Untrusted redirect host is blocked before downloading
    redirectTarget = "https://evil.example.com/Neos75Screen-Setup-1.5.0.exe";
    await assert.rejects(() => dl(validSha), /不在安全白名单/);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("startInAppUpdate respects flashing.lock and generates syntactically valid PowerShell updater script", async () => {
  const { context, tempRoot } = loadMain({ version: "1.4.1", isPackaged: true });
  try {
    const home = path.join(tempRoot, "home");
    fs.mkdirSync(home, { recursive: true });
    const lockFile = path.join(home, "flashing.lock");
    fs.writeFileSync(lockFile, JSON.stringify({ pid: process.pid }), "utf8");

    const blocked = await context.startInAppUpdate();
    assert.equal(blocked.ok, false);
    assert.match(blocked.error, /正在刷写屏幕固件/);

    const psScript = context.buildWindowsUpdaterScript().replace(/^\uFEFF/, "");
    assert.match(psScript, /\/S \/D=\$instDir/);
    if (process.platform === "win32") {
      const scriptFile = path.join(tempRoot, "apply-update.ps1");
      fs.writeFileSync(scriptFile, context.buildWindowsUpdaterScript(), "utf8");
      execFileSync("powershell.exe", [
        "-NoProfile", "-NonInteractive", "-Command",
        "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile($env:TEST_PS_FILE, [ref]$null, [ref]$e); if ($e) { throw ($e | Out-String) }",
      ], { env: { ...process.env, TEST_PS_FILE: scriptFile } });

      // Execute the generated updater script end-to-end against a dummy .cmd installer and .cmd app binary
      const instDir = path.join(tempRoot, "Installed App");
      const previewsDir = path.join(tempRoot, "previews");
      fs.mkdirSync(instDir, { recursive: true });
      fs.mkdirSync(previewsDir, { recursive: true });
      fs.writeFileSync(path.join(previewsDir, "stale.png"), "old", "utf8");
      const markerArgs = path.join(tempRoot, "installer-args.txt");
      const markerLaunch = path.join(tempRoot, "relaunched-env.txt");
      const fakeInstaller = path.join(tempRoot, "FakeSetup.cmd");
      const fakeApp = path.join(instDir, "FakeNeos75.cmd");
      const markerDone = path.join(tempRoot, "relaunched-done.txt");
      fs.writeFileSync(fakeInstaller, `@echo off\r\n> "${markerArgs}" echo %*\r\nexit /b 0\r\n`, "utf8");
      fs.writeFileSync(fakeApp, `@echo off\r\ncd /d "%SystemRoot%"\r\n> "${markerLaunch}" echo UPD_PID=%NEOS75_UPD_PID%\r\n> "${markerDone}" echo ok\r\nexit 0\r\n`, "utf8");

      fs.rmSync(lockFile, { force: true });
      const logFile = path.join(tempRoot, "updater.log");
      execFileSync("powershell.exe", [
        "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", scriptFile,
      ], {
        env: {
          ...process.env,
          NEOS75_UPD_PID: "999999",
          NEOS75_UPD_INSTALLER: fakeInstaller,
          NEOS75_UPD_DIR: `${instDir}\\`,
          NEOS75_UPD_EXE: fakeApp,
          NEOS75_UPD_PREVIEWS: previewsDir,
          NEOS75_UPD_LOG: logFile,
          NEOS75_UPD_LOCK: lockFile,
        },
      });
      for (let i = 0; i < 30 && !fs.existsSync(markerDone); i++) {
        await new Promise(r => setTimeout(r, 100));
      }
      assert.equal(fs.readFileSync(markerArgs, "utf8").trim(), `/S /D=${instDir}`);
      assert.equal(fs.existsSync(fakeInstaller), false, "temporary installer should be deleted after success");
      assert.equal(fs.existsSync(path.join(previewsDir, "stale.png")), false, "cached previews should be cleared");
      assert.equal(fs.readFileSync(markerLaunch, "utf8").trim(), "UPD_PID=", "NEOS75_UPD_* env vars must not leak");
    }
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("startInAppUpdate supports mid-download cancellation, immediate retry, and neos75d shutdown handoff", async () => {
  const payload = Buffer.from("neos75-release-binary-stream-for-lifecycle-test");
  const validSha = crypto.createHash("sha256").update(payload).digest("hex");
  const dlUrl = "https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.5.1/Neos75Screen-Setup-1.5.1.exe";

  let holdStream = true;
  function fakeHttpsGet(_url, _opts, cb) {
    const req = new EventEmitter();
    req.destroy = err => { if (err) process.nextTick(() => req.emit("error", err)); };
    process.nextTick(() => {
      const res = new EventEmitter();
      res.pause = () => {};
      res.resume = () => {};
      res.statusCode = 200;
      res.headers = { "content-length": String(payload.length) };
      cb(res);
      process.nextTick(() => {
        res.emit("data", payload.subarray(0, 10));
        if (!holdStream) {
          res.emit("data", payload.subarray(10));
          res.emit("end");
        }
      });
    });
    return req;
  }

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

  const { context, handlers, exited, tempRoot } = loadMain({
    version: "1.5.0",
    isPackaged: true,
    httpsGet: fakeHttpsGet,
  });
  try {
    const home = path.join(tempRoot, "home");
    fs.mkdirSync(home, { recursive: true });
    fs.writeFileSync(
      path.join(home, "service.json"),
      JSON.stringify({ port, token: "tok-test-150", pid: process.pid }),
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
    context.release = {
      tag_name: "v1.5.1",
      html_url: "https://github.com/Tsukumi233/aula-neos75-screen/releases/tag/v1.5.1",
      body: "- One-click update verification",
      assets: [{
        name: "Neos75Screen-Setup-1.5.1.exe",
        browser_download_url: dlUrl,
        size: payload.length,
        digest: `sha256:${validSha}`,
      }],
    };
    vm.runInContext("fetchJsonHttps = async () => release", context);

    const spawnedHelpers = [];
    context.spawnUpdateHelper = (p, kind) => spawnedHelpers.push({ p, kind });

    // 1. Start download, cancel mid-flight via IPC handler, verify clean cancellation
    const pendingCancelRun = handlers.get("install-update")({ senderFrame: mainFrame });
    for (let i = 0; i < 30 && !progressEvents.some(e => e.state === "downloading" && e.transferred > 0); i++) {
      await new Promise(r => setTimeout(r, 20));
    }
    const cancelRes = handlers.get("cancel-update")({ senderFrame: mainFrame });
    assert.equal(cancelRes.ok, true);
    const cancelledOutcome = await pendingCancelRun;
    assert.equal(cancelledOutcome.ok, false);
    assert.equal(cancelledOutcome.cancelled, true);
    assert.equal(progressEvents.at(-1).state, "cancelled");
    assert.equal(spawnedHelpers.length, 0);

    // 2. Immediate retry (verifying async .part close from cancelled run never deletes the new download!)
    progressEvents.length = 0;
    holdStream = false;
    const okOutcome = await handlers.get("install-update")({ senderFrame: mainFrame });
    assert.equal(okOutcome.ok, true);
    assert.equal(okOutcome.installing, true);
    assert.equal(okOutcome.version, "1.5.1");
    assert.equal(spawnedHelpers.length, 1);
    assert.equal(spawnedHelpers[0].kind, "silent-nsis");
    assert.deepEqual(fs.readFileSync(spawnedHelpers[0].p), payload);
    assert.equal(shutdownHits, 1, "neos75d must receive POST /api/shutdown before installer runs");
    assert.equal(shutdownToken, "tok-test-150");

    const states = progressEvents.map(e => e.state);
    assert.ok(states.includes("downloading"));
    assert.ok(states.includes("verifying"));
    assert.equal(states.at(-1), "installing");

    await new Promise(r => setTimeout(r, 180));
    assert.deepEqual(exited, [0]);
  } finally {
    await new Promise(resolve => srv.close(resolve));
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("renderer DOM IDs and preload bridge methods match auto-update UI contract", () => {
  const appDir = path.join(__dirname, "../app");
  const html = fs.readFileSync(path.join(appDir, "renderer/index.html"), "utf8");
  const preload = fs.readFileSync(path.join(appDir, "preload.js"), "utf8");

  for (const id of [
    "nav-update-badge",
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

  const pkg = JSON.parse(fs.readFileSync(path.join(appDir, "package.json"), "utf8"));
  assert.ok(Array.isArray(pkg.build?.files) && pkg.build.files.includes("main/**/*"), "app/package.json build.files must include main/**/*");
  assert.equal(typeof require(path.join(appDir, "main", "updater")).createUpdater, "function");
  assert.equal(typeof require(path.join(appDir, "main", "flasher")).createFlasher, "function");
});

test("downloadVerifiedAsset reuses SHA-256 verified cached installer and redownloads corrupt cache", async () => {
  const payload = Buffer.from("neos75-cached-installer-bytes-v161");
  const validSha = crypto.createHash("sha256").update(payload).digest("hex");
  const dlUrl = "https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.6.1/Neos75Screen-Setup-1.6.1.exe";

  let networkHits = 0;
  function fakeHttpsGet(_url, _opts, cb) {
    networkHits += 1;
    const req = new EventEmitter();
    req.destroy = err => { if (err) process.nextTick(() => req.emit("error", err)); };
    process.nextTick(() => {
      const res = new EventEmitter();
      res.pause = () => {};
      res.resume = () => {};
      res.statusCode = 200;
      res.headers = { "content-length": String(payload.length) };
      cb(res);
      res.emit("data", payload);
      res.emit("end");
    });
    return req;
  }

  const { context, tempRoot } = loadMain({ version: "1.6.0", isPackaged: true, httpsGet: fakeHttpsGet });
  try {
    const destDir = path.join(tempRoot, "cache-dl");
    fs.mkdirSync(destDir, { recursive: true });
    const cachedFile = path.join(destDir, "Neos75Screen-Setup-1.6.1.exe");
    fs.writeFileSync(cachedFile, payload);

    // 1. Valid cache: zero network calls, zero leftover .part files
    const reused = await context.downloadVerifiedAsset(dlUrl, destDir, "Neos75Screen-Setup-1.6.1.exe", validSha, payload.length);
    assert.equal(reused, cachedFile);
    assert.equal(networkHits, 0, "valid cached installer must be reused without hitting network");
    assert.deepEqual(fs.readdirSync(destDir), ["Neos75Screen-Setup-1.6.1.exe"]);

    // 2. Corrupted cache (same size, flipped byte): deleted and re-downloaded cleanly
    const corrupt = Buffer.from(payload);
    corrupt[0] ^= 0xff;
    fs.writeFileSync(cachedFile, corrupt);
    const fixed = await context.downloadVerifiedAsset(dlUrl, destDir, "Neos75Screen-Setup-1.6.1.exe", validSha, payload.length);
    assert.equal(fixed, cachedFile);
    assert.equal(networkHits, 1, "corrupt cache must trigger fresh download");
    assert.deepEqual(fs.readFileSync(cachedFile), payload);
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
  }
});

test("Windows spawnUpdateHelper survives immediate parent exit and completes install + relaunch", { skip: process.platform !== "win32" }, async () => {
  const { spawn } = require("node:child_process");
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), "neos75 upd 中文 "));
  try {
    const homeDir = path.join(tempRoot, "home");
    const instDir = path.join(tempRoot, "install dir 中文");
    const dlDir = path.join(tempRoot, "dl dir");
    const previewsDir = path.join(homeDir, "previews");
    for (const d of [homeDir, instDir, dlDir, previewsDir]) fs.mkdirSync(d, { recursive: true });
    fs.writeFileSync(path.join(previewsDir, "old.png"), "png", "utf8");

    const markerDir = fs.mkdtempSync(path.join(os.tmpdir(), "neos75-upd-markers-"));
    const markerArgs = path.join(markerDir, "args.txt");
    const markerLaunch = path.join(markerDir, "launch.txt");
    const markerDone = path.join(markerDir, "done.txt");
    const fakeInstaller = path.join(dlDir, "FakeSetup.cmd");
    const fakeApp = path.join(instDir, "FakeApp.cmd");
    fs.writeFileSync(fakeInstaller, `@echo off\r\n> "${markerArgs}" echo %*\r\nexit /b 0\r\n`, "utf8");
    fs.writeFileSync(fakeApp, `@echo off\r\ncd /d "%SystemRoot%"\r\n> "${markerLaunch}" echo UPD_PID=%NEOS75_UPD_PID%\r\n> "${markerDone}" echo ok\r\nexit 0\r\n`, "utf8");

    try {
      // Run real spawnUpdateHelper() inside a child Node process that exits immediately (mimicking Electron app.exit(0)).
      const runner = `
        const fs = require('node:fs');
        const path = require('node:path');
        const vm = require('node:vm');
        const appDir = ${JSON.stringify(path.join(__dirname, "../app"))};
        const electron = {
          app: {
            isPackaged: true,
            getVersion: () => '1.6.0',
            getPath: () => ${JSON.stringify(tempRoot)},
            getLoginItemSettings: () => ({ wasOpenedAtLogin: false }),
            requestSingleInstanceLock: () => false,
            quit() {},
            exit() {},
          },
          ipcMain: { handle() {} },
        };
        const ctx = vm.createContext({
          __dirname: appDir,
          URL, Buffer, setTimeout, clearTimeout,
          process: {
            platform: 'win32', arch: 'x64', pid: process.pid,
            resourcesPath: ${JSON.stringify(path.join(tempRoot, "resources"))},
            execPath: ${JSON.stringify(fakeApp)},
            argv: [],
            env: { ...process.env, NEOS75_HOME: ${JSON.stringify(homeDir)} },
            kill: process.kill.bind(process),
          },
          require: name => (name === 'electron' ? electron : require(name)),
        });
        vm.runInContext(fs.readFileSync(path.join(appDir, 'main.js'), 'utf8'), ctx);
        const helperPid = ctx.spawnUpdateHelper(${JSON.stringify(fakeInstaller)}, 'silent-nsis');
        if (!Number.isInteger(helperPid) || helperPid <= 0) process.exit(2);
        setTimeout(() => process.exit(0), 50);
      `;
      const child = spawn(process.execPath, ["-e", runner], { stdio: "pipe" });
      let stderr = "";
      child.stderr.on("data", d => { stderr += d.toString("utf8"); });
      const childCode = await new Promise(resolve => child.on("exit", resolve));
      assert.equal(childCode, 0, `helper launcher child failed: ${stderr}`);

      // Wait for the detached PowerShell updater to finish after the parent exited.
      for (let i = 0; i < 80 && !fs.existsSync(markerDone); i++) {
        await new Promise(r => setTimeout(r, 150));
      }
      const logFile = path.join(homeDir, "updater.log");
      const logText = fs.existsSync(logFile) ? fs.readFileSync(logFile, "utf8") : "(missing updater.log)";
      assert.equal(fs.existsSync(markerDone), true, `detached updater did not finish and relaunch app; log:\n${logText}`);
      assert.equal(fs.existsSync(markerArgs), true, "fake installer should have run");
      assert.equal(fs.existsSync(fakeInstaller), false, "temporary installer should be deleted after success");
      assert.equal(fs.existsSync(path.join(previewsDir, "old.png")), false, "cached previews should be cleared");
      assert.equal(fs.readFileSync(markerLaunch, "utf8").trim(), "UPD_PID=", "NEOS75_UPD_* env vars must not leak");
      assert.match(logText, /Installer exited with code 0/);
      assert.match(logText, /Relaunching/);
    } finally {
      fs.rmSync(markerDir, { recursive: true, force: true, maxRetries: 15, retryDelay: 150 });
    }
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true, maxRetries: 15, retryDelay: 150 });
  }
});
