// The keyboard's pages (in place of Aula Hub): keys, knobs, macros, advanced keys, lighting, performance, device.
// Everything except the PC-side knob actions is written into the keyboard over VIA / Vial by the service
// (/api/keyboard/via*, sdk/src/neos75screen/via.py). Uses app.js globals ($, $$, el, api, act, toast, S).
"use strict";

const KB = {
  state: null, catalog: null, codeMap: null, knobs: null, view: null, layer: 0, target: null, busy: false, loading: null, error: null,
  pickerGroup: null, pickerQuery: "",
  macroSel: 0, macroDraft: null, macroPick: null, recording: null,
  tdDraft: null, tdTarget: null,
};
const KB_VIEWS = { keys: renderKeys, knobs: renderKnobs, macros: renderMacros, advanced: renderAdvanced,
                   lighting: renderLighting, performance: renderPerformance, device: renderDevice };
const LAYER_NAMES = ["基础层", "Fn 层", "第 2 层"];
const LINK_NAMES = { wired: "有线", "2.4g": "2.4G 接收器" };
const KNOB_ENCODER = { screen: 1, volume: 0 };
const TD_FIELDS = [["tap", "点按"], ["hold", "按住"], ["double_tap", "双击"], ["tap_hold", "点按后按住"]];
const MACRO_TYPES = [["tap", "点按"], ["down", "按下"], ["up", "松开"], ["delay", "延时"], ["text", "文字"]];
const QK_MACRO = 0x7700, QK_TD = 0x5700;
// KeyboardEvent.code -> HID usage (the basic keycode), for "press the key you want" and macro recording
const HID = (() => {
  const m = {};
  "ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("").forEach((c, i) => (m[`Key${c}`] = 0x04 + i));
  "1234567890".split("").forEach((c, i) => (m[`Digit${c}`] = 0x1e + i));
  for (let n = 1; n <= 12; n++) m[`F${n}`] = 0x39 + n;
  for (let n = 13; n <= 24; n++) m[`F${n}`] = 0x68 + n - 13;
  for (let n = 1; n <= 9; n++) m[`Numpad${n}`] = 0x59 + n - 1;
  Object.assign(m, { Numpad0: 0x62, Enter: 0x28, Escape: 0x29, Backspace: 0x2a, Tab: 0x2b, Space: 0x2c, Minus: 0x2d,
    Equal: 0x2e, BracketLeft: 0x2f, BracketRight: 0x30, Backslash: 0x31, Semicolon: 0x33, Quote: 0x34, Backquote: 0x35,
    Comma: 0x36, Period: 0x37, Slash: 0x38, CapsLock: 0x39, PrintScreen: 0x46, ScrollLock: 0x47, Pause: 0x48,
    Insert: 0x49, Home: 0x4a, PageUp: 0x4b, Delete: 0x4c, End: 0x4d, PageDown: 0x4e, ArrowRight: 0x4f,
    ArrowLeft: 0x50, ArrowDown: 0x51, ArrowUp: 0x52, NumLock: 0x53, NumpadDivide: 0x54, NumpadMultiply: 0x55,
    NumpadSubtract: 0x56, NumpadAdd: 0x57, NumpadEnter: 0x58, NumpadDecimal: 0x63, ContextMenu: 0x65,
    ControlLeft: 0xe0, ShiftLeft: 0xe1, AltLeft: 0xe2, MetaLeft: 0xe3, ControlRight: 0xe4, ShiftRight: 0xe5,
    AltRight: 0xe6, MetaRight: 0xe7 });
  return m;
})();

// --- data ------------------------------------------------------------------------------------------------
function labelOfSlot(kind, n) { return KB.state?.labels?.[kind]?.[String(n)] || ""; }

function describe(code) {
  if (code >= QK_MACRO && code < QK_MACRO + 0x20) {
    const n = code - QK_MACRO, name = labelOfSlot("macros", n);
    return { code, label: name || `M${n + 1}`, name: `宏 ${n + 1}${name ? ` · ${name}` : ""}` };
  }
  if (code >= QK_TD && code < QK_TD + 0x100) {
    const n = code - QK_TD, name = labelOfSlot("tap_dances", n);
    return { code, label: name || `TD${n + 1}`, name: `高级键 ${n + 1}${name ? ` · ${name}` : ""}` };
  }
  const hit = KB.codeMap && KB.codeMap.get(code);
  if (hit) return hit;
  return KB.state?.names?.[code] || { code, label: `0x${code.toString(16).padStart(4, "0").toUpperCase()}`, name: "" };
}
const nameOf = code => { const d = describe(code); return d.name || d.label; };

async function loadKeyboard(force = false) {
  if (KB.loading) return KB.loading;
  if (KB.state && !force) return KB.state;
  KB.loading = (async () => {
    try {
      if (!KB.catalog) {
        KB.catalog = await api("GET", "/api/keyboard/via/catalog");
        KB.codeMap = new Map();
        for (const g of KB.catalog.keycodes) for (const k of g.keys) if (!KB.codeMap.has(k.code)) KB.codeMap.set(k.code, k);
      }
      KB.state = await api("GET", "/api/keyboard/via");
      KB.error = null;
      KB.macroDraft = null; KB.tdDraft = null;
      KB.layer = Math.min(KB.layer, KB.state.layers - 1);
    } catch (e) {
      KB.error = errMessage(e);
    } finally {
      KB.loading = null;
    }
    if (typeof renderTitleStatus === "function") renderTitleStatus();
    return KB.state;
  })();
  return KB.loading;
}

async function loadKnobs() {
  const d = await api("GET", "/api/knobs").catch(() => null);
  if (d) KB.knobs = d;
  return KB.knobs;
}

async function showKbView(name, force = false) {
  stopRecording();
  if (KB.view !== name) { KB.target = null; KB.tdTarget = null; KB.macroPick = null; KB.pickerQuery = ""; }
  KB.view = name;
  const body = $(`.view[data-view="${name}"] [data-kb-body]`);
  if (!KB.state || force) {
    body.replaceChildren(el("div", "dim kb-loading", "正在读取键盘…"));
    $(`.view[data-view="${name}"] [data-kb-tools]`).replaceChildren();
  }
  await Promise.all([loadKeyboard(force), name === "knobs" ? loadKnobs() : null]);
  if (KB.view === name) renderKb();
}

function renderKb() {
  const name = KB.view;
  if (!name || !KB_VIEWS[name]) return;
  const view = $(`.view[data-view="${name}"]`);
  if (!view || !view.classList.contains("active")) return;
  view.querySelector("[data-kb-tools]").replaceChildren(...kbTools(name));
  const body = view.querySelector("[data-kb-body]");
  if (!KB.state) {
    const retry = el("button", "pill primary", "重新读取键盘");
    retry.type = "button";
    retry.onclick = () => showKbView(name, true);
    const faqBtn = el("button", "pill ghost", "查看连接排障 Q&A");
    faqBtn.type = "button";
    faqBtn.onclick = () => { if (typeof openFaq === "function") openFaq("wireless"); };
    const list = el("ul", "kb-empty-list");
    for (const tip of [
      "请使用 USB 数据线或 2.4G 接收器连接电脑（蓝牙模式不开放改键协议）。",
      "如官方 Aula Hub 正在运行（含右下角托盘图标），请先完全退出后再重试。",
      "若刚切换有线 / 2.4G 档位，等待数秒后点击「重新读取键盘」。",
    ]) {
      list.append(el("li", null, tip));
    }
    const acts = el("div", "empty-state-actions");
    acts.append(retry, faqBtn);
    const box = el("div", "panel empty-state");
    box.append(el("div", "note warn", KB.error || "没有读到键盘"), list, acts);
    body.replaceChildren(box);
    return;
  }
  const scroll = $("#views").scrollTop;
  body.replaceChildren(...[KB_VIEWS[name]()].flat().filter(Boolean));
  $("#views").scrollTop = scroll;
}

function kbTools(name) {
  const out = [];
  if (KB.state && (name === "keys" || name === "knobs")) out.push(layerBar());
  const refresh = el("button", "pill ghost", "刷新");
  refresh.title = "重新读取键盘";
  refresh.onclick = () => showKbView(name, true);
  out.push(refresh);
  return out;
}

