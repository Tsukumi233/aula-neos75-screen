// Neos75 屏幕 — desktop app (Electron main process).
// Finds or starts the screen service (neos75d, Python SDK in ../sdk), opens the window, keeps a tray icon.
// Installed (tools/build_app.py): the service runs on the bundled Python in resources/python, and the pages
// come from resources/design (NEOS75_ROOT).
// Flags: --fake (service with the fake screen), --hidden (start in the tray; used for autostart),
//        --shots=DIR (take GUI screenshots into DIR and quit).
const { app, BrowserWindow, Tray, Menu, ipcMain, dialog, nativeImage, shell, clipboard, nativeTheme } = require("electron");
const path = require("path");
const fs = require("fs");
const os = require("os");
const crypto = require("crypto");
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

async function stopService({ force = false } = {}) {
  const target = (service && (service.spawned || force)) ? service : (force ? await findService() : null);
  if (!target) return;
  deliberate = true;
  try {
    try { await request(target.port, "POST", "/api/shutdown", target.token); } catch { /* already gone */ }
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
const UPDATE_ASSET_HOSTS = ["github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"];
const MAX_UPDATE_ASSET_BYTES = 600 * 1024 * 1024;
let updateCache = null;
let activeUpdateAbort = null;
const updateJob = {
  active: false,
  state: "idle",       // idle | downloading | verifying | installing | error | cancelled
  version: null,
  assetName: null,
  percent: 0,
  transferred: 0,
  total: 0,
  message: "",
};

function snapshotUpdateJob() {
  return { ...updateJob };
}

function emitUpdateProgress(patch) {
  Object.assign(updateJob, patch);
  if (win && !win.isDestroyed()) win.webContents.send("update-progress", snapshotUpdateJob());
}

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

function extractAssetSha256(asset, releaseBody) {
  if (!asset || typeof asset.name !== "string") return null;
  if (typeof asset.digest === "string") {
    const dm = asset.digest.trim().match(/^sha256:([0-9a-fA-F]{64})$/);
    if (dm) return dm[1].toLowerCase();
  }
  if (typeof releaseBody === "string" && releaseBody) {
    for (const rawLine of releaseBody.split(/\r?\n/)) {
      const m = rawLine.trim().match(/^([0-9a-fA-F]{64})\s+\*?(\S+)$/);
      if (m && m[2] === asset.name) return m[1].toLowerCase();
    }
  }
  return null;
}

function isMacBundleWritable() {
  if (!MAC || !PACKAGED || typeof process.execPath !== "string") return false;
  const bundle = path.resolve(process.execPath, "../../..");
  if (!bundle.endsWith(".app")) return false;
  try {
    fs.accessSync(path.dirname(bundle), fs.constants.W_OK);
    fs.accessSync(bundle, fs.constants.W_OK);
    return true;
  } catch {
    return false;
  }
}

async function checkForUpdates({ force = false } = {}) {
  const current = app.getVersion();
  if (SHOTS) return { current, latest: current, hasUpdate: false, canAutoUpdate: false, releaseUrl: RELEASES_PAGE, skipped: true };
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
    const rawBody = typeof rel.body === "string" ? rel.body : "";
    const expectedNames = MAC
      ? [`Neos75Screen-${latest}-${process.arch}.dmg`, `Neos75Screen-${latest}-${process.arch}.zip`]
      : [`Neos75Screen-Setup-${latest}.exe`];
    const wanted = expectedNames
      .map(name => assets.find(a => a.name === name))
      .find(Boolean) || null;
    const autoExpectedNames = MAC
      ? [`Neos75Screen-${latest}-${process.arch}.zip`]
      : [`Neos75Screen-Setup-${latest}.exe`];
    const autoWanted = autoExpectedNames
      .map(name => assets.find(a => a.name === name))
      .find(Boolean) || null;
    const releaseUrl = canonicalReleaseUrl(rel.html_url) || RELEASES_PAGE;
    const downloadUrl = wanted ? canonicalReleaseUrl(wanted.browser_download_url) : null;
    const autoDownloadUrl = autoWanted ? canonicalReleaseUrl(autoWanted.browser_download_url) : null;
    const autoSha256 = autoWanted && autoDownloadUrl ? extractAssetSha256(autoWanted, rawBody) : null;
    const autoSize = autoWanted && Number.isFinite(autoWanted.size) && autoWanted.size > 0 ? autoWanted.size : null;
    const hasUpdate = cmp > 0;
    let autoUpdateKind = null;
    if (PACKAGED && hasUpdate && autoDownloadUrl && autoSha256) {
      if (WINDOWS) autoUpdateKind = "silent-nsis";
      else if (MAC && isMacBundleWritable()) autoUpdateKind = "silent-zip";
    }
    const result = {
      current,
      latest,
      hasUpdate,
      canAutoUpdate: !!autoUpdateKind,
      autoUpdateKind,
      releaseUrl,
      downloadUrl,
      assetName: wanted && downloadUrl ? wanted.name : null,
      autoDownloadUrl,
      autoAssetName: autoWanted && autoDownloadUrl ? autoWanted.name : null,
      assetSha256: autoSha256,
      assetSize: autoSize,
      publishedAt: rel.published_at || null,
      notes: rawBody.slice(0, 1200),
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
      canAutoUpdate: false,
      autoUpdateKind: null,
      releaseUrl: RELEASES_PAGE,
      downloadUrl: null,
      assetName: null,
      autoDownloadUrl: null,
      autoAssetName: null,
      assetSha256: null,
      assetSize: null,
      publishedAt: null,
      notes: "",
      checkedAt: Date.now(),
      error: String(e.message || e),
    };
    if (win && !win.isDestroyed()) win.webContents.send("update-status", result);
    return result;
  }
}

function isFirmwareLockActive() {
  if (flasherProc || flasherState.active || flasherState.writing) return true;
  const lockPath = path.join(dataDir(), "flashing.lock");
  if (!fs.existsSync(lockPath)) return false;
  try {
    const info = JSON.parse(fs.readFileSync(lockPath, "utf8"));
    const pid = Number(info && info.pid);
    if (!Number.isInteger(pid) || pid <= 0) return true;
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return !!(e && e.code === "EPERM");
  }
}

function updateTempDir() {
  const base = (typeof app.getPath === "function" && app.getPath("temp")) || os.tmpdir();
  return path.join(base, "neos75screen-update");
}

function downloadVerifiedAsset(initialUrl, destDir, assetName, expectedSha256, expectedSize) {
  return new Promise((resolve, reject) => {
    if (!canonicalReleaseUrl(initialUrl)) {
      reject(new Error("非法的更新包下载地址"));
      return;
    }
    if (!/^[0-9a-f]{64}$/i.test(String(expectedSha256 || ""))) {
      reject(new Error("缺少有效的 SHA-256 校验值，已拒绝自动更新"));
      return;
    }
    if (!/^[A-Za-z0-9._-]+$/.test(assetName) || assetName.includes("..")) {
      reject(new Error("更新包文件名非法"));
      return;
    }
    fs.mkdirSync(destDir, { recursive: true });
    const finalPath = path.join(destDir, assetName);

    let aborted = false;
    let settled = false;
    let currentReq = null;
    let out = null;
    let partPath = null;
    let verifyStream = null;

    const cleanup = err => {
      if (settled) return;
      settled = true;
      activeUpdateAbort = null;
      try { if (verifyStream) verifyStream.destroy(); } catch { /* ignore */ }
      try { if (out) out.destroy(); } catch { /* ignore */ }
      try { if (currentReq) currentReq.destroy(); } catch { /* ignore */ }
      if (partPath) {
        const p = partPath;
        if (out) out.once("close", () => { try { fs.unlinkSync(p); } catch { /* ignore */ } });
        try { fs.unlinkSync(p); } catch { /* ignore */ }
      }
      reject(err);
    };

    activeUpdateAbort = () => {
      aborted = true;
      cleanup(Object.assign(new Error("已取消更新下载"), { cancelled: true }));
    };

    const startNetworkDownload = () => {
      if (aborted || settled) return;
      partPath = path.join(destDir, `${assetName}.${crypto.randomBytes(6).toString("hex")}.part`);
      out = fs.createWriteStream(partPath);
      const hash = crypto.createHash("sha256");
      let transferred = 0;
      let total = expectedSize || 0;
      let lastEmit = 0;

      out.on("error", err => cleanup(new Error(`写入临时更新包失败：${err.message || err}`)));

      const follow = (url, redirectsLeft) => {
        if (aborted || settled) return;
        const allowed = redirectsLeft === 5 ? ["github.com"] : UPDATE_ASSET_HOSTS;
        if (!isAllowedGitHubUrl(url, allowed)) {
          cleanup(new Error("更新重定向域名不在安全白名单内"));
          return;
        }
        const req = https.get(url, {
          timeout: 30000,
          headers: {
            "User-Agent": `Neos75Screen/${app.getVersion()}`,
            Accept: "application/octet-stream",
          },
        }, res => {
          if (aborted || settled) { res.resume(); return; }
          if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
            if (redirectsLeft <= 0) {
              res.resume();
              cleanup(new Error("更新下载重定向次数过多"));
              return;
            }
            let nextUrl;
            try { nextUrl = new URL(res.headers.location, url).href; } catch {
              res.resume();
              cleanup(new Error("无效的更新重定向地址"));
              return;
            }
            res.resume();
            follow(nextUrl, redirectsLeft - 1);
            return;
          }
          if (res.statusCode < 200 || res.statusCode >= 300) {
            res.resume();
            cleanup(new Error(`下载失败（HTTP ${res.statusCode}）`));
            return;
          }
          const cl = Number(res.headers["content-length"]);
          if (Number.isFinite(cl) && cl > 0) total = cl;
          if (total > MAX_UPDATE_ASSET_BYTES) {
            res.resume();
            cleanup(new Error("安装包体积超出安全上限"));
            return;
          }

          res.on("data", chunk => {
            if (aborted || settled) return;
            transferred += chunk.length;
            if (transferred > MAX_UPDATE_ASSET_BYTES || (expectedSize && transferred > expectedSize)) {
              cleanup(new Error("下载字节数超出预期大小，已安全中止"));
              return;
            }
            hash.update(chunk);
            if (!out.write(chunk)) {
              res.pause();
              out.once("drain", () => { if (!aborted && !settled) res.resume(); });
            }
            const now = Date.now();
            if (now - lastEmit >= 100 || (total > 0 && transferred >= total)) {
              lastEmit = now;
              const pct = total > 0 ? Math.min(99, Math.round((transferred / total) * 100)) : 0;
              emitUpdateProgress({
                state: "downloading",
                transferred,
                total,
                percent: pct,
                message: `正在下载 v${updateJob.version}…`,
              });
            }
          });
          res.on("error", err => cleanup(new Error(`网络传输中断：${err.message || err}`)));
          res.on("end", () => {
            if (aborted || settled) return;
            out.end(() => {
              if (aborted || settled) return;
              emitUpdateProgress({
                state: "verifying",
                transferred,
                total: total || transferred,
                percent: 100,
                message: "正在校验安装包 SHA-256 完整性…",
              });
              if (expectedSize && transferred !== expectedSize) {
                cleanup(new Error(`安装包大小不匹配（已下载 ${transferred} 字节，预期 ${expectedSize} 字节）`));
                return;
              }
              const actualSha = hash.digest("hex").toLowerCase();
              if (actualSha !== expectedSha256.toLowerCase()) {
                cleanup(new Error("安装包 SHA-256 校验未通过，已安全丢弃下载文件"));
                return;
              }
              try {
                try { fs.unlinkSync(finalPath); } catch { /* ignore */ }
                fs.renameSync(partPath, finalPath);
              } catch (err) {
                cleanup(new Error(`保存安装包失败：${err.message || err}`));
                return;
              }
              settled = true;
              activeUpdateAbort = null;
              resolve(finalPath);
            });
          });
        });
        currentReq = req;
        req.on("error", err => { if (!aborted) cleanup(new Error(`连接下载服务器失败：${err.message || err}`)); });
        req.on("timeout", () => req.destroy(new Error("下载连接超时")));
      };

      follow(initialUrl, 5);
    };

    // Reuse an already-downloaded installer in temp dir if size and SHA-256 match exactly.
    let cachedStat = null;
    try {
      const st = fs.statSync(finalPath);
      if (st.isFile() && st.size > 0 && st.size <= MAX_UPDATE_ASSET_BYTES) cachedStat = st;
    } catch { /* no cache */ }
    if (cachedStat && (!expectedSize || cachedStat.size === expectedSize)) {
      emitUpdateProgress({
        state: "verifying",
        transferred: cachedStat.size,
        total: expectedSize || cachedStat.size,
        percent: 100,
        message: "检测到本地已缓存安装包，正在校验 SHA-256 完整性…",
      });
      const cacheHash = crypto.createHash("sha256");
      let cacheBytes = 0;
      const rs = fs.createReadStream(finalPath);
      verifyStream = rs;
      rs.on("data", chunk => {
        if (aborted || settled) return;
        cacheBytes += chunk.length;
        cacheHash.update(chunk);
      });
      rs.on("error", () => {
        verifyStream = null;
        if (aborted || settled) return;
        try { fs.unlinkSync(finalPath); } catch { /* ignore */ }
        startNetworkDownload();
      });
      rs.on("end", () => {
        verifyStream = null;
        if (aborted || settled) return;
        const actualSha = cacheHash.digest("hex").toLowerCase();
        if ((!expectedSize || cacheBytes === expectedSize) && actualSha === expectedSha256.toLowerCase()) {
          settled = true;
          activeUpdateAbort = null;
          resolve(finalPath);
          return;
        }
        try { fs.unlinkSync(finalPath); } catch { /* ignore */ }
        startNetworkDownload();
      });
      return;
    }
    if (cachedStat) {
      try { fs.unlinkSync(finalPath); } catch { /* ignore */ }
    }
    startNetworkDownload();
  });
}

