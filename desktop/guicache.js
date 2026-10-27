// A new install never shows the old GUI (#1079). Plain node, no Electron: tested by
// tests/api/test_desktop_guicache.py.
//
// The window's HTTP cache and V8 code cache live in the shell's userData (`Cache`, `Code Cache`)
// and survive a reinstall, so after an update the window could keep running the old /app/ assets
// while the tray showed the new version. The shell records the build it last ran in
// userData/gui-build.json; when the installed build differs it clears both caches before the
// window first loads /app/. The server also sends /app/ with `Cache-Control: no-cache` (api/gui.py),
// so a cached asset is always revalidated; clearing here also drops what an older server cached
// without that header.

"use strict";

const fs = require("node:fs");
const path = require("node:path");

const STAMP_FILE = "gui-build.json";

/** What identifies the installed build: the shell's version and the installer's record. */
function buildStamp(config, appVersion) {
  const install = config && typeof config.install === "object" && config.install !== null ? config.install : {};
  const text = (value) => (typeof value === "string" && value ? value : null);
  // installed_at changes on every reinstall, so a reinstall of the same commit (a local checkout
  // with uncommitted changes) also counts as a new build.
  return {
    app: text(appVersion),
    version: text(install.version),
    commit: text(install.commit),
    installed_at: text(install.installed_at),
  };
}

function readStamp(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

function sameStamp(a, b) {
  if (!a || typeof a !== "object") return false;
  return ["app", "version", "commit", "installed_at"].every((key) => (a[key] ?? null) === (b[key] ?? null));
}

/**
 * Clears the GUI caches when `stamp` differs from the one recorded in `dir`, then records it.
 * `clear` is an async function that clears them (the session's cache and code caches). Returns
 * true when it cleared. A failed clear leaves the old stamp, so the next start tries again.
 */
async function freshenGuiCache({ dir, stamp, clear }) {
  const file = path.join(dir, STAMP_FILE);
  if (sameStamp(readStamp(file), stamp)) return false;
  await clear();
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(file, JSON.stringify(stamp, null, 2) + "\n");
  return true;
}

/** The clear for Electron's default session: HTTP cache and V8 code cache. */
function clearSession(session) {
  return async () => {
    await session.clearCache();
    await session.clearCodeCaches({});
  };
}

module.exports = { STAMP_FILE, buildStamp, clearSession, freshenGuiCache };
