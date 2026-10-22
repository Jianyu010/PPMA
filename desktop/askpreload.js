// The only bridge between a question window (askpage.js) and the desktop shell: the person's
// answer, *Ask me later*, a dismissal (the × or the Escape key: PPMA will not ask it again,
// #1043), PPMA's explanation of the question, and that the person is writing an answer (so an
// unattended window is not closed for idle, #1043). Nothing else from Node or Electron (#621).

"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("ppmaAsk", {
  // Each resolves to {ok, error?} once the answer is delivered (#739): the window says "Sending…"
  // until then, "Received" when PPMA took it, and why not when it didn't.
  /** The choice at `index` (a button). */
  choose: (index) => ipcRenderer.invoke("ppma-ask:answer", { choice: Number(index) }),
  /** A typed answer. */
  text: (value) => ipcRenderer.invoke("ppma-ask:answer", { text: String(value ?? "") }),
  /** Not now: the question stays open and is asked again later. */
  later: () => ipcRenderer.invoke("ppma-ask:answer", { later: true }),
  /** Readable text: why PPMA is asking (the decision's explanation, or its one-line reason). */
  why: () => ipcRenderer.invoke("ppma-ask:why"),
  /** Not now, not ever: dismiss the question; PPMA will not ask it again (#1043). */
  dismiss: () => ipcRenderer.invoke("ppma-ask:answer", { dismiss: true }),
  /** The person is writing an answer: keep the window open past the unattended timeout. */
  activity: (draft) => ipcRenderer.invoke("ppma-ask:activity", draft !== false),
});
