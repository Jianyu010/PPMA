// The only bridge between the page and the desktop shell. The page gets a platform name and,
// on request, the local setup token and the backup's disk and move (#464) and a picked folder (#663); nothing else from Node or
// Electron. A click on an inbox notification (#629) tells the page which feed item to show. The
// page can send a test notification and record whether the owner saw it (#908); the tray's
// "Check that PPMA can notify you…" sends the page to that check. The page reports the language
// the owner picked (#1042), so the shell's tray, notifications and windows speak it too. The page
// says when its first paint has settled, so the startup screen gives way to it then (#1146).

"use strict";

const { contextBridge, ipcRenderer } = require("electron");

// A click can arrive before the page has booted far enough to listen: keep the last one for it.
let openItem = null;
let waitingItem = null;
ipcRenderer.on("ppma:open-item", (_event, id) => {
  if (openItem) openItem(String(id));
  else waitingItem = String(id);
});
let openCheck = null;
let waitingCheck = false;
ipcRenderer.on("ppma:open-notify-check", () => {
  if (openCheck) openCheck();
  else waitingCheck = true;
});

contextBridge.exposeInMainWorld("ppmaShell", {
  platform: process.platform,
  setupToken: () => ipcRenderer.invoke("ppma:setup-token"),
  /** The owner's language pick ("en", "zh", or null to follow the system); the shell's language. */
  setLanguage: (code) => ipcRenderer.invoke("ppma:language", typeof code === "string" ? code : null),
  /** { same_disk: boolean|null, movable, reason } for the backup at `location`. */
  backupDisk: (location) => ipcRenderer.invoke("ppma:backup-disk", String(location ?? "")),
  /** Folder picker, desktop.json "backup_dir", sidecar restart: { ok, cancelled?, backup_dir?, reason? }. */
  moveBackup: () => ipcRenderer.invoke("ppma:move-backup"),
  /** Folder picker for a linked app's folders (#663): the chosen path, or null when cancelled. */
  pickFolder: () => ipcRenderer.invoke("ppma:pick-folder"),
  /** The first paint has settled: the startup screen may give way to this window. */
  pageReady: () => ipcRenderer.send("ppma:page-ready"),
  /** `callback(itemId)` when the person clicked the notification of that feed item. */
  onOpenItem: (callback) => {
    openItem = callback;
    if (waitingItem !== null) callback(waitingItem);
    waitingItem = null;
  },
  /** { status: "ok"|"off"|"unknown", platform, can_open_settings } (#908). */
  notifyCheck: () => ipcRenderer.invoke("ppma:notify-check"),
  /** Show one test notification: { shown }. */
  notifyTest: () => ipcRenderer.invoke("ppma:notify-test"),
  /** Record whether the owner saw it; the new check. */
  notifyAnswer: (seen) => ipcRenderer.invoke("ppma:notify-answer", seen === true),
  /** Open the system's notification settings: true when there is a place to open. */
  openNotifySettings: () => ipcRenderer.invoke("ppma:open-notify-settings"),
  /** `callback()` when the tray asked for the notification check. */
  onOpenNotifyCheck: (callback) => {
    openCheck = callback;
    if (waitingCheck) callback();
    waitingCheck = false;
  },
});
