"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { execFileSync } = require("node:child_process");
const { createDarwinAdapter } = require("../app/main/platform/darwin");
const { loadMain } = require("./main-harness");

const root = path.resolve(__dirname, "..");
const read = file => fs.readFileSync(path.join(root, file), "utf8");
const probe = {
  platform: "darwin", macos_version: "14.2.1", arch: "arm64", core_audio_tap_supported: true, knob_helper: true,
  permissions: { accessibility: false, input_monitoring: true, post_events: false, audio_capture: "prompt_on_use" },
  sensors: { thermal_state: "nominal" },
};

test("probe uses only capabilities, both helper locations, and handles failed or malformed replies", async () => {
  const calls = [];
  let reply = JSON.stringify(probe), error = null;
  const adapter = createDarwinAdapter({ app: { isPackaged: false }, execFile(file, args, opts, cb) {
    calls.push([file, args, opts.timeout]);
    setImmediate(cb, error, reply);
  } });
  const paths = { packaged: false, repo: "/repo", resourcesPath: "/bundle" };
  for (const packaged of [false, true]) {
    const result = await adapter.platformCapabilities({ ...paths, packaged });
    assert.deepEqual(result, { platform: "darwin", helperReady: true, arch: "arm64", macosVersion: "14.2.1",
      coreAudioTapSupported: true, knobHelper: true, permissions: probe.permissions, sensors: probe.sensors });
  }
  assert.deepEqual(calls, [
    [path.join("/repo", "native/macos/build/Neos75Helper"), ["capabilities"], 3000],
    [path.join("/bundle", "helpers/Neos75Helper"), ["capabilities"], 3000],
  ]);
  for (const failure of ["ENOENT", "ETIMEDOUT", null]) {
    error = failure && new Error(failure);
    reply = "{";
    const result = await adapter.platformCapabilities(paths);
    assert.equal(result.platform, "darwin");
    assert.equal(result.helperReady, false);
    assert.ok(result.error);
  }
});

test("privacy links only open the four named macOS panes", async () => {
  const urls = [];
  const adapter = createDarwinAdapter({ app: { isPackaged: false }, shell: { openExternal: async url => urls.push(url) } });
  const anchors = { accessibility: "Privacy_Accessibility", input_monitoring: "Privacy_ListenEvent",
    audio_capture: "Privacy_AudioCapture", automation: "Privacy_Automation" };
  for (const pane of Object.keys(anchors)) assert.ok((await adapter.openSystemSettings(pane)).ok);
  for (const pane of ["https://example.org", "__proto__", "constructor", {}, null])
    assert.equal((await adapter.openSystemSettings(pane)).ok, false);
  assert.deepEqual(urls, Object.values(anchors).map(anchor => "x-apple.systempreferences:com.apple.preference.security?" + anchor));
});

test("preload delegates and main authorizes the calling frame for both IPC methods", async t => {
  const h = loadMain();
  t.after(() => fs.rmSync(h.tempRoot, { recursive: true, force: true }));
  const frame = h.fakeWin.webContents.mainFrame;
  h.context.testWindow = h.fakeWin;
  vm.runInContext("win = testWindow", h.context);
  let bridge, senderFrame = {};
  vm.runInNewContext(read("app/preload.js"), { process: { platform: "win32" }, require: () => ({
    contextBridge: { exposeInMainWorld: (_, value) => { bridge = value; } },
    ipcRenderer: { invoke: (ch, ...args) => h.handlers.get(ch)({ senderFrame }, ...args) },
  }) });
  assert.match((await bridge.platformCapabilities()).error, /未授权/);
  assert.match((await bridge.openSystemSettings("automation")).error, /未授权/);
  senderFrame = frame;
  assert.deepEqual(await bridge.platformCapabilities(), { platform: "win32", helperReady: true });
  assert.equal((await bridge.openSystemSettings("automation")).error, "仅 macOS 支持打开系统隐私设置");
});

// The renderer uses only these DOM operations for the cards. Run the actual event handlers in a VM.
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.textContent = ""; }
  append(...nodes) { this.children.push(...nodes); }
  setAttribute(key, value) { this[key] = value; }
  *nodes() {
    yield this;
    for (const child of this.children) if (child instanceof Element) yield* child.nodes();
  }
  get text() { return this.textContent + this.children.map(child => child.text ?? child).join(" "); }
  querySelector(selector) { return this.children.find(child => selector === `[data-pane="${child.dataset.pane}"]`); }
  querySelectorAll(selector) { return [...this.nodes()].filter(e => e.className?.split(" ").includes(selector.slice(1))); }
}

function renderer(platform) {
  const list = new Element("div");
  const context = vm.createContext({
    document: { documentElement: { dataset: {} }, createElement: tag => new Element(tag),
      querySelector: selector => selector === "#s-mac-perms" ? list : null },
    window: { matchMedia: () => ({}), neos: { platform, info: () => new Promise(() => {}) } },
    structuredClone,
  });
  for (const name of ["troubleshoot", "keyboard", "app"]) vm.runInContext(read(`app/renderer/${name}.js`), context);
  const run = code => vm.runInContext(code, context);
  return { run, context, kb: run("KB"), list };
}