function buildWindowsUpdaterScript() {
  return "\uFEFF" + [
    "$ErrorActionPreference = 'Stop'",
    "$oldPid = [int]$env:NEOS75_UPD_PID",
    "$installer = $env:NEOS75_UPD_INSTALLER",
    "$instDir = $env:NEOS75_UPD_DIR.TrimEnd('\\')",
    "$exePath = $env:NEOS75_UPD_EXE",
    "$previewsDir = $env:NEOS75_UPD_PREVIEWS",
    "$logFile = $env:NEOS75_UPD_LOG",
    "$lockFile = $env:NEOS75_UPD_LOCK",
    "Remove-Item Env:NEOS75_UPD_* -ErrorAction SilentlyContinue",
    "Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue",
    "function Log($msg) {",
    "  try { Add-Content -LiteralPath $logFile -Value ('[{0}] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg) -Encoding UTF8 } catch {}",
    "}",
    "function Launch-App() {",
    "  if (-not (Test-Path -LiteralPath $exePath)) { return $false }",
    "  try {",
    "    $appPsi = New-Object System.Diagnostics.ProcessStartInfo",
    "    $appPsi.FileName = $exePath",
    "    $appPsi.WorkingDirectory = $instDir",
    "    $appPsi.UseShellExecute = $false",
    "    $appPsi.WindowStyle = [System.Diagnostics.ProcessWindowStyle]::Normal",
    "    [void][System.Diagnostics.Process]::Start($appPsi)",
    "    return $true",
    "  } catch {",
    "    Log \"Launch-App failed: $_\"",
    "    return $false",
    "  }",
    "}",
    "try {",
    "  Log \"Starting silent update for PID $oldPid in $instDir\"",
    "  for ($i = 0; $i -lt 40; $i++) {",
    "    $alive = @(Get-Process -Id $oldPid -ErrorAction SilentlyContinue)",
    "    $inDir = @(Get-Process | Where-Object { $_.Id -ne $PID -and $_.Path -and $_.Path.StartsWith(\"$instDir\\\", 'OrdinalIgnoreCase') })",
    "    if (-not $alive.Count -and -not $inDir.Count) { break }",
    "    Start-Sleep -Milliseconds 500",
    "  }",
    "  $left = @(Get-Process | Where-Object { $_.Id -ne $PID -and $_.Path -and $_.Path.StartsWith(\"$instDir\\\", 'OrdinalIgnoreCase') })",
    "  if ($left.Count) {",
    "    Log \"Force-stopping $($left.Count) lingering process(es)\"",
    "    $left | Stop-Process -Force -ErrorAction SilentlyContinue",
    "    Start-Sleep -Milliseconds 500",
    "  }",
    "  if (Test-Path -LiteralPath $lockFile) {",
    "    try {",
    "      $lk = Get-Content -LiteralPath $lockFile -Raw | ConvertFrom-Json",
    "      if ($lk.pid -and (Get-Process -Id ([int]$lk.pid) -ErrorAction SilentlyContinue)) {",
    "        Log \"Aborted: firmware lock active (PID $($lk.pid))\"",
    "        [void](Launch-App)",
    "        exit 42",
    "      }",
    "    } catch {}",
    "  }",
    "  $psi = New-Object System.Diagnostics.ProcessStartInfo",
    "  $psi.FileName = $installer",
    "  $psi.Arguments = \"/S /D=$instDir\"",
    "  $psi.UseShellExecute = $false",
    "  $p = [System.Diagnostics.Process]::Start($psi)",
    "  $p.WaitForExit()",
    "  $code = $p.ExitCode",
    "  Log \"Installer exited with code $code\"",
    "  if ($code -eq 0 -and (Test-Path -LiteralPath $exePath)) {",
    "    if ($previewsDir -and (Test-Path -LiteralPath $previewsDir)) {",
    "      Remove-Item -Force (Join-Path $previewsDir '*.png') -ErrorAction SilentlyContinue",
    "    }",
    "    Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue",
    "    Log \"Relaunching $exePath\"",
    "    [void](Launch-App)",
    "    exit 0",
    "  }",
    "  Log \"Silent install failed (code $code); restoring UI or showing installer\"",
    "  if (-not (Launch-App)) {",
    "    Start-Process -FilePath 'explorer.exe' -ArgumentList \"/select,`\"$installer`\"\"",
    "  }",
    "  exit 1",
    "} catch {",
    "  Log \"Updater fatal error: $_\"",
    "  if (-not (Launch-App)) {",
    "    try { Start-Process -FilePath 'explorer.exe' -ArgumentList \"/select,`\"$installer`\"\" } catch {}",
    "  }",
    "  exit 1",
    "}",
    "",
  ].join("\r\n");
}

