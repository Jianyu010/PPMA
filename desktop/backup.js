// Where the automatic backup goes, as the desktop app moves it (#464, ADR-0035 §2 point 6): plain
// functions, no Electron, so node can test them (tests/api/test_desktop_backup.py).
//
// - The owner picks a folder (another disk); the backup goes into a `ppma-backup` folder inside
//   it, never the folder itself: PPMA makes its backup root owner-only (0700), which must not
//   happen to a disk's root or a shared folder.
// - The choice is written to desktop.json's "backup_dir" (create-then-rename, the other keys
//   kept), and the shell restarts its sidecar with `--backup-dir`.
// - Same disk: a backup on the disk that holds PPMA's data does not survive that disk. Two paths
//   are on the same disk when their nearest existing directories share a device number.

"use strict";

const fs = require("node:fs");
const path = require("node:path");

const BACKUP_FOLDER = "ppma-backup";

/** The backup directory for a folder the owner picked. */
function backupFolder(chosen) {
  return path.join(path.resolve(chosen), BACKUP_FOLDER);
}

/** `target`, or the closest of its parents that exists (a backup dir PPMA has not created yet). */
function nearestExisting(target, exists = fs.existsSync) {
  let current = path.resolve(target);
  while (!exists(current)) {
    const parent = path.dirname(current);
    if (parent === current) return current;
    current = parent;
  }
  return current;
}

/** True/false when both paths' disks are known; null when either can't be read. */
function sameDisk(a, b, stat = fs.statSync) {
  try {
    return stat(nearestExisting(a)).dev === stat(nearestExisting(b)).dev;
  } catch {
    return null;
  }
}

const within = (child, parent) => {
  const relative = path.relative(parent, child);
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative));
};

/**
 * Whether the backup may move to `dir`: `{ ok: true }` or `{ ok: false, reason }` in words for
 * the owner. PPMA_BACKUP_DIR outranks desktop.json, so a move would not take effect while it is
 * set; a directory inside the data directory (or holding it) is refused by PPMA itself.
 */
function checkMove(dir, dataDir, env) {
  if (env.PPMA_BACKUP_DIR) {
    return { ok: false, reason: "PPMA_BACKUP_DIR is set, and it decides where the backup goes. Unset it to choose here." };
  }
  const target = path.resolve(dir);
  const data = path.resolve(dataDir);
  if (within(target, data) || within(data, target)) {
    return { ok: false, reason: "That folder is inside PPMA's data (or holds it). Choose a folder on another disk." };
  }
  try {
    fs.mkdirSync(target, { recursive: true, mode: 0o700 });
    fs.accessSync(target, fs.constants.W_OK);
  } catch (error) {
    return { ok: false, reason: `PPMA can't write to ${target}: ${error.code ?? error.message}.` };
  }
  return { ok: true };
}

/**
 * Set (or with `null`, remove) "backup_dir" in `<configDir>/desktop.json`, keeping every other
 * key. A file that isn't JSON is left alone (an error), never overwritten. `auth` is the mode the
 * sidecar runs with: written when the file has no "auth", since a desktop.json without one reads
 * as an old install's dev auth (sidecar.authMode), and moving the backup must not change auth.
 */
function writeBackupDir(configDir, dir, { auth } = {}) {
  const file = path.join(configDir, "desktop.json");
  let config = {};
  try {
    config = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch (error) {
    if (error.code !== "ENOENT") throw new Error(`${file} could not be read (${error.message}); it was left as it is.`);
  }
  if (dir === null) delete config.backup_dir;
  else config.backup_dir = dir;
  if (auth && config.auth === undefined) config.auth = auth;
  fs.mkdirSync(configDir, { recursive: true, mode: 0o700 });
  const temporary = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify(config, null, 2) + "\n", { mode: 0o600 });
  fs.renameSync(temporary, file);
  return config;
}

module.exports = { BACKUP_FOLDER, backupFolder, checkMove, nearestExisting, sameDisk, writeBackupDir };