function layerBar() {
  const bar = el("div", "seg kb-layers");
  for (let l = 0; l < KB.state.layers; l++) {
    const b = el("button", `pill${l === KB.layer ? " active" : ""}`, LAYER_NAMES[l] || `第 ${l} 层`);
    b.onclick = () => { KB.layer = l; KB.target = null; renderKb(); };
    bar.append(b);
  }
  return bar;
}

function where(code) {
  // "Fn 层 · 键 2,3" for every place a keycode is used (keys and knob turns)
  const s = KB.state, out = [];
  s.keymap.forEach((layer, l) => layer.forEach((row, r) => row.forEach((c, k) => { if (c === code) out.push(`${LAYER_NAMES[l]} ${r},${k}`); })));
  s.encoders.forEach((layer, l) => layer.forEach((e, i) => ["cw", "ccw"].forEach(g => {
    if (e[g] === code) out.push(`${LAYER_NAMES[l]} ${i === 1 ? "屏幕旋钮" : "音量旋钮"}${g === "cw" ? "顺转" : "逆转"}`);
  })));
  return out;
}

// --- key picker (shared) ------------------------------------------------------------------------------
function pickerGroups(opts) {
  const groups = KB.catalog.keycodes.map(g => ({ group: g.group, keys: opts.basicOnly ? g.keys.filter(k => k.code > 0 && k.code <= 0xff) : g.keys }))
    .filter(g => g.keys.length);
  if (!opts.basicOnly) {
    const s = KB.state;
    if (s.macro_space && !opts.noMacros)
      groups.splice(1, 0, { group: "宏", keys: [...Array(s.macro_space.count)].map((_, n) => describe(QK_MACRO + n)) });
    if (s.tap_dances && s.tap_dances.length && !opts.noTapDance)
      groups.splice(1, 0, { group: "高级键", keys: s.tap_dances.map((_, n) => describe(QK_TD + n)) });
  }
  return groups;
}

function keyPicker(opts) {
  // opts: {title, current, onPick(code), onClose, basicOnly, noMacros, noTapDance}
  const box = el("div", "kb-picker");
  const head = el("div", "kb-picker-head");
  head.append(el("span", "kb-picker-title", opts.title));
  if (opts.current != null) head.append(el("span", "dim", `现在：${nameOf(opts.current)}`));
  if (opts.onClose) {
    const close = el("button", "pill ghost round", "×");
    close.title = "关闭";
    close.onclick = opts.onClose;
    head.append(close);
  }
  box.append(head);

  const bar = el("div", "kb-picker-bar");
  const rec = el("input", "field kb-record");
  rec.readOnly = true;
  rec.placeholder = opts.basicOnly ? "点这里后按一个键" : "点这里后按一个键（可带 Ctrl/Shift/Alt/Win）";
  rec.onkeydown = e => {
    e.preventDefault(); e.stopPropagation();
    const code = HID[e.code];
    if (code == null) return;
    if (opts.basicOnly) { opts.onPick(code); return; }
    if (code >= 0xe0) return;   // a modifier alone: wait for the key
    const m = (e.ctrlKey ? 1 : 0) | (e.shiftKey ? 2 : 0) | (e.altKey ? 4 : 0) | (e.metaKey ? 8 : 0);
    opts.onPick(m ? (m << 8) | code : code);
  };
  const search = el("input", "field kb-search");
  search.placeholder = "搜索：音量、F5、宏…";
  search.value = KB.pickerQuery;
  bar.append(rec, search);
  box.append(bar);

  const groups = pickerGroups(opts);
  if (!groups.find(g => g.group === KB.pickerGroup)) KB.pickerGroup = groups[0].group;
  const tabs = el("div", "kb-group-tabs");
  const list = el("div", "kb-group-keys");
  const draw = () => {
    const q = KB.pickerQuery.trim().toLowerCase();
    tabs.replaceChildren(...groups.map(g => {
      const b = el("button", `kb-tab${!q && g.group === KB.pickerGroup ? " active" : ""}`, g.group);
      b.onclick = () => { KB.pickerGroup = g.group; KB.pickerQuery = ""; search.value = ""; draw(); };
      return b;
    }));
    const keys = q ? groups.flatMap(g => g.keys).filter(k => `${k.label} ${k.name}`.toLowerCase().includes(q))
                   : groups.find(g => g.group === KB.pickerGroup).keys;
    const seen = new Set();
    list.replaceChildren(...keys.filter(k => !seen.has(k.code) && seen.add(k.code)).map(k => {
      const b = el("button", `pill kb-code${k.code === opts.current ? " active" : ""}`, k.label || "无");
      b.title = k.name;
      b.onclick = () => opts.onPick(k.code);
      return b;
    }));
    if (!list.children.length) list.append(el("span", "dim", "没有找到"));
  };
  search.oninput = () => { KB.pickerQuery = search.value; draw(); };
  draw();
  box.append(tabs, list);
  setTimeout(() => box.scrollIntoView({ block: "nearest", behavior: "smooth" }), 0);
  return box;
}

// --- keys: physical AULA Neos75 hardware layout ----------------------------------------------------------
// Matches the real 75% key block (84 keys, 16u × 6u) plus the right-hand dual-knob, 3-media-key,
// concentric round key (5,9), magnetic NÉOS badge, and 480×360 LCD display module.
// Does not rely on the external KLE/VIA layout file being present.
/** @type {Array<Array<[number, number, number, string?]>>} */
const NEOS75_MAIN_ROWS = [
  // Row 0 (16u): Esc, F1–F12, PrtSc, Ins, Del
  [[0, 0, 1, "mod"], [0, 1, 1, "mod"], [0, 2, 1, "mod"], [0, 3, 1, "mod"], [0, 4, 1, "mod"], [0, 5, 1, "mod"],
   [0, 6, 1, "mod"], [0, 7, 1, "mod"], [0, 8, 1, "mod"], [0, 9, 1, "mod"], [0, 10, 1, "mod"], [0, 11, 1, "mod"],
   [0, 12, 1, "mod"], [0, 13, 1, "mod"], [3, 13, 1, "mod"], [0, 14, 1, "mod"]],
  // Row 1 (16u): `, 1–0, -, =, Backspace (2u), Home
  [[1, 0, 1, "mod"], [1, 1, 1], [1, 2, 1], [1, 3, 1], [1, 4, 1], [1, 5, 1], [1, 6, 1], [1, 7, 1], [1, 8, 1],
   [1, 9, 1], [1, 10, 1], [1, 11, 1], [1, 12, 1], [1, 13, 2, "mod"], [1, 14, 1, "mod"]],
  // Row 2 (16u): Tab (1.5u), Q–], \ (1.5u), End
  [[2, 0, 1.5, "mod"], [2, 1, 1], [2, 2, 1], [2, 3, 1], [2, 4, 1], [2, 5, 1], [2, 6, 1], [2, 7, 1], [2, 8, 1],
   [2, 9, 1], [2, 10, 1], [2, 11, 1], [2, 12, 1], [2, 13, 1.5, "mod"], [2, 14, 1, "mod"]],
  // Row 3 (16u): Caps (1.75u), A–', Enter (2.25u), PgUp
  [[3, 0, 1.75, "mod"], [3, 1, 1], [3, 2, 1], [3, 3, 1], [3, 4, 1], [3, 5, 1], [3, 6, 1], [3, 7, 1], [3, 8, 1],
   [3, 9, 1], [3, 10, 1], [3, 11, 1], [3, 12, 2.25, "mod"], [3, 14, 1, "mod"]],
  // Row 4 (16u): LShift (2.25u), Z–/, RShift (1.75u), Up, PgDn
  [[4, 0, 2.25, "mod"], [4, 1, 1], [4, 2, 1], [4, 3, 1], [4, 4, 1], [4, 5, 1], [4, 6, 1], [4, 7, 1], [4, 8, 1],
   [4, 9, 1], [4, 10, 1], [4, 11, 1.75, "mod"], [4, 13, 1, "mod"], [4, 14, 1, "mod"]],
  // Row 5 (16u): LCtrl, LWin, LAlt (1.25u×3), Space (6.25u), RAlt, Fn, RCtrl, Left, Down, Right
  [[5, 0, 1.25, "mod"], [5, 1, 1.25, "mod"], [5, 2, 1.25, "mod"], [5, 3, 6.25, "mod space"],
   [5, 6, 1, "mod"], [5, 7, 1, "mod"], [5, 11, 1, "mod"], [5, 12, 1, "mod"], [5, 13, 1, "mod"], [5, 14, 1, "mod"]],
];
const MEDIA_GLYPHS = { 0x00AC: "«", 0x00AE: "⏯\uFE0E", 0x00AB: "»" };