function buildMacUpdaterScript() {
  return [
    "#!/bin/sh",
    "set -eu",
    "OLD_PID=\"$NEOS75_UPD_PID\"",
    "ZIP_PATH=\"$NEOS75_UPD_INSTALLER\"",
    "APP_BUNDLE=\"$NEOS75_UPD_BUNDLE\"",
    "PREVIEWS_DIR=\"$NEOS75_UPD_PREVIEWS\"",
    "LOG_FILE=\"$NEOS75_UPD_LOG\"",
    "unset NEOS75_UPD_PID NEOS75_UPD_INSTALLER NEOS75_UPD_BUNDLE NEOS75_UPD_PREVIEWS NEOS75_UPD_LOG ELECTRON_RUN_AS_NODE",
    "log() { printf '[%s] %s\\n' \"$(date '+%Y-%m-%d %H:%M:%S')\" \"$1\" >> \"$LOG_FILE\" 2>/dev/null || true; }",
    "log \"Waiting for PID $OLD_PID to exit\"",
    "i=0",
    "while [ \"$i\" -lt 40 ]; do",
    "  if ! kill -0 \"$OLD_PID\" 2>/dev/null; then break; fi",
    "  sleep 0.5",
    "  i=$((i + 1))",
    "done",
    "STAGE_DIR=\"$(mktemp -d \"${TMPDIR:-/tmp}/neos75-upd-stage.XXXXXX\")\"",
    "cleanup() { rm -rf \"$STAGE_DIR\"; }",
    "trap cleanup EXIT",
    "/usr/bin/ditto -x -k \"$ZIP_PATH\" \"$STAGE_DIR\"",
    "NEW_APP=\"$(find \"$STAGE_DIR\" -maxdepth 2 -name '*.app' -print -quit)\"",
    "if [ -z \"$NEW_APP\" ] || [ ! -x \"$NEW_APP/Contents/MacOS/Neos75Screen\" ]; then",
    "  log \"Extracted archive did not contain a valid app bundle\"",
    "  /usr/bin/open \"$APP_BUNDLE\" || true",
    "  exit 1",
    "fi",
    "/usr/bin/xattr -cr \"$NEW_APP\" 2>/dev/null || true",
    "BAK_BUNDLE=\"${APP_BUNDLE}.bak.$$\"",
    "mv \"$APP_BUNDLE\" \"$BAK_BUNDLE\"",
    "if mv \"$NEW_APP\" \"$APP_BUNDLE\"; then",
    "  rm -rf \"$BAK_BUNDLE\" \"$ZIP_PATH\"",
    "  rm -f \"$PREVIEWS_DIR\"/*.png 2>/dev/null || true",
    "  log \"Relaunching $APP_BUNDLE\"",
    "  /usr/bin/open \"$APP_BUNDLE\"",
    "  exit 0",
    "else",
    "  mv \"$BAK_BUNDLE\" \"$APP_BUNDLE\" 2>/dev/null || true",
    "  log \"Failed to move new bundle into place\"",
    "  /usr/bin/open \"$APP_BUNDLE\" || true",
    "  exit 1",
    "fi",
    "",
  ].join("\n");
}

