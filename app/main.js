// Neos75 屏幕 — desktop app (Electron main process).
// Finds or starts the screen service (neos75d, Python SDK in ../sdk), opens the window, keeps a tray icon.
// Installed (tools/build_app.py): the service runs on the bundled Python in resources/python, and the pages
// come from resources/design (NEOS75_ROOT).
// Flags: --fake (service with the fake screen), --hidden (start in the tray; used for autostart),
//        --shots=DIR (take GUI screenshots into DIR and quit).
const { app, BrowserWindow, Tray, Menu, ipcMain, dialog, nativeImage, shell, clipboard, nativeTheme } = require("electron");
const path = require("path");
const fs = require("fs");
const http = require("http");
const https = require("https");
const { pathToFileURL } = require("url");
const { spawn, execFileSync } = require("child_process");

const MAC = process.platform === "darwin";
const WINDOWS = process.platform === "win32";
const PACKAGED = app.isPackaged;
const ROOT = PACKAGED ? process.resourcesPath : path.resolve(__dirname, "..");
const ARGS = process.argv.slice(1);
const FAKE = ARGS.includes("--fake") || process.env.NEOS75_FAKE === "1";
const HIDDEN = ARGS.includes("--hidden") || (MAC && PACKAGED && app.getLoginItemSettings().wasOpenedAtLogin);
const QUIT = ARGS.includes("--quit");      // ask the running app to quit (the installer, before replacing files)
const SHOTS = (ARGS.find(a => a.startsWith("--shots=")) || "").slice(8) || null;
const ART = path.join(ROOT, "design", "official", "jpg");

const dataDir = () => process.env.NEOS75_HOME || path.join((WINDOWS && process.env.APPDATA) || app.getPath("appData"), "neos75screen");
const discoveryPath = () => path.join(dataDir(), "service.json");
const appSettingsPath = () => path.join(dataDir(), "app.json");

let win = null, tray = null, child = null, service = null, serviceReady = null, quitting = false;
let deliberate = false;          // stopService is ending the service: do not restart it
const crashes = [];              // times of unexpected exits, to give up on a crash loop
let flasherProc = null;
const flasherState = {
  active: false,
  writing: false,
  mode: null,
  step: 0,
  total: 6,
  title: "",
  prompt: null,
  progress: null,
  logs: [],
  lastResult: null,
};

const THEME_CHROME = {
  hades:  { bg: "#08090b", overlay: "#0e0f13", symbol: "#d4d6dc" },
  selene: { bg: "#17191c", overlay: "#1f2227", symbol: "#e2e5ea" },
  venus:  { bg: "#e4e6ea", overlay: "#eceef2", symbol: "#2a2e35" },
  athena: { bg: "#f4f4f6", overlay: "#fafafb", symbol: "#242428" },
};
function resolveThemeChrome(pref) {
  const key = THEME_CHROME[pref] ? pref : (nativeTheme.shouldUseDarkColors ? "hades" : "athena");
  return THEME_CHROME[key];
}
function applyWindowTheme(pref) {
  if (!win || win.isDestroyed()) return;
  const c = resolveThemeChrome(pref);
  try { win.setBackgroundColor(c.bg); } catch { /* ignore */ }
  if (!WINDOWS) return;
  try { win.setTitleBarOverlay({ color: c.overlay, symbolColor: c.symbol, height: 55 }); } catch { /* ignore */ }
}

// --- app settings (window/tray/theme behaviour; the service has its own settings.json) ----------------
function readAppSettings() {
  const defaults = { closeToTray: true, theme: "hades" };
  try { return { ...defaults, ...JSON.parse(fs.readFileSync(appSettingsPath(), "utf8")) }; } catch { return defaults; }
}
function writeAppSettings(s) {
  fs.mkdirSync(dataDir(), { recursive: true });
  fs.writeFileSync(appSettingsPath(), JSON.stringify(s, null, 2));
}

// --- service ---------------------------------------------------------------------------------------------
function request(port, method, p, token, body) {
  return new Promise((resolve, reject) => {
    const data = body ? Buffer.from(JSON.stringify(body)) : null;
    const req = http.request({ host: "127.0.0.1", port, path: p, method, timeout: 2000,
      headers: { ...(token ? { "X-Neos75-Token": token } : {}), ...(data ? { "Content-Type": "application/json", "Content-Length": data.length } : {}) } },
      res => { let s = ""; res.on("data", c => (s += c)); res.on("end", () => { try { resolve(JSON.parse(s)); } catch (e) { reject(e); } }); });
    req.on("error", reject);
    req.on("timeout", () => req.destroy(new Error("timeout")));
    if (data) req.write(data);
    req.end();
  });
}

async function findService() {
  try {
    const info = JSON.parse(fs.readFileSync(discoveryPath(), "utf8"));
    const health = await request(info.port, "GET", "/api/health");
    if (health.ok && health.pid === info.pid) return info;
  } catch { /* not running */ }
  return null;
}

// written by tools/build_app.py: { version, repo, built }
function buildInfo() {
  try { return JSON.parse(fs.readFileSync(path.join(ROOT, "build-info.json"), "utf8")); } catch { return {}; }
}

function pythonPath() {
  if (MAC) return PACKAGED ? path.join(ROOT, "python", "bin", "python3") : path.join(ROOT, "sdk", ".venv", "bin", "python");
  if (PACKAGED) return path.join(ROOT, "python", "python.exe");
  const venv = path.join(ROOT, "sdk", ".venv", "Scripts", "python.exe");
  return fs.existsSync(venv) ? venv : "python";
}

function resolveCustomDir() {
  if (process.env.NEOS75_CUSTOM) return process.env.NEOS75_CUSTOM;
  if (PACKAGED && MAC) return macCustomDir();
  return path.join(ROOT, "design", "custom");
}

