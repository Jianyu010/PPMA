"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("ppmaStartup", {
  skip: () => ipcRenderer.send("ppma-startup:skip"),
});