test("shortcut recorder distinguishes Command from Windows, including modified Escape", () => {
  for (const [platform, mod] of [["darwin", "cmd"], ["win32", "win"]]) {
    const { run } = renderer(platform);
    assert.equal(run('shortcutFrom({code:"KeyA", metaKey:true})'), mod + "+a");
    assert.equal(run('shortcutFrom({code:"Escape", metaKey:true})'), mod + "+esc");
    assert.equal(run('shortcutFrom({code:"MetaLeft", metaKey:true})'), null);
  }
});

test("knob UI confirms exact writes, reloads both models, preserves conflicts and explicitly forces restore", async () => {
  const { run, context, kb } = renderer("darwin");
  const actions = [], confirmations = [];
  let allow = false, result = {};
  Object.assign(context, { confirm: msg => { confirmations.push(msg); return allow; },
    api: async (method, route, body) => { actions.push([method, route, JSON.parse(JSON.stringify(body))]); return result; },
    toast() {}, loadKeyboard: async force => actions.push(["keyboard", force]), loadKnobs: async () => actions.push(["knobs"]) });
  kb.layer = 1;
  kb.state = { encoders: [[], [{ cw: 4 }, { cw: 4 }]] };
  const gestures = Object.fromEntries(["cw", "ccw", "press", "hold_cw", "hold_ccw"].map(k => [k, { action: "default" }]));
  kb.knobs = {
    config: { enabled: true, screen: gestures, volume: { ...gestures, cw: { action: "run", target: "Safari.app" } } },
    catalog: { knobs: [{ id: "volume", label: "音量旋钮" }], gestures: [{ id: "cw", label: "顺时针" }], actions: [] },
    status: { pc_input: false, capabilities: { platform: "darwin", volume_turns: true, suppress_media: true },
      hook_error: "permission_denied", via_enhanced: { status: "inactive" } },
  };
  const draw = () => { const tree = new Element("root"); tree.append(...run("renderKnobs()")); return tree; };
  const button = (tree, text) => [...tree.nodes()].find(e => e.tag === "button" && e.text.startsWith(text));
  let tree = draw();
  assert.doesNotMatch(tree.text, /仅支持 Windows/);
  for (const text of ["VIA 增强旋钮模式", "非独占", "输入监控设置", "辅助功能设置", "实验性系统媒体键拦截"])
    assert.ok(tree.text.includes(text), text);
  assert.equal(button(tree, "启用 VIA 增强模式").disabled, true);
  assert.match(tree.text, /启用需要 Neos75Helper/);
  kb.knobs.status.capabilities.helper_ready = true;
  tree = draw();
  const card = [...tree.nodes()].find(e => e.tag === "section");
  const press = [...card.nodes()].find(e => e.type === "checkbox");
  assert.equal(press.checked, false);
  const enable = button(tree, "启用 VIA 增强模式");
  assert.equal(enable.disabled, false);
  await enable.onclick();
  assert.deepEqual(actions, []);
  assert.doesNotMatch(confirmations[0], /F15/);
  allow = true;
  press.checked = true;
  const slots = [{ slot: "cw", original_desc: { label: "Vol+" }, sentinel_desc: { label: "F13" } }];
  result = { active: true, layer: 1, status: "active", include_press: true, slots };
  await enable.onclick();
  assert.match(confirmations.at(-1), /Fn 层（1）[\s\S]*顺时针、逆时针及按下分配 F13 至 F20/);
  assert.deepEqual(actions.splice(0), [["POST", "/api/keyboard/via/knob-enhance/enable", { layer: 1, include_press: true }],
    ["knobs"], ["keyboard", true]]);
  kb.knobs.status.capabilities.helper_ready = false;
  tree = draw();
  assert.equal(button(tree, "一键安全还原").disabled, false);
  assert.match(tree.text, /Vol\+ → F13/);
  assert.ok([...tree.nodes()].some(e => e.type === "checkbox" && e.checked && e.disabled));
  result = { status: "conflict", layer: 1, slots, conflicts: ["cw"] };
  await button(tree, "一键安全还原").onclick();
  assert.deepEqual(actions.splice(0), [["POST", "/api/keyboard/via/knob-enhance/restore", {}], ["knobs"], ["keyboard", true]]);
  tree = draw();
  assert.match(tree.text, /已保留手动修改的槽位：顺时针/);
  allow = false;
  await button(tree, "强制恢复原值").onclick();
  assert.deepEqual(actions, []);
  allow = true;
  result = { status: "inactive" };
  await button(tree, "强制恢复原值").onclick();
  assert.deepEqual(actions[0], ["POST", "/api/keyboard/via/knob-enhance/restore", { force: true }]);
  kb.knobs.status.via_enhanced = { status: "pending", layer: 1, slots };
  assert.ok(button(draw(), "一键安全还原"));
  delete kb.knobs.status.capabilities;
  context.window.neos.platform = "win32";
  kb.knobs.status.pc_input = true;
  delete kb.knobs.status.via_enhanced;
  assert.doesNotMatch(draw().text, /VIA 增强旋钮模式/);
  assert.ok(run('supportsGesture(knobCapabilities(KB.knobs.status), "volume", "press")'));
});

