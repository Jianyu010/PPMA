// The sidecar's log file, kept bounded (#456): plain node, no Electron, so node can test it
// (tests/api/test_desktop_logfile.py).
//
// The shell pipes the sidecar's stdout and stderr through a writer that appends to `ppma.log` and,
// before a write would take it past the size limit, renames it to `ppma.log.1` (shifting older
// files up to `ppma.log.<keep-1>` and deleting the oldest) and starts a fresh `ppma.log`. Only
// this process holds the file open, and it closes it before renaming, so rotation also works on
// Windows. A log already past the limit when the shell starts is rotated first.

"use strict";

const fs = require("node:fs");

const MAX_BYTES = 5 * 1024 * 1024;
const KEEP = 5; // ppma.log and ppma.log.1 … ppma.log.4

/** Shift `<logPath>.1 … .<keep-2>` up by one, drop the oldest, and move `logPath` to `.1`. */
function rotate(logPath, keep = KEEP) {
  fs.rmSync(`${logPath}.${keep - 1}`, { force: true });
  for (let i = keep - 2; i >= 1; i -= 1) {
    if (fs.existsSync(`${logPath}.${i}`)) fs.renameSync(`${logPath}.${i}`, `${logPath}.${i + 1}`);
  }
  if (fs.existsSync(logPath)) {
    if (keep > 1) fs.renameSync(logPath, `${logPath}.1`);
    else fs.rmSync(logPath, { force: true });
  }
}

/**
 * An append-only writer to `logPath` that rotates at `maxBytes`, keeping `keep` files in all.
 * `write` takes a string or Buffer; a single chunk larger than the limit is written whole to a
 * fresh file. Write errors are swallowed: a full disk must not take the shell down.
 */
function rotatingLog(logPath, { maxBytes = MAX_BYTES, keep = KEEP } = {}) {
  let fd = null;
  let size = 0;
  const open = () => {
    fd = fs.openSync(logPath, "a");
    size = fs.fstatSync(fd).size;
  };
  const close = () => {
    if (fd !== null) fs.closeSync(fd);
    fd = null;
  };
  open();
  if (size >= maxBytes) {
    close();
    rotate(logPath, keep);
    open();
  }
  return {
    write(chunk) {
      const data = typeof chunk === "string" ? Buffer.from(chunk) : chunk;
      try {
        if (fd === null) open();
        if (size > 0 && size + data.length > maxBytes) {
          close();
          rotate(logPath, keep);
          open();
        }
        fs.writeSync(fd, data);
        size += data.length;
      } catch {
        close(); // retried on the next write
      }
    },
    close() {
      try {
        close();
      } catch {
        fd = null;
      }
    },
  };
}

module.exports = { KEEP, MAX_BYTES, rotate, rotatingLog };