function resolveSkillPaths() {
  const skillDir = PACKAGED ? path.join(ROOT, "skill") : path.join(ROOT, ".claude", "skills", "neos75-screen");
  const skillFile = path.join(skillDir, "SKILL.md");
  const reference = path.join(skillDir, "reference.md");
  const apiDoc = PACKAGED
    ? path.join(skillDir, "API.md")
    : path.join(ROOT, "sdk", "src", "neos75screen", "service", "API.md");
  const venvCtl = !PACKAGED && path.join(ROOT, "sdk", ".venv", MAC ? "bin" : "Scripts", MAC ? "neos75ctl" : "neos75ctl.exe");
  const cli = (venvCtl && fs.existsSync(venvCtl)) ? venvCtl : `"${pythonPath()}" -B -m neos75screen.service.cli`;
  return { skillDir, skillFile, reference, apiDoc, cli, customDir: resolveCustomDir() };
}

// The prompt behind "复制提示词": always uses this app's real installed/repo skill paths, so any agent
// knows the screen, custom pages, knobs and VIA keyboard controls after one paste.
function agentPrompt() {
  const { skillFile, reference, apiDoc, cli, customDir } = resolveSkillPaths();
  const skill = fs.readFileSync(skillFile, "utf8").replace(/\r\n/g, "\n")
    .replace(/^---\n[\s\S]*?\n---\n+/, "")
    .replace(/\]\(reference\.md\)/g, `](${reference})`)
    .replace(/\]\(\.\.\/\.\.\/\.\.\/sdk\/src\/neos75screen\/service\/API\.md\)/g, `](${apiDoc})`);
  const env = [
    `- Skill 文件：${skillFile}`,
    `- 参考文档（页面数据字段、模板规范、样式与排错）：${reference}`,
    `- HTTP API 文档：${apiDoc}`,
    `- 工作目录：${ROOT}（下文的相对路径都相对于它，命令也在这里运行）`,
    `- 命令行：${cli}（下文的 \`neos75ctl\` 和 \`sdk/.venv/Scripts/neos75ctl\` 都指它）`,
    `- 自定义屏幕页面目录：${customDir}`,
  ];
  if (PACKAGED) {
    const vars = MAC ? `NEOS75_ROOT=${ROOT} 且 NEOS75_CUSTOM=${customDir}` : `NEOS75_ROOT=${ROOT}`;
    env.push(`- 这是安装版：运行 CLI 命令前设置环境变量 ${vars}；\`neos75ctl check\` 已直接基于系统 Chrome/Edge CDP 运行，无需 Playwright。`);
  }
  return [
    "你可以操作这台电脑上 AULA Neos75 键盘的全部功能（屏幕页面管理、新建/编辑/校验自定义 HTML 屏幕页面、双旋钮映射、以及键盘改键/宏/高级键/灯光/性能设置）。请按下面的真实路径与技能说明执行，先运行 status --json 查看当前状态。",
    "", "本机环境：", ...env, "", "---", "", skill.trimEnd(), "",
  ].join("\n");
}

// Keep user-authored HTML outside the signed app. Its ../neos and ../widgets links continue
// to resolve after the user moves or updates the app.
function macCustomDir() {
  const design = path.join(dataDir(), "design");
  const bundled = path.join(ROOT, "design");
  const custom = path.join(design, "custom");
  fs.mkdirSync(design, { recursive: true });
  for (const name of ["neos", "widgets", "official", "vendor"]) {
    const link = path.join(design, name), target = path.join(bundled, name);
    const existing = fs.lstatSync(link, { throwIfNoEntry: false });
    if (existing?.isSymbolicLink() && fs.readlinkSync(link) !== target) fs.unlinkSync(link);
    else if (existing) continue;
    fs.symlinkSync(target, link);
  }
  fs.cpSync(path.join(bundled, "custom"), custom, { recursive: true, force: false });
  return custom;
}

function serviceEnv() {
  // NEOS75_PARENT_PID: the service stops when this app ends, even when it is killed
  const env = { ...process.env, PYTHONIOENCODING: "utf-8", NEOS75_PARENT_PID: String(process.pid),
                OPENBLAS_NUM_THREADS: "1", OMP_NUM_THREADS: "1", MKL_NUM_THREADS: "1" };
  if (PACKAGED) {
    env.NEOS75_ROOT = ROOT;
    if (MAC) env.PYTHONNOUSERSITE = "1";
    delete env.PYTHONHOME;
    delete env.PYTHONPATH;
    if (MAC) env.NEOS75_CUSTOM ||= macCustomDir();
  }
  return env;
}

// The development launcher (Neos75.cmd) registered autostart as Electron's default entry; the installed app
// takes it over so the keyboard screen does not start twice at login.
function adoptDevAutostart() {
  const repo = buildInfo().repo;
  if (!PACKAGED || !repo) return;
  const key = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run", name = "electron.app.Electron";
  let out;
  try { out = execFileSync("reg", ["query", key, "/v", name], { encoding: "utf8", windowsHide: true }); } catch { return; }
  if (!out.toLowerCase().includes(path.join(repo, "app").toLowerCase())) return;
  try { execFileSync("reg", ["delete", key, "/v", name, "/f"], { windowsHide: true }); } catch { return; }
  app.setLoginItemSettings({ openAtLogin: true, path: process.execPath, args: ["--hidden"] });
}

