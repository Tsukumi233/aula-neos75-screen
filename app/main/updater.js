// Auto-updater backed by electron-updater (Windows NSIS: SHA-512 verification, .blockmap differential download,
// Electron net system-proxy support, native silent NSIS upgrade & relaunch), with graceful GitHub Releases API
// fallback when latest.yml is absent or on ad-hoc signed macOS / unpackaged dev builds.
"use strict";

const REPO_SLUG = "Tsukumi233/aula-neos75-screen";
const RELEASES_PAGE = `https://github.com/${REPO_SLUG}/releases`;
const LATEST_RELEASE_API = `https://api.github.com/repos/${REPO_SLUG}/releases/latest`;
const RELEASES_LIST_API = `https://api.github.com/repos/${REPO_SLUG}/releases?per_page=20`;
const SEMVER_RE = /^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$/;

/** @param {string} v */
function parseSemver(v) {
  const m = String(v || "").trim().match(SEMVER_RE);
  if (!m) return null;
  return {
    nums: [BigInt(m[1]), BigInt(m[2]), BigInt(m[3])],
    pre: m[4] ? m[4].split(".") : [],
  };
}

/** @param {unknown} v @returns {boolean} */
function isPrereleaseVersion(v) {
  const parsed = parseSemver(String(v || ""));
  return !!(parsed && parsed.pre.length > 0);
}

/**
 * Resolve effective update channel: explicit setting takes precedence, otherwise infer from current build.
 * @param {unknown} channel
 * @param {string} [currentVersion]
 * @returns {UpdateChannel}
 */
function resolveUpdateChannel(channel, currentVersion) {
  if (channel === "stable" || channel === "beta") return channel;
  return isPrereleaseVersion(currentVersion) ? "beta" : "stable";
}

/**
 * @param {string} a
 * @param {string} b
 * @returns {-1 | 0 | 1 | null}
 */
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

/**
 * @param {unknown} rawUrl
 * @param {string[]} allowedHosts
 */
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

/** @param {unknown} rawUrl */
function isAllowedReleaseUrl(rawUrl) {
  if (!isAllowedGitHubUrl(rawUrl, ["github.com"])) return false;
  const u = new URL(/** @type {string} */ (rawUrl));
  const prefix = `/${REPO_SLUG}/releases`;
  return u.pathname === prefix || u.pathname.startsWith(`${prefix}/`);
}

/** @param {unknown} rawUrl */
function canonicalReleaseUrl(rawUrl) {
  return isAllowedReleaseUrl(rawUrl) ? new URL(/** @type {string} */ (rawUrl)).href : null;
}

/**
 * Normalize Markdown or GitHub Atom HTML release notes into safe plain text.
 * @param {unknown} raw
 * @returns {string}
 */
function normalizeReleaseNotes(raw) {
  let text = "";
  if (typeof raw === "string") {
    text = raw;
  } else if (Array.isArray(raw)) {
    text = raw
      .map(item => (item && typeof item === "object" && typeof item.note === "string" ? item.note : ""))
      .filter(Boolean)
      .join("\n");
  }
  if (!text) return "";
  if (/<[a-z][\s\S]*>/i.test(text)) {
    text = text
      .replace(/\r\n/g, "\n")
      .replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1>/gi, "")
      .replace(/<li\b[^>]*>/gi, "\n- ")
      .replace(/<br\s*\/?>/gi, "\n")
      .replace(/<\/(?:p|div|h[1-6]|li|ul|ol)>/gi, "\n")
      .replace(/<[^>]+>/g, "")
      .replace(/&nbsp;/gi, " ")
      .replace(/&amp;/gi, "&")
      .replace(/&lt;/gi, "<")
      .replace(/&gt;/gi, ">")
      .replace(/&quot;/gi, '"')
      .replace(/&#39;|&apos;/gi, "'");
  }
  return text
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map(line => line.trimEnd())
    .filter((line, idx, arr) => line.trim() !== "" || (idx > 0 && arr[idx - 1].trim() !== ""))
    .join("\n")
    .trim()
    .slice(0, 1200);
}

/** @param {any} err */
function isMetadataFallbackError(err) {
  if (!err) return false;
  if (err.code === "ERR_UPDATER_CHANNEL_FILE_NOT_FOUND" || err.code === "ERR_UPDATER_INVALID_RELEASE_FEED") {
    return true;
  }
  const msg = String(err.message || err);
  if (/Cannot find [a-z0-9_.-]+\.yml/i.test(msg) || /ERR_UPDATER_CHANNEL_FILE_NOT_FOUND/i.test(msg)) {
    return true;
  }
  if (err.code === "ENOENT" && /app-update\.yml/i.test(msg)) {
    return true;
  }
  return false;
}

/**
 * Convert raw electron-updater / network / OS errors into concise, single-line Chinese messages for UI.
 * Full raw details are always preserved in updater.log.
 * @param {unknown} err
 * @returns {string}
 */
