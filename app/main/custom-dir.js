// Keeps user-authored custom HTML pages outside the install folder (under <dataDir>/design/custom)
// on packaged Windows and macOS builds, so upgrades and reinstalls never wipe user pages.
// Sibling links (NTFS junctions on Windows, symlinks on macOS) point ../neos, ../widgets,
// ../official, and ../vendor back at the app's bundled resources/design directories.
"use strict";

const SIBLINGS = ["neos", "widgets", "official", "vendor"];

/**
 * Strip Windows extended-length prefix and resolve a symlink/junction target for comparison.
 * @param {string} raw
 * @param {string} baseDir
 * @param {typeof import("path")} pathMod
 * @param {boolean} isWin
 */
function normalizeTarget(raw, baseDir, pathMod, isWin) {
  let s = String(raw || "");
  if (isWin) {
    if (s.startsWith("\\\\?\\UNC\\")) s = "\\\\" + s.slice(8);
    else if (s.startsWith("\\\\?\\")) s = s.slice(4);
  }
  const resolved = pathMod.resolve(baseDir, s);
  return isWin ? resolved.toLowerCase() : resolved;
}

/**
 * @param {string} a
 * @param {string} b
 * @param {typeof import("path")} pathMod
 * @param {boolean} isWin
 */
function samePath(a, b, pathMod, isWin) {
  const ra = pathMod.resolve(a);
  const rb = pathMod.resolve(b);
  return isWin ? ra.toLowerCase() === rb.toLowerCase() : ra === rb;
}

/**
 * Prepare `<dataDir>/design/custom` with sibling links to `<resourcesRoot>/design/{neos,widgets,official,vendor}`
 * and copy bundled starter files (e.g. README.md) without overwriting existing user files.
 * @param {{
 *   dataDir: string,
 *   resourcesRoot: string,
 *   platform?: string,
 *   fs?: typeof import("fs"),
 *   path?: typeof import("path"),
 * }} opts
 * @returns {string}
 */
function ensurePackagedCustomDir({
  dataDir,
  resourcesRoot,
  platform = process.platform,
  fs = require("fs"),
  path = require("path"),
}) {
  const isWin = platform === "win32";
  const design = path.join(dataDir, "design");
  const bundled = path.join(resourcesRoot, "design");
  const custom = path.join(design, "custom");

  fs.mkdirSync(design, { recursive: true });
  fs.mkdirSync(custom, { recursive: true });

  for (const name of SIBLINGS) {
    const link = path.join(design, name);
    const target = path.resolve(bundled, name);
    if (!fs.existsSync(target) || samePath(link, target, path, isWin)) continue;

    const existing = fs.lstatSync(link, { throwIfNoEntry: false });
    if (existing) {
      if (!existing.isSymbolicLink()) continue;
      let matches = false;
      try {
        matches = normalizeTarget(fs.readlinkSync(link), design, path, isWin)
          === normalizeTarget(target, design, path, isWin);
      } catch {
        matches = false;
      }
      if (matches) continue;
      try {
        fs.unlinkSync(link);
      } catch {
        try { fs.rmdirSync(link); } catch { continue; }
      }
    }
    try {
      fs.symlinkSync(target, link, isWin ? "junction" : "dir");
    } catch {
      // Non-NTFS volumes (e.g. FAT32/exFAT) may not support junctions; keep startup resilient.
    }
  }

  const bundledCustom = path.join(bundled, "custom");
  if (fs.existsSync(bundledCustom) && !samePath(bundledCustom, custom, path, isWin)) {
    fs.cpSync(bundledCustom, custom, { recursive: true, force: false, errorOnExist: false });
  }
  return custom;
}

module.exports = {
  SIBLINGS,
  ensurePackagedCustomDir,
};