function trimLog(file, maxBytes = 2 * 1024 * 1024, keepBytes = 1024 * 1024) {
  try {
    const st = fs.statSync(file);
    if (st.size <= maxBytes) return;
    const fd = fs.openSync(file, "r");
    const buf = Buffer.alloc(keepBytes);
    try { fs.readSync(fd, buf, 0, keepBytes, st.size - keepBytes); } finally { fs.closeSync(fd); }
    const nl = buf.indexOf(0x0a);
    fs.writeFileSync(file, nl >= 0 ? buf.subarray(nl + 1) : buf);
  } catch { /* ignore locked or missing log */ }
}

async function ensureService() {
  let running = await findService();
  if (running && !!running.fake !== FAKE) {
    // e.g. a demo service left running: the app must not show simulated data when the keyboard is wanted
    try { await request(running.port, "POST", "/api/shutdown", running.token); } catch { /* gone */ }
    for (let i = 0; i < 50 && (await findService()); i++) await new Promise(r => setTimeout(r, 200));
    running = await findService();
    if (running) throw new Error("另一个屏幕服务仍在运行（模式不同），请先退出它");
  }
  if (running) return { ...running, spawned: false };
  fs.mkdirSync(dataDir(), { recursive: true });
  const logPath = path.join(dataDir(), "neos75d.log");
  trimLog(logPath);
  const log = fs.openSync(logPath, "a");
  try {
    child = spawn(pythonPath(), ["-B", "-m", "neos75screen.service", ...(FAKE ? ["--fake"] : [])],
      { cwd: PACKAGED ? ROOT : path.join(ROOT, "sdk"), windowsHide: true, stdio: ["ignore", log, log],
        env: serviceEnv() });
  } finally {
    try { fs.closeSync(log); } catch { /* ignore */ }
  }
  child.once("error", error => {
    fs.appendFileSync(logPath, `${error.message}\n`);
    child = null;
  });
  child.on("exit", code => {
    child = null;
    if (quitting || deliberate) return;
    // died on its own (2026-11-08: a native crash): start it again, unless it keeps dying
    const now = Date.now();
    crashes.push(now);
    while (crashes.length && now - crashes[0] > 10 * 60000) crashes.shift();
    if (crashes.length > 5) { if (win) win.webContents.send("service-exit", code); return; }
    setTimeout(async () => {
      if (quitting || deliberate || child) return;
      try {
        serviceReady = ensureService();
        service = await serviceReady;
        if (win) win.webContents.send("service-restarted", { service, code });
      } catch (e) {
        if (win) win.webContents.send("service-exit", code);
      }
    }, 2000);
  });
  let elapsed = 0;
  for (let i = 0; elapsed < 20000; i++) {
    const delay = i < 4 ? 50 : i < 10 ? 100 : 200;
    await new Promise(r => setTimeout(r, delay));
    elapsed += delay;
    const info = await findService();
    if (info) return { ...info, spawned: true };
    if (!child) break;
  }
  throw new Error(`屏幕服务没有启动，见 ${logPath}`);
}

async function stopService() {
  if (!service || !service.spawned) return;
  deliberate = true;
  try {
    try { await request(service.port, "POST", "/api/shutdown", service.token); } catch { /* already gone */ }
    for (let i = 0; i < 30 && child; i++) await new Promise(r => setTimeout(r, 100));
    if (child) child.kill();
    for (let i = 0; i < 30 && child; i++) await new Promise(r => setTimeout(r, 100));
  } finally {
    deliberate = false;
  }
}

// --- window and tray -------------------------------------------------------------------------------------
function iconImage(size) {
  // the chrome ring of the official artwork when the UI pack is unpacked, else our own ring
  const official = path.join(ART, "sg25.jpg");
  if (fs.existsSync(official)) {
    const img = nativeImage.createFromPath(official);
    if (!img.isEmpty()) return img.crop({ x: 53, y: 3, width: 134, height: 134 }).resize({ width: size, height: size, quality: "best" });
  }
  return nativeImage.createFromPath(path.join(__dirname, "assets", "ring.png")).resize({ width: size, height: size });
}

function createWindow() {
  const chrome = resolveThemeChrome(readAppSettings().theme);
  win = new BrowserWindow({
    width: SHOTS ? 1440 : 1360, height: SHOTS ? 900 : 880, minWidth: 1120, minHeight: 720,
    backgroundColor: chrome.bg, show: !HIDDEN && !SHOTS, title: FAKE ? "Neos75 屏幕（模拟设备）" : "Neos75 屏幕", icon: iconImage(256),
    ...(MAC ? { titleBarStyle: "hiddenInset", trafficLightPosition: { x: 14, y: 20 } }
            : { titleBarStyle: "hidden", titleBarOverlay: { color: chrome.overlay, symbolColor: chrome.symbol, height: 55 } }),
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true,
                      backgroundThrottling: !SHOTS },
  });
  win.loadFile(path.join(__dirname, "renderer", "index.html"));
  win.on("close", e => {
    if (flasherState.writing && !SHOTS) {
      e.preventDefault();
      dialog.showMessageBox(win, {
        type: "warning",
        title: "正在刷写屏幕固件",
        message: "屏幕固件正在安全写入或重启静默保护中，请等待完成（通常只需 30 秒），不要关闭软件或拔掉键盘。",
        buttons: ["知道了"],
      });
      return;
    }
    // Closing the window really closes it, also to the tray: a hidden window kept its renderer and GPU memory
    // (about 100 MB) and kept fetching the live mirror. The tray opens a new one. Without "close to tray",
    // closing the window quits the app.
    if (!quitting && !SHOTS && !readAppSettings().closeToTray) { quitting = true; app.quit(); }
  });
  win.on("closed", () => { win = null; });
  if (SHOTS) win.once("ready-to-show", () => win.show());
}

function showWindow() { if (!win) createWindow(); win.show(); win.focus(); }