function isSpecialCode(code) {
  return (code >= QK_MACRO && code < QK_MACRO + 0x20) || (code >= QK_TD && code < QK_TD + 0x100);
}

function makeKeyBtn(k, code, extraCls, opts, displayLabel) {
  const d = describe(code);
  const cls = ["kb-key", extraCls, opts.selected(k) ? "sel" : "", code === 1 ? "trns" : "",
               isSpecialCode(code) ? "special" : ""].filter(Boolean).join(" ");
  const btn = el("button", cls);
  btn.type = "button";
  const lbl = displayLabel != null ? displayLabel : (d.label || "—");
  btn.append(el("span", "k-lbl", lbl));
  const knobNote = k.encoder != null
    ? `（${k.encoder === 1 ? "屏幕" : "音量"}旋钮按下；转动在「旋钮」页设置）` : "";
  btn.title = `${d.name || d.label || "无"}${knobNote}  [${k.row},${k.col}]`;
  btn.onclick = () => opts.onKey(k, code);
  return btn;
}

function board(opts) {
  // opts: {layer, selected(k) -> bool, onKey(k, code)}
  const s = KB.state, keymap = s.keymap[opts.layer];
  const stage = el("div", "kb-stage");
  const chassis = el("div", "neos-chassis");
  chassis.append(el("div", "neos-brand", "AULA"));

  const body = el("div", "neos-body");

  // --- Left 75% key well (16u × 6u) ---
  const mainWell = el("div", "neos-main-well");
  const keysLayer = el("div", "neos-keys");
  NEOS75_MAIN_ROWS.forEach((rowDef, y) => {
    let x = 0;
    for (const [row, col, w, extra = ""] of rowDef) {
      const k = { row, col };
      const code = keymap[row]?.[col] ?? 0;
      const btn = makeKeyBtn(k, code, extra, opts);
      Object.assign(btn.style, {
        left: `calc(${x} * (100% / 16) + 2px)`,
        top: `calc(${y} * (100% / 6) + 2px)`,
        width: `calc(${w} * (100% / 16) - 4px)`,
        height: `calc((100% / 6) - 4px)`,
      });
      keysLayer.append(btn);
      x += w;
    }
  });
  mainWell.append(keysLayer);

  // --- Right control & display module ---
  const right = el("div", "neos-right");

  // 1. Diagonal dual-knob capsule + 3 vertical status LEDs
  const knobZone = el("div", "neos-knob-zone");
  knobZone.append(
    el("div", "neos-knob-bridge"),
    el("span", "neos-knob-tag vol", "音量"),
    el("span", "neos-knob-tag scr", "屏幕"),
  );
  const volK = { row: 6, col: 8, encoder: 0 };
  const scrK = { row: 5, col: 8, encoder: 1 };
  const volBtn = makeKeyBtn(volK, keymap[6]?.[8] ?? 0, "neos-knob vol-knob", opts);
  const scrBtn = makeKeyBtn(scrK, keymap[5]?.[8] ?? 0, "neos-knob scr-knob", opts);
  const leds = el("div", "neos-leds");
  leds.append(el("i"), el("i"), el("i"));
  knobZone.append(volBtn, scrBtn, leds);

  // 2. Recessed 3-key circular-dish media strip: (5,10), (6,9), (6,10)
  const mediaStrip = el("div", "neos-media-strip");
  for (const [row, col, cls] of [[5, 10, "m1"], [6, 9, "m2"], [6, 10, "m3"]]) {
    const k = { row, col };
    const code = keymap[row]?.[col] ?? 0;
    const d = describe(code);
    const glyph = MEDIA_GLYPHS[code] || d.label || "—";
    const btn = el("button", `kb-key neos-media ${cls}${opts.selected(k) ? " sel" : ""}${code === 1 ? " trns" : ""}${isSpecialCode(code) ? " special" : ""}`);
    btn.type = "button";
    btn.append(el("span", "media-disc", glyph));
    btn.title = `${d.name || d.label || "无"}  [${row},${col}]`;
    btn.onclick = () => opts.onKey(k, code);
    mediaStrip.append(btn);
  }

  // 3. Concentric round key (5,9) + magnetic NÉOS pill badge
  const midRow = el("div", "neos-mid-row");
  const roundK = { row: 5, col: 9 };
  const roundBtn = makeKeyBtn(roundK, keymap[5]?.[9] ?? 0, "neos-round", opts);
  const badge = el("div", "neos-badge", "NÉOS");
  badge.title = "磁吸金属铭牌（隐藏式 2.4G 接收器收纳仓）";
  midRow.append(roundBtn, badge);

  // 4. 4:3 LCD display bezel (shows live screen mirror when running; clicks through to Screen view)
  const lcd = el("button", "neos-lcd");
  lcd.type = "button";
  lcd.title = "点击前往「屏幕页面」配置 480×360 显示内容";
  const rState = S.status && S.status.runner;
  const live = rState && rState.state === "running" && rState.frames > 0 && S.mirrorSrc;
  const lcdImg = el("img");
  lcdImg.id = "kb-lcd-img";
  lcdImg.alt = "键盘屏幕预览";
  if (live) lcdImg.src = S.mirrorSrc;
  else lcdImg.classList.add("hidden");
  const lcdFallback = el("div", "neos-lcd-fallback");
  lcdFallback.append(document.createTextNode("NÉOS"), el("span", null, rState && rState.label ? rState.label : "480×360 屏幕"));
  lcd.append(lcdFallback, lcdImg, el("span", "neos-lcd-badge", "屏幕设置 →"));
  lcd.onclick = () => showView("screen");

  right.append(knobZone, mediaStrip, midRow, lcd);
  body.append(mainWell, right);
  chassis.append(body);
  stage.append(chassis);
  return stage;
}

function renderKeys() {
  const t = KB.target && KB.target.kind === "key" ? KB.target : null;
  const parts = [board({
    layer: KB.layer,
    selected: k => t && t.row === k.row && t.col === k.col,
    onKey: (k, code) => { KB.target = { kind: "key", row: k.row, col: k.col, code, encoder: k.encoder }; renderKb(); },
  })];
  if (t) {
    const knob = t.encoder != null ? ` · ${t.encoder === 1 ? "屏幕" : "音量"}旋钮按下` : "";
    const goKnob = t.encoder != null ? el("button", "pill ghost", "旋钮的转动 →") : null;
    if (goKnob) goKnob.onclick = () => showView("knobs");
    const picker = keyPicker({
      title: `${LAYER_NAMES[KB.layer]} · 键 ${t.row},${t.col}${knob}`, current: t.code,
      onClose: () => { KB.target = null; renderKb(); },
      onPick: code => writeKey(t, code),
    });
    if (goKnob) picker.querySelector(".kb-picker-head").insertBefore(goKnob, picker.querySelector(".kb-picker-head .round"));
    parts.push(picker);
  } else {
    const legend = el("div", "kb-legend");
    const item = (dotCls, text) => {
      const span = el("span", "kb-legend-item");
      if (dotCls) span.append(el("i", `kb-legend-dot ${dotCls}`));
      span.append(document.createTextNode(text));
      return span;
    };
    legend.append(
      item("sel", "点击任意按键即可改键"),
      item("special", "金色边框：宏 / 高级键"),
      item("", "▽：沿用下层"),
    );
    parts.push(legend);
  }
  return parts;
}

async function writeKey(t, code) {
  if (KB.busy) return;
  KB.busy = true;
  try {
    const d = await api("PUT", "/api/keyboard/via/key", { layer: KB.layer, row: t.row, col: t.col, keycode: code });
    KB.state.names[d.code] = d;
    KB.state.keymap[KB.layer][t.row][t.col] = d.code;
    if (t.encoder != null) KB.state.encoders[KB.layer][t.encoder].press = d.code;
    toast(`已写进键盘：${nameOf(d.code)}`);
    KB.target = null;
  } catch (e) { toast(errMessage(e), true); }
  KB.busy = false;
  renderKb();
}