function spawnUpdateHelper(installerPath, kind) {
  const destDir = path.dirname(installerPath);
  fs.mkdirSync(dataDir(), { recursive: true });
  const logPath = path.join(dataDir(), "updater.log");
  const previewsDir = path.join(dataDir(), "previews");
  const lockPath = path.join(dataDir(), "flashing.lock");

  if (kind === "silent-nsis" && WINDOWS) {
    const scriptPath = path.join(destDir, "apply-update.ps1");
    fs.writeFileSync(scriptPath, buildWindowsUpdaterScript(), "utf8");
    const sysRoot = process.env.SystemRoot || "C:\\Windows";
    const psExe = path.join(sysRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
    const psBin = fs.existsSync(psExe) ? psExe : "powershell.exe";
    // Do NOT spawn Windows PowerShell 5.1 directly with Node `detached: true`: libuv sets DETACHED_PROCESS,
    // which causes powershell.exe to exit 0 immediately without executing -File. Launching via Start-Process
    // creates an independent hidden console that reliably survives app.exit(0).
    const launcher = [
      "$arg = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File \"' + $env:NEOS75_UPD_SCRIPT.Replace('\"', '\\\"') + '\"'",
      "$p = Start-Process -FilePath $env:NEOS75_UPD_PS -ArgumentList $arg -WindowStyle Hidden -PassThru -ErrorAction Stop",
      "if (-not $p -or -not $p.Id) { throw 'Failed to start updater helper' }",
      "Write-Output $p.Id",
    ].join("; ");
    const out = execFileSync(psBin, [
      "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-Command", launcher,
    ], {
      windowsHide: true,
      encoding: "utf8",
      timeout: 15000,
      env: {
        ...process.env,
        NEOS75_UPD_PS: psBin,
        NEOS75_UPD_SCRIPT: scriptPath,
        NEOS75_UPD_PID: String(process.pid),
        NEOS75_UPD_INSTALLER: installerPath,
        NEOS75_UPD_DIR: path.dirname(process.execPath),
        NEOS75_UPD_EXE: process.execPath,
        NEOS75_UPD_PREVIEWS: previewsDir,
        NEOS75_UPD_LOG: logPath,
        NEOS75_UPD_LOCK: lockPath,
      },
    });
    const helperPid = Number(String(out || "").trim().split(/\r?\n/).pop());
    if (!Number.isInteger(helperPid) || helperPid <= 0) {
      throw new Error(`无法启动静默更新助手（未获得有效进程号：${String(out || "").trim()}）`);
    }
    return helperPid;
  }

  if (kind === "silent-zip" && MAC) {
    const scriptPath = path.join(destDir, "apply-update.sh");
    fs.writeFileSync(scriptPath, buildMacUpdaterScript(), { encoding: "utf8", mode: 0o700 });
    const appBundle = path.resolve(process.execPath, "../../..");
    const helper = spawn("/bin/sh", [scriptPath], {
      detached: true,
      stdio: "ignore",
      env: {
        ...process.env,
        NEOS75_UPD_PID: String(process.pid),
        NEOS75_UPD_INSTALLER: installerPath,
        NEOS75_UPD_BUNDLE: appBundle,
        NEOS75_UPD_PREVIEWS: previewsDir,
        NEOS75_UPD_LOG: logPath,
      },
    });
    helper.unref();
    return;
  }

  throw new Error("当前平台不支持静默自动替换");
}

async function startInAppUpdate() {
  if (SHOTS || !PACKAGED || FAKE) return { ok: false, error: "开发或模拟模式下不执行覆盖升级，请使用正式安装版体验。" };
  if (updateJob.active) return { ok: false, error: "更新任务正在进行中。" };
  if (isFirmwareLockActive()) {
    return { ok: false, error: "正在刷写屏幕固件或处于 20 秒重启静默保护期，请等待完成后再更新应用。" };
  }
  const info = (updateCache && updateCache.hasUpdate) ? updateCache : await checkForUpdates({ force: true });
  if (!info || info.error) return { ok: false, error: (info && info.error) || "检查更新失败" };
  if (!info.hasUpdate) return { ok: false, error: "当前已是最新版本。" };
  if (!info.canAutoUpdate || !info.autoDownloadUrl || !info.autoAssetName || !info.assetSha256) {
    return { ok: false, error: "当前环境不支持一键静默升级，请点击「浏览器下载」手动安装。" };
  }

  const destDir = updateTempDir();
  emitUpdateProgress({
    active: true,
    state: "downloading",
    version: info.latest,
    assetName: info.autoAssetName,
    percent: 0,
    transferred: 0,
    total: info.assetSize || 0,
    message: `准备下载 v${info.latest}…`,
  });

  try {
    const downloadedPath = await downloadVerifiedAsset(
      info.autoDownloadUrl,
      destDir,
      info.autoAssetName,
      info.assetSha256,
      info.assetSize,
    );
    if (isFirmwareLockActive()) {
      throw new Error("检测到屏幕固件刷写正在进行，已推迟安装更新。");
    }
    emitUpdateProgress({
      active: true,
      state: "installing",
      percent: 100,
      message: `SHA-256 校验通过，正在退出并静默升级至 v${info.latest}（完成后自动重启）…`,
    });
    spawnUpdateHelper(downloadedPath, info.autoUpdateKind);
    quitting = true;
    await stopService({ force: true });
    setTimeout(() => app.exit(0), 120);
    return { ok: true, installing: true, version: info.latest };
  } catch (e) {
    const cancelled = !!(e && e.cancelled);
    const msg = String((e && e.message) || e);
    emitUpdateProgress({
      active: false,
      state: cancelled ? "cancelled" : "error",
      message: msg,
    });
    return { ok: false, cancelled, error: msg };
  }
}

function cancelInAppUpdate() {
  if (!updateJob.active || updateJob.state === "installing") {
    return { ok: false, error: updateJob.state === "installing" ? "正在执行静默安装切换，无法取消。" : "当前没有进行中的下载。" };
  }
  if (activeUpdateAbort) {
    activeUpdateAbort();
    return { ok: true };
  }
  return { ok: false, error: "无法取消当前下载。" };
}

// --- built-in screen firmware flasher (Windows) ----------------------------------------------------------
const ZADIG_URL = "https://zadig.akeo.ie/";
let zadigProc = null;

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
  const prebuilt = PACKAGED
    ? path.join(ROOT, "flasher", "prebuilt")
    : path.join(ROOT, "firmware", "prebuilt");
  const zadig = PACKAGED
    ? path.join(ROOT, "flasher", "tools", "zadig-2.9.exe")
    : path.join(ROOT, "tools", "zadig-2.9.exe");
  const workTmp = path.join(dataDir(), "flasher_tmp");
  return { script, py, toolchain, prebuilt, zadig, workTmp };
}