function createTray() {
  tray = new Tray(iconImage(MAC ? 18 : 32));
  tray.setToolTip(FAKE ? "Neos75 屏幕（模拟设备，未连接键盘）" : "Neos75 屏幕");
  const menu = () => Menu.buildFromTemplate([
    { label: "打开 Neos75 屏幕", click: showWindow },
    { type: "separator" },
    { label: "开始显示", click: () => !flasherState.active && service && request(service.port, "POST", "/api/runner/start", service.token).catch(() => {}) },
    { label: "停止显示（释放设备）", click: () => !flasherState.active && service && request(service.port, "POST", "/api/runner/stop", service.token).catch(() => {}) },
    { type: "separator" },
    { label: "退出", click: () => { quitting = true; app.quit(); } },
  ]);
  tray.setContextMenu(menu());
  if (!MAC) tray.on("click", showWindow);
}

const REPO_SLUG = "Tsukumi233/aula-neos75-screen";
const RELEASES_PAGE = `https://github.com/${REPO_SLUG}/releases`;
const LATEST_RELEASE_API = `https://api.github.com/repos/${REPO_SLUG}/releases/latest`;
let updateCache = null;

const SEMVER_RE = /^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$/;

function parseSemver(v) {
  const m = String(v || "").trim().match(SEMVER_RE);
  if (!m) return null;
  return {
    nums: [BigInt(m[1]), BigInt(m[2]), BigInt(m[3])],
    pre: m[4] ? m[4].split(".") : [],
  };
}

function compareSemver(a, b) {
  const pa = parseSemver(a), pb = parseSemver(b);
  if (!pa || !pb) return null;
  for (let i = 0; i < 3; i++) {
    if (pa.nums[i] !== pb.nums[i]) return pa.nums[i] < pb.nums[i] ? -1 : 1;
  }
  if (!pa.pre.length && !pb.pre.length) return 0;
  if (!pa.pre.length) return 1;
  if (!pb.pre.length) return -1;
  const n = Math.max(pa.pre.length, pb.pre.length);
  for (let i = 0; i < n; i++) {
    if (i >= pa.pre.length) return -1;
    if (i >= pb.pre.length) return 1;
    const ai = pa.pre[i], bi = pb.pre[i];
    if (ai === bi) continue;
    const aNum = /^\d+$/.test(ai), bNum = /^\d+$/.test(bi);
    if (aNum && bNum) {
      const ba = BigInt(ai), bb = BigInt(bi);
      return ba < bb ? -1 : 1;
    }
    if (aNum !== bNum) return aNum ? -1 : 1;
    return ai < bi ? -1 : 1;
  }
  return 0;
}

function isAllowedGitHubUrl(rawUrl, allowedHosts) {
  if (typeof rawUrl !== "string") return false;
  try {
    const u = new URL(rawUrl);
    if (u.protocol !== "https:") return false;
    if (u.username || u.password || u.port) return false;
    if (!allowedHosts.includes(u.hostname)) return false;
    return true;
  } catch {
    return false;
  }
}

function isAllowedReleaseUrl(rawUrl) {
  if (!isAllowedGitHubUrl(rawUrl, ["github.com"])) return false;
  const u = new URL(rawUrl);
  const prefix = `/${REPO_SLUG}/releases`;
  return u.pathname === prefix || u.pathname.startsWith(`${prefix}/`);
}

function canonicalReleaseUrl(rawUrl) {
  return isAllowedReleaseUrl(rawUrl) ? new URL(rawUrl).href : null;
}

function fetchJsonHttps(url, timeoutMs = 8000, redirects = 3) {
  return new Promise((resolve, reject) => {
    if (!isAllowedGitHubUrl(url, ["api.github.com", "github.com"])) {
      reject(new Error("不支持的更新地址"));
      return;
    }
    const req = https.get(url, {
      timeout: timeoutMs,
      headers: {
        "User-Agent": `Neos75Screen/${app.getVersion()}`,
        Accept: "application/vnd.github+json",
      },
    }, res => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location && redirects > 0) {
        let nextUrl;
        try { nextUrl = new URL(res.headers.location, url).href; } catch {
          res.resume();
          reject(new Error("无效的重定向地址"));
          return;
        }
        res.resume();
        resolve(fetchJsonHttps(nextUrl, timeoutMs, redirects - 1));
        return;
      }
      const chunks = [];
      let total = 0;
      const MAX_BYTES = 1024 * 1024;
      res.on("data", chunk => {
        total += chunk.length;
        if (total > MAX_BYTES) {
          req.destroy(new Error("响应体过大"));
          return;
        }
        chunks.push(chunk);
      });
      res.on("error", reject);
      res.on("end", () => {
        if (res.statusCode < 200 || res.statusCode >= 300) {
          reject(new Error(`HTTP ${res.statusCode}`));
          return;
        }
        try { resolve(JSON.parse(Buffer.concat(chunks).toString("utf8"))); } catch (e) { reject(e); }
      });
    });
    req.on("error", reject);
    req.on("timeout", () => req.destroy(new Error("请求超时")));
  });
}