// --- knobs: one place for both knobs, written into the keyboard or handled by the PC ------------------------
function knobCapabilities(status) {
  if (status.capabilities) return status.capabilities;
  const supported = !!status.pc_input;
  return { platform: window.neos?.platform, screen_turn: supported, screen_press: supported,
    volume_turns: supported, volume_press: supported, post_shortcut: supported, suppress_media: false };
}

function supportsGesture(caps, knob, gesture) {
  const press = knob === "screen" ? caps.screen_press : caps.volume_press;
  const turns = knob === "screen" ? caps.screen_turn : caps.volume_turns;
  if (gesture === "press") return press;
  return turns && (!gesture.startsWith("hold_") || press);
}

function knobNotes(caps) {
  const { config, status } = KB.knobs;
  const notes = [];
  const custom = (k, gs) => gs.some(g => config[k][g].action !== "default");
  if (caps.platform === "darwin" && status.hook_error) {
    notes.push(["warn", `旋钮监听未启动（${status.hook_error}）。屏幕旋钮仍可通过固件上报转动。`]);
  }
  if (!config.enabled) return notes;
  if (custom("screen", ["cw", "ccw", "hold_cw", "hold_ccw"])) {
    if (status.firmware_takeover === false)
      notes.push(["warn", "屏幕固件不支持接管旋钮转动（需要新版固件），屏幕旋钮转动的电脑端动作暂不生效。"]);
    else if (!status.connected)
      notes.push(["warn", "屏幕旋钮转动的电脑端动作由屏幕芯片转交：屏幕在显示时（「屏幕页面」→ 开始显示）才生效。"]);
  }
  if (custom("screen", ["cw", "ccw"]))
    notes.push(["", "屏幕旋钮转动交给电脑端后，屏幕不再随它翻页；想翻页可把某个动作设成“屏幕下一页/上一页”。"]);
  if (caps.platform === "darwin") {
    if (Object.values(config.volume).some(entry => entry.action !== "default") &&
        !status.via_enhanced?.active && !config.suppress_media && !status.suppress_media)
      notes.push(["", "macOS 默认非独占监听音量旋钮，自定义动作会与系统音量同时生效。可在下方启用 VIA 增强模式。"]);
  } else if (status.hook_error) notes.push(["warn", `电脑端接管没有启动：${status.hook_error}`]);
  return notes;
}

const VIA_SLOT_NAMES = { cw: "顺时针", ccw: "逆时针", press: "按下" };

async function changeViaMode(action, body) {
  if (KB.busy) return;
  KB.busy = true;
  renderKb();
  try {
    const result = await api("POST", `/api/keyboard/via/knob-enhance/${action}`, body);
    KB.knobs.status.via_enhanced = result;
    if (result.conflicts?.length)
      toast(`已保留手动修改的槽位：${result.conflicts.map(slot => VIA_SLOT_NAMES[slot]).join("、")}`, true);
    else toast(action === "enable" ? "已启用 VIA 增强模式" : "已还原原键码");
  } catch (e) { toast(errMessage(e), true); }
  finally {
    // A partial write may leave a pending journal even when the request failed.
    await Promise.all([loadKnobs(), loadKeyboard(true)]);
    KB.busy = false;
    renderKb();
  }
}

function viaEnhanceCard(caps) {
  const { config, status } = KB.knobs;
  const tx = status.via_enhanced;
  const recorded = tx?.active || ["pending", "conflict"].includes(tx?.status);
  const layer = recorded ? tx.layer : KB.layer;
  const layerName = `${LAYER_NAMES[layer] || "键盘层"}（${layer}）`;
  const card = el("section", "panel knob-enhance");
  card.append(el("h3", null, "VIA 增强旋钮模式"),
    el("p", "dim", "仅本机映射（零改写键盘，默认）。VIA 增强模式将音量旋钮转动写为F13 至 F20 中空闲的功能键，可一键还原。"));
  const options = el("div", "knob-options");
  const include = el("input");
  include.type = "checkbox";
  include.checked = !!tx?.include_press;
  include.disabled = recorded || !tx;
  const label = el("label");
  label.append(include, "同时为音量旋钮按下分配功能键");
  options.append(label);
  if (recorded) {
    const slots = tx.slots || [];
    const state = tx.active ? "已启用" : tx.status === "conflict" ? "有手动修改" : "等待还原";
    card.append(el("strong", null, `${layerName} · ${state}`));
    const diff = el("ul", "knob-diff");
    for (const slot of slots) {
      const item = el("li");
      item.append(el("span", null, slot.label || VIA_SLOT_NAMES[slot.slot]),
        el("span", null, `${slot.original_desc?.label || nameOf(slot.original)} → ${slot.sentinel_desc?.label || nameOf(slot.sentinel)}`));
      diff.append(item);
    }
    card.append(diff);
    const restore = el("button", "pill primary", "一键安全还原");
    restore.disabled = KB.busy;
    restore.onclick = () => changeViaMode("restore", {});
    options.append(restore);
    if (tx.status === "conflict") {
      const names = slots.map(slot => slot.label || VIA_SLOT_NAMES[slot.slot]).join("、");
      card.append(el("p", "note warn", `已保留手动修改的槽位：${names}。强制恢复会覆盖这些位置的当前键码。`));
      const force = el("button", "pill", "强制恢复原值");
      force.disabled = KB.busy;
      force.onclick = () => {
        if (confirm(`将 ${layerName} 的${names}覆盖为上方记录的原键码？`)) return changeViaMode("restore", { force: true });
      };
      options.append(force);
    }
  } else {
    const enable = el("button", "pill primary", `启用 VIA 增强模式（当前层：${layerName}）`);
    const missingHelper = caps.platform === "darwin" && !caps.helper_ready;
    enable.disabled = KB.busy || !tx || missingHelper;
    if (missingHelper) card.append(el("p", "dim", "启用需要 Neos75Helper，请先安装或构建 macOS 助手。"));
    if (!tx) card.append(el("p", "dim", "请更新本地服务以启用增强模式。"));
    enable.onclick = () => {
      const press = include.checked;
      const slots = [`为音量旋钮顺时针、逆时针${press ? "及按下" : ""}分配 F13 至 F20 中空闲的功能键。`];
      if (confirm([`写入${layerName}？`, ...slots, "其余按键、层和灯光保持原值。",
        "专用键会随键盘带到其他电脑。本机保存原键码，可在这里一键还原。"].join("\n")))
        return changeViaMode("enable", { layer, include_press: press });
    };
    options.append(enable);
  }
  card.append(options);
  if (caps.platform === "darwin") {
    const advanced = el("details", "knob-advanced");
    const toggle = el("input"); toggle.type = "checkbox"; toggle.checked = !!config.suppress_media;
    toggle.disabled = !caps.suppress_media && !toggle.checked;
    toggle.onchange = () => saveKnobConfig(c => { c.suppress_media = toggle.checked; });
    const control = el("label");
    control.append(toggle, "拦截系统媒体键");
    advanced.append(el("summary", null, "高级选项：实验性系统媒体键拦截"), control,
      el("p", "dim", "需要辅助功能授权，仅在本机拦截媒体键，不改写键盘映射。"));
    card.append(advanced);
  }
  return card;
}

function pcActionLabel(entry) {
  const a = KB.knobs.catalog.actions.find(x => x.id === entry.action);
  const label = a ? a.label : entry.action;
  if (entry.action === "keys") return `${label} ${entry.keys || ""}`;
  if (entry.action === "run") return `${label} ${(entry.target || "").split(/[\\/]/).pop()}`;
  return label;
}

