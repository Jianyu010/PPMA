// Where the automatic backup goes, as the desktop app moves it (#464, ADR-0035 §2 point 6): plain
// functions, no Electron, so node can test them (tests/api/test_desktop_backup.py).
//
// - The owner picks a folder (another disk); the backup goes into a `ppma-backup` folder inside
//   it, never the folder itself: PPMA makes its backup root owner-only (0700), which must not
//   happen to a disk's root or a shared folder.
// - The choice is written to desktop.json's "backup_dir" (create-then-rename, the other keys
//   kept), and the shell restarts its sidecar with `--backup-dir`.
// - Same disk: a backup on the disk that holds PPMA's data does not survive that disk. Two paths
//   are on the same disk when their nearest existing directories share a device number. The
//   answer is unknown, never a guess from a folder on another disk, when a path's own directory
//   and its parent are both missing (an ejected volume's mount point), or when the path itself is
//   missing and sits right in a folder that holds mount points (`/Volumes/X`, `/mnt/X`,
//   `/media/<user>/X`): that folder is the boot disk's, whatever disk X was.

"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { t } = require("./i18n");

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

/** Folders whose entries are mount points (macOS, Linux, udisks): a missing entry is an ejected volume. */
function holdsMounts(folder) {
  const parent = path.dirname(folder);
  return ["/Volumes", "/mnt", "/media", "/run/media"].includes(folder) || parent === "/media" || parent === "/run/media";
}

/** The directory whose disk `target` is on: itself or its parent, else null (unknown). */
function diskOf(target, exists) {
  const resolved = path.resolve(target);
  const near = nearestExisting(resolved, exists);
  if (near === resolved) return near;
  return near === path.dirname(resolved) && !holdsMounts(near) ? near : null;
}

/** True/false when both paths' disks are known; null when either can't be read. */
function sameDisk(a, b, stat = fs.statSync, exists = fs.existsSync) {
  const [left, right] = [diskOf(a, exists), diskOf(b, exists)];
  if (left === null || right === null) return null;
  try {
    return stat(left).dev === stat(right).dev;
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
    return { ok: false, reason: t("PPMA_BACKUP_DIR is set, and it decides where the backup goes. Unset it to choose here.") };
  }
  const target = path.resolve(dir);
  const data = path.resolve(dataDir);
  if (within(target, data) || within(data, target)) {
    return { ok: false, reason: t("That folder is inside PPMA's data (or holds it). Choose a folder on another disk.") };
  }
  // Probe without creating anything: PPMA makes the folder when it starts with it.
  const existing = nearestExisting(target);
  try {
    // The target, or a file standing where one of its folders should be.
    if (!fs.statSync(existing).isDirectory()) {
      return { ok: false, reason: t("{path} exists and is not a folder.", { path: existing }) };
    }
    fs.accessSync(existing, fs.constants.W_OK);
  } catch (error) {
    return { ok: false, reason: t("PPMA can't write to {path}: {error}.", { path: existing, error: error.code ?? error.message }) };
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
    if (error.code !== "ENOENT") throw new Error(t("{file} could not be read ({error}); it was left as it is.", { file, error: error.message }));
  }
  if (config === null || typeof config !== "object" || Array.isArray(config)) {
    throw new Error(t("{file} is not a JSON object; it was left as it is.", { file }));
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

/** A restart's result, with a throw counted as a failed start. */
async function attempt(restart) {
  try {
    return await restart();
  } catch (error) {
    return { ok: false, reason: String(error?.message ?? error) };
  }
}

/**
 * Move the backup to `dir`: `write(dir)` (desktop.json and the shell's own state), then
 * `restart()`. If PPMA does not come back (a failed start or a throw), `write(previous)` and
 * `restart()` again, and remove `dir` if it is left empty (PPMA may have created it), so a failed
 * move leaves nothing behind; when the old folder could not be written back, PPMA restarts on
 * `dir`, so `dir` is kept. Resolves `{ ok: true }` or `{ ok: false, reason }`; never rejects
 * after the first write.
 */
async function applyMove({ dir, previous, write, restart, removeEmpty = (folder) => fs.rmdirSync(folder) }) {
  write(dir);
  const started = await attempt(restart);
  if (started.ok) return { ok: true };
  let putBack = true;
  let putBackError = null;
  try {
    write(previous);
  } catch (error) {
    putBack = false;
    putBackError = String(error.message ?? error);
  }
  const back = await attempt(restart);
  if (putBack) {
    try {
      removeEmpty(dir);
    } catch {
      /* not empty, or never created: leave it */
    }
  }
  const vars = { reason: started.reason, error: putBackError, again: back.reason };
  // Whole sentences per outcome, so a language can word each its own way (#1042).
  const reason = putBack
    ? back.ok
      ? t("PPMA didn't start with the new folder ({reason}); it is back on the old one.", vars)
      : t("PPMA didn't start with the new folder ({reason}); it is back on the old one. It didn't restart either: {again}", vars)
    : back.ok
      ? t("PPMA didn't start with the new folder ({reason}); and putting the old one back failed too ({error}).", vars)
      : t("PPMA didn't start with the new folder ({reason}); and putting the old one back failed too ({error}). It didn't restart either: {again}", vars);
  return { ok: false, reason };
}

module.exports = { BACKUP_FOLDER, applyMove, backupFolder, checkMove, nearestExisting, sameDisk, writeBackupDir };