async function checkForUpdates({ force = false } = {}) {
  const current = app.getVersion();
  if (SHOTS) return { current, latest: current, hasUpdate: false, releaseUrl: RELEASES_PAGE, skipped: true };
  if (!force && updateCache && Date.now() - updateCache.checkedAt < 10 * 60 * 1000) return updateCache;
  try {
    const rel = await fetchJsonHttps(LATEST_RELEASE_API);
    const rawTag = typeof rel.tag_name === "string" ? rel.tag_name.trim() : "";
    const parsedLatest = parseSemver(rawTag);
    if (!parsedLatest) throw new Error("远端发布版本号格式无效");
    const cmp = compareSemver(rawTag, current);
    if (cmp === null) throw new Error("本机或远端版本号格式无效");
    const latest = rawTag.replace(/^v/i, "");
    const assets = Array.isArray(rel.assets) ? rel.assets : [];
    const expectedNames = MAC
      ? [`Neos75Screen-${latest}-${process.arch}.dmg`, `Neos75Screen-${latest}-${process.arch}.zip`]
      : [`Neos75Screen-Setup-${latest}.exe`];
    const wanted = expectedNames
      .map(name => assets.find(a => a.name === name))
      .find(Boolean) || null;
    const releaseUrl = canonicalReleaseUrl(rel.html_url) || RELEASES_PAGE;
    const downloadUrl = wanted ? canonicalReleaseUrl(wanted.browser_download_url) : null;
    const result = {
      current,
      latest,
      hasUpdate: cmp > 0,
      releaseUrl,
      downloadUrl,
      assetName: wanted && downloadUrl ? wanted.name : null,
      publishedAt: rel.published_at || null,
      notes: typeof rel.body === "string" ? rel.body.slice(0, 1200) : "",
      checkedAt: Date.now(),
      error: null,
    };
    updateCache = result;
    if (win && !win.isDestroyed()) win.webContents.send("update-status", result);
    return result;
  } catch (e) {
    const result = {
      current,
      latest: null,
      hasUpdate: false,
      releaseUrl: RELEASES_PAGE,
      downloadUrl: null,
      assetName: null,
      publishedAt: null,
      notes: "",
      checkedAt: Date.now(),
      error: String(e.message || e),
    };
    if (win && !win.isDestroyed()) win.webContents.send("update-status", result);
    return result;
  }
}

// --- built-in screen firmware flasher (Windows) ----------------------------------------------------------
const ZADIG_URL = "https://zadig.akeo.ie/";

function isMainWindowFrame(e) {
  return !!(win && !win.isDestroyed() && e && e.senderFrame === win.webContents.mainFrame);
}

function resolveFlasherPaths() {
  const script = PACKAGED
    ? path.join(ROOT, "flasher", "tools", "patch_screen.py")
    : path.join(ROOT, "tools", "patch_screen.py");
  const fwVenvPy = path.join(ROOT, "firmware", ".venv", "Scripts", "python.exe");
  const py = PACKAGED ? pythonPath() : (WINDOWS && fs.existsSync(fwVenvPy) ? fwVenvPy : pythonPath());
  const repoTc = path.join(ROOT, "firmware", "toolchain");
  const toolchain = !PACKAGED && fs.existsSync(path.join(repoTc, "bin", "arm-none-eabi-gcc.exe"))
    ? repoTc
    : path.join(dataDir(), "toolchain");
  const workTmp = path.join(dataDir(), "flasher_tmp");
  return { script, py, toolchain, workTmp };
}

function flasherEnv(paths) {
  fs.mkdirSync(paths.workTmp, { recursive: true });
  return {
    ...process.env,
    PYTHONIOENCODING: "utf-8",
    PYTHONUTF8: "1",
    NEOS75_TOOLCHAIN: paths.toolchain,
    NEOS75_WORK_TMP: paths.workTmp,
    ...(PACKAGED ? { NEOS75_ROOT: ROOT } : {}),
  };
}

function pushFlasherEvent(evt) {
  if (evt.type === "step") {
    flasherState.step = evt.step || 0;
    flasherState.total = evt.total || 6;
    flasherState.title = evt.title || "";
    flasherState.progress = null;
  } else if (evt.type === "progress") {
    flasherState.progress = { phase: evt.phase, percent: evt.percent, detail: evt.detail || "" };
  } else if (evt.type === "prompt") {
    flasherState.prompt = evt;
  } else if (evt.type === "log") {
    flasherState.logs.push(evt.text || "");
    if (flasherState.logs.length > 300) flasherState.logs.shift();
  } else if (evt.type === "done" || evt.type === "error") {
    flasherState.prompt = null;
    flasherState.writing = false;
    flasherState.lastResult = evt;
  }
  if (win && !win.isDestroyed()) win.webContents.send("firmware-event", evt);
}

function snapshotFlasherState() {
  return { ...flasherState, logs: flasherState.logs.slice(-120) };
}

function probeFirmwareStatus() {
  const paths = resolveFlasherPaths();
  const makeBase = () => ({
    supported: WINDOWS && fs.existsSync(paths.script),
    supports_backup_free_restore: WINDOWS && fs.existsSync(paths.script),
    fake: FAKE,
    platform: process.platform,
    scriptFound: fs.existsSync(paths.script),
    state: snapshotFlasherState(),
  });
  if (!WINDOWS || !fs.existsSync(paths.script) || SHOTS) {
    return Promise.resolve({
      ...makeBase(),
      toolchain_ready: false,
      backups: [],
      dfu_present: false,
      aula_hub_running: false,
      supported_targets: [
        { name: "factory_20260906_2318", build_string: "V1.0.3 Sep  6 2026 23:18:16", hw_verified: true },
        { name: "cloud_20260906_2047", build_string: "V1.0.3 Sep  6 2026 20:47:09", hw_verified: false },
      ],
    });
  }
  return new Promise(resolve => {
    const p = spawn(paths.py, ["-B", paths.script, "--probe-json"], {
      windowsHide: true,
      env: flasherEnv(paths),
      stdio: ["ignore", "pipe", "pipe"],
    });
    let out = "", err = "";
    const timer = setTimeout(() => { try { p.kill(); } catch { /* ignore */ } }, 10000);
    p.stdout.on("data", d => { out += d.toString("utf8"); });
    p.stderr.on("data", d => { err += d.toString("utf8"); });
    p.on("error", e => {
      clearTimeout(timer);
      resolve({ ...makeBase(), error: String(e.message || e), backups: [], supported_targets: [] });
    });
    p.on("exit", code => {
      clearTimeout(timer);
      if (code === 0) {
        try {
          const parsed = JSON.parse(out.trim());
          resolve({ ...makeBase(), ...parsed, state: snapshotFlasherState(), error: null });
          return;
        } catch (e) {
          resolve({ ...makeBase(), error: `探测输出解析失败：${e.message}`, backups: [], supported_targets: [] });
          return;
        }
      }
      resolve({ ...makeBase(), error: (err || out || `exit ${code}`).trim().slice(0, 400), backups: [], supported_targets: [] });
    });
  });
}