function renderKnobs() {
  if (!KB.knobs) return el("div", "note warn", "没有读到电脑端旋钮设置（屏幕服务）");
  const { config, catalog, status } = KB.knobs;
  const caps = knobCapabilities(status);
  const pcInput = caps.screen_turn || caps.screen_press || caps.volume_turns || caps.volume_press;
  const s = KB.state;
  const parts = [];

  const master = el("div", "panel knob-master");
  const text = el("div");
  text.append(el("div", null, "电脑端动作"),
              el("div", "dim", "关闭后将恢复使用键盘当前层键值"));
  const sw = el("label", "switch");
  const input = el("input"); input.type = "checkbox"; input.disabled = !pcInput; input.checked = pcInput && config.enabled;
  input.setAttribute("aria-label", "电脑端动作");
  input.onchange = () => saveKnobConfig(c => { c.enabled = input.checked; });
  sw.append(input, el("i"));
  master.append(text, sw);
  parts.push(master);
  const notes = knobNotes(caps);
  if (notes.length) {
    const box = el("div", "knob-notes");
    box.append(...notes.map(([cls, t]) => el("div", `note ${cls}`, t)));
    if (caps.platform === "darwin" && status.hook_error) {
      const actions = el("div", "mac-states");
      actions.append(privacyButton("input_monitoring", "开启输入监控"), privacyButton("accessibility", "开启辅助功能"));
      box.append(actions);
    }
    parts.push(box);
  }
  if (caps.platform === "darwin" && !status.hook_error && typeof macProbe !== "undefined" && macProbe?.helperReady) {
    const missingInput = macProbe.permissions?.input_monitoring === false;
    const missingAx = macProbe.permissions?.accessibility === false;
    if (missingInput || missingAx) {
      const bar = el("div", "mac-ctx-bar");
      const copy = el("div", "mac-ctx-copy");
      const msg = missingInput && missingAx
        ? "开启「输入监控」与「辅助功能」后，可在 Mac 上自定义音量旋钮、按压手势及快捷键动作。"
        : missingInput
          ? "开启「输入监控」后，可识别音量旋钮旋转及双旋钮按下手势。"
          : "开启「辅助功能」后，旋钮动作可发送自定义快捷键。";
      copy.append(el("span", "mac-ctx-dot"), el("span", null, msg));
      const actions = el("div", "mac-ctx-actions");
      if (missingInput) actions.append(privacyButton("input_monitoring", "开启输入监控"));
      if (missingAx) actions.append(privacyButton("accessibility", "开启辅助功能"));
      bar.append(copy, actions);
      parts.push(bar);
    }
  }

  const cards = el("div", "knob-cards");
  for (const knob of catalog.knobs) {
    const enc = KNOB_ENCODER[knob.id];
    const card = el("div", "knob-card");
    card.append(el("h4", null, knob.label));
    for (const g of catalog.gestures) {
      const pc = config[knob.id][g.id];
      const supported = supportsGesture(caps, knob.id, g.id);
      const pcOn = supported && config.enabled && pc.action !== "default";
      const inKb = ["cw", "ccw", "press"].includes(g.id);
      const code = inKb ? s.encoders[KB.layer][enc][g.id] : null;
      const sel = KB.target && KB.target.kind === "knob" && KB.target.knob === knob.id && KB.target.gesture === g.id;
      const row = el("button", `gesture-row${sel ? " sel" : ""}`);
      row.disabled = !supported && !inKb;
      row.dataset.gesture = `${knob.id}.${g.id}`;
      let value, badge;
      if (pcOn) { value = pcActionLabel(pc); badge = ["pc", "电脑端"]; }
      else if (inKb) { value = nameOf(code); badge = ["kb", `键盘 · ${LAYER_NAMES[KB.layer]}`]; }
      else { value = "同普通转动"; badge = ["off", "未设置"]; }
      row.append(el("span", "g-name", g.label), el("span", "g-value", value), el("span", `badge ${badge[0]}`, badge[1]));
      row.onclick = () => {
        KB.target = sel ? null : { kind: "knob", knob: knob.id, gesture: g.id, tab: pcOn || !inKb ? "pc" : "kb" };
        renderKb();
      };
      card.append(row);
    }
    cards.append(card);
  }
  parts.push(cards);
  if (KB.target && KB.target.kind === "knob") parts.push(knobEditor());
  else parts.push(el("div", "dim kb-hint", "点击任意动作即可修改；「按住转动」仅支持电脑端动作。"));
  if (caps.platform === "darwin" || status.via_enhanced?.active || ["conflict", "pending"].includes(status.via_enhanced?.status)) {
    const tx = status.via_enhanced;
    const fold = el("details", "panel knob-enhance-fold");
    if (tx?.active || ["conflict", "pending"].includes(tx?.status)) fold.open = true;
    fold.append(el("summary", null, tx?.active ? "VIA 增强旋钮模式（已启用）" : "高级：VIA 增强旋钮模式（macOS）"), viaEnhanceCard(caps));
    parts.push(fold);
  }
  return parts;
}

function knobEditor() {
  const t = KB.target, { config, catalog } = KB.knobs;
  const knob = catalog.knobs.find(k => k.id === t.knob), gesture = catalog.gestures.find(g => g.id === t.gesture);
  const enc = KNOB_ENCODER[t.knob];
  const inKb = ["cw", "ccw", "press"].includes(t.gesture);
  const caps = knobCapabilities(KB.knobs.status);
  const supported = supportsGesture(caps, t.knob, t.gesture);
  const box = el("div", "knob-editor");
  const head = el("div", "kb-picker-head");
  head.append(el("span", "kb-picker-title", `${knob.label} · ${gesture.label}`));
  const seg = el("div", "seg");
  for (const [id, label] of [["kb", "写进键盘"], ["pc", "电脑端动作"]]) {
    const b = el("button", `pill${t.tab === id ? " active" : ""}`, label);
    b.disabled = id === "kb" ? !inKb : !supported;
    b.title = id === "kb" && !inKb ? "按住转动只能由电脑端处理" : "";
    b.onclick = () => { t.tab = id; renderKb(); };
    seg.append(b);
  }
  const close = el("button", "pill ghost round", "×");
  close.onclick = () => { KB.target = null; renderKb(); };
  head.append(seg, close);
  box.append(head);

  if (t.tab === "kb") {
    const pcOn = supported && config.enabled && config[t.knob][t.gesture].action !== "default";
    if (pcOn) box.append(el("div", "note warn", "这个动作现在由电脑端处理；选一个键写进键盘后，电脑端的设置会清除。"));
    box.append(keyPicker({
      title: `写进键盘（${LAYER_NAMES[KB.layer]}）`, current: KB.state.encoders[KB.layer][enc][t.gesture],
      onPick: code => writeKnobKey(t, enc, code),
    }));
    return box;
  }
  // PC-side action
  const entry = { ...config[t.knob][t.gesture] };
  const stock = catalog.default[`${t.knob}.${t.gesture}`] || "同普通转动";
  const form = el("div", "pc-form");
  const select = el("select", "field");
  const groups = [];
  for (const a of catalog.actions) {
    let g = groups.find(x => x.name === a.group);
    if (!g) groups.push(g = { name: a.group, items: [] });
    g.items.push(a);
  }
  for (const g of groups) {
    const og = document.createElement("optgroup");
    og.label = g.name;
    for (const a of g.items) {
      const o = el("option", null, a.id === "default" ? (inKb ? "不用电脑端（按键盘里的设置）" : `不设置（${stock}）`) : a.label);
      o.value = a.id;
      o.disabled = a.id === "keys" && !caps.post_shortcut;
      og.append(o);
    }
    select.append(og);
  }
  select.value = entry.action;
  const arg = el("div", "g-arg");
  const drawArg = () => {
    const needs = catalog.actions.find(a => a.id === select.value).needs;
    arg.replaceChildren();
    if (!needs) return;
    const input = el("input", "field");
    if (needs === "keys") {
      input.readOnly = true;
      input.placeholder = "点这里，然后按下组合键（Esc 取消）";
      input.value = entry.action === "keys" ? entry.keys || "" : "";
      input.onfocus = () => input.classList.add("recording");
      input.onblur = () => input.classList.remove("recording");
      input.onkeydown = e => {
        e.preventDefault(); e.stopPropagation();
        if (e.key === "Escape" && !e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey) { input.blur(); return; }
        const keys = shortcutFrom(e);
        if (!keys) return;
        input.value = keys;
        input.blur();
        saveKnobEntry(t, { action: "keys", keys });
      };
      arg.append(input);
    } else {
      input.placeholder = caps.platform === "darwin" ? "程序、文件或网址，例如 /Applications/Safari.app"
        : "程序、文件或网址，例如 https://… 或 C:/…/app.exe";
      input.value = entry.action === "run" ? entry.target || "" : "";
      input.onchange = () => input.value.trim() && saveKnobEntry(t, { action: "run", target: input.value.trim() });
      const pick = el("button", "pill", "选择…");
      pick.onclick = async () => {
        const file = await window.neos.pickFile([]);
        if (file) { input.value = file; saveKnobEntry(t, { action: "run", target: file }); }
      };
      arg.append(input, pick);
    }
    setTimeout(() => input.focus(), 0);
  };
  select.onchange = () => {
    const needs = catalog.actions.find(a => a.id === select.value).needs;
    if (needs) drawArg(); else saveKnobEntry(t, { action: select.value });
  };
  drawArg();
  form.append(select, arg);
  box.append(form, el("div", "dim kb-hint",
    "电脑端动作需要本应用在运行（可在「应用设置」里设为开机启动、关闭时隐藏到托盘）。快捷键：点输入框后直接按组合键。"));
  return box;
}

