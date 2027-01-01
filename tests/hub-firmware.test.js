"use strict";

const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const ROOT = path.resolve(__dirname, "..");
const { createHubFirmware, TARGETS } = require("../app/main/hub-firmware");

function deps(overrides = {}) {
  return {
    fs, path,
    spawn: () => { throw new Error("spawn should not be called"); },
    processObj: { platform: "darwin", env: {} },
    ROOT, PACKAGED: false, WINDOWS: false, MAC: true, FAKE: false, SHOTS: false,
    dataDir: () => path.join(ROOT, "tmp"),
    pythonPath: () => "python",
    probeFirmwareStatus: () => null,
    ...overrides,
  };
}

test("official target hashes match the Python DFU module catalog", () => {
  const py = fs.readFileSync(path.join(ROOT, "tools", "hub_firmware.py"), "utf8");
  for (const item of Object.values(TARGETS)) {
    assert.ok(py.includes(item.sha256), `missing SHA-256 for ${item.label}`);
    assert.match(item.sha256, /^[0-9a-f]{64}$/);
  }
  assert.equal(TARGETS.keyboard_mcu.id, 498);
  assert.equal(TARGETS.dongle.id, 499);
  assert.equal(TARGETS.screen_ui.id, 500);
  assert.equal(TARGETS.screen_mcu.id, 501);
});

test("hub firmware center is disabled in fake/screenshot mode", async () => {
  const hub = createHubFirmware(deps({ FAKE: true }));
  assert.equal(hub.catalog().supported, false);
  const status = await hub.status();
  assert.equal(status.dfu, null);
  assert.equal(status.keyboardVerify, null);
});

function fakeSpawn(stdoutText) {
  return () => {
    const proc = new EventEmitter();
    proc.stdout = new EventEmitter();
    proc.stderr = new EventEmitter();
    process.nextTick(() => {
      proc.stdout.emit("data", Buffer.from(stdoutText));
      proc.emit("close", 0);
    });
    return proc;
  };
}

test("hub firmware center reports catalog and guarded status on macOS", async () => {
  const hub = createHubFirmware(deps({ spawn: fakeSpawn('{"keyboard_mcu": false}\n') }));
  const cat = hub.catalog();
  assert.equal(cat.supported, true);
  assert.equal(cat.platform, "darwin");
  assert.ok(cat.targets.keyboard_mcu.version.includes("V3.0.7"));
  const status = await hub.status();
  assert.equal(status.supported, true);
  assert.equal(status.dfu.keyboard_mcu, false);
  assert.equal(status.keyboardVerify, null);
});

test("hub firmware verify surfaces the read-back SHA-256 result", async () => {
  const hub = createHubFirmware(deps({
    spawn: fakeSpawn('{"target":"keyboard_mcu","present":true,"match":true}\n'),
  }));
  const result = await hub.verify();
  assert.equal(result.match, true);
});

test("renderer DOM and preload bridge expose the hardware firmware controls", () => {
  const html = fs.readFileSync(path.join(ROOT, "app", "renderer", "index.html"), "utf8");
  const preload = fs.readFileSync(path.join(ROOT, "app", "preload.js"), "utf8");
  const main = fs.readFileSync(path.join(ROOT, "app", "main.js"), "utf8");
  for (const id of ["s-hardware-firmware", "s-hw-list", "s-hw-check", "s-hw-flash-kb", "s-hw-open-screen", "s-hw-status"]) {
    assert.ok(html.includes(`id="${id}"`), `missing DOM #${id}`);
  }
  for (const method of ["hubFirmwareStatus", "hubFirmwareVerify", "hubFirmwareFlash"]) {
    assert.ok(preload.includes(`${method}:`), `missing preload ${method}`);
  }
  for (const channel of ["hub-firmware-status", "hub-firmware-verify", "hub-firmware-flash"]) {
    assert.ok(main.includes(`ipcMain.handle("${channel}"`), `missing IPC ${channel}`);
  }
});

test("packaging bundles the hub firmware script", () => {
  const build = fs.readFileSync(path.join(ROOT, "tools", "build_app.py"), "utf8");
  assert.ok(build.includes('("tools/hub_firmware.py", "flasher/tools/hub_firmware.py")'));
});