function startFirmwareJob(opts) {
  if (!WINDOWS) return { ok: false, error: "当前仅支持在 Windows 上刷写屏幕固件（刷完后可直接插回 macOS 使用全部实时页面）。" };
  if (FAKE) return { ok: false, error: "模拟设备模式下不执行真机刷写。" };
  if (flasherProc) return { ok: false, error: "已有刷写任务正在进行中。" };
  const mode = opts && opts.mode === "restore" ? "restore" : opts && opts.mode === "patch" ? "patch" : null;
  if (!mode) return { ok: false, error: "无效的刷写模式。" };
  const restoreSource = opts.restoreSource === undefined ? "auto" : opts.restoreSource;
  if (!["auto", "backup", "unpatch"].includes(restoreSource) || (mode !== "restore" && restoreSource !== "auto")) {
    return { ok: false, error: "无效的原厂固件恢复来源。" };
  }

  const paths = resolveFlasherPaths();
  if (!fs.existsSync(paths.script)) return { ok: false, error: `找不到刷写脚本：${paths.script}` };

  const cliArgs = ["-B", paths.script, "--gui-json"];
  if (mode === "restore") cliArgs.push("--restore", "--restore-source", restoreSource);
  if (opts && opts.force === true) cliArgs.push("--force");
  if (opts.backupDir != null && typeof opts.backupDir !== "string") {
    return { ok: false, error: "原厂备份目录必须是路径字符串。" };
  }
  if (opts.backupDir && opts.backupDir.trim()) {
    const bd = path.resolve(opts.backupDir.trim());
    try {
      if (bd.startsWith("-") || !fs.statSync(bd).isDirectory()) {
        return { ok: false, error: `指定路径不是原厂备份目录：${bd}` };
      }
    } catch {
      return { ok: false, error: `无法访问原厂备份目录：${bd}` };
    }
    cliArgs.push("--backup", bd);
  }

  Object.assign(flasherState, {
    active: true,
    writing: false,
    mode,
    step: 0,
    total: mode === "restore" ? 5 : 6,
    title: mode === "restore" ? "正在启动无损恢复流程…" : "正在启动一键刷写流程…",
    prompt: null,
    progress: null,
    logs: [],
    lastResult: null,
  });
  pushFlasherEvent({ type: "started", mode, total: flasherState.total });

  const proc = spawn(paths.py, cliArgs, {
    windowsHide: true,
    env: flasherEnv(paths),
    stdio: ["pipe", "pipe", "pipe"],
  });
  flasherProc = proc;
  let stdoutBuf = "";
  let stderrBuf = "";
  let gotTerminalEvent = false;

  proc.stdout.on("data", chunk => {
    stdoutBuf += chunk.toString("utf8");
    let nl;
    while ((nl = stdoutBuf.indexOf("\n")) >= 0) {
      const line = stdoutBuf.slice(0, nl).replace(/\r$/, "");
      stdoutBuf = stdoutBuf.slice(nl + 1);
      if (!line.trim()) continue;
      try {
        const evt = JSON.parse(line);
        if (evt && typeof evt === "object" && typeof evt.type === "string") {
          if (evt.type === "done" || evt.type === "error") gotTerminalEvent = true;
          pushFlasherEvent(evt);
          continue;
        }
      } catch { /* fall through to log */ }
      pushFlasherEvent({ type: "log", level: "info", text: line });
    }
  });
  proc.stderr.on("data", chunk => {
    stderrBuf += chunk.toString("utf8");
    const lines = stderrBuf.split(/\r?\n/);
    stderrBuf = lines.pop() || "";
    for (const ln of lines) {
      if (ln.trim()) pushFlasherEvent({ type: "log", level: "warn", text: ln });
    }
  });
  proc.on("error", e => {
    flasherProc = null;
    flasherState.active = false;
    flasherState.writing = false;
    flasherState.prompt = null;
    if (!gotTerminalEvent) pushFlasherEvent({ type: "error", message: `无法启动刷写进程：${e.message || e}` });
  });
  proc.on("exit", code => {
    if (stderrBuf.trim()) pushFlasherEvent({ type: "log", level: "warn", text: stderrBuf.trim() });
    flasherProc = null;
    flasherState.active = false;
    flasherState.writing = false;
    flasherState.prompt = null;
    if (!gotTerminalEvent) {
      if (code === 0) pushFlasherEvent({ type: "done", mode, summary: "操作已完成。" });
      else pushFlasherEvent({ type: "error", message: `刷写进程异常退出（code ${code}），请查看详细日志。` });
    }
  });
  return { ok: true };
}

