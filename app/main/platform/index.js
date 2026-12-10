"use strict";

const { createWindowsAdapter } = require("./win32");
const { createDarwinAdapter } = require("./darwin");

/** @param {NodeJS.Platform} platform @param {PlatformDeps} deps @returns {PlatformAdapter} */
function createPlatformAdapter(platform, deps) {
  return platform === "darwin" ? createDarwinAdapter(deps) : createWindowsAdapter(deps);
}

module.exports = { createPlatformAdapter };
