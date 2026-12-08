const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

test("check-updates matches prerelease installer names case-sensitively", async () => {
  const appDir = path.join(__dirname, "../app");
  const handlers = new Map();
  const electron = {
    app: { getVersion: () => "1.1.0", requestSingleInstanceLock: () => false, quit() {} },
    ipcMain: { handle: (name, handler) => handlers.set(name, handler) },
  };
  const release = { tag_name: "v1.2.0-RC.1", assets: [] };
  const context = vm.createContext({
    __dirname: appDir, URL, release,
    process: { platform: "win32", argv: [], env: {} },
    require: name => name === "electron" ? electron : require(name),
  });
  vm.runInContext(fs.readFileSync(path.join(appDir, "main.js"), "utf8"), context);
  vm.runInContext("fetchJsonHttps = async () => release", context);
  const check = () => handlers.get("check-updates")(null, { force: true });
  function asset(version) {
    const name = `Neos75Screen-Setup-${version}.exe`;
    const base = "https://github.com/Tsukumi233/aula-neos75-screen/releases/download";
    return { name, browser_download_url: `${base}/v${version}/${name}` };
  }

  release.assets.push(asset("1.2.0-rc.1"));
  const mismatch = await check();
  assert.equal(mismatch.error, null);
  assert.equal(mismatch.hasUpdate, true);
  assert.equal(mismatch.assetName, null);
  assert.equal(mismatch.downloadUrl, null);

  const exact = asset("1.2.0-RC.1");
  release.assets.push(exact);
  const match = await check();
  assert.equal(match.assetName, exact.name);
  assert.equal(match.downloadUrl, exact.browser_download_url);
});