function replyFirmwarePrompt(id, action) {
  if (!flasherProc || !flasherProc.stdin || !flasherState.prompt) return { ok: false, error: "当前没有等待确认的提示。" };
  if (typeof id !== "string" || id !== flasherState.prompt.id) return { ok: false, error: "提示序号已过期。" };
  const kind = flasherState.prompt.kind;
  const allowed = kind === "confirm_write" ? ["confirm", "cancel"] : ["continue", "cancel"];
  if (!allowed.includes(action)) return { ok: false, error: `无效的操作指令：${action}` };
  if (kind === "confirm_write" && action === "confirm") {
    flasherState.writing = true;
  }
  flasherState.prompt = null;
  try {
    flasherProc.stdin.write(JSON.stringify({ id, action }) + "\n", "utf8");
    return { ok: true };
  } catch (e) {
    return { ok: false, error: String(e.message || e) };
  }
}

function cancelFirmwareJob() {
  if (!flasherProc) return { ok: true };
  if (flasherState.prompt) {
    return replyFirmwarePrompt(flasherState.prompt.id, "cancel");
  }
  if (flasherState.writing) {
    return { ok: false, error: "正在写入闪存或等待 20 秒重启静默期，为保护硬件无法强制终止，请等待当前步骤完成。" };
  }
  const proc = flasherProc;
  try {
    // Cooperative cancellation first so patch_screen.py exits cleanly through finally (resuming neos75d & removing lock).
    if (proc.stdin && !proc.stdin.destroyed) {
      proc.stdin.write(JSON.stringify({ type: "cancel" }) + "\n", "utf8");
      proc.stdin.end();
    }
    setTimeout(() => {
      if (flasherProc === proc && !flasherState.writing) {
        try { proc.kill(); } catch { /* ignore */ }
      }
    }, 3500);
    return { ok: true };
  } catch (e) {
    return { ok: false, error: String(e.message || e) };
  }
}

// --- IPC -------------------------------------------------------------------------------------------------
ipcMain.handle("info", async () => {
  if (!service && serviceReady) { try { await serviceReady; } catch { /* reported in main */ } }
  const { skillFile, apiDoc, customDir } = resolveSkillPaths();
  return { service, fakeRequested: FAKE, root: ROOT, art: fs.existsSync(ART) ? pathToFileURL(ART).href : null,
           version: app.getVersion(), dataDir: dataDir(), skillFile, apiDoc, customDir,
           autostartSupported: !MAC || PACKAGED, shots: !!SHOTS, updateInfo: updateCache };
});
ipcMain.handle("check-updates", (_e, opts) => checkForUpdates(opts || {}));
ipcMain.handle("open-update-link", (e, kind) => {
  if (!isMainWindowFrame(e)) return false;
  let target = null;
  if (kind === "download") target = updateCache && canonicalReleaseUrl(updateCache.downloadUrl);
  else if (kind === "release") target = (updateCache && canonicalReleaseUrl(updateCache.releaseUrl)) || RELEASES_PAGE;
  if (!target) return false;
  return shell.openExternal(target);
});
ipcMain.handle("firmware-status", e => (isMainWindowFrame(e) ? probeFirmwareStatus() : { supported: false }));
ipcMain.handle("firmware-start", (e, opts) => (isMainWindowFrame(e) ? startFirmwareJob(opts || {}) : { ok: false, error: "未授权的调用来源" }));
ipcMain.handle("firmware-reply", (e, { id, action } = {}) => (isMainWindowFrame(e) ? replyFirmwarePrompt(id, action) : { ok: false }));
ipcMain.handle("firmware-cancel", e => (isMainWindowFrame(e) ? cancelFirmwareJob() : { ok: false }));
ipcMain.handle("open-zadig", e => (isMainWindowFrame(e) ? shell.openExternal(ZADIG_URL) : false));
ipcMain.handle("pick-image", async () => {
  const r = await dialog.showOpenDialog(win, { title: "选择图片", properties: ["openFile"],
    filters: [{ name: "图片", extensions: ["jpg", "jpeg", "png", "webp", "gif", "svg", "bmp"] }] });
  return r.canceled ? null : r.filePaths[0].replace(/\\/g, "/");
});
ipcMain.handle("pick-file", async (_e, extensions) => {
  const r = await dialog.showOpenDialog(win, { properties: ["openFile"],
    filters: extensions && extensions.length ? [{ name: "文件", extensions }] : [] });
  return r.canceled ? null : r.filePaths[0].replace(/\\/g, "/");
});
ipcMain.handle("pick-folder", async () => {
  const r = await dialog.showOpenDialog(win, { properties: ["openDirectory"] });
  return r.canceled ? null : r.filePaths[0];
});
ipcMain.handle("app-settings", () => ({ ...readAppSettings(), autostart: app.getLoginItemSettings({ args: ["--hidden"] }).openAtLogin }));
ipcMain.handle("set-app-settings", (_e, changes) => {
  const s = { ...readAppSettings() };
  if (typeof changes.closeToTray === "boolean") s.closeToTray = changes.closeToTray;
  if (typeof changes.theme === "string" && (changes.theme === "auto" || THEME_CHROME[changes.theme])) {
    s.theme = changes.theme;
    applyWindowTheme(s.theme);
  }
  writeAppSettings(s);
  if (typeof changes.autostart === "boolean" && !SHOTS) {
    // starts this app hidden in the tray at login; the app starts the service
    const exe = process.execPath, appArgs = app.isPackaged ? ["--hidden"] : [path.resolve(__dirname), "--hidden"];
    if (MAC && PACKAGED) app.setLoginItemSettings({ openAtLogin: changes.autostart });
    else if (!MAC) app.setLoginItemSettings({ openAtLogin: changes.autostart, path: exe, args: appArgs });
  }
  return { ...s, autostart: app.getLoginItemSettings({ args: app.isPackaged ? ["--hidden"] : [path.resolve(__dirname), "--hidden"] }).openAtLogin };
});
ipcMain.handle("apply-theme-chrome", (_e, theme) => { applyWindowTheme(theme); });
ipcMain.handle("show-item", (_e, p) => shell.showItemInFolder(p));
ipcMain.handle("open-path", (_e, p) => shell.openPath(p));
ipcMain.handle("copy-agent-prompt", () => { const text = agentPrompt(); clipboard.writeText(text); return text; });
ipcMain.handle("restart-service", async () => {
  await stopService();
  serviceReady = ensureService();
  service = await serviceReady;
  return service;
});

