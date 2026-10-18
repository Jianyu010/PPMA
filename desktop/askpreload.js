// The only bridge between a question window (askpage.js) and the desktop shell: the person's
// answer, *Ask me later*, and PPMA's explanation of the question. Nothing else from Node or
// Electron (#621).

"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("ppmaAsk", {
  /** The choice at `index` (a button). */
  choose: (index) => ipcRenderer.send("ppma-ask:answer", { choice: Number(index) }),
  /** A typed answer. */
  text: (value) => ipcRenderer.send("ppma-ask:answer", { text: String(value ?? "") }),
  /** Not now: the question stays open and is asked again later. */
  later: () => ipcRenderer.send("ppma-ask:answer", { later: true }),
  /** Readable text: why PPMA is asking (the decision's explanation, or its one-line reason). */
  why: () => ipcRenderer.invoke("ppma-ask:why"),
});
