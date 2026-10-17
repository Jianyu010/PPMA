// The only bridge between the page and the desktop shell. The page gets a platform name and,
// on request, the local setup token and the backup's disk and move (#464); nothing else from Node or
// Electron.

"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("ppmaShell", {
  platform: process.platform,
  setupToken: () => ipcRenderer.invoke("ppma:setup-token"),
  /** { same_disk: boolean|null, movable, reason } for the backup at `location`. */
  backupDisk: (location) => ipcRenderer.invoke("ppma:backup-disk", String(location ?? "")),
  /** Folder picker, desktop.json "backup_dir", sidecar restart: { ok, cancelled?, backup_dir?, reason? }. */
  moveBackup: () => ipcRenderer.invoke("ppma:move-backup"),
});
