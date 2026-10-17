// PPMA desktop shell (ADR-0027). A thin Electron window around the GUI PPMA serves at /app/.
//
// - Attaches to a PPMA already listening on the configured port, or starts one as a sidecar.
// - Closing the window hides it; PPMA keeps running. Quit is explicit (tray / menu bar / Cmd-Q).
// - Starts its sidecar with `--auth strict` (ADR-0030) unless told otherwise (PPMA_AUTH / "auth").
// - Hands the owner token (PPMA_OWNER_TOKEN, else ~/.config/ppma/setup-token) to the page over IPC
//   only after a loopback server proves knowledge of that token with a fresh HMAC challenge.
//   A 200 on /app/ alone proves nothing. Old/unverified servers fail closed; PPMA_TRUST_ATTACHED=1
//   is an explicit development override, not a production default.
//   No Node in the page: contextIsolation + sandbox.
//
// Config: ~/.config/ppma/desktop.json (written by scripts/install.sh), overridden by env:
//   PPMA_BIN      path to the `ppma` command        (default: `ppma` on PATH, then ~/.local/bin)
//   PPMA_PORT     port PPMA listens on (loopback)   (default 8765)
//   PPMA_AGENT    agent for a sidecar it starts     ("agent"; claude-code, openai or fake)
//   PPMA_AGENT_MODEL  its model                     ("agent_model"; optional)
//   PPMA_AGENT_TRUST  its engine's trust level      ("agent_trust"; local, approved-cloud, cloud)
//   PPMA_AGENT_CLEAR  labels the engine may see     ("agent_clear"; e.g. "health,personal", or [])
//   PPMA_BACKUP_DIR   where the automatic backup goes ("backup_dir"; default
//                     ~/.local/share/ppma-backup, "none" turns it off; #461)
//   "path" in desktop.json: a directory put first on the sidecar's PATH (where `claude` is)
//   PPMA_AUTH     auth for a sidecar it starts      (default "strict"; "dev" for app development)
//   PPMA_TRUST_ATTACHED=1  hand the setup token to a PPMA this shell didn't start (development)

"use strict";

const { app, BrowserWindow, Menu, Tray, ipcMain, nativeImage, shell } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { rotatingLog } = require("./logfile");
const {
  authMode,
  desktopAgent,
  ownerToken,
  serveArgs,
  sidecarPath,
  staleLockReason,
  stopSidecar,
  verifyAttachedOwner,
} = require("./sidecar");

const CONFIG_DIR = path.join(os.homedir(), ".config", "ppma");
const config = readConfig();
const PORT = Number(process.env.PPMA_PORT || config.port || 8765);
const AGENT = desktopAgent(config, process.env);
const AGENT_MODEL = process.env.PPMA_AGENT_MODEL || config.agent_model || null;
const AGENT_TRUST = process.env.PPMA_AGENT_TRUST || config.agent_trust || null;
// An empty variable is unset, like the others; "none" (or [] in desktop.json) clears nothing.
const AGENT_CLEAR = process.env.PPMA_AGENT_CLEAR || config.agent_clear || null;
const BACKUP_DIR = process.env.PPMA_BACKUP_DIR || config.backup_dir || null;
const AUTH = authMode(config, process.env);
const ORIGIN = `http://127.0.0.1:${PORT}`;
const HOME_URL = `${ORIGIN}/app/`;

let win = null;
let tray = null;
let refreshTray = () => {}; // rebuilds the tray menu once it exists
let sidecar = null; // the PPMA process we started, if any
let quitting = false;
let stopping = null; // the sidecar's stop, once quitting started it

function readConfig() {
  try {
    return JSON.parse(fs.readFileSync(path.join(CONFIG_DIR, "desktop.json"), "utf8"));
  } catch {
    return {};
  }
}

function ppmaCommand() {
  if (process.env.PPMA_BIN) return process.env.PPMA_BIN;
  if (config.ppma && fs.existsSync(config.ppma)) return config.ppma;
  const local = path.join(os.homedir(), ".local", "bin", process.platform === "win32" ? "ppma.exe" : "ppma");
  return fs.existsSync(local) ? local : "ppma";
}

/** Resolves true when PPMA answers on its GUI route. */
function ppmaIsUp() {
  return new Promise((resolve) => {
    const request = http.get(HOME_URL, { timeout: 1500 }, (response) => {
      response.resume();
      resolve(response.statusCode === 200);
    });
    request.on("error", () => resolve(false));
    request.on("timeout", () => {
      request.destroy();
      resolve(false);
    });
  });
}