test("settings shows separate permission and provider states and routes every pane", async () => {
  const html = read("app/renderer/index.html").split('class="view" data-view="settings"')[1].split("<!-- common")[0];
  for (const id of ["s-mac-panel", "s-mac-refresh", "s-mac-perms"]) assert.ok(html.includes(`id="${id}"`));
  assert.match(html, /class="[^"]*hidden" id="s-mac-panel"/);
  const { context, run, list } = renderer("darwin"), panes = [];
  context.window.neos.openSystemSettings = async pane => { panes.push(pane); return { ok: true }; };
  context.probe = { helperReady: true, knobHelper: true, coreAudioTapSupported: true, permissions: probe.permissions };
  run('S.view = "settings"; macProbe = probe; S.status = {providers:{audio:{state:"idle"}}}; renderMacPermissions()');
  assert.equal(list.children.length, 4);
  assert.match(list.children[0].text, /首次使用时由系统提示.*待机/);
  assert.match(list.children[1].text, /已授权.*固件转动免权限/);
  assert.match(list.children[2].text, /未授权/);
  run('S.status.providers.audio.state = "running"; renderMacPermissions()');
  assert.match(list.children[0].text, /已授权.*24 段频谱运行中/);
  run('macProbe = {helperReady:false}; S.status = null; renderMacPermissions()');
  assert.match(list.text, /状态未知.*Helper 未就绪/);
  for (const row of list.children) await row.children.at(-1).onclick();
  assert.deepEqual(panes, ["audio_capture", "input_monitoring", "accessibility", "automation"]);
});

test("FAQ and diagnostics cover the native macOS backends", () => {
  const { run } = renderer("darwin");
  const faq = run('FAQ_ITEMS.find(i => i.id === "macos").points.join(" ")');
  for (const term of ["DFU", "无损还原", "Electron", "GPU", "14.2", "24 段", "Apple Music / Spotify",
    "/api/media/now-playing", "VIA 增强", "xattr -cr", "macOS 系统能力与权限"]) assert.ok(faq.includes(term), term);
  const report = run('buildDiagnosticReport({status:{render_backend:"electron", providers:{audio:{backend:"core_audio_tap",state:"running"},media:{source:"external",state:"ok"},mac_helper_ready:false}}})');
  for (const line of ["渲染后端: electron", "音频: core_audio_tap | 状态: running", "媒体来源: external | 状态: ok", "macOS Helper: 未就绪"])
    assert.ok(report.includes(line), line);
  assert.doesNotMatch(run("buildDiagnosticReport({})"), /渲染后端|macOS Helper/);
});

test("setup.sh uses LF and parses as a shell script", () => {
  assert.doesNotMatch(read("setup.sh"), /\r/);
  if (process.platform !== "win32") {
    fs.accessSync(path.join(root, "setup.sh"), fs.constants.X_OK);
    execFileSync("bash", ["-n", "setup.sh"], { cwd: root });
  }
});

test("setup probes HID only with clear ownership records in both data directories", { skip: process.platform === "win32" }, t => {
  const dir = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "neos75-setup-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const home = path.join(dir, "profile"), override = path.join(dir, "override");
  const defaultDir = process.platform === "darwin" ? path.join(home, "Library/Application Support/neos75screen")
    : path.join(home, ".config/neos75screen");
  const bin = path.join(dir, "sdk/.venv/bin");
  for (const d of [bin, override, defaultDir]) fs.mkdirSync(d, { recursive: true });
  fs.symlinkSync(path.join(root, "tools"), path.join(dir, "tools"), "dir");
  fs.writeFileSync(path.join(bin, "neos75"), '#!/bin/sh\necho DIRECT\n', { mode: 0o755 });
  fs.writeFileSync(path.join(bin, "neos75ctl"), '#!/bin/sh\nexit 3\n', { mode: 0o755 });
  const script = read("setup.sh").slice(read("setup.sh").indexOf('if [ "$skip_device" = false ]'));
  const run = () => execFileSync("sh", ["-c", 'set -eu\nskip_device=false\npy=python3\n' + script], {
    cwd: dir, env: { ...process.env, HOME: home, APPDATA: "", NEOS75_HOME: override }, encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
  });
  for (const d of [override, defaultDir]) {
    for (const [file, data] of [
      ["service.json", { pid: process.pid }], ["service.json", "corrupt"],
      ["flashing.lock", { pid: process.pid }], ["reboot_silence.json", { until: Date.now() / 1000 + 60 }],
    ]) {
      const marker = path.join(d, file);
      fs.writeFileSync(marker, typeof data === "string" ? data : JSON.stringify(data));
      assert.doesNotMatch(run(), /DIRECT/);
      fs.unlinkSync(marker);
    }
  }
  assert.match(run(), /DIRECT/);
});
