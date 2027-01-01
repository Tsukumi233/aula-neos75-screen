// Hardware firmware center (Windows/macOS): official vendor build catalog, read-only
// DfuSe verification and confirmed keyboard MCU DFU update. No binaries in this repo.
"use strict";

const TARGETS = {
  keyboard_mcu: {
    id: 498, label: "键盘主控", version: "V3.0.7",
    sha256: "0cdd1b6c7c5c0be2f8156e79181d2009df0e1ab62f5859d39e6baf2834bdff2a",
    channel: "dfu",
  },
  dongle: {
    id: 499, label: "2.4G 接收器", version: "V2.2.1 / RF V1.2.0",
    sha256: "c6c5d59fc761bdf30c1fb033fdbc6efd43b7323adefd56ea0d867929b0010d3b",
    channel: "official-toolbox",
  },
  screen_ui: {
    id: 500, label: "屏幕 UI", version: "20261111",
    sha256: "efb754728c085a5bf78a812e9b18e8065a35e01e0bfc9025b482856ecf1c2e3c",
    channel: "screen-flasher",
  },
  screen_mcu: {
    id: 501, label: "屏幕主控", version: "V1.0.3 Nov 11 2026",
    sha256: "8c35d5d73bb041713bd7f1df8e3b19b0c58c9e7a52213ed709bbf606e41ef87c",
    channel: "screen-flasher",
  },
};

/**
 * @param {object} deps
 * @param {typeof import("fs")} deps.fs
 * @param {typeof import("path")} deps.path
 * @param {typeof import("child_process").spawn} deps.spawn
 * @param {Pick<NodeJS.Process, "platform" | "execPath" | "env">} deps.processObj
 * @param {string} deps.ROOT
 * @param {boolean} deps.PACKAGED
 * @param {boolean} deps.WINDOWS
 * @param {boolean} deps.MAC
 * @param {boolean} deps.FAKE
 * @param {boolean} deps.SHOTS
 * @param {() => string} deps.dataDir
 * @param {() => string} deps.pythonPath
 * @param {() => any} deps.probeFirmwareStatus
 */
function createHubFirmware(deps) {
  const { fs, path, spawn, processObj, ROOT, PACKAGED, WINDOWS, MAC, FAKE, SHOTS, dataDir, pythonPath } = deps;
  const supported = Boolean((WINDOWS || MAC) && !FAKE && !SHOTS);

  function scriptPath() {
    return PACKAGED
      ? path.join(ROOT, "flasher", "tools", "hub_firmware.py")
      : path.join(ROOT, "tools", "hub_firmware.py");
  }

  /** @param {"status"|"verify"|"flash"} action */
  function run(action) {
    return new Promise(resolve => {
      if (!supported) return resolve({ ok: false, error: "当前环境不支持硬件固件升级" });
      const script = scriptPath();
      if (!fs.existsSync(script)) return resolve({ ok: false, error: "固件升级模块缺失，请重新安装应用" });
      const py = pythonPath();
      const proc = spawn(py, ["-B", script, "--action", action, "--cache-dir", path.join(dataDir(), "hub_firmware")], {
        cwd: path.dirname(script),
        env: { ...processObj.env, PYTHONUNBUFFERED: "1" },
        windowsHide: true,
      });
      let stdout = "";
      let stderr = "";
      proc.stdout.on("data", chunk => { stdout += chunk.toString("utf8"); });
      proc.stderr.on("data", chunk => { stderr += chunk.toString("utf8"); });
      proc.on("error", err => resolve({ ok: false, error: err.message }));
      proc.on("close", code => {
        const lines = stdout.trim().split(/\r?\n/).filter(Boolean);
        /** @type {any} */
        let parsed = null;
        for (let i = lines.length - 1; i >= 0; i--) {
          try { parsed = JSON.parse(lines[i]); break; } catch { /* logs before the JSON line */ }
        }
        if (code === 0 && parsed) return resolve(parsed);
        const reason = parsed && typeof parsed === "object" ? parsed.error : null;
        resolve({ ok: false, error: reason || stderr.trim().slice(-400) || `升级进程退出（${code}）` });
      });
    });
  }

  function catalog() {
    return { supported, platform: processObj.platform, targets: TARGETS };
  }

  async function status() {
    const base = catalog();
    if (!supported) return { ...base, dfu: null, screen: null, keyboardVerify: null };
    const [dfu, screen] = await Promise.all([
      run("status"),
      Promise.resolve().then(() => {
        try { return deps.probeFirmwareStatus?.() || null; } catch { return null; }
      }),
    ]);
    const keyboardVerify = dfu?.keyboard_mcu ? await run("verify") : null;
    return { ...base, dfu, screen, keyboardVerify };
  }

  return { catalog, status, verify: () => run("verify"), flash: () => run("flash") };
}

module.exports = { createHubFirmware, TARGETS };