async function writeKnobKey(t, enc, code) {
  if (KB.busy) return;
  KB.busy = true;
  try {
    const d = await api("PUT", "/api/keyboard/via/knob", { layer: KB.layer, encoder: enc, gesture: t.gesture, keycode: code });
    KB.state.names[d.code] = d;
    KB.state.encoders[KB.layer][enc][t.gesture] = d.code;
    if (t.gesture === "press") {
      const [r, c] = enc === 0 ? [6, 8] : [5, 8];
      KB.state.keymap[KB.layer][r][c] = d.code;
    }
    if (KB.knobs.config[t.knob][t.gesture].action !== "default")
      await saveKnobConfig(c => { c[t.knob][t.gesture] = { action: "default" }; }, false);
    toast(`已写进键盘：${nameOf(d.code)}`);
    KB.target = null;
  } catch (e) { toast(errMessage(e), true); }
  KB.busy = false;
  renderKb();
}

async function saveKnobEntry(t, entry) {
  await saveKnobConfig(c => {
    c[t.knob][t.gesture] = entry;
    if (entry.action !== "default") c.enabled = true;
  });
}

async function saveKnobConfig(change, announce = true) {
  const config = structuredClone(KB.knobs.config);
  change(config);
  const data = await act(() => api("PUT", "/api/knobs", { config }), announce ? "已保存" : null);
  if (data) KB.knobs = data;
  renderKb();
}

function kbFlashGesture(e) {
  if (KB.view !== "knobs") return;
  const row = $(`.gesture-row[data-gesture="${e.knob}.${e.gesture}"]`);
  if (!row) return;
  row.classList.add("flash");
  clearTimeout(row.timer);
  row.timer = setTimeout(() => row.classList.remove("flash"), 500);
}

function kbKnobsChanged() {
  if (KB.view === "knobs") loadKnobs().then(renderKb);
}

// --- macros --------------------------------------------------------------------------------------------
function macroBytes(actions) {
  let n = 1;
  for (const a of actions) n += a.type === "delay" ? 3 + String(a.ms).length : a.type === "text" ? a.text.length : 3;
  return n;
}
function macroSummary(actions) {
  if (!actions.length) return "空";
  const parts = actions.slice(0, 6).map(a => a.type === "delay" ? `${a.ms}ms` : a.type === "text" ? `“${a.text}”`
    : `${a.type === "down" ? "↓" : a.type === "up" ? "↑" : ""}${describe(a.code).label}`);
  return parts.join(" ") + (actions.length > 6 ? " …" : "");
}

function renderMacros() {
  const s = KB.state;
  if (!s.macros) return el("div", "note warn", "键盘没有回应宏的读取。");
  KB.macroDraft = KB.macroDraft || structuredClone(s.macros);
  const draft = KB.macroDraft, sel = KB.macroSel;
  const dirty = JSON.stringify(draft) !== JSON.stringify(s.macros);
  const used = draft.reduce((n, m) => n + macroBytes(m), 0);

  const wrap = el("div", "macro-layout");
  const list = el("div", "macro-list");
  draft.forEach((m, n) => {
    const item = el("button", `macro-item${n === sel ? " active" : ""}`);
    const name = labelOfSlot("macros", n);
    const changed = JSON.stringify(m) !== JSON.stringify(s.macros[n]);
    item.append(el("div", "macro-title", `宏 ${n + 1}${name ? ` · ${name}` : ""}${changed ? " •" : ""}`),
                el("div", "dim macro-sum", macroSummary(m)));
    const bound = where(QK_MACRO + n);
    if (bound.length) item.append(el("div", "macro-bound", `在 ${bound.join("、")}`));
    item.onclick = () => { stopRecording(); KB.macroSel = n; KB.macroPick = null; renderKb(); };
    list.append(item);
  });

  const ed = el("div", "panel macro-editor");
  const actions = draft[sel];
  const head = el("div", "macro-head");
  const nameInput = el("input", "field macro-name");
  nameInput.placeholder = `宏 ${sel + 1} 的名字（只存在本机）`;
  nameInput.value = labelOfSlot("macros", sel);
  nameInput.onchange = () => saveLabel("macros", sel, nameInput.value);
  head.append(el("h3", null, `宏 ${sel + 1}`), nameInput);
  ed.append(head);

  const rows = el("div", "macro-rows");
  actions.forEach((a, i) => rows.append(macroRow(actions, a, i)));
  if (!actions.length) rows.append(el("div", "dim macro-empty", "还没有动作。点“录制”在键盘上按一遍，或用下面的按钮添加。"));
  ed.append(rows);
  if (KB.macroPick != null && actions[KB.macroPick]) {
    ed.append(keyPicker({
      title: `第 ${KB.macroPick + 1} 步的按键`, current: actions[KB.macroPick].code, basicOnly: true,
      onClose: () => { KB.macroPick = null; renderKb(); },
      onPick: code => { actions[KB.macroPick].code = code; KB.macroPick = null; renderKb(); },
    }));
  }

  const add = el("div", "macro-add");
  const rec = el("button", `pill${KB.recording ? " recording" : ""}`, KB.recording ? "■ 停止录制" : "● 录制");
  rec.onclick = () => (KB.recording ? stopRecording(true) : startRecording());
  const delays = el("label", "check");
  const dIn = el("input"); dIn.type = "checkbox"; dIn.checked = KB.recordDelays !== false;
  dIn.onchange = () => { KB.recordDelays = dIn.checked; };
  delays.append(dIn, el("span", null, "录下停顿"));
  const addKey = el("button", "pill", "+ 按键");
  addKey.onclick = () => { actions.push({ type: "tap", code: 0x04 }); KB.macroPick = actions.length - 1; renderKb(); };
  const addDelay = el("button", "pill", "+ 延时");
  addDelay.onclick = () => { actions.push({ type: "delay", ms: 100 }); renderKb(); };
  const addText = el("button", "pill", "+ 文字");
  addText.onclick = () => { actions.push({ type: "text", text: "" }); renderKb(); };
  const clear = el("button", "pill ghost", "清空");
  clear.onclick = () => { draft[sel] = []; KB.macroPick = null; renderKb(); };
  add.append(rec, delays, addKey, addDelay, addText, clear);
  ed.append(add);

  const foot = el("div", "macro-foot");
  const meter = el("div", "meter");
  const bar = el("i");
  bar.style.width = `${Math.min(100, used / s.macro_space.size * 100)}%`;
  meter.append(bar);
  meter.classList.toggle("over", used > s.macro_space.size);
  const save = el("button", "pill primary", "写进键盘");
  save.disabled = !dirty || used > s.macro_space.size;
  save.onclick = saveMacros;
  const revert = el("button", "pill ghost", "撤销修改");
  revert.disabled = !dirty;
  revert.onclick = () => { KB.macroDraft = null; KB.macroPick = null; renderKb(); };
  foot.append(el("span", "dim", `空间 ${used} / ${s.macro_space.size} 字节`), meter, revert, save);
  ed.append(foot);
  ed.append(el("div", "dim kb-hint", "文字仅支持英文与符号；点「写进键盘」保存全部 16 组宏。"));
  wrap.append(list, ed);
  return wrap;
}