/** Resolves true when anything at all answers HTTP on the port. */
function portAnswers() {
  return new Promise((resolve) => {
    const request = http.get(`${ORIGIN}/`, { timeout: 1500 }, (response) => {
      response.resume();
      resolve(true);
    });
    request.on("error", () => resolve(false));
    request.on("timeout", () => {
      request.destroy();
      resolve(false);
    });
  });
}

async function ensurePpma() {
  if (await ppmaIsUp()) {
    // An HTTP 200 on /app/ is not evidence that an attached process is PPMA.
    // Fail at startup rather than presenting a GUI that can never Save/Test.
    const token = ownerToken(CONFIG_DIR, process.env);
    if (
      process.env.PPMA_TRUST_ATTACHED !== "1"
      && !(await verifyAttachedOwner(ORIGIN, token))
    ) {
      return {
        ok: false,
        reason: `PPMA is already running on port ${PORT}, but it appears to be an older or incompatible version. Quit the existing PPMA process and reopen the PPMA desktop app to finish updating.`,
      };
    }
    return { ok: true };
  }
  const logDir = app.getPath("logs");
  fs.mkdirSync(logDir, { recursive: true });
  const logPath = path.join(logDir, "ppma.log");
  if (await portAnswers()) {
    return {
      ok: false,
      logPath,
      reason: `Another program (or an older PPMA without the app) is using port ${PORT}. Stop it, or set "port" in ~/.config/ppma/desktop.json.`,
    };
  }
  const command = ppmaCommand();
  const args = serveArgs({
    port: PORT,
    auth: AUTH,
    agent: AGENT,
    agentModel: AGENT_MODEL,
    agentTrust: AGENT_TRUST,
    agentClear: AGENT_CLEAR,
    backupDir: BACKUP_DIR,
  });
  // The child's output comes through a pipe so this process can rotate the file (5 x 5 MB, #456).
  let log = null;
  try {
    log = rotatingLog(logPath);
    log.write(`\n--- ${new Date().toISOString()} starting: ${command} ${args.join(" ")}\n`);
    const env = { ...process.env, PATH: sidecarPath(os.homedir(), process.env.PATH, config.path) };
    sidecar = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"], env });
  } catch (error) {
    log?.close();
    return { ok: false, logPath, reason: String(error) };
  }
  let output = ""; // the last few KB, to explain an early exit
  for (const stream of [sidecar.stdout, sidecar.stderr]) {
    stream.on("data", (chunk) => {
      log.write(chunk);
      output = (output + chunk.toString("utf8")).slice(-4096);
    });
    stream.on("error", () => {}); // a torn-down pipe loses output; it must not crash the shell
  }
  let exited = null;
  sidecar.on("exit", () => {
    sidecar = null;
    refreshTray();
  });
  // Explain the exit on "close", not "exit": only then is the child's output fully read.
  sidecar.on("close", (code, signal) => {
    log.close();
    exited ??= staleLockReason(output, PORT) ?? `PPMA exited (${signal ?? code})`;
  });
  sidecar.on("error", (error) => {
    exited = `Couldn't start ${command}: ${error.message}`;
  });
  for (let i = 0; i < 60 && exited === null; i += 1) {
    if (await ppmaIsUp()) {
      const token = ownerToken(CONFIG_DIR, process.env);
      if (process.env.PPMA_TRUST_ATTACHED === "1" || await verifyAttachedOwner(ORIGIN, token)) {
        return { ok: true };
      }
      return {
        ok: false,
        logPath,
        reason: "PPMA needs an update before model settings can be used. Quit PPMA, update the installed PPMA service, and reopen the desktop app.",
      };
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return { ok: false, logPath, reason: exited ?? "PPMA didn't answer within 30 seconds" };
}

function createWindow() {
  win = new BrowserWindow({
    width: 1100,
    height: 780,
    minWidth: 420,
    minHeight: 520,
    title: "PPMA",
    show: false,
    backgroundColor: "#f6f3ec",
    titleBarStyle: process.platform === "darwin" ? "hiddenInset" : "default",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  });
  win.once("ready-to-show", () => win.show());
  // Stay on PPMA's origin; anything else opens in the user's browser.
  win.webContents.on("will-navigate", (event, url) => {
    if (!url.startsWith(ORIGIN + "/")) {
      event.preventDefault();
      if (/^https?:/.test(url)) shell.openExternal(url);
    }
  });
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/.test(url)) shell.openExternal(url);
    return { action: "deny" };
  });
  win.on("close", (event) => {
    if (!quitting) {
      event.preventDefault();
      win.hide();
    }
  });
  win.loadURL(HOME_URL);
}

const escapeHtml = (text) =>
  String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

