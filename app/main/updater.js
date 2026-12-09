// In-app GitHub Releases auto-updater (check, SHA-256 cached download, silent NSIS / macOS ZIP replace & relaunch).
// Extracted from app/main.js with dependency injection so Electron and unit tests share one clean implementation.
"use strict";

const REPO_SLUG = "Tsukumi233/aula-neos75-screen";
const RELEASES_PAGE = `https://github.com/${REPO_SLUG}/releases`;
const LATEST_RELEASE_API = `https://api.github.com/repos/${REPO_SLUG}/releases/latest`;
const UPDATE_ASSET_HOSTS = ["github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"];
const MAX_UPDATE_ASSET_BYTES = 600 * 1024 * 1024;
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
 * @param {{ name?: string, digest?: string } | null | undefined} asset
 * @param {string} releaseBody
 */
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

/**
 * @param {object} deps
 * @param {Pick<import("electron").App, "getVersion" | "getPath" | "exit">} deps.app
 * @param {typeof import("fs")} deps.fs
 * @param {typeof import("os")} deps.os
 * @param {typeof import("path")} deps.path
 * @param {typeof import("crypto")} deps.crypto
 * @param {typeof import("https")} deps.https
 * @param {typeof import("child_process").spawn} deps.spawn
 * @param {typeof import("child_process").execFileSync} deps.execFileSync
 * @param {Pick<NodeJS.Process, "pid" | "arch" | "execPath" | "env">} deps.processObj
 * @param {boolean} deps.WINDOWS
 * @param {boolean} deps.MAC
 * @param {boolean} deps.PACKAGED
 * @param {boolean} deps.FAKE
 * @param {string | null} deps.SHOTS
 * @param {() => string} deps.dataDir
 * @param {() => boolean} deps.isFirmwareLockActive
 * @param {(opts?: { force?: boolean }) => Promise<void>} deps.stopService
 * @param {() => import("electron").BrowserWindow | null} deps.getWindow
 * @param {(val: boolean) => void} deps.setQuitting
 * @param {((url: string, timeoutMs?: number, redirects?: number) => Promise<any>) | undefined} [deps.callFetchJsonHttps]
 * @param {((installerPath: string, kind: string) => number | void) | undefined} [deps.callSpawnUpdateHelper]
 */
