// Can PPMA's notifications reach the owner? (#908, #891)
//
// The operating system can hide an app's notifications (macOS: System Settings › Notifications;
// Windows: notification settings, Focus assist) and still tell the app it showed them: Electron
// fires `show` and the shell answers `/v1/notify` with "shown". Electron has no API that reports
// the setting, so the owner confirms it: the shell sends a test notification and the page asks
// "Did you see it?". The answer is kept in ~/.local/share/ppma-desktop/notify-check.json (0600,
// folder 0700), and the page and the tray offer the check again until the owner says yes.
//
// Plain node: no Electron here, so it is tested by tests/api/test_desktop_notifycheck.py.

"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const DEFAULT_FILE = process.env.PPMA_NOTIFY_CHECK_PATH
  || path.join(os.homedir(), ".local", "share", "ppma-desktop", "notify-check.json");

/** Where the owner fixes it: the system's notification settings, or null where there is no link. */
function settingsUrl(platform) {
  if (platform === "darwin") return "x-apple.systempreferences:com.apple.Notifications-Settings.extension";
  if (platform === "win32") return "ms-settings:notifications";
  return null;
}

const stamp = (value) => (typeof value === "string" && !Number.isNaN(Date.parse(value)) ? value : null);

function read(file) {
  try {
    const found = JSON.parse(fs.readFileSync(file, "utf8"));
    if (!found || typeof found !== "object") return {};
    return { confirmed_at: stamp(found.confirmed_at), denied_at: stamp(found.denied_at), tested_at: stamp(found.tested_at) };
  } catch {
    return {};
  }
}

function write(file, state) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const temp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temp, JSON.stringify(state), { mode: 0o600 });
  fs.renameSync(temp, file);
}

/** "ok" (the newest answer is yes), "off" (it is no) or "unknown" (never answered). */
function statusOf(state) {
  const yes = state.confirmed_at ? Date.parse(state.confirmed_at) : null;
  const no = state.denied_at ? Date.parse(state.denied_at) : null;
  if (yes === null && no === null) return "unknown";
  if (no === null) return "ok";
  if (yes === null) return "off";
  return yes >= no ? "ok" : "off";
}

/** The check, kept in `file`; `now()` gives the time (tests pass their own). */
function notifyCheck({ file = DEFAULT_FILE, now = () => new Date() } = {}) {
  return {
    status: () => statusOf(read(file)),
    /** A test notification was sent. */
    recordTest() {
      write(file, { ...read(file), tested_at: now().toISOString() });
    },
    /** The owner's answer to "Did you see it?"; returns the new status. */
    recordAnswer(seen) {
      const state = read(file);
      state[seen === true ? "confirmed_at" : "denied_at"] = now().toISOString();
      write(file, state);
      return statusOf(state);
    },
  };
}

module.exports = { notifyCheck, settingsUrl, statusOf };
