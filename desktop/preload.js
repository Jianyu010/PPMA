// The only bridge between the page and the desktop shell. The page gets a platform name and,
// on request, the local setup token and the backup's disk and move (#464) and a picked folder (#663); nothing else from Node or
// Electron. A click on an inbox notification (#629) tells the page which feed item to show.

"use strict";

const { contextBridge, ipcRenderer } = require("electron");

// A click can arrive before the page has booted far enough to listen: keep the last one for it.
let openItem = null;
let waitingItem = null;
ipcRenderer.on("ppma:open-item", (_event, id) => {
  if (openItem) openItem(String(id));
  else waitingItem = String(id);
});

contextBridge.exposeInMainWorld("ppmaShell", {
  platform: process.platform,
  setupToken: () => ipcRenderer.invoke("ppma:setup-token"),
  /** { same_disk: boolean|null, movable, reason } for the backup at `location`. */
  backupDisk: (location) => ipcRenderer.invoke("ppma:backup-disk", String(location ?? "")),
  /** Folder picker, desktop.json "backup_dir", sidecar restart: { ok, cancelled?, backup_dir?, reason? }. */
  moveBackup: () => ipcRenderer.invoke("ppma:move-backup"),
  /** Folder picker for a linked app's folders (#663): the chosen path, or null when cancelled. */
  pickFolder: () => ipcRenderer.invoke("ppma:pick-folder"),
  /** `callback(itemId)` when the person clicked the notification of that feed item. */
  onOpenItem: (callback) => {
    openItem = callback;
    if (waitingItem !== null) callback(waitingItem);
    waitingItem = null;
  },
});