function formatUpdaterError(err) {
  const obj = /** @type {any} */ (err);
  const code = String((obj && obj.code) || "");
  const raw = err instanceof Error ? (err.message || String(err)) : String(err || "未知错误");
  const firstLine = raw.split(/\r?\n/).map(s => s.trim()).find(Boolean) || "未知错误";
  const combined = `${code} ${raw}`;

  if (/ERR_CONNECTION_TIMED_OUT|ETIMEDOUT|请求超时|AbortError/i.test(combined)) {
    return "连接 GitHub 超时，请检查网络或代理设置后重试";
  }
  if (/ERR_NAME_NOT_RESOLVED|ENOTFOUND|ERR_INTERNET_DISCONNECTED|ERR_ADDRESS_UNREACHABLE/i.test(combined)) {
    return "无法连接 GitHub，请检查网络连接或系统代理";
  }
  if (/ERR_PROXY_CONNECTION_FAILED|ERR_TUNNEL_CONNECTION_FAILED/i.test(combined)) {
    return "系统代理连接失败，请检查代理配置后重试";
  }
  if (/ERR_CONNECTION_RESET|ERR_CONNECTION_REFUSED|ERR_CONNECTION_CLOSED|ECONNRESET|ECONNREFUSED|EPIPE/i.test(combined)) {
    return "与 GitHub 的连接被中断，请稍后重试";
  }
  if (/ERR_CHECKSUM_MISMATCH|sha512 checksum mismatch/i.test(combined)) {
    return "安装包 SHA-512 校验失败，已自动清理损坏文件，请重试或改用浏览器下载";
  }
  if (/ERR_UPDATER_INVALID_SIGNATURE|not signed by the application owner/i.test(combined)) {
    return "安装包签名校验未通过，请前往 Releases 页面手动下载";
  }
  if (/ERR_UPDATER_LATEST_VERSION_NOT_FOUND|ERR_UPDATER_NO_PUBLISHED_VERSIONS/i.test(combined)) {
    return "未获取到 GitHub 发布版本信息，请稍后重试";
  }
  if (/ERR_UPDATER_WEB_INSTALLER_DISABLED/i.test(combined)) {
    return "不支持在线引导安装器，请改用浏览器下载完整安装包";
  }
  if (/ENOSPC/i.test(combined)) {
    return "磁盘空间不足，请清理空间后重试更新";
  }
  if (/EACCES|EPERM|EBUSY/i.test(combined)) {
    return "安装包被系统或安全软件拦截/占用，请重试或改用浏览器下载";
  }
  if (/HTTP 403|statusCode=403|rate limit/i.test(combined)) {
    return "GitHub 请求次数受限（403），请稍后再试或前往 Releases 页面手动查看";
  }
  if (/HTTP 404|statusCode=404/i.test(combined)) {
    return "未找到对应的发布页面或安装包（404）";
  }
  const cleaned = firstLine.replace(/\s+at\s+\S+.*$/, "").trim() || "更新失败，请查看 updater.log";
  return cleaned.length > 160 ? `${cleaned.slice(0, 159)}…` : cleaned;
}

/**
 * @param {object} deps
 * @param {Pick<import("electron").App, "getVersion">} deps.app
 * @param {typeof import("fs")} deps.fs
 * @param {typeof import("path")} deps.path
 * @param {typeof import("https")} deps.https
 * @param {{ fetch?: typeof fetch } | null | undefined} [deps.net]
 * @param {Pick<NodeJS.Process, "arch"> & { env?: NodeJS.ProcessEnv, resourcesPath?: string }} deps.processObj
 * @param {boolean} deps.WINDOWS
 * @param {boolean} deps.MAC
 * @param {boolean} deps.PACKAGED
 * @param {boolean} deps.FAKE
 * @param {string | null} deps.SHOTS
 * @param {() => string} deps.dataDir
 * @param {() => boolean} deps.isFirmwareLockActive
 * @param {() => boolean} [deps.isFirmwareBusy]
 * @param {(opts?: { force?: boolean }) => Promise<void>} deps.stopService
 * @param {() => import("electron").BrowserWindow | null} deps.getWindow
 * @param {(val: boolean) => void} deps.setQuitting
 * @param {(val: boolean) => void} [deps.setInstallingUpdate]
 * @param {() => UpdateChannel} [deps.getUpdateChannel]
 * @param {(info: UpdateInfo | null) => void} [deps.onUpdateStatusChange]
 * @param {(prog: UpdateProgress) => void} [deps.onUpdateProgressChange]
 * @param {(err: unknown) => void} [deps.onInstallFailed]
 * @param {((url: string, timeoutMs?: number, redirects?: number) => Promise<any>) | undefined} [deps.callFetchJsonHttps]
 * @param {(() => { autoUpdater: any, CancellationToken: new () => { cancel: () => void, cancelled?: boolean } }) | undefined} [deps.loadAutoUpdater]
 */