// --- screenshots (--shots=DIR) ---------------------------------------------------------------------------
async function takeShots() {
  const dir = path.resolve(SHOTS);
  fs.mkdirSync(dir, { recursive: true });
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const run = js => win.webContents.executeJavaScript(js, true);
  const shot = async name => {
    win.webContents.invalidate();                 // repaint now, so the capture is not the previous frame
    await wait(400);
    fs.writeFileSync(path.join(dir, name), (await win.webContents.capturePage()).toPNG());
  };
  await run("window.__shots.ready(120000)");
  await run("window.__shots.mirror(60000)");
  await run("window.__shots.knob(1)");          // the screen knob turns to Page 8 (fake device)
  await wait(3500);
  await shot("01-screen.png");
  await run("window.__shots.openOptions()");
  await run("window.__shots.ready(60000)");
  await wait(1500);
  await shot("02-page-options.png");
  await run("window.__shots.closeAll(); window.__shots.openLibraryItem('neos_hifi_player')");
  await run("window.__shots.ready(60000)");
  await wait(1200);
  await shot("03-add-page.png");
  await run("window.__shots.closeAll(); window.__shots.scrollLibrary()");
  await wait(1500);
  await shot("04-library.png");
  // the keyboard's pages (a simulated keyboard in --fake mode)
  await run("window.__shots.closeAll(); window.__shots.view('keys')");
  await run("window.__shots.keyboardReady()");
  await run("window.__shots.selectKey(3, 1)");
  await wait(600);
  await shot("05-keys.png");
  await run("window.__shots.closeAll(); window.__shots.view('knobs')");
  await run("window.__shots.keyboardReady()");
  await run("window.__shots.selectKnob('screen', 'cw', 'kb')");
  await wait(600);
  await shot("06-knobs.png");
  await run("window.__shots.closeAll(); window.__shots.view('macros')");
  await run("window.__shots.demoMacro()");
  await wait(600);
  await shot("07-macros.png");
  for (const [name, file] of [["advanced", "08-advanced.png"], ["lighting", "09-lighting.png"],
                              ["performance", "10-performance.png"], ["device", "11-device.png"], ["settings", "12-settings.png"]]) {
    await run(`window.__shots.closeAll(); window.__shots.view('${name}')`);
    await wait(900);
    await shot(file);
  }
  for (const [theme, file] of [["selene", "13-theme-selene.png"], ["venus", "14-theme-venus.png"], ["athena", "15-theme-athena.png"]]) {
    await run(`window.__shots.setTheme('${theme}'); window.__shots.view('keys')`);
    await run("window.__shots.keyboardReady()");
    await wait(600);
    await shot(file);
  }
  await run("window.__shots.setTheme('hades')");
  quitting = true;
  app.quit();
}

// --- lifecycle -------------------------------------------------------------------------------------------
// screenshots run beside an installed copy: their own profile, so the single-instance lock does not stop them
if (SHOTS) {
  app.setPath("userData", path.join(app.getPath("temp"), "neos75-shots-profile"));
} else if (MAC) {
  const cache = process.env.NEOS75_HOME || path.join(app.getPath("home"), "Library", "Caches", "neos75screen");
  for (const [name, dir] of [["userData", dataDir()], ["sessionData", path.join(cache, "electron")]]) {
    fs.mkdirSync(dir, { recursive: true });
    app.setPath(name, dir);
  }
}
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else if (QUIT) {
  app.quit();                               // nothing running: nothing to do
} else {
  app.on("second-instance", (_e, argv) => {
    if (argv.includes("--quit")) { quitting = true; app.quit(); }   // before-quit stops the service
    else showWindow();
  });
  app.whenReady().then(async () => {
    nativeTheme.on("updated", () => {
      const pref = readAppSettings().theme;
      if (pref === "auto") applyWindowTheme("auto");
    });
    if (WINDOWS && !SHOTS) { try { adoptDevAutostart(); } catch { /* keep the old entry */ } }
    if (!SHOTS) setTimeout(() => { checkForUpdates({ force: false }).catch(() => {}); }, 3000);
    serviceReady = ensureService().then(s => (service = s));
    if (!HIDDEN || SHOTS) createWindow();   // load renderer in parallel while the service starts
    try {
      await serviceReady;
    } catch (e) {
      dialog.showErrorBox("Neos75 屏幕", String(e.message || e));
    }
    if (MAC && !SHOTS) app.on("activate", showWindow);
    if (!SHOTS) createTray();
    else takeShots().catch(e => { console.error(e); quitting = true; app.quit(); });
  });
  app.on("window-all-closed", () => { if (quitting || SHOTS) app.quit(); });
  let stopping = false;
  app.on("before-quit", e => {
    if (flasherState.writing && !SHOTS) {
      e.preventDefault();
      quitting = false;
      if (win && !win.isDestroyed()) {
        showWindow();
        dialog.showMessageBox(win, {
          type: "warning",
          title: "正在刷写屏幕固件",
          message: "屏幕固件正在安全写入或等待重启静默期，请等待完成后再退出。",
          buttons: ["知道了"],
        });
      }
      return;
    }
    quitting = true;
    if (!stopping && service && service.spawned && child) {  // the service we started ends with the app
      e.preventDefault();
      stopping = true;
      stopService().finally(() => app.exit(0));
    }
  });
}