function macroRow(actions, a, i) {
  const row = el("div", `macro-row${KB.macroPick === i ? " sel" : ""}`);
  row.append(el("span", "macro-step dim", String(i + 1)));
  const type = el("select", "field macro-type");
  for (const [id, label] of MACRO_TYPES) { const o = el("option", null, label); o.value = id; type.append(o); }
  type.value = a.type;
  type.onchange = () => {
    const t = type.value;
    actions[i] = t === "delay" ? { type: t, ms: 100 } : t === "text" ? { type: t, text: "" } : { type: t, code: a.code || 0x04 };
    renderKb();
  };
  row.append(type);
  if (a.type === "delay") {
    const ms = el("input", "field macro-val");
    ms.type = "number"; ms.min = 0; ms.max = 60000; ms.step = 10; ms.value = a.ms;
    ms.onchange = () => { a.ms = Math.max(0, Math.min(60000, Math.round(Number(ms.value) || 0))); renderKb(); };
    row.append(ms, el("span", "dim", "毫秒"));
  } else if (a.type === "text") {
    const tx = el("input", "field macro-val wide");
    tx.value = a.text; tx.placeholder = "要输入的文字（英文、数字、符号）";
    tx.onchange = () => {
      const v = tx.value.replace(/[^\x20-\x7e]/g, "");
      if (v !== tx.value) toast("只保留了英文字母、数字和符号", true);
      a.text = v; renderKb();
    };
    row.append(tx);
  } else {
    const k = el("button", "pill macro-key", describe(a.code).label);
    k.title = nameOf(a.code);
    k.onclick = () => { KB.macroPick = KB.macroPick === i ? null : i; renderKb(); };
    row.append(k);
  }
  const tools = el("span", "macro-tools");
  const up = el("button", "pill ghost round", "↑"); up.disabled = i === 0;
  up.onclick = () => { [actions[i - 1], actions[i]] = [actions[i], actions[i - 1]]; KB.macroPick = null; renderKb(); };
  const down = el("button", "pill ghost round", "↓"); down.disabled = i === actions.length - 1;
  down.onclick = () => { [actions[i + 1], actions[i]] = [actions[i], actions[i + 1]]; KB.macroPick = null; renderKb(); };
  const del = el("button", "pill ghost round", "×");
  del.onclick = () => { actions.splice(i, 1); KB.macroPick = null; renderKb(); };
  tools.append(up, down, del);
  row.append(tools);
  return row;
}

function startRecording() {
  const actions = KB.macroDraft[KB.macroSel];
  const rec = { actions: [], last: null, down: new Set() };
  const push = (type, code) => {
    const now = performance.now();
    if (KB.recordDelays !== false && rec.last != null) {
      const ms = Math.round((now - rec.last) / 10) * 10;
      if (ms >= 20) rec.actions.push({ type: "delay", ms });
    }
    rec.last = now;
    rec.actions.push({ type, code });
  };
  rec.keydown = e => {
    const code = HID[e.code];
    e.preventDefault(); e.stopPropagation();
    if (code == null || e.repeat || rec.down.has(code)) return;
    rec.down.add(code); push("down", code);
  };
  rec.keyup = e => {
    const code = HID[e.code];
    e.preventDefault(); e.stopPropagation();
    if (code == null || !rec.down.has(code)) return;
    rec.down.delete(code); push("up", code);
  };
  rec.target = actions;
  window.addEventListener("keydown", rec.keydown, true);
  window.addEventListener("keyup", rec.keyup, true);
  KB.recording = rec;
  KB.macroPick = null;
  if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
  toast("正在录制：在键盘上按一遍，完成后点“停止录制”");
  renderKb();
}

function stopRecording(apply = false) {
  const rec = KB.recording;
  if (!rec) return;
  window.removeEventListener("keydown", rec.keydown, true);
  window.removeEventListener("keyup", rec.keyup, true);
  KB.recording = null;
  if (apply) {
    for (const code of rec.down) rec.actions.push({ type: "up", code });   // keys still held: release them
    // a key pressed and released with nothing in between is one tap
    const out = [];
    for (const a of rec.actions) {
      const prev = out[out.length - 1];
      if (a.type === "up" && prev && prev.type === "down" && prev.code === a.code) prev.type = "tap";
      else out.push(a);
    }
    rec.target.push(...out);
    renderKb();
  }
}

async function saveMacros() {
  stopRecording(true);
  const r = await act(() => api("PUT", "/api/keyboard/via/macros", { macros: KB.macroDraft }), "宏已写进键盘");
  if (r) {
    KB.state.macros = r.macros;
    KB.state.macro_space = r.macro_space;
    KB.macroDraft = null;
  }
  renderKb();
}

async function saveLabel(kind, index, name) {
  const r = await act(() => api("PUT", "/api/keyboard/via/label", { kind, index, name }));
  if (r) { KB.state.labels = r; renderKb(); }
}

// --- advanced keys (Vial tap dance) ------------------------------------------------------------------
function renderAdvanced() {
  const s = KB.state;
  if (!s.tap_dances) return el("div", "note warn", "键盘没有回应高级键的读取。");
  KB.tdDraft = KB.tdDraft || structuredClone(s.tap_dances);
  const cards = el("div", "td-cards");
  KB.tdDraft.forEach((td, n) => {
    const orig = s.tap_dances[n];
    const dirty = JSON.stringify(td) !== JSON.stringify(orig);
    const card = el("div", `panel td-card${KB.tdTarget && KB.tdTarget.index === n ? " active" : ""}`);
    const head = el("div", "td-head");
    const name = el("input", "field td-name");
    name.placeholder = "名字（只存在本机）";
    name.value = labelOfSlot("tap_dances", n);
    name.onchange = () => saveLabel("tap_dances", n, name.value);
    head.append(el("h3", null, `高级键 ${n + 1}`), name);
    card.append(head);
    for (const [f, label] of TD_FIELDS) {
      const sel = KB.tdTarget && KB.tdTarget.index === n && KB.tdTarget.field === f;
      const row = el("div", `td-row${sel ? " sel" : ""}`);
      const b = el("button", "pill td-key", td[f] ? describe(td[f]).label : "—");
      b.title = td[f] ? nameOf(td[f]) : "未设置";
      b.onclick = () => { KB.tdTarget = sel ? null : { index: n, field: f }; renderKb(); };
      const x = el("button", "pill ghost round", "×");
      x.title = "清除";
      x.disabled = !td[f];
      x.onclick = () => { td[f] = 0; renderKb(); };
      row.append(el("span", "td-label", label), b, x);
      card.append(row);
    }
    const term = el("div", "td-row");
    const slider = el("input", "kb-slider"); slider.type = "range"; slider.min = 100; slider.max = 1000; slider.step = 10;
    slider.value = td.term || 200;
    const val = el("span", "td-term", `${td.term || 200} ms`);
    slider.oninput = () => { val.textContent = `${slider.value} ms`; };
    slider.onchange = () => { td.term = Number(slider.value); renderKb(); };
    term.append(el("span", "td-label", "判定时间"), slider, val);
    card.append(term);
    const bound = where(QK_TD + n);
    card.append(el("div", "dim td-bound", bound.length ? `已绑定：${bound.join("、")}` : "未绑定"));
    const foot = el("div", "td-foot");
    const revert = el("button", "pill ghost", "撤销");
    revert.disabled = !dirty;
    revert.onclick = () => { KB.tdDraft[n] = structuredClone(orig); renderKb(); };
    const save = el("button", "pill primary", "写进键盘");
    save.disabled = !dirty;
    save.onclick = () => saveTapDance(n);
    foot.append(revert, save);
    card.append(foot);
    cards.append(card);
  });
  const parts = [cards];
  if (KB.tdTarget) {
    const t = KB.tdTarget, td = KB.tdDraft[t.index];
    parts.push(keyPicker({
      title: `高级键 ${t.index + 1} · ${TD_FIELDS.find(f => f[0] === t.field)[1]}`, current: td[t.field], noTapDance: true,
      onClose: () => { KB.tdTarget = null; renderKb(); },
      onPick: code => { td[t.field] = code; if (!td.term) td.term = 200; KB.tdTarget = null; renderKb(); },
    }));
  }
  return parts;
}

async function saveTapDance(n) {
  const td = KB.tdDraft[n];
  const r = await act(() => api("PUT", "/api/keyboard/via/tapdance", { index: n, ...td, term: td.term || 200 }), `高级键 ${n + 1} 已写进键盘`);
  if (r) {
    Object.assign(KB.state.names, r.names || {});
    const { names, ...entry } = r;
    KB.state.tap_dances[n] = entry;
    KB.tdDraft[n] = structuredClone(entry);
  }
  renderKb();
}