function createUpdater(deps) {
  const {
    app, fs, path, https, net, processObj,
    WINDOWS, MAC, PACKAGED, FAKE, SHOTS, dataDir, isFirmwareLockActive, isFirmwareBusy, stopService,
    getWindow, setQuitting, setInstallingUpdate, getUpdateChannel, onUpdateStatusChange, onUpdateProgressChange,
    onInstallFailed, callFetchJsonHttps, loadAutoUpdater,
  } = deps;
  const os = require("os");

  /** @type {UpdateInfo | null} */
  let updateCache = null;
  /** @type {Promise<UpdateInfo> | null} */
  let inFlightCheck = null;
  /** @type {UpdateChannel | null} */
  let inFlightChannel = null;
  let inFlightSeq = 0;
  let checkSeq = 0;
  /** @type {any} */
  let configuredUpdater = null;
  /** @type {(new () => { cancel: () => void, cancelled?: boolean }) | null} */
  let CancellationTokenCtor = null;
  /** @type {{ cancel: () => void, cancelled?: boolean } | null} */
  let activeCancellationToken = null;
  let installHandoffActive = false;
  let installRecovered = false;
  /** @type {UpdateProgress} */
  const updateJob = {
    active: false,
    state: "idle",
    version: null,
    assetName: null,
    percent: 0,
    transferred: 0,
    total: 0,
    bytesPerSecond: 0,
    message: "",
  };

  const CACHE_TTL_MS = 10 * 60 * 1000;

  /** @param {unknown} [override] @returns {UpdateChannel} */
  function activeChannel(override) {
    if (override === "stable" || override === "beta") return override;
    if (typeof getUpdateChannel === "function") {
      return resolveUpdateChannel(getUpdateChannel(), app.getVersion());
    }
    return resolveUpdateChannel(null, app.getVersion());
  }

  /** @param {{ notify?: boolean }} [opts] */
  function invalidateUpdateCache({ notify = true } = {}) {
    checkSeq += 1;
    updateCache = null;
    inFlightCheck = null;
    inFlightChannel = null;
    inFlightSeq = 0;
    if (notify && onUpdateStatusChange) {
      try { onUpdateStatusChange(null); } catch { /* ignore */ }
    }
  }

  function checkFirmwareBusy() {
    return !!(isFirmwareLockActive() || (isFirmwareBusy && isFirmwareBusy()));
  }

  /** @returns {UpdateProgress} */
  function snapshotUpdateJob() {
    return { ...updateJob };
  }

  /** @param {Partial<UpdateProgress>} patch */
  function emitUpdateProgress(patch) {
    Object.assign(updateJob, patch);
    const snap = snapshotUpdateJob();
    if (onUpdateProgressChange) {
      try { onUpdateProgressChange(snap); } catch { /* ignore */ }
    }
    const win = getWindow();
    if (win && !win.isDestroyed()) win.webContents.send("update-progress", snap);
  }

  /** @param {UpdateInfo} info */
  function publishUpdateStatus(info) {
    if (onUpdateStatusChange) {
      try { onUpdateStatusChange(info); } catch { /* ignore */ }
    }
    const win = getWindow();
    if (win && !win.isDestroyed()) win.webContents.send("update-status", info);
  }

  /** @param {string} level @param {unknown} message */
  function appendUpdaterLog(level, message) {
    try {
      fs.mkdirSync(dataDir(), { recursive: true });
      const logPath = path.join(dataDir(), "updater.log");
      try {
        const st = fs.statSync(logPath);
        if (st.size > 2 * 1024 * 1024) {
          const tail = fs.readFileSync(logPath).subarray(st.size - 1024 * 1024);
          const nl = tail.indexOf(0x0a);
          fs.writeFileSync(logPath, nl >= 0 ? tail.subarray(nl + 1) : tail);
        }
      } catch { /* ignore stat/trim failure */ }
      const stamp = new Date().toISOString().replace("T", " ").slice(0, 19);
      const text = message instanceof Error ? (message.stack || message.message) : String(message ?? "");
      fs.appendFileSync(logPath, `[${stamp}] [${level}] ${text}\n`, "utf8");
    } catch { /* ignore log write errors */ }
  }

  const updaterLogger = {
    info: (/** @type {unknown} */ msg) => appendUpdaterLog("INFO", msg),
    warn: (/** @type {unknown} */ msg) => appendUpdaterLog("WARN", msg),
    error: (/** @type {unknown} */ msg) => appendUpdaterLog("ERROR", msg),
    debug: (/** @type {unknown} */ msg) => appendUpdaterLog("DEBUG", msg),
  };

  function previewCacheDirs() {
    const dirs = new Set();
    dirs.add(path.join(dataDir(), "previews"));
    const env = (processObj && processObj.env) || process.env;
    if (!env.NEOS75_HOME) {
      if (MAC) {
        dirs.add(path.join(os.homedir(), "Library", "Caches", "neos75screen", "previews"));
      } else if (WINDOWS) {
        const local = env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
        dirs.add(path.join(local, "neos75screen", "previews"));
      } else {
        dirs.add(path.join(os.homedir(), ".cache", "neos75screen", "previews"));
      }
    }
    return [...dirs];
  }

  function clearPreviewCache() {
    for (const dir of previewCacheDirs()) {
      try {
        if (!fs.existsSync(dir)) continue;
        for (const name of fs.readdirSync(dir)) {
          if (name.endsWith(".png")) {
            try { fs.unlinkSync(path.join(dir, name)); } catch { /* ignore */ }
          }
        }
      } catch { /* ignore */ }
    }
  }

  function updaterCacheDir() {
    if (!WINDOWS) return null;
    const env = (processObj && processObj.env) || process.env;
    const local = env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
    let dirName = "neos75-screen-app-updater";
    try {
      const ymlPath = path.join((processObj && processObj.resourcesPath) || "", "app-update.yml");
      if (fs.existsSync(ymlPath)) {
        const m = fs.readFileSync(ymlPath, "utf8").match(/^\s*updaterCacheDirName\s*:\s*([^\r\n#]+)/m);
        const clean = m ? m[1].trim().replace(/^["']|["']$/g, "") : "";
        if (clean && path.basename(clean) === clean) dirName = clean;
      }
    } catch { /* fallback to default */ }
    return path.join(local, dirName);
  }

  /**
   * Drop electron-updater's redundant `pending/` installer copy once that version is installed,
   * keeping parent `installer.exe` + `current.blockmap` intact for future differential updates.
   * @param {{ justUpdated?: boolean }} [opts]
   */
  async function cleanupPendingUpdateCache({ justUpdated = false } = {}) {
    if (!isElectronUpdaterSupported() || updateJob.active) return false;
    const cacheDir = updaterCacheDir();
    if (!cacheDir) return false;
    const pendingDir = path.join(cacheDir, "pending");
    if (!fs.existsSync(pendingDir)) return false;
    let shouldClean = !!justUpdated;
    if (!shouldClean) {
      try {
        const info = JSON.parse(fs.readFileSync(path.join(pendingDir, "update-info.json"), "utf8"));
        const m = typeof info.fileName === "string" && info.fileName.match(/(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)/);
        const cmp = m ? compareSemver(m[1], app.getVersion()) : null;
        if (cmp !== null && cmp <= 0) shouldClean = true;
      } catch { /* leave untouched if unreadable */ }
    }
    if (!shouldClean || updateJob.active) return false;
    try {
      await fs.promises.rm(pendingDir, { recursive: true, force: true, maxRetries: 8, retryDelay: 500 });
      appendUpdaterLog("INFO", `cleaned redundant pending update cache: ${pendingDir}`);
      return true;
    } catch (e) {
      appendUpdaterLog("WARN", `failed to clean pending update cache: ${e instanceof Error ? e.message : String(e)}`);
      return false;
    }
  }

  function isElectronUpdaterSupported() {
    // Windows NSIS uses electron-updater natively (SHA-512 + .blockmap delta + silent NSIS relaunch).
    // macOS builds use ad-hoc signing (`identity: "-"`), which Squirrel.Mac refuses to self-replace;
    // macOS and unpackaged dev builds therefore use GitHub Releases detection + browser download.
    return WINDOWS && PACKAGED && !FAKE && !SHOTS;
  }

  function getElectronUpdater() {
    if (!isElectronUpdaterSupported()) return null;
    if (configuredUpdater) return configuredUpdater;
    const loader = loadAutoUpdater || (() => {
      const mod = require("electron-updater");
      return { autoUpdater: mod.autoUpdater, CancellationToken: mod.CancellationToken };
    });
    const loaded = loader();
    if (!loaded || !loaded.autoUpdater) return null;
    const au = loaded.autoUpdater;
    CancellationTokenCtor = loaded.CancellationToken || null;
    au.autoDownload = false;
    au.autoInstallOnAppQuit = false;
    au.autoRunAppAfterInstall = true;
    au.disableWebInstaller = true;
    au.allowPrerelease = activeChannel() === "beta";
    au.allowDowngrade = false;
    au.logger = updaterLogger;

    let lastEmit = 0;
    au.on("download-progress", (/** @type {any} */ p) => {
      if (!updateJob.active || updateJob.state === "installing") return;
      const now = Date.now();
      const total = Number(p && p.total) || updateJob.total || 0;
      const transferred = Number(p && p.transferred) || 0;
      const rawPct = Number(p && p.percent);
      const pct = Number.isFinite(rawPct)
        ? Math.max(0, Math.min(99, Math.round(rawPct)))
        : (total > 0 ? Math.min(99, Math.round((transferred / total) * 100)) : 0);
      if (now - lastEmit < 100 && pct < 99) return;
      lastEmit = now;
      emitUpdateProgress({
        active: true,
        state: "downloading",
        percent: pct,
        transferred,
        total,
        bytesPerSecond: Number(p && p.bytesPerSecond) || 0,
        message: `正在下载 v${updateJob.version || ""}…`,
      });
    });
    au.on("update-downloaded", () => {
      if (!updateJob.active) return;
      emitUpdateProgress({
        active: true,
        state: "verifying",
        percent: 100,
        bytesPerSecond: 0,
        message: "安装包 SHA-512 校验通过，准备升级并重启…",
      });
    });
    au.on("error", (/** @type {any} */ err) => {
      appendUpdaterLog("ERROR", err);
      if (installHandoffActive) {
        installHandoffActive = false;
        if (setInstallingUpdate) setInstallingUpdate(false);
        setQuitting(false);
        const msg = formatUpdaterError(err);
        emitUpdateProgress({
          active: false,
          state: "error",
          bytesPerSecond: 0,
          message: `启动安装程序失败：${msg}`,
        });
        if (onInstallFailed && !installRecovered) {
          installRecovered = true;
          try { onInstallFailed(err); } catch { /* ignore */ }
        }
      }
    });

    configuredUpdater = au;
    return au;
  }

  /**
   * @param {string} url
   * @param {number} [timeoutMs]
   * @param {number} [redirects]
   * @returns {Promise<any>}
   */
  async function fetchJsonViaElectronNet(url, timeoutMs = 8000, redirects = 3) {
    if (!net || typeof net.fetch !== "function") {
      return fetchJsonViaNodeHttps(url, timeoutMs, redirects);
    }
    if (!isAllowedGitHubUrl(url, ["api.github.com", "github.com"])) {
      throw new Error("不支持的更新地址");
    }
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const res = await net.fetch(url, {
        redirect: "manual",
        signal: ctrl.signal,
        headers: {
          "User-Agent": `Neos75Screen/${app.getVersion()}`,
          Accept: "application/vnd.github+json",
        },
      });
      const status = res.status || 0;
      const loc = res.headers.get("location");
      if (status >= 300 && status < 400 && loc && redirects > 0) {
        let nextUrl;
        try { nextUrl = new URL(loc, url).href; } catch { throw new Error("无效的重定向地址"); }
        return fetchJsonViaElectronNet(nextUrl, timeoutMs, redirects - 1);
      }
      if (status < 200 || status >= 300) {
        throw new Error(`HTTP ${status}`);
      }
      const text = await res.text();
      if (Buffer.byteLength(text, "utf8") > 1024 * 1024) {
        throw new Error("响应体过大");
      }
      return JSON.parse(text);
    } catch (e) {
      if (e && typeof e === "object" && "name" in e && e.name === "AbortError") {
        throw new Error("请求超时");
      }
      throw e;
    } finally {
      clearTimeout(timer);
    }
  }

  /**
   * @param {string} url
   * @param {number} [timeoutMs]
   * @param {number} [redirects]
   * @returns {Promise<any>}
   */
  function fetchJsonViaNodeHttps(url, timeoutMs = 8000, redirects = 3) {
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
        if ((res.statusCode || 0) >= 300 && (res.statusCode || 0) < 400 && res.headers.location && redirects > 0) {
          let nextUrl;
          try { nextUrl = new URL(res.headers.location, url).href; } catch {
            res.resume();
            reject(new Error("无效的重定向地址"));
            return;
          }
          res.resume();
          resolve(fetchJsonViaNodeHttps(nextUrl, timeoutMs, redirects - 1));
          return;
        }
        /** @type {Buffer[]} */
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
          if ((res.statusCode || 0) < 200 || (res.statusCode || 0) >= 300) {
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

  /**
   * @param {string} url
   * @param {number} [timeoutMs]
   * @param {number} [redirects]
   */
  function fetchJsonHttps(url, timeoutMs = 8000, redirects = 3) {
    if (net && typeof net.fetch === "function") {
      return fetchJsonViaElectronNet(url, timeoutMs, redirects);
    }
    return fetchJsonViaNodeHttps(url, timeoutMs, redirects);
  }

  /**
   * Pick the highest valid SemVer non-draft release from GitHub's /releases list.
   * @param {unknown} list
   */
  function selectLatestReleaseFromList(list) {
    if (!Array.isArray(list)) throw new Error("远端发布列表格式无效");
    /** @type {any} */
    let best = null;
    for (const rel of list) {
      if (!rel || typeof rel !== "object" || rel.draft) continue;
      const tag = typeof rel.tag_name === "string" ? rel.tag_name.trim() : "";
      if (!parseSemver(tag)) continue;
      if (!best) {
        best = rel;
        continue;
      }
      const cmp = compareSemver(tag, String(best.tag_name || ""));
      if (cmp !== null && cmp > 0) best = rel;
    }
    return best;
  }

  /** @param {string} current @param {UpdateChannel} channel @returns {Promise<UpdateInfo>} */
  async function checkViaGitHubApi(current, channel) {
    const fetcher = callFetchJsonHttps || fetchJsonHttps;
    let rel;
    if (channel === "beta") {
      const list = await fetcher(RELEASES_LIST_API);
      rel = selectLatestReleaseFromList(list);
      if (!rel) {
        const err = Object.assign(new Error("未找到可用的 GitHub 发布版本"), { code: "ERR_UPDATER_NO_PUBLISHED_VERSIONS" });
        throw err;
      }
    } else {
      rel = await fetcher(LATEST_RELEASE_API);
      if (!rel || typeof rel !== "object" || rel.draft) {
        throw new Error("未获取到有效的 GitHub 正式版本信息");
      }
    }
    const rawTag = typeof rel.tag_name === "string" ? rel.tag_name.trim() : "";
    const parsedLatest = parseSemver(rawTag);
    if (!parsedLatest) throw new Error("远端发布版本号格式无效");
    const cmp = compareSemver(rawTag, current);
    if (cmp === null) throw new Error("本机或远端版本号格式无效");
    const latest = rawTag.replace(/^v/i, "");
    const isPrerelease = Boolean(rel.prerelease) || parsedLatest.pre.length > 0;
    const currentIsPrerelease = isPrereleaseVersion(current);
    /** @type {any[]} */
    const assets = Array.isArray(rel.assets) ? rel.assets : [];
    const rawBody = typeof rel.body === "string" ? rel.body : "";
    const expectedNames = MAC
      ? [`Neos75Screen-${latest}-${processObj.arch}.dmg`, `Neos75Screen-${latest}-${processObj.arch}.zip`]
      : [`Neos75Screen-Setup-${latest}.exe`];
    const wanted = expectedNames
      .map(name => assets.find(a => a.name === name))
      .find(Boolean) || null;
    const releaseUrl = canonicalReleaseUrl(rel.html_url) || RELEASES_PAGE;
    const downloadUrl = wanted ? canonicalReleaseUrl(wanted.browser_download_url) : null;
    const assetSize = wanted && Number.isFinite(wanted.size) && wanted.size > 0 ? wanted.size : null;
    const hasUpdate = cmp > 0 && !(channel === "stable" && isPrerelease);
    const aheadOfStable = currentIsPrerelease && channel === "stable" && !isPrerelease && cmp < 0;
    return {
      current,
      currentIsPrerelease,
      latest,
      channel,
      isPrerelease,
      aheadOfStable,
      hasUpdate,
      canAutoUpdate: false,
      autoUpdateKind: null,
      engine: "github-api",
      releaseUrl,
      downloadUrl,
      assetName: wanted && downloadUrl ? wanted.name : null,
      assetSize,
      publishedAt: rel.published_at || null,
      notes: normalizeReleaseNotes(rawBody),
      checkedAt: Date.now(),
      error: null,
    };
  }

  /** @param {string} current @param {any} au @param {UpdateChannel} channel @returns {Promise<UpdateInfo>} */
  async function checkViaElectronUpdater(current, au, channel) {
    // Only toggle allowPrerelease and keep allowDowngrade=false; never mutate au.channel because
    // electron-updater's channel setter flips allowDowngrade=true and forbids resetting back to null.
    au.allowPrerelease = channel === "beta";
    au.allowDowngrade = false;
    const checkRes = await au.checkForUpdates();
    const info = checkRes && checkRes.updateInfo;
    if (!info || typeof info.version !== "string") {
      throw new Error("未获取到有效的更新清单（latest.yml）");
    }
    const latest = info.version.trim().replace(/^v/i, "");
    const cmp = compareSemver(latest, current);
    if (cmp === null) throw new Error("本机或远端版本号格式无效");
    const isPrerelease = isPrereleaseVersion(latest);
    const currentIsPrerelease = isPrereleaseVersion(current);
    const hasUpdate = cmp > 0 && (checkRes.isUpdateAvailable !== false) && !(channel === "stable" && isPrerelease);
    const aheadOfStable = currentIsPrerelease && channel === "stable" && !isPrerelease && cmp < 0;
    const rawTag = typeof info.tag === "string" && info.tag.trim() ? info.tag.trim() : `v${latest}`;
    const files = Array.isArray(info.files) ? info.files : [];
    const exeFile = files.find((/** @type {any} */ f) => f && typeof f.url === "string" && f.url.toLowerCase().endsWith(".exe")) || files[0] || null;
    const assetName = exeFile && typeof exeFile.url === "string"
      ? path.basename(exeFile.url)
      : (typeof info.path === "string" ? path.basename(info.path) : `Neos75Screen-Setup-${latest}.exe`);
    const assetSize = exeFile && Number.isFinite(exeFile.size) && exeFile.size > 0 ? exeFile.size : null;
    const releaseUrl = canonicalReleaseUrl(`https://github.com/${REPO_SLUG}/releases/tag/${encodeURIComponent(rawTag)}`) || RELEASES_PAGE;
    const downloadUrl = canonicalReleaseUrl(
      `https://github.com/${REPO_SLUG}/releases/download/${encodeURIComponent(rawTag)}/${encodeURIComponent(assetName)}`
    );
    return {
      current,
      currentIsPrerelease,
      latest,
      channel,
      isPrerelease,
      aheadOfStable,
      hasUpdate,
      canAutoUpdate: hasUpdate,
      autoUpdateKind: hasUpdate ? "electron-updater" : null,
      engine: "electron-updater",
      releaseUrl,
      downloadUrl,
      assetName: downloadUrl ? assetName : null,
      assetSize,
      publishedAt: info.releaseDate || null,
      notes: normalizeReleaseNotes(info.releaseNotes),
      checkedAt: Date.now(),
      error: null,
    };
  }

  /**
   * @param {{ force?: boolean, background?: boolean, channel?: UpdateChannel }} [opts]
   * @returns {Promise<UpdateInfo>}
   */
  async function checkForUpdates({ force = false, background = false, channel: channelOverride } = {}) {
    const current = app.getVersion();
    const currentIsPrerelease = isPrereleaseVersion(current);
    const channel = activeChannel(channelOverride);
    if (SHOTS) {
      return {
        current,
        currentIsPrerelease,
        latest: current,
        channel,
        isPrerelease: currentIsPrerelease,
        aheadOfStable: false,
        hasUpdate: false,
        canAutoUpdate: false,
        releaseUrl: RELEASES_PAGE,
        skipped: true,
      };
    }
    if (!force && updateCache && updateCache.channel === channel && updateCache.checkedAt && Date.now() - updateCache.checkedAt < CACHE_TTL_MS) {
      return updateCache;
    }
    if (inFlightCheck && inFlightChannel === channel) return inFlightCheck;

    const seq = ++checkSeq;
    inFlightChannel = channel;
    inFlightSeq = seq;
    inFlightCheck = (async () => {
      try {
        /** @type {UpdateInfo} */
        let result;
        const au = getElectronUpdater();
        if (au) {
          try {
            result = await checkViaElectronUpdater(current, au, channel);
          } catch (err) {
            if (isMetadataFallbackError(err)) {
              appendUpdaterLog("WARN", `electron-updater metadata unavailable (${/** @type {any} */ (err)?.code || "fallback"}); falling back to GitHub API [channel=${channel}]`);
              result = await checkViaGitHubApi(current, channel);
            } else {
              throw err;
            }
          }
        } else {
          result = await checkViaGitHubApi(current, channel);
        }
        if (seq === checkSeq) {
          updateCache = result;
          publishUpdateStatus(result);
        }
        return result;
      } catch (e) {
        const rawMsg = e instanceof Error ? (e.stack || e.message) : String(e);
        const userMsg = formatUpdaterError(e);
        appendUpdaterLog("ERROR", `checkForUpdates [channel=${channel}] failed: ${rawMsg}`);
        if (background && seq === checkSeq && updateCache && !updateCache.error && updateCache.channel === channel) {
          // Keep previously detected update state intact across transient offline/sleep wake failures.
          return updateCache;
        }
        /** @type {UpdateInfo} */
        const result = {
          current,
          currentIsPrerelease,
          latest: null,
          channel,
          isPrerelease: false,
          aheadOfStable: false,
          hasUpdate: false,
          canAutoUpdate: false,
          autoUpdateKind: null,
          releaseUrl: RELEASES_PAGE,
          downloadUrl: null,
          assetName: null,
          assetSize: null,
          publishedAt: null,
          notes: "",
          checkedAt: Date.now(),
          error: userMsg,
        };
        if (!background && seq === checkSeq) publishUpdateStatus(result);
        return result;
      } finally {
        if (inFlightSeq === seq) {
          inFlightCheck = null;
          inFlightChannel = null;
          inFlightSeq = 0;
        }
      }
    })();

    return inFlightCheck;
  }

  /** @returns {Promise<InstallUpdateResult>} */
  async function startInAppUpdate() {
    if (SHOTS || !PACKAGED || FAKE) return { ok: false, error: "开发或模拟模式下不执行覆盖升级，请使用正式安装版体验。" };
    if (!WINDOWS) return { ok: false, error: "macOS 版本未签名，暂不支持应用内自替换；请点击「下载新版本」手动安装 DMG。" };
    if (updateJob.active) return { ok: false, error: "更新任务正在进行中。" };
    if (checkFirmwareBusy()) {
      return { ok: false, error: "正在刷写屏幕固件或处于 20 秒重启静默保护期，请等待完成后再更新应用。" };
    }
    const au = getElectronUpdater();
    if (!au) return { ok: false, error: "自动更新组件未就绪，请点击「浏览器下载」手动安装。" };

    const channel = activeChannel();
    const freshCache = updateCache
      && updateCache.channel === channel
      && updateCache.hasUpdate
      && updateCache.autoUpdateKind === "electron-updater"
      && updateCache.checkedAt
      && (Date.now() - updateCache.checkedAt < CACHE_TTL_MS);
    const info = freshCache ? updateCache : await checkForUpdates({ force: true, channel });
    if (!info || info.error) return { ok: false, error: (info && info.error) || "检查更新失败" };
    if (!info.hasUpdate) {
      return {
        ok: false,
        error: info.aheadOfStable
          ? "当前正在运行测试版，且高于正式版通道最新版本；将在更高正式版发布后自动升级，如需立即回退请点击「浏览器下载正式版」。"
          : "当前已是最新版本。",
      };
    }
    if (!info.canAutoUpdate || info.autoUpdateKind !== "electron-updater") {
      return { ok: false, error: "该版本发布包未附带自动更新清单（latest.yml / beta.yml），请点击「下载新版本」从浏览器安装。" };
    }

    const versionLabel = info.isPrerelease ? `测试版 v${info.latest}` : `v${info.latest}`;
    emitUpdateProgress({
      active: true,
      state: "downloading",
      version: info.latest,
      assetName: info.assetName || null,
      percent: 0,
      transferred: 0,
      total: info.assetSize || 0,
      bytesPerSecond: 0,
      message: `正在连接更新源并下载 ${versionLabel}…`,
    });

    const token = CancellationTokenCtor ? new CancellationTokenCtor() : {
      cancelled: false,
      cancel() { this.cancelled = true; },
    };
    activeCancellationToken = token;

    let stoppedService = false;
    installRecovered = false;
    try {
      await au.downloadUpdate(token);
      activeCancellationToken = null;
      if (checkFirmwareBusy()) {
        throw new Error("检测到屏幕固件刷写正在进行，已推迟安装更新。");
      }
      emitUpdateProgress({
        active: true,
        state: "installing",
        percent: 100,
        bytesPerSecond: 0,
        message: `校验通过，正在退出并静默升级至 v${info.latest}（完成后自动重启）…`,
      });
      clearPreviewCache();
      if (setInstallingUpdate) setInstallingUpdate(true);
      setQuitting(true);
      stoppedService = true;
      await stopService({ force: true });
      installHandoffActive = true;
      au.quitAndInstall(true, true);
      if (!installHandoffActive) {
        return { ok: false, error: updateJob.message || "启动安装程序失败，请改用浏览器下载安装。" };
      }
      return { ok: true, installing: true, version: info.latest || undefined };
    } catch (e) {
      installHandoffActive = false;
      activeCancellationToken = null;
      if (setInstallingUpdate) setInstallingUpdate(false);
      setQuitting(false);
      const err = /** @type {any} */ (e);
      const cancelled = !!(token.cancelled || (err && (err.cancelled || err.canceled || err.name === "CancellationError")));
      const msg = cancelled ? "已取消更新下载" : formatUpdaterError(err);
      appendUpdaterLog(cancelled ? "INFO" : "ERROR", `startInAppUpdate ${cancelled ? "cancelled" : "failed"}: ${err instanceof Error ? (err.stack || err.message) : String(err)}`);
      emitUpdateProgress({
        active: false,
        state: cancelled ? "cancelled" : "error",
        bytesPerSecond: 0,
        message: msg,
      });
      if (stoppedService && !installRecovered && onInstallFailed) {
        installRecovered = true;
        try { onInstallFailed(err); } catch { /* ignore */ }
      }
      return { ok: false, cancelled, error: msg };
    }
  }

  /** @returns {ActionResult} */
  function cancelInAppUpdate() {
    if (!updateJob.active || updateJob.state === "installing") {
      return { ok: false, error: updateJob.state === "installing" ? "正在执行静默安装切换，无法取消。" : "当前没有进行中的下载。" };
    }
    if (activeCancellationToken) {
      activeCancellationToken.cancel();
      return { ok: true };
    }
    return { ok: false, error: "无法取消当前下载。" };
  }

  function abortActiveUpdate() {
    if (activeCancellationToken) {
      try { activeCancellationToken.cancel(); } catch { /* ignore */ }
    }
  }

  return {
    RELEASES_PAGE,
    canonicalReleaseUrl,
    getUpdateCache: () => updateCache,
    invalidateUpdateCache,
    snapshotUpdateJob,
    fetchJsonHttps,
    checkForUpdates,
    startInAppUpdate,
    cancelInAppUpdate,
    abortActiveUpdate,
    cleanupPendingUpdateCache,
  };
}

module.exports = {
  createUpdater,
  REPO_SLUG,
  RELEASES_PAGE,
  parseSemver,
  compareSemver,
  isPrereleaseVersion,
  resolveUpdateChannel,
  isAllowedGitHubUrl,
  isAllowedReleaseUrl,
  canonicalReleaseUrl,
  normalizeReleaseNotes,
  formatUpdaterError,
};