function flasherEnv(paths) {
  fs.mkdirSync(paths.workTmp, { recursive: true });
  return {
    ...process.env,
    PYTHONIOENCODING: "utf-8",
    PYTHONUTF8: "1",
    NEOS75_TOOLCHAIN: paths.toolchain,
    NEOS75_WORK_TMP: paths.workTmp,
    ...(fs.existsSync(paths.prebuilt) ? { NEOS75_PREBUILT: paths.prebuilt } : {}),
    ...(fs.existsSync(paths.zadig) ? { NEOS75_ZADIG: paths.zadig } : {}),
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
      prebuilt_ready: false,
      patch_engine: "toolchain",
      zadig_bundled: false,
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

function openZadigTool() {
  const paths = resolveFlasherPaths();
  if (!WINDOWS || !fs.existsSync(paths.zadig)) {
    return Promise.resolve(shell.openExternal(ZADIG_URL)).then(() => ({ ok: true, bundled: false }));
  }
  if (zadigProc) {
    return Promise.resolve({
      ok: false,
      bundled: true,
      busy: true,
      error: "内置驱动工具（Zadig）已在运行，请在弹出的窗口中完成 WinUSB 安装。",
    });
  }
  const psScript = [
    "try {",
    "  Start-Process -FilePath $env:NEOS75_ZADIG_EXE -WorkingDirectory $env:NEOS75_ZADIG_DIR -Wait -ErrorAction Stop",
    "  exit 0",
    "} catch {",
    "  if ($_.Exception.InnerException -and $_.Exception.InnerException.NativeErrorCode -eq 1223) { exit 1223 }",
    "  [Console]::Error.WriteLine($_.Exception.Message)",
    "  exit 1",
    "}",
  ].join("\n");
  return new Promise(resolve => {
    const proc = spawn("powershell.exe", ["-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", psScript], {
      windowsHide: true,
      env: {
        ...process.env,
        NEOS75_ZADIG_EXE: paths.zadig,
        NEOS75_ZADIG_DIR: path.dirname(paths.zadig),
      },
      stdio: ["ignore", "ignore", "pipe"],
    });
    zadigProc = proc;
    let err = "";
    if (proc.stderr) proc.stderr.on("data", d => { err += d.toString("utf8"); });
    proc.on("error", e => {
      if (zadigProc === proc) zadigProc = null;
      resolve({ ok: false, bundled: true, error: `无法启动内置 Zadig：${e.message || e}` });
    });
    proc.on("exit", code => {
      if (zadigProc === proc) zadigProc = null;
      if (code === 0) {
        resolve({ ok: true, bundled: true, exited: true });
      } else if (code === 1223) {
        resolve({ ok: false, bundled: true, canceled: true, error: "已取消管理员授权，可重新点击打开内置驱动工具。" });
      } else {
        resolve({ ok: false, bundled: true, error: (err.trim() || `内置 Zadig 启动失败（code ${code}）`).slice(0, 300) });
      }
    });
  });
}

// --- IPC -------------------------------------------------------------------------------------------------
ipcMain.handle("info", async () => {
  if (!service && serviceReady) { try { await serviceReady; } catch { /* reported in main */ } }
  const { skillFile, apiDoc, customDir } = resolveSkillPaths();
  return { service, fakeRequested: FAKE, root: ROOT, art: fs.existsSync(ART) ? pathToFileURL(ART).href : null,
           version: app.getVersion(), dataDir: dataDir(), skillFile, apiDoc, customDir,
           autostartSupported: !MAC || PACKAGED, shots: !!SHOTS, updateInfo: updateCache,
           updateProgress: snapshotUpdateJob() };
});
ipcMain.handle("check-updates", (_e, opts) => checkForUpdates(opts || {}));
ipcMain.handle("install-update", e => (isMainWindowFrame(e) ? startInAppUpdate() : { ok: false, error: "未授权的调用来源" }));
ipcMain.handle("cancel-update", e => (isMainWindowFrame(e) ? cancelInAppUpdate() : { ok: false }));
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
ipcMain.handle("open-zadig", e => (isMainWindowFrame(e) ? openZadigTool() : { ok: false, error: "未授权的调用来源" }));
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
  app.exit(0);                              // nothing running: exit immediately without spinning up windows
} else {
  app.on("second-instance", (_e, argv) => {
    if (argv.includes("--quit")) {
      quitting = true;
      stopService({ force: true }).finally(() => app.exit(0));
    } else showWindow();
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
    if (activeUpdateAbort) { try { activeUpdateAbort(); } catch { /* ignore */ } }
    if (!stopping && service && service.spawned && child) {  // the service we started ends with the app
      e.preventDefault();
      stopping = true;
      stopService().finally(() => app.exit(0));
    }
  });
}