function createUpdater(deps) {
  const {
    app, fs, os, path, crypto, https, spawn, execFileSync, processObj,
    WINDOWS, MAC, PACKAGED, FAKE, SHOTS, dataDir, isFirmwareLockActive, stopService, getWindow, setQuitting,
    callFetchJsonHttps, callSpawnUpdateHelper,
  } = deps;

  /** @type {UpdateInfo | null} */
  let updateCache = null;
  /** @type {(() => void) | null} */
  let activeUpdateAbort = null;
  /** @type {UpdateProgress} */
  const updateJob = {
    active: false,
    state: "idle",
    version: null,
    assetName: null,
    percent: 0,
    transferred: 0,
    total: 0,
    message: "",
  };

  /** @returns {UpdateProgress} */
  function snapshotUpdateJob() {
    return { ...updateJob };
  }

  /** @param {Partial<UpdateProgress>} patch */
  function emitUpdateProgress(patch) {
    Object.assign(updateJob, patch);
    const win = getWindow();
    if (win && !win.isDestroyed()) win.webContents.send("update-progress", snapshotUpdateJob());
  }

  /**
   * @param {string} url
   * @param {number} [timeoutMs]
   * @param {number} [redirects]
   * @returns {Promise<any>}
   */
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
        if ((res.statusCode || 0) >= 300 && (res.statusCode || 0) < 400 && res.headers.location && redirects > 0) {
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

  function isMacBundleWritable() {
    if (!MAC || !PACKAGED || typeof processObj.execPath !== "string") return false;
    const bundle = path.resolve(processObj.execPath, "../../..");
    if (!bundle.endsWith(".app")) return false;
    try {
      fs.accessSync(path.dirname(bundle), fs.constants.W_OK);
      fs.accessSync(bundle, fs.constants.W_OK);
      return true;
    } catch {
      return false;
    }
  }

  /**
   * @param {{ force?: boolean }} [opts]
   * @returns {Promise<UpdateInfo>}
   */
  async function checkForUpdates({ force = false } = {}) {
    const current = app.getVersion();
    if (SHOTS) return { current, latest: current, hasUpdate: false, canAutoUpdate: false, releaseUrl: RELEASES_PAGE, skipped: true };
    if (!force && updateCache && updateCache.checkedAt && Date.now() - updateCache.checkedAt < 10 * 60 * 1000) return updateCache;
    try {
      const fetcher = callFetchJsonHttps || fetchJsonHttps;
      const rel = await fetcher(LATEST_RELEASE_API);
      const rawTag = typeof rel.tag_name === "string" ? rel.tag_name.trim() : "";
      const parsedLatest = parseSemver(rawTag);
      if (!parsedLatest) throw new Error("远端发布版本号格式无效");
      const cmp = compareSemver(rawTag, current);
      if (cmp === null) throw new Error("本机或远端版本号格式无效");
      const latest = rawTag.replace(/^v/i, "");
      /** @type {any[]} */
      const assets = Array.isArray(rel.assets) ? rel.assets : [];
      const rawBody = typeof rel.body === "string" ? rel.body : "";
      const expectedNames = MAC
        ? [`Neos75Screen-${latest}-${processObj.arch}.dmg`, `Neos75Screen-${latest}-${processObj.arch}.zip`]
        : [`Neos75Screen-Setup-${latest}.exe`];
      const wanted = expectedNames
        .map(name => assets.find(a => a.name === name))
        .find(Boolean) || null;
      const autoExpectedNames = MAC
        ? [`Neos75Screen-${latest}-${processObj.arch}.zip`]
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
      /** @type {"silent-nsis" | "silent-zip" | null} */
      let autoUpdateKind = null;
      if (PACKAGED && hasUpdate && autoDownloadUrl && autoSha256) {
        if (WINDOWS) autoUpdateKind = "silent-nsis";
        else if (MAC && isMacBundleWritable()) autoUpdateKind = "silent-zip";
      }
      /** @type {UpdateInfo} */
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
      const win = getWindow();
      if (win && !win.isDestroyed()) win.webContents.send("update-status", result);
      return result;
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      /** @type {UpdateInfo} */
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
        error: msg,
      };
      const win = getWindow();
      if (win && !win.isDestroyed()) win.webContents.send("update-status", result);
      return result;
    }
  }

  function updateTempDir() {
    const base = (typeof app.getPath === "function" && app.getPath("temp")) || os.tmpdir();
    return path.join(base, "neos75screen-update");
  }

  /**
   * @param {string} initialUrl
   * @param {string} destDir
   * @param {string} assetName
   * @param {string} expectedSha256
   * @param {number | null | undefined} expectedSize
   * @returns {Promise<string>}
   */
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
      /** @type {import("http").ClientRequest | null} */
      let currentReq = null;
      /** @type {import("fs").WriteStream | null} */
      let out = null;
      /** @type {string | null} */
      let partPath = null;
      /** @type {import("fs").ReadStream | null} */
      let verifyStream = null;

      /** @param {Error} err */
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
        const pPath = path.join(destDir, `${assetName}.${crypto.randomBytes(6).toString("hex")}.part`);
        partPath = pPath;
        const ws = fs.createWriteStream(pPath);
        out = ws;
        const hash = crypto.createHash("sha256");
        let transferred = 0;
        let total = expectedSize || 0;
        let lastEmit = 0;

        ws.on("error", err => cleanup(new Error(`写入临时更新包失败：${err.message || err}`)));

        /**
         * @param {string} url
         * @param {number} redirectsLeft
         */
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
            if ((res.statusCode || 0) >= 300 && (res.statusCode || 0) < 400 && res.headers.location) {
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
            if ((res.statusCode || 0) < 200 || (res.statusCode || 0) >= 300) {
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
              if (!ws.write(chunk)) {
                res.pause();
                ws.once("drain", () => { if (!aborted && !settled) res.resume(); });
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
              ws.end(() => {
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
                  fs.renameSync(pPath, finalPath);
                } catch (err) {
                  const msg = err instanceof Error ? err.message : String(err);
                  cleanup(new Error(`保存安装包失败：${msg}`));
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
      /** @type {import("fs").Stats | null} */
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

  /**
   * @param {string} installerPath
   * @param {string} kind
   */
  function spawnUpdateHelper(installerPath, kind) {
    const destDir = path.dirname(installerPath);
    fs.mkdirSync(dataDir(), { recursive: true });
    const logPath = path.join(dataDir(), "updater.log");
    const previewsDir = path.join(dataDir(), "previews");
    const lockPath = path.join(dataDir(), "flashing.lock");

    if (kind === "silent-nsis" && WINDOWS) {
      const scriptPath = path.join(destDir, "apply-update.ps1");
      fs.writeFileSync(scriptPath, buildWindowsUpdaterScript(), "utf8");
      const sysRoot = processObj.env.SystemRoot || "C:\\Windows";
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
          ...processObj.env,
          NEOS75_UPD_PS: psBin,
          NEOS75_UPD_SCRIPT: scriptPath,
          NEOS75_UPD_PID: String(processObj.pid),
          NEOS75_UPD_INSTALLER: installerPath,
          NEOS75_UPD_DIR: path.dirname(processObj.execPath),
          NEOS75_UPD_EXE: processObj.execPath,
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
      const appBundle = path.resolve(processObj.execPath, "../../..");
      const helper = spawn("/bin/sh", [scriptPath], {
        detached: true,
        stdio: "ignore",
        env: {
          ...processObj.env,
          NEOS75_UPD_PID: String(processObj.pid),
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

  /** @returns {Promise<InstallUpdateResult>} */
  async function startInAppUpdate() {
    if (SHOTS || !PACKAGED || FAKE) return { ok: false, error: "开发或模拟模式下不执行覆盖升级，请使用正式安装版体验。" };
    if (updateJob.active) return { ok: false, error: "更新任务正在进行中。" };
    if (isFirmwareLockActive()) {
      return { ok: false, error: "正在刷写屏幕固件或处于 20 秒重启静默保护期，请等待完成后再更新应用。" };
    }
    const info = (updateCache && updateCache.hasUpdate) ? updateCache : await checkForUpdates({ force: true });
    if (!info || info.error) return { ok: false, error: (info && info.error) || "检查更新失败" };
    if (!info.hasUpdate) return { ok: false, error: "当前已是最新版本。" };
    if (!info.canAutoUpdate || !info.autoDownloadUrl || !info.autoAssetName || !info.assetSha256 || !info.autoUpdateKind) {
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
      const helperLauncher = callSpawnUpdateHelper || spawnUpdateHelper;
      helperLauncher(downloadedPath, info.autoUpdateKind);
      setQuitting(true);
      await stopService({ force: true });
      setTimeout(() => app.exit(0), 120);
      return { ok: true, installing: true, version: info.latest || undefined };
    } catch (e) {
      const err = /** @type {Error & { cancelled?: boolean }} */ (e);
      const cancelled = !!(err && err.cancelled);
      const msg = String((err && err.message) || err);
      emitUpdateProgress({
        active: false,
        state: cancelled ? "cancelled" : "error",
        message: msg,
      });
      return { ok: false, cancelled, error: msg };
    }
  }

  /** @returns {ActionResult} */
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

  function abortActiveUpdate() {
    if (activeUpdateAbort) {
      try { activeUpdateAbort(); } catch { /* ignore */ }
    }
  }

  return {
    RELEASES_PAGE,
    canonicalReleaseUrl,
    getUpdateCache: () => updateCache,
    snapshotUpdateJob,
    fetchJsonHttps,
    checkForUpdates,
    downloadVerifiedAsset,
    buildWindowsUpdaterScript,
    buildMacUpdaterScript,
    spawnUpdateHelper,
    startInAppUpdate,
    cancelInAppUpdate,
    abortActiveUpdate,
  };
}

module.exports = {
  createUpdater,
  REPO_SLUG,
  RELEASES_PAGE,
  parseSemver,
  compareSemver,
  isAllowedGitHubUrl,
  isAllowedReleaseUrl,
  canonicalReleaseUrl,
  extractAssetSha256,
  buildWindowsUpdaterScript,
  buildMacUpdaterScript,
};
