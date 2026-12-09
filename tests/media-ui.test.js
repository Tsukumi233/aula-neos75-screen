"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");

test("Page 5 modal uses native <dialog> with modern-web-guidance rules and generalized media picker", () => {
  const html = fs.readFileSync(path.join(ROOT, "app", "renderer", "index.html"), "utf8");
  const css = fs.readFileSync(path.join(ROOT, "app", "renderer", "styles.css"), "utf8");
  const appJs = fs.readFileSync(path.join(ROOT, "app", "renderer", "app.js"), "utf8");
  const mainJs = fs.readFileSync(path.join(ROOT, "app", "main.js"), "utf8");
  const preloadJs = fs.readFileSync(path.join(ROOT, "app", "preload.js"), "utf8");

  // Native <dialog> contract: no redundant role="dialog" or aria-modal, has closedby + aria-labelledby + h1 + safe autofocus.
  const dlgMatch = html.match(/<dialog\b[^>]*id="page5-dialog"[^>]*>([\s\S]*?)<\/dialog>/);
  assert.ok(dlgMatch, "page5-dialog must exist as a native <dialog>");
  const dlgTag = dlgMatch[0].slice(0, dlgMatch[0].indexOf(">") + 1);
  assert.match(dlgTag, /closedby="any"/);
  assert.match(dlgTag, /aria-labelledby="p5-title"/);
  assert.doesNotMatch(dlgTag, /role="dialog"|aria-modal/);
  assert.match(dlgMatch[1], /<h1\s+id="p5-title">/);
  assert.match(dlgMatch[1], /id="p5-cancel"[^>]*autofocus/);
  assert.match(html, /id="d-save-page5"/);

  // CSS rules: overscroll containment on dialog:modal & dialog::backdrop, display scoped to [open].
  assert.match(css, /dialog:modal\s*\{[^}]*overscroll-behavior:\s*contain/);
  assert.match(css, /dialog::backdrop\s*\{[^}]*overflow:\s*hidden[^}]*overscroll-behavior:\s*contain/);
  assert.match(css, /dialog\.p5-dialog\[open\]\s*\{[^}]*display:\s*flex/);

  // JS behavior: showModal(), returnValue reset, light-dismiss fallback, media_upload SSE, generalized video picker.
  assert.match(appJs, /dlg\.showModal\(\)/);
  assert.match(appJs, /dlg\.returnValue\s*=\s*""/);
  assert.match(appJs, /closedBy["']\s+in\s+HTMLDialogElement\.prototype/);
  assert.match(appJs, /case\s+"media_upload":/);
  assert.match(appJs, /\/api\/screen\/page5/);
  assert.match(mainJs, /ipcMain\.handle\("pick-media"/);
  assert.match(preloadJs, /pickMedia:\s*\(\)\s*=>\s*ipcRenderer\.invoke\("pick-media"\)/);
});

test("neos_media built-in page declares generalized media formats and dynamic video/image playback", () => {
  const mediaHtml = fs.readFileSync(path.join(ROOT, "design", "neos", "neos_media.html"), "utf8");
  assert.match(mediaHtml, /name="neos75:title"\s+content="动图 \/ 视频"/);
  for (const ext of ["gif", "webp", "apng", "mp4", "webm", "mov"]) {
    assert.ok(mediaHtml.includes(`"${ext}"`), `neos_media.html should accept ${ext}`);
  }
  assert.match(mediaHtml, /document\.createElement\("video"\)/);
  assert.match(mediaHtml, /video\.playbackRate\s*=\s*speed/);
});
