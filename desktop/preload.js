// The only bridge between the page and the desktop shell. The page gets a platform name and,
// on request, the local setup token; nothing else from Node or Electron.

"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("ppmaShell", {
  platform: process.platform,
  setupToken: () => ipcRenderer.invoke("ppma:setup-token"),
});