// --- lighting --------------------------------------------------------------------------------------------
function renderLighting() {
  const L = KB.state.lighting;
  const effect = KB.catalog.effects.find(e => e.id === L.effect) || { speed: true, color: true };
  const panel = el("div", "panel");
  const grid = el("div", "effect-grid");
  for (const e of KB.catalog.effects) {
    const b = el("button", `effect${e.id === L.effect ? " active" : ""}`, e.name);
    b.onclick = () => setLight({ effect: e.id });
    grid.append(b);
  }
  panel.append(el("div", "section-label", "灯效"), grid);
  const form = el("div", "panel kb-form");
  form.append(row("亮度", slider(L.brightness, 0, 255, v => setLight({ brightness: v }))));
  if (effect.speed) form.append(row("速度", slider(L.speed, 0, 255, v => setLight({ speed: v }))));
  if (effect.color) {
    const hue = slider(L.hue, 0, 255, v => setLight({ hue: v }));
    hue.classList.add("hue");
    form.append(row("颜色", hue));
    form.append(row("饱和度", slider(L.saturation, 0, 255, v => setLight({ saturation: v }))));
    const sw = el("div", "kb-swatch");
    sw.style.background = `hsl(${L.hue / 255 * 360}, ${L.saturation / 255 * 100}%, 50%)`;
    form.append(row("", sw));
  } else {
    form.append(el("div", "dim kb-hint", "这个灯效自带颜色，不能调色。"));
  }
  return [panel, form];
}
function row(label, control, hint) {
  const r = el("div", "setting");
  const text = el("div");
  text.append(el("div", null, label));
  if (hint) text.append(el("div", "dim", hint));
  r.append(text, control);
  return r;
}
function slider(value, min, max, onchange) {
  const s = el("input", "kb-slider"); s.type = "range"; s.min = min; s.max = max; s.value = value;
  s.onchange = () => onchange(Number(s.value));
  return s;
}
async function setLight(changes) {
  const L = await act(() => api("PUT", "/api/keyboard/via/lighting", changes));
  if (L) { KB.state.lighting = L; renderKb(); }
}

// --- performance (the vendor's system settings) ------------------------------------------------------
const SYSTEM_HINTS = {
  5: "切到 macOS 后，Win/Alt 等按 Mac 习惯工作",
  1: "两次按键之间的最短间隔",
  2: "先发送：响应更快；先防抖：更不容易误触",
  7: "键盘无操作多久后进入休眠",
  9: "手靠近时唤醒键盘",
  4: "让电脑上的灯光软件控制键盘背光",
};
function renderPerformance() {
  const s = KB.state, panel = el("div", "panel narrow-panel");
  for (const item of KB.catalog.system) {
    let control;
    const save = async value => {
      const r = await act(() => api("PUT", "/api/keyboard/via/system", { item: item.item, value }), "已保存");
      if (r) { s.system[item.item] = r.value; renderKb(); }
    };
    if (item.options.length <= 4) {
      control = el("div", "seg");
      for (const o of item.options) {
        const b = el("button", `pill${s.system[item.item] === o.value ? " active" : ""}`, o.label);
        b.onclick = () => save(o.value);
        control.append(b);
      }
    } else {
      control = el("select", "field narrow-select");
      for (const o of item.options) { const op = el("option", null, o.label); op.value = o.value; control.append(op); }
      control.value = s.system[item.item];
      control.onchange = () => save(Number(control.value));
    }
    panel.append(row(item.label, control, SYSTEM_HINTS[item.item]));
  }
  return panel;
}

// --- device and backup -----------------------------------------------------------------------------------
function renderDevice() {
  const s = KB.state, st = S.status || {};
  const kbCard = el("div", "panel info-card");
  kbCard.append(el("h3", null, "键盘"));
  const facts = el("dl", "facts wide");
  const add = (k, v) => facts.append(el("dt", null, k), el("dd", null, v));
  add("连接", s.simulated ? "模拟键盘（不是你的键盘）" : LINK_NAMES[s.connection] || s.connection);
  add("电量", s.battery ? `${s.battery.percent}%${s.battery.charging ? " · 充电中" : ""}` : "—");
  add("协议", `VIA ${s.protocol} · Vial`);
  add("按键", `${s.layers} 层 · 矩阵 ${s.rows}×${s.cols} · 内置 Neos75 实物布局`);
  add("宏", s.macro_space ? `${s.macro_space.count} 个 · 已用 ${s.macro_space.used} / ${s.macro_space.size} 字节` : "—");
  add("高级键", s.tap_dances ? `${s.tap_dances.length} 个` : "—");
  add("固件版本", "键盘不提供读取（官方驱动也读不到）");
  kbCard.append(facts);

  const scCard = el("div", "panel info-card");
  scCard.append(el("h3", null, "屏幕"));
  const sf = el("dl", "facts wide");
  const d = st.device || {};
  const add2 = (k, v) => sf.append(el("dt", null, k), el("dd", null, v));
  const stockScreen = typeof isStockScreenStatus === "function" && isStockScreenStatus(st);
  const screenDiag = typeof diagnoseScreenIssue === "function" ? diagnoseScreenIssue(st) : null;
  const stateLabel = stockScreen
    ? "已连接（原厂固件，尚未解锁实时显示）"
    : ({ connected: "已连接", connecting: "连接中", absent: "没找到（2.4G/蓝牙下电脑看不到屏幕）", idle: "已释放", error: "通信异常" }[d.state] || d.state || "—");
  add2("状态", stateLabel);
  if (d.model) add2("型号", `${d.model}（屏幕硬件型号）`);
  if (d.build) add2("固件构建", d.build);
  if (d.error && !stockScreen) add2("异常信息", d.error);
  const fwUpgrade = typeof getFirmwareUpgradeInfo === "function"
    ? getFirmwareUpgradeInfo(st, S.fwProbe, S.info)
    : null;
  if (d.capabilities) {
    const c = d.capabilities;
    const patchNode = el("span", null, c.patch_version ? `第 ${c.patch_version} 版 · 协议 ${c.proto_version}` : d.realtime === false ? "原厂固件（未解锁实时显示）" : "—");
    if (fwUpgrade) {
      patchNode.append(el("span", "fw-inline-chip", `可升级至第 ${fwUpgrade.latestVersion} 版`));
    }
    sf.append(el("dt", null, "我们的补丁"), el("dd", null, ""));
    sf.lastElementChild.append(patchNode);
    const names = { knob: "旋钮事件", host_pages: "多页", telemetry: "键盘状态", region: "局部刷新", knob_takeover: "旋钮接管", test_knob: "电脑转旋钮" };
    add2("实时功能", Object.entries(names).filter(([k]) => c[k]).map(([, v]) => v).join("、") || "—");
  }
  scCard.append(sf);
  const scBtns = el("div", "empty-state-actions");
  scBtns.style.marginTop = "12px";
  const fwBtn = el(
    "button",
    fwUpgrade ? "pill fw-banner-cta" : "pill",
    fwUpgrade ? `一键升级至第 ${fwUpgrade.latestVersion} 版固件 →` : "屏幕固件刷写 / 恢复 →"
  );
  fwBtn.type = "button";
  fwBtn.onclick = () => (typeof jumpToFirmwareUpgrade === "function" ? jumpToFirmwareUpgrade() : showView("firmware"));
  const faqBtn = el("button", "pill ghost", "常见 Q&A 与排障");
  faqBtn.type = "button";
  faqBtn.onclick = () => { if (typeof openFaq === "function") openFaq(screenDiag ? screenDiag.faqId : "zg06"); };
  scBtns.append(fwBtn, faqBtn);
  scCard.append(scBtns);

  const bk = el("div", "panel info-card");
  bk.append(el("h3", null, "备份"));
  bk.append(el("p", "dim", s.backup
    ? `首次连接已自动备份按键、旋钮、灯光、性能、宏与高级键${s.backup_time ? `（${s.backup_time}）` : ""}。`
    : "首次连接键盘后将自动生成备份。"));
  const restore = el("button", "pill", "恢复到备份");
  restore.disabled = !s.backup;
  restore.onclick = async () => {
    if (!confirm("把按键、旋钮、灯光、性能设置、宏和高级键恢复到备份？")) return;
    const r = await act(() => api("POST", "/api/keyboard/via/restore"));
    if (r) { toast(`已恢复（${r.changed} 处改动）`); showKbView("device", true); }
  };
  bk.append(restore);
  const grid = el("div", "info-grid");
  grid.append(kbCard, scCard, bk);
  return grid;
}