/**
 * Explain a failed start in a small ordinary window, not a native alert: a modal alert blocks the
 * event loop on macOS, so a SIGTERM (uninstall, logout) could not stop the app while it showed.
 */
function showStartError(started) {
  quitting = true;
  const errorWindow = new BrowserWindow({
    width: 480,
    height: 260,
    resizable: false,
    title: "PPMA couldn't start",
    backgroundColor: "#f6f3ec",
    webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  const html = `<!doctype html><meta charset="utf-8"><title>PPMA couldn't start</title>
<style>body{font:14px/1.5 -apple-system,system-ui,sans-serif;margin:28px;color:#1f1d19;background:#f6f3ec}
h1{font:400 22px ui-serif,Georgia,serif;margin:0 0 10px}p{margin:0 0 10px}
code{font:12px ui-monospace,Menlo,monospace;color:#6f6a60;word-break:break-all}
@media (prefers-color-scheme:dark){body{background:#141512;color:#ece8de}code{color:#a19c90}}</style>
<h1>PPMA couldn't start.</h1><p>${escapeHtml(started.reason)}</p>
<p>Log: <code>${escapeHtml(started.logPath ?? "none")}</code></p><p>Close this window to quit.</p>`;
  errorWindow.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(html));
  errorWindow.webContents.on("will-navigate", (event) => event.preventDefault());
  errorWindow.on("closed", () => app.quit());
}

function showWindow() {
  if (!win) createWindow();
  else {
    win.show();
    win.focus();
  }
}

function createTray() {
  const icon = nativeImage.createFromPath(path.join(__dirname, "trayTemplate.png"));
  icon.setTemplateImage(true);
  tray = new Tray(icon);
  tray.setToolTip("PPMA");
  const refresh = () =>
    tray.setContextMenu(
      Menu.buildFromTemplate([
        { label: "Open PPMA", click: showWindow },
        { type: "separator" },
        { label: `Running on 127.0.0.1:${PORT}${sidecar ? ` (${AUTH} auth)` : " (attached)"}`, enabled: false },
        // Login items are a macOS/Windows API; Linux autostart (XDG) is not wired yet.
        process.platform !== "linux" && {
          label: "Open at login",
          type: "checkbox",
          checked: app.getLoginItemSettings().openAtLogin,
          click: (item) => {
            app.setLoginItemSettings({ openAtLogin: item.checked, args: ["--hidden"] });
            refresh();
          },
        },
        { type: "separator" },
        { label: "Quit PPMA", click: () => app.quit() },
      ].filter(Boolean)),
    );
  refreshTray = refresh;
  refresh();
  if (process.platform !== "darwin") tray.on("click", showWindow);
}

/**
 * Never hand the owner credential to an arbitrary process occupying the PPMA
 * port. An attached (or restarted) server must prove that it knows the same
 * secret first. PPMA_TRUST_ATTACHED is an explicit, insecure dev override.
 */
ipcMain.handle("ppma:setup-token", async (event) => {
  if (!event.senderFrame || !event.senderFrame.url.startsWith(ORIGIN + "/")) return null;
  const token = ownerToken(CONFIG_DIR, process.env);
  if (!token) return null;
  if (process.env.PPMA_TRUST_ATTACHED === "1") return token;
  return (await verifyAttachedOwner(ORIGIN, token)) ? token : null;
});

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.setName("PPMA");
  app.on("second-instance", showWindow);
  app.on("activate", showWindow);
  // Quit waits for the sidecar to stop (SIGKILL after a grace period), then quits for real.
  app.on("before-quit", (event) => {
    quitting = true;
    if (!sidecar) return;
    event.preventDefault();
    if (!stopping) {
      stopping = stopSidecar(sidecar).then(() => {
        sidecar = null;
        app.quit();
      });
    }
  });
  app.on("window-all-closed", () => {
    /* keep running in the tray */
  });
  // An uninstall or logout sends SIGTERM: stop the sidecar and exit.
  process.on("SIGTERM", () => {
    quitting = true;
    stopping = stopping ?? stopSidecar(sidecar);
    stopping.then(() => app.exit(0));
  });

  app.whenReady().then(async () => {
    createTray();
    const started = await ensurePpma();
    refreshTray(); // the sidecar (and its auth mode) is known only now
    if (!started.ok) {
      showStartError(started);
      return;
    }
    // Started at login: stay in the tray. (Electron 44 dropped openAsHidden/wasOpenedAsHidden;
    // macOS reports wasOpenedAtLogin, Windows passes the --hidden arg we registered.)
    const hidden = process.argv.includes("--hidden") || app.getLoginItemSettings().wasOpenedAtLogin === true;
    if (!hidden) createWindow();
  });
}
