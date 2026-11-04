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
//                     The app's Backup and export page can move it to another disk: a folder
//                     picker, then "backup_dir" in desktop.json and a sidecar restart (#464).
//   "path" in desktop.json: a directory put first on the sidecar's PATH (where `claude` is)
//   PPMA_AUTH     auth for a sidecar it starts      (default "strict"; "dev" for app development)
//   PPMA_TRUST_ATTACHED=1  hand the setup token to a PPMA this shell didn't start (development)
//   "install" in desktop.json: the channel, ref, version and commit the installer put here; the
//                 tray shows them and "Update" re-runs the bundled installer for that channel
//                 (ADR-0021 Amendment 4 point 6; update.js). When they differ from the build the
//                 shell last ran, it clears the window's HTTP and code caches first (#1079; guicache.js).
//
// Connectors' notifications and questions (#614, #621, ADR-0038): while the app runs, notices.js
// serves them on loopback; a notification is PPMA's own (clicking it opens PPMA) and a question
// opens a PPMA window (askpage.js) whose "Why?" reads the decision's explanation as the owner.
//
// PPMA's inbox (#629, ADR-0038 point 4): inbox.js reads /_local/feed as the owner and announces
// each new item once as a PPMA notification; a click opens the window at that item. A new open
// question also opens the question window, whose answer goes to the feed, and an answer in the
// feed closes it (#738, ADR-0038 Amendment 1). A connector's notice is in the feed too: both
// paths claim its command id (`claimOnce`), so it is shown once.
//
// Language (#1042): every word the shell writes itself goes through i18n.js's `t`, in the language
// the owner picked in the GUI (the page reports it at boot), else the system's.

"use strict";

const { app, BrowserWindow, Menu, Notification, Tray, dialog, ipcMain, nativeImage, session, shell } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { applyMove, backupFolder, checkMove, sameDisk, writeBackupDir } = require("./backup");
const { askPage, explainText } = require("./askpage");
const { buildStamp, clearSession, freshenGuiCache } = require("./guicache");
const { LANGUAGES, fromSystem, htmlLang, language, readPick, t, use, writePick } = require("./i18n");
const { rotatingLog } = require("./logfile");
const { missionEnv } = require("./missions");
const { startNotices } = require("./notices");
const { watchInbox } = require("./inbox");
const { watchAttention } = require("./attention");
const { notifyCheck, settingsUrl } = require("./notifycheck");
const { installInfo, updateEnv, updateLabel, versionLabel } = require("./update");
const {
  authMode,
  desktopAgent,
  ownerToken,
  parseConfig,
  portBusyReason,
  portHolder,
  serveArgs,
  sidecarPath,
  staleLockReason,
  stopSidecar,
  verifyAttachedOwner,
} = require("./sidecar");

const CONFIG_DIR = process.env.PPMA_CONFIG_DIR || path.join(os.homedir(), ".config", "ppma");
const config = readConfig();
const PORT = Number(process.env.PPMA_PORT || config.port || 8765);
const AGENT = desktopAgent(config, process.env);
const AGENT_MODEL = process.env.PPMA_AGENT_MODEL || config.agent_model || null;
const AGENT_TRUST = process.env.PPMA_AGENT_TRUST || config.agent_trust || null;
// An empty variable is unset, like the others; "none" (or [] in desktop.json) clears nothing.
const AGENT_CLEAR = process.env.PPMA_AGENT_CLEAR || config.agent_clear || null;
let backupDir = process.env.PPMA_BACKUP_DIR || config.backup_dir || null; // the page may move it
// The sidecar's data directory: PPMA's default path (ADR-0031); the backup's disk is compared to it.
const DATA_DIR = process.env.PPMA_DATA_DIR || path.join(os.homedir(), ".local", "share", "ppma");
const AUTH = authMode(config, process.env);
const ORIGIN = `http://127.0.0.1:${PORT}`;
const HOME_URL = `${ORIGIN}/app/`;
const INSTALL = installInfo(config);
// The colour app icon for windows and the Windows/Linux tray (#850): macOS takes the Dock icon from
// the bundle's .icns and recolours the black tray template; elsewhere neither happens. An app
// directory an older installer filled has no icon.png: keep Electron's icon and the template then.
const COLOUR_ICON = path.join(__dirname, "icon.png");
const APP_ICON = process.platform !== "darwin" && fs.existsSync(COLOUR_ICON) ? COLOUR_ICON : undefined;
const INSTALLER = path.join(__dirname, process.platform === "win32" ? "install.ps1" : "install.sh");

let win = null;
let splash = null;
let ppmaReady = false;
let startupFailed = false;
let pageSettled = null; // reveals the home window hidden behind the startup screen (#1146)
let tray = null;
let refreshTray = () => {}; // rebuilds the tray menu once it exists
const notifyState = notifyCheck(); // the owner's answer to "Did you see the test notification?" (#908)
let sidecar = null; // the PPMA process we started, if any
let backendAttached = false; // true when the running backend was not started by this shell
let quitting = false;
let stopping = null; // the sidecar's stop, once quitting started it
let notices = null; // the loopback service connectors hand notifications and questions to
let inbox = null; // the watcher that announces new feed items
let attention = null; // the watcher that announces the page's owner cards (#919)

function readConfig() {
  try {
    return parseConfig(fs.readFileSync(path.join(CONFIG_DIR, "desktop.json"), "utf8"));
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
        reason: t("PPMA is already running on port {port}, but it appears to be an older or incompatible version. Quit the existing PPMA process and reopen the PPMA desktop app to finish updating.", { port: PORT }),
      };
    }
    backendAttached = true;
    return { ok: true };
  }
  const logDir = app.getPath("logs");
  fs.mkdirSync(logDir, { recursive: true });
  const logPath = path.join(logDir, "ppma.log");
  if (await portAnswers()) {
    return {
      ok: false,
      logPath,
      reason: portBusyReason(PORT, await portHolder(PORT)),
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
    backupDir,
  });
  // The child's output comes through a pipe so this process can rotate the file (5 x 5 MB, #456).
  let log = null;
  try {
    log = rotatingLog(logPath);
    log.write(`\n--- ${new Date().toISOString()} starting: ${command} ${args.join(" ")}\n`);
    const env = missionEnv(config, { ...process.env, PATH: sidecarPath(os.homedir(), process.env.PATH, config.path) });
    sidecar = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"], env, windowsHide: true });
    backendAttached = false;
  } catch (error) {
    log?.close();
    return { ok: false, logPath, reason: String(error) };
  }
  const launched = sidecar; // old exit events must never clear a replacement sidecar
  let output = ""; // the last few KB, to explain an early exit
  for (const stream of [launched.stdout, launched.stderr]) {
    stream.on("data", (chunk) => {
      log.write(chunk);
      output = (output + chunk.toString("utf8")).slice(-4096);
    });
    stream.on("error", () => {}); // a torn-down pipe loses output; it must not crash the shell
  }
  let exited = null;
  launched.on("exit", (code, signal) => {
    if (sidecar === launched) {
      sidecar = null;
      refreshTray();
    }
    // Pipes a grandchild still holds would delay "close": don't wait the whole 30 s for it.
    setTimeout(() => {
      exited ??= t("PPMA exited ({code})", { code: signal ?? code });
    }, 1000);
  });
  // Explain the exit on "close", not "exit": only then is the child's output fully read.
  launched.on("close", (code, signal) => {
    log.close();
    exited ??= staleLockReason(output, PORT) ?? t("PPMA exited ({code})", { code: signal ?? code });
  });
  launched.on("error", (error) => {
    exited = t("Couldn't start {command}: {error}", { command, error: error.message });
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
        reason: t("PPMA needs an update before model settings can be used. Quit PPMA, update the installed PPMA service, and reopen the desktop app."),
      };
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return { ok: false, logPath, reason: exited ?? t("PPMA didn't answer within 30 seconds") };
}

function createWindow({ waitForPpma = !ppmaReady, behindStartup = false } = {}) {
  if (win && !win.isDestroyed()) return win;
  win = new BrowserWindow({
    width: 1100,
    height: 780,
    minWidth: 420,
    minHeight: 520,
    title: "PPMA",
    icon: APP_ICON,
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
  if (behindStartup) revealWhenSettled(win);
  else win.once("ready-to-show", () => win.show());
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
  if (waitForPpma) {
    win.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(
      `<!doctype html><html lang="${htmlLang()}"><meta charset=utf-8><title>PPMA</title><style>body{margin:0;display:grid;place-items:center;height:100vh;background:#171914;color:#f4f0e6;font:14px system-ui}main{text-align:center}h1{font:400 30px Georgia}p{color:#b9b8aa}</style><main><h1>PPMA</h1><p>${escapeHtml(t("Connecting to PPMA…"))}</p></main>`,
    ));
  } else {
    win.loadURL(HOME_URL);
  }
  return win;
}

function startupPage() {
  return `<!doctype html><html lang="${htmlLang()}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PPMA</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;overflow:hidden;
  color:#f4f0e6;background:#171914;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
.scene{position:relative;width:100%;height:100vh;display:grid;place-items:center;isolation:isolate}
.glow{position:absolute;width:260px;height:260px;border:1px solid #d1dfb233;border-radius:50%;
  box-shadow:0 0 90px #b5ca7920,inset 0 0 70px #b5ca7912;animation:breathe 3s ease-in-out infinite}
.glow:before,.glow:after{content:"";position:absolute;inset:24px;border:1px solid #d1dfb22b;border-radius:50%;animation:breathe 3s ease-in-out infinite reverse}
.glow:after{inset:50px;animation-delay:.5s}.mark{z-index:1;width:18px;height:18px;border-radius:50%;background:#bed18b;
  box-shadow:0 0 32px 10px #b5ca7950}.content{position:absolute;top:calc(50% + 150px);text-align:center;letter-spacing:.12em}
h1{font:400 25px/1.2 ui-serif,Georgia,serif;letter-spacing:.22em;margin:0 0 10px}.status{color:#b9b8aa;font-size:11px;letter-spacing:.16em}
@keyframes breathe{50%{transform:scale(1.06);opacity:.65}}
@media(prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important}}
</style><main class="scene"><div class="glow"></div><div class="mark"></div><div class="content"><h1>PPMA</h1><div class="status">${escapeHtml(t("A MOMENT, THEN WE BEGIN"))}</div></div></main>`;
}

function showStartup() {
  splash = new BrowserWindow({
    width: 640,
    height: 420,
    minWidth: 480,
    minHeight: 340,
    title: "PPMA",
    frame: false,
    resizable: false,
    show: false,
    icon: APP_ICON,
    backgroundColor: "#171914",
    webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  splash.webContents.on("will-navigate", (event) => event.preventDefault());
  splash.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  splash.on("closed", () => {
    const dismissedByUser = splash === splashWindow;
    if (dismissedByUser) splash = null;
    if (dismissedByUser && !quitting) showWindow();
  });
  const splashWindow = splash;
  splash.once("ready-to-show", () => splash?.show());
  splash.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(startupPage()));
}

function closeStartup() {
  const current = splash;
  splash = null;
  if (current && !current.isDestroyed()) current.close();
}

// The home page loads behind the startup screen, which stays until the page's first paint has
// settled (#1146): the page says so (ppma:page-ready), or the wait runs out.
const PAGE_SETTLE_MS = 8000;

function revealWhenSettled(target) {
  let timer;
  // Only the page's own load failing reveals early; a subframe or a cancelled load (-3) does not (#1161).
  const failed = (_event, errorCode, _description, _url, isMainFrame) => {
    if (isMainFrame && errorCode !== -3) reveal();
  };
  const reveal = () => {
    if (pageSettled !== reveal) return;
    pageSettled = null;
    clearTimeout(timer);
    if (!target.isDestroyed()) target.webContents.removeListener("did-fail-load", failed);
    // Quitting or a failed start owns the windows now: never show the home window over it (#1161).
    if (quitting || startupFailed) return;
    closeStartup();
    if (!target.isDestroyed()) {
      target.show();
      target.focus();
    }
  };
  pageSettled = reveal;
  // Armed now, not on did-finish-load: a load that stalls must not keep the splash up (#1150 F2).
  timer = setTimeout(reveal, PAGE_SETTLE_MS);
  target.webContents.on("did-fail-load", failed);
}

ipcMain.on("ppma:page-ready", (event) => {
  if (win && event.sender === win.webContents && fromPage(event)) pageSettled?.();
});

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
    title: t("PPMA couldn't start"),
    icon: APP_ICON,
    backgroundColor: "#f6f3ec",
    webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  const log = `<code>${escapeHtml(started.logPath ?? t("none"))}</code>`;
  const html = `<!doctype html><html lang="${htmlLang()}"><meta charset="utf-8"><title>${escapeHtml(t("PPMA couldn't start"))}</title>
<style>body{font:14px/1.5 -apple-system,system-ui,sans-serif;margin:28px;color:#1f1d19;background:#f6f3ec}
h1{font:400 22px ui-serif,Georgia,serif;margin:0 0 10px}p{margin:0 0 10px}
code{font:12px ui-monospace,Menlo,monospace;color:#6f6a60;word-break:break-all}
@media (prefers-color-scheme:dark){body{background:#141512;color:#ece8de}code{color:#a19c90}}</style>
<h1>${escapeHtml(t("PPMA couldn't start."))}</h1><p>${escapeHtml(started.reason)}</p>
<p>${escapeHtml(t("Log: {path}")).replace("{path}", () => log)}</p><p>${escapeHtml(t("Close this window to quit."))}</p>`;
  errorWindow.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(html));
  errorWindow.webContents.on("will-navigate", (event) => event.preventDefault());
  errorWindow.on("closed", () => app.quit());
}

function showWindow() {
  if (quitting || startupFailed) return; // no window shows or takes focus while quitting (#1174)
  if (!win || win.isDestroyed()) createWindow();
  else if (pageSettled) pageSettled(); // reveal now, once: no later pop-up or focus steal (#1150 F3)
  else {
    win.show();
    win.focus();
  }
}

function createTray() {
  let icon = nativeImage.createFromPath(APP_ICON ?? path.join(__dirname, "trayTemplate.png"));
  if (APP_ICON) icon = icon.resize({ width: 32, height: 32, quality: "best" });
  else icon.setTemplateImage(true);
  tray = new Tray(icon);
  tray.setToolTip("PPMA");
  const refresh = () =>
    tray.setContextMenu(
      Menu.buildFromTemplate([
        { label: t("Open PPMA"), click: showWindow },
        // Until the owner saw a test notification (#908): the OS may be hiding PPMA's notifications.
        notifyState.status() !== "ok" && { label: t("Check that PPMA can notify you…"), click: openNotifyCheck },
        { type: "separator" },
        {
          // Which backend answers is the flag's to say, not `sidecar`'s: that is null before the
          // shell spawns one, after it crashes and while a restart replaces it, none of which is
          // an attached backend (#2293 F3).
          label: backendAttached
            ? t("Running on 127.0.0.1:{port} (attached)", { port: PORT })
            : sidecar
              ? t("Running on 127.0.0.1:{port} ({auth} auth)", { port: PORT, auth: AUTH })
              : ppmaReady
                ? t("Not running on 127.0.0.1:{port}", { port: PORT })
                : t("Starting on 127.0.0.1:{port}…", { port: PORT }),
          enabled: false,
        },
        { label: versionLabel(INSTALL), enabled: false },
        {
          // Only for the PPMA this shell started: quitting the app does not stop an attached one,
          // which would keep running from the environment the installer replaces. A backend this
          // shell started but no longer runs is not its to replace either (#2293 F3).
          label: backendAttached
            ? t("Update (quit the attached PPMA first)")
            : !sidecar
              ? t("Update (PPMA is not running)")
              : updating ? t("Updating PPMA…") : updateLabel(INSTALL),
          enabled: !updating && !moving && !changingCliIsolation && sidecar !== null && fs.existsSync(INSTALLER),
          click: updatePpma,
        },
        process.platform === "win32" && {
          // The shell can restart only a backend it started; an attached one outlives the app by
          // design. Say why the item is disabled, as the Update item above does, instead of naming
          // an action that cannot take effect (#2292). During startup or restart, show a neutral
          // label: `attached` is maintained alongside `sidecar` to distinguish a backend the shell
          // did not start from the moments before/during spawning, and a backend it started that
          // is gone gets its own neutral label rather than one of the two actions (#2293 F1).
          label: !ppmaReady || restartingSidecar
            ? t("CLI isolation (starting…)")
            : backendAttached
              ? t("CLI isolation (quit the attached PPMA first)")
              : !sidecar
                ? t("CLI isolation (PPMA is not running)")
                : process.env.PPMA_AGENT_SANDBOX === "off"
                  ? t("Disable unisolated CLI (restart PPMA)")
                  : t("Allow unisolated CLI for this session…"),
          enabled: sidecar !== null && !restartingSidecar && !changingCliIsolation && !updating && !moving,
          click: toggleWindowsCliIsolation,
        },
        // Login items are a macOS/Windows API; Linux autostart (XDG) is not wired yet.
        process.platform !== "linux" && {
          label: t("Open at login"),
          type: "checkbox",
          checked: app.getLoginItemSettings().openAtLogin,
          click: (item) => {
            app.setLoginItemSettings({ openAtLogin: item.checked, args: ["--hidden"] });
            refresh();
          },
        },
        { type: "separator" },
        { label: t("Quit PPMA"), click: () => app.quit() },
      ].filter(Boolean)),
    );
  refreshTray = refresh;
  refresh();
  if (process.platform !== "darwin") tray.on("click", showWindow);
}

let updating = false;
let changingCliIsolation = false;

/** Windows has no supported CLI sandbox yet (#466). The override is memory-only. */
async function toggleWindowsCliIsolation() {
  if (process.platform !== "win32" || sidecar === null || updating || moving || changingCliIsolation) return;
  // Reserve the update/restart lock before the confirmation dialog awaits.
  changingCliIsolation = true;
  refreshTray();
  const enabling = process.env.PPMA_AGENT_SANDBOX !== "off";
  if (enabling) {
    const question = {
      type: "warning",
      buttons: [t("Cancel"), t("Allow for this session")],
      defaultId: 0,
      cancelId: 0,
      noLink: true,
      message: t("Run local model CLIs without process isolation?"),
      detail: t("On Windows, unisolated Claude Code, Codex and OpenCode can read PPMA's local token and data. Only allow trusted tools, prompts and files. This permission ends when PPMA quits."),
    };
    const currentWindow = win && !win.isDestroyed() ? win : null;
    let response;
    try {
      ({ response } = currentWindow
        ? await dialog.showMessageBox(currentWindow, question)
        : await dialog.showMessageBox(question));
    } catch {
      changingCliIsolation = false;
      refreshTray();
      return;
    }
    if (response !== 1) {
      changingCliIsolation = false;
      refreshTray();
      return;
    }
  }
  const previous = process.env.PPMA_AGENT_SANDBOX;
  const restore = () => {
    if (previous === undefined) delete process.env.PPMA_AGENT_SANDBOX;
    else process.env.PPMA_AGENT_SANDBOX = previous;
  };
  if (enabling) process.env.PPMA_AGENT_SANDBOX = "off";
  else delete process.env.PPMA_AGENT_SANDBOX;
  let applied = false;
  try {
    // A thrown restart is a failed restart too: the old backend may already be gone.
    let started;
    try {
      started = await restartSidecar();
    } catch (error) {
      started = { ok: false, reason: String(error?.message ?? error) };
    }
    if (!started.ok) {
      restore(); // do not retain temporary CLI permission after any restart failure
      let recovered;
      try {
        recovered = await restartSidecar(); // restore the previous backend, including on throw
      } catch (error) {
        recovered = { ok: false, reason: String(error?.message ?? error) };
      }
      await dialog.showMessageBox({
        type: "error",
        message: t("PPMA couldn't restart with the requested CLI isolation."),
        detail: recovered.ok
          ? String(started.reason ?? t("Unknown error"))
          : t("{reason} Previous settings could not be restarted; quit PPMA and retry. Do not assume the backend has stopped.", {
            reason: String(started.reason ?? t("Unknown error")),
          }),
      });
      return;
    }
    applied = true;
    if (win && !win.isDestroyed()) win.webContents.reload();
  } catch (error) {
    // A successful backend restart must keep its matching env setting even if the UI fails.
    const detail = String(error?.message ?? error);
    console.error("CLI isolation update could not finish:", detail);
    await dialog.showMessageBox({
      type: "error",
      message: applied
        ? t("PPMA changed CLI isolation, but couldn't refresh its window.")
        : t("PPMA couldn't show the CLI isolation result."),
      detail: applied
        ? t("The backend uses the requested isolation setting. {detail}", { detail })
        : t("Check the backend before retrying. {detail}", { detail }),
    }).catch(() => {});
  } finally {
    changingCliIsolation = false;
    refreshTray();
  }
}

/**
 * Update within the channel: re-run the installer this install came with, detached, so it
 * outlives the app. The installer quits PPMA (which stops the sidecar), replaces the `ppma`
 * command and the app, and opens PPMA again; data and settings stay. The script is fed on stdin
 * (as with `curl … | sh`), so the installer may replace the folder it lives in and no copy is
 * left behind. install.log holds the last update's output only.
 */
async function updatePpma() {
  if (updating || moving || changingCliIsolation || sidecar === null) return;
  updating = true; // before the dialog, so a second click cannot start a second installer
  const failed = (detail) => {
    updating = false;
    refreshTray();
    if (detail) dialog.showMessageBox({ type: "error", message: t("PPMA couldn't update."), detail }).catch(() => {});
  };
  let response;
  try {
    refreshTray();
    ({ response } = await dialog.showMessageBox({
      type: "question",
      buttons: [t("Update and restart"), t("Cancel")],
      defaultId: 0,
      cancelId: 1,
      message: updateLabel(INSTALL).replace("…", t("?")),
      detail: t("Installed: {version}.\nPPMA quits, installs, and opens again in a minute or two. Your data and settings are kept.", {
        version: versionLabel(INSTALL),
      }),
    }));
  } catch (error) {
    return failed(String(error?.message ?? error));
  }
  if (response !== 0) return failed(null);
  const logPath = path.join(app.getPath("logs"), "install.log");
  let script = null;
  let out = null;
  let updateDir = null;
  const cleanUpdateDir = () => {
    if (!updateDir) return;
    fs.rmSync(updateDir, { recursive: true, force: true });
    updateDir = null;
  };
  try {
    fs.mkdirSync(path.dirname(logPath), { recursive: true });
    if (process.platform === "win32") {
      // The installer replaces $ProgramDir, so neither the script nor cwd may be inside it.
      updateDir = fs.mkdtempSync(path.join(os.tmpdir(), "ppma-update-"));
      const updateInstaller = path.join(updateDir, "install.ps1");
      fs.copyFileSync(INSTALLER, updateInstaller);
    } else {
      script = fs.openSync(INSTALLER, "r");
    }
    out = fs.openSync(logPath, "w");
    const env = updateEnv(INSTALL, { ...process.env, PATH: sidecarPath(os.homedir(), process.env.PATH, config.path) });
    const updateCommand = process.platform === "win32" ? "powershell.exe" : "/bin/sh";
    const updateArgs = process.platform === "win32"
      ? ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path.join(updateDir, "install.ps1")]
      : ["-s"];
    const child = spawn(updateCommand, updateArgs, {
      detached: true,
      cwd: updateDir || undefined,
      stdio: [process.platform === "win32" ? "ignore" : script, out, out],
      windowsHide: true,
      env,
    });
    // Reached only if the installer ends without quitting the app; a non-zero exit is a failure.
    child.on("exit", (code) => {
      cleanUpdateDir();
      failed(code === 0 ? null : t("See {path}.", { path: logPath }));
    });
    child.on("error", (error) => {
      cleanUpdateDir();
      failed(String(error.message ?? error));
    });
    child.unref();
  } catch (error) {
    cleanUpdateDir();
    failed(String(error.message ?? error));
  } finally {
    for (const fd of [script, out]) if (fd !== null) fs.closeSync(fd);
  }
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

/** Only PPMA's own page (the main window on PPMA's origin) may ask the shell about the backup. */
const fromPage = (event) => Boolean(event.senderFrame && event.senderFrame.url.startsWith(ORIGIN + "/"));

// ------------------------------------------------------------------ language (#1042)

/** This computer's language, as the page's "Same as this computer" reads it. */
const systemLanguage = () => fromSystem([...(app.getPreferredSystemLanguages?.() ?? []), app.getLocale()]);

/** The page's pick ("en", "zh", or null to follow the system), kept for the next start. */
ipcMain.handle("ppma:language", (event, pick) => {
  if (!fromPage(event)) return null;
  const code = LANGUAGES.includes(pick) ? pick : null;
  try {
    writePick(code);
  } catch (error) {
    console.error(`The language choice was not saved: ${error?.message ?? error}`); // still applies now
  }
  use(code ?? systemLanguage());
  refreshTray();
  return language();
});

// ------------------------------------------------------------------ can PPMA notify you? (#908)

const checkView = () => ({
  status: notifyState.status(),
  platform: process.platform,
  can_open_settings: settingsUrl(process.platform) !== null,
});

ipcMain.handle("ppma:notify-check", (event) => (fromPage(event) ? checkView() : null));

ipcMain.handle("ppma:notify-test", (event) => {
  if (!fromPage(event)) return null;
  const shown = showNotice({ title: t("PPMA test notification"), body: t("If you can see this, PPMA can reach you."), kind: "update" });
  if (shown) notifyState.recordTest();
  return { shown };
});

ipcMain.handle("ppma:notify-answer", (event, seen) => {
  if (!fromPage(event)) return null;
  notifyState.recordAnswer(seen === true);
  refreshTray();
  return checkView();
});

ipcMain.handle("ppma:open-notify-settings", async (event) => {
  const url = settingsUrl(process.platform);
  if (!fromPage(event) || !url) return false;
  await shell.openExternal(url);
  return true;
});

/** Open the window at the notification check (the tray's item). */
function openNotifyCheck() {
  showWindow();
  if (!win || win.isDestroyed()) return; // PPMA failed to start: there is no window to open
  const send = () => win?.webContents.send("ppma:open-notify-check");
  if (win.webContents.isLoading()) win.webContents.once("did-finish-load", send);
  else send();
}

/** Only one operation may stop/spawn the sidecar at a time, including recovery paths. */
let restartingSidecar = false;

/** Stop the sidecar this shell started and start it again (with the current backupDir). */
async function restartSidecar() {
  if (restartingSidecar) {
    return { ok: false, reason: t("PPMA is already restarting.") };
  }
  restartingSidecar = true;
  try {
    // The disabled CLI item must say "starting…" for the seconds the backend is down, not keep
    // the pre-restart action label until an unrelated refresh replaces it (#2293 F5). Inside the
    // protected block, so a rebuild that throws cannot bypass the release below (#2293 F7).
    refreshTray();
    const old = sidecar;
    if (old) {
      await stopSidecar(old);
      if (sidecar === old) sidecar = null;
      // Do not reattach to the old server and mistake it for a fresh, isolated process.
      for (let i = 0; i < 10 && await portAnswers(); i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 200));
      }
      if (await portAnswers()) {
        return { ok: false, reason: t("The old PPMA backend is still using this port. Quit it before retrying.") };
      }
    }
    const started = await ensurePpma();
    return started;
  } finally {
    restartingSidecar = false;
    // The restart is over: show the state that is really there, not the "starting…" one (#2293 F5).
    // A rebuild that throws here must not turn a restart that finished into a reported failure
    // that makes the caller revert it (#2293 F9).
    try {
      refreshTray();
    } catch (error) {
      console.error(`The tray was not rebuilt: ${error?.message ?? error}`);
    }
  }
}

/**
 * Is the backup at `location` (what /_local/status says) on the disk PPMA's data is on? Known only
 * for the sidecar this shell started (DATA_DIR is its data directory; an attached PPMA may run
 * with another `--data-dir`), else null. `movable`: the page may offer to move it (nothing
 * outranks desktop.json, and the shell started this PPMA).
 */
ipcMain.handle("ppma:backup-disk", (event, location) => {
  if (!fromPage(event)) return null;
  return {
    same_disk: sidecar !== null && typeof location === "string" && location ? sameDisk(location, DATA_DIR) : null,
    movable: !process.env.PPMA_BACKUP_DIR && sidecar !== null,
    reason: process.env.PPMA_BACKUP_DIR
      ? t("PPMA_BACKUP_DIR is set, and it decides where the backup goes.")
      : sidecar === null
        ? t("This PPMA wasn't started by the desktop app, so the app can't restart it with a new backup folder.")
        : null,
  };
});

/**
 * A folder for a linked app to watch (#663: the code connector's repositories). Only the path
 * goes back to the page; whether it is a Git work tree is the connector's to say.
 */
ipcMain.handle("ppma:pick-folder", async (event) => {
  if (!fromPage(event)) return null;
  const picked = await dialog.showOpenDialog(win, {
    title: t("Add a repository"),
    message: t("Choose a Git repository's folder. PPMA watches it from now on."),
    buttonLabel: t("Watch"),
    properties: ["openDirectory"],
  });
  return picked.canceled || picked.filePaths.length === 0 ? null : picked.filePaths[0];
});

let moving = false;

/**
 * Pick a folder on another disk; the backup goes into its `ppma-backup` folder. Writes
 * desktop.json and restarts the sidecar; if PPMA does not come back with the new folder, the old
 * one is put back and PPMA restarted with it.
 */
ipcMain.handle("ppma:move-backup", async (event) => {
  if (!fromPage(event) || moving) return null;
  if (updating || changingCliIsolation || restartingSidecar) {
    return { ok: false, reason: t("PPMA is restarting or updating; retry the backup move afterwards.") };
  }
  if (process.env.PPMA_BACKUP_DIR || sidecar === null) {
    return { ok: false, reason: t("The desktop app can't move this PPMA's backup (see above).") };
  }
  moving = true;
  refreshTray();
  try {
    const picked = await dialog.showOpenDialog(win, {
      title: t("Back up PPMA to another disk"),
      message: t("Choose a folder on another disk. PPMA keeps its backup in a ppma-backup folder inside it."),
      buttonLabel: t("Back up here"),
      properties: ["openDirectory", "createDirectory"],
    });
    if (picked.canceled || picked.filePaths.length === 0) return { ok: false, cancelled: true };
    const dir = backupFolder(picked.filePaths[0]);
    const allowed = checkMove(dir, DATA_DIR, process.env);
    if (!allowed.ok) return { ok: false, reason: allowed.reason };
    const moved = await applyMove({
      dir,
      previous: config.backup_dir ?? null,
      write: (value) => {
        writeBackupDir(CONFIG_DIR, value, { auth: AUTH });
        config.backup_dir = value ?? undefined;
        backupDir = value;
      },
      restart: restartSidecar,
    });
    return moved.ok ? { ok: true, backup_dir: dir, same_disk: sameDisk(dir, DATA_DIR) } : moved;
  } catch (error) {
    return { ok: false, reason: String(error.message ?? error) };
  } finally {
    moving = false;
    refreshTray();
  }
});

// ------------------------------------------------------------------ connectors' notices (#614, #621)

const shownNotes = new Set(); // a Notification nobody references is collected and loses its click

/** Show a notification as PPMA's own; clicking it opens PPMA (`onClick`, else the window). */
function showNotice(notice, onClick = showWindow) {
  if (!Notification.isSupported()) return false;
  const note = new Notification({
    title: notice.title,
    subtitle: notice.subtitle ?? (notice.kind === "attention" ? t("Needs your attention") : undefined),
    body: notice.body,
  });
  shownNotes.add(note);
  note.on("click", () => {
    shownNotes.delete(note);
    onClick();
  });
  note.on("close", () => shownNotes.delete(note));
  note.show();
  return true;
}

// ------------------------------------------------------------------ PPMA's inbox (#629)

const claimed = new Set(); // command ids shown as a notification this run (feed or connector)
const MAX_CLAIMED = 2000;

/** True the first time `id` is shown on this computer this run (#738). */
function claimOnce(id) {
  if (claimed.has(id)) return false;
  claimed.add(id);
  if (claimed.size > MAX_CLAIMED) claimed.delete(claimed.values().next().value);
  return true;
}

/** Open the window at one feed item (the page scrolls to it); with no id, just the window. */
function openFeedItem(id) {
  showWindow();
  if (!win || win.isDestroyed()) return; // PPMA failed to start or is quitting: no window to open
  if (!id) return;
  const send = () => win?.webContents.send("ppma:open-item", id);
  if (win.webContents.isLoading()) win.webContents.once("did-finish-load", send);
  else send();
}

let attachedMisses = 0; // consecutive polls that found the attached backend gone (#2293 F4)

/**
 * Forget an attached backend that exited. It is not this shell's child, so no exit handler runs;
 * the labels would keep saying `(attached)` and advise quitting a PPMA that is already gone
 * (#2293 F4). Only a failed feed read probes the port, and one miss is that server restarting,
 * not evidence of its exit: two consecutive misses are.
 */
async function forgetAttachedBackendIfGone() {
  if (!backendAttached || sidecar) return; // our own child has an exit handler of its own
  if (await ppmaIsUp()) {
    attachedMisses = 0;
    return;
  }
  attachedMisses += 1;
  if (attachedMisses < 2) return;
  attachedMisses = 0;
  backendAttached = false;
  feedTrusted = false; // proving the owner again is cheap compared to acting on a dead one
  refreshTray();
}

/** The feed read the inbox watcher uses: it also keeps the attached-backend flag honest (#2293). */
async function readFeedWatchingBackend(space) {
  const feed = await readFeed(space);
  if (feed === null) {
    await forgetAttachedBackendIfGone();
    return feed;
  }
  // A good read breaks the streak: only consecutive misses are evidence (#2293 F8).
  attachedMisses = 0;
  if (!backendAttached && !sidecar) {
    // Forgetting is reversible: a backend answering this shell's reads while it owns no sidecar
    // is an attached one again, and only quitting the app would otherwise put the labels back
    // (#2293 F6). `ensurePpma` is the only other writer and runs only at startup or a restart.
    backendAttached = true;
    refreshTray();
  }
  return feed;
}

let feedTrusted = false; // the server proved it knows the owner token; checked again after a failure

/** The feed as the owner, or null when it cannot be read now (the watcher tries again). */
async function readFeed() {
  const token = ownerToken(CONFIG_DIR, process.env);
  if (!token) return null;
  if (!feedTrusted) {
    feedTrusted = process.env.PPMA_TRUST_ATTACHED === "1" || (await verifyAttachedOwner(ORIGIN, token));
    if (!feedTrusted) return null;
  }
  try {
    const headers = { Accept: "application/json", Authorization: `Bearer ${token}`, "X-PPMA-Setup-Token": token };
    const response = await fetch(`${ORIGIN}/_local/interruptions/poll`, {
      method: "POST",
      headers,
      signal: AbortSignal.timeout(5000),
    });
    if (response.ok) return await response.json();
    if (response.status === 404 || response.status === 405) {
      // An older PPMA (or a trust-attached one) has no budgeted poll route: read the plain
      // feed so notifications and question windows keep working, unbudgeted as before.
      const fallback = await fetch(`${ORIGIN}/_local/feed`, {
        headers,
        signal: AbortSignal.timeout(5000),
      });
      if (fallback.ok) return await fallback.json();
    }
  } catch {
    /* PPMA restarting, or not PPMA any more: prove it again before the next read */
  }
  feedTrusted = false;
  return null;
}

/** One /_local read as the owner for the page's owner cards (#919), or null when it cannot be read now. */
async function readLocal(where) {
  const token = ownerToken(CONFIG_DIR, process.env);
  if (!token || !feedTrusted) return null; // the feed reader proves the owner first
  try {
    const response = await fetch(`${ORIGIN}${where}`, {
      headers: { Accept: "application/json", Authorization: `Bearer ${token}`, "X-PPMA-Setup-Token": token },
      signal: AbortSignal.timeout(5000),
    });
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

/** Answer a feed question as the owner, as the page does; false when the feed refused it. */
async function answerFeed(space, id, body) {
  const token = ownerToken(CONFIG_DIR, process.env);
  if (!token || space !== "me" || !feedTrusted) return false;
  try {
    const response = await fetch(`${ORIGIN}/_local/feed/${encodeURIComponent(id)}/answer`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
        "X-PPMA-Setup-Token": token,
      },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(10000),
    });
    return response.ok; // 409: answered in the feed first; one answer per command
  } catch {
    return false;
  }
}

/** Dismiss a feed question as the owner, as the page does; false when the feed refused it (#1043). */
async function dismissFeed(space, id) {
  const token = ownerToken(CONFIG_DIR, process.env);
  if (!token || space !== "me" || !feedTrusted) return false;
  try {
    const response = await fetch(`${ORIGIN}/_local/feed/${encodeURIComponent(id)}/dismiss`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        "X-PPMA-Setup-Token": token,
      },
      signal: AbortSignal.timeout(10000),
    });
    return response.ok; // 409: closed in the feed first (answered, dismissed or expired)
  } catch {
    return false;
  }
}

const asking = new Map(); // webContents id -> { question, submit }
const RECEIVED_SHOWN_MS = 1200; // how long a window says "Received" before it closes (#739)

/**
 * Open a question window; resolves to {status, answer?, delivered?} once the person acts or it
 * closes. With `deliver(result)` (resolving true when PPMA took the answer), the window stays
 * open while the answer is delivered: it says "Received" and closes when it was taken, and says
 * why not, keeping its buttons, when it was not (#739). Without it, an answer closes the window.
 * `activity()` fires when the person interacts with the window (typed text), so an unattended
 * window with an answer being written in is not closed for idle (#1043).
 * A window the person closes is a dismissal (#1043): the OS close button means the same as the
 * page's ×, so both settle {status: "dismissed"}. Every other close is not one — the watcher's
 * abort (answered, dismissed or expired in the feed, idle, expiry), "Received", *Ask me later*
 * and the app quitting each settle their own status first, so the OS close only ever names an
 * unsettled window the person closed (or one the quitting app is closing: "closed").
 */
function showAsk(question, signal, deliver = null, activity = null) {
  return new Promise((resolve) => {
    const window = new BrowserWindow({
      width: 560,
      height: 480,
      minWidth: 380,
      minHeight: 300,
      title: question.title,
      show: false,
      icon: APP_ICON,
      backgroundColor: "#f6f3ec",
      webPreferences: {
        preload: path.join(__dirname, "askpreload.js"),
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
      },
    });
    const id = window.webContents.id;
    let settled = false;
    const settle = (result) => {
      if (settled) return;
      settled = true;
      asking.delete(id);
      resolve(result);
      if (!window.isDestroyed()) window.close();
    };
    let delivering = false;
    let taken = false; // PPMA took the person's answer: "Received" shows until the window closes
    let closedWhileDelivering = false; // the person closed it while the answer was on its way
    const submit = async (result) => {
      if (settled || delivering) return { ok: false, error: t("Already sent.") };
      if (!deliver || result.status !== "answered") {
        settle(result);
        return { ok: true };
      }
      delivering = true;
      try {
        taken = await deliver(result);
      } catch {
        taken = false;
      }
      delivering = false;
      // #1077 review F6: the window went while the answer was on its way. A taken answer is
      // delivered; one PPMA did not take goes back to the watcher, which retries it and reopens
      // the window while the question is still open, so the answer is not lost.
      if (closedWhileDelivering) {
        settle(taken ? { ...result, delivered: true } : result);
        return { ok: taken };
      }
      if (!taken) return { ok: false, error: t("PPMA did not take your answer: it may be restarting, or the question was answered in PPMA. Try again, or open PPMA.") };
      setTimeout(() => settle({ ...result, delivered: true }), RECEIVED_SHOWN_MS);
      return { ok: true };
    };
    asking.set(id, { question, submit, activity });
    signal.addEventListener("abort", () => settle({ status: "closed" }), { once: true });
    // #1043: this line only ever names a close nothing else settled: the person's (the OS close
    // button, a dismissal like the page's ×) or the quitting app's (not a dismissal). A close
    // while an answer is on its way or was just taken is no dismissal either (#1077 review F5).
    window.on("closed", () => {
      if (delivering && !quitting) {
        closedWhileDelivering = true; // submit settles once the answer is taken or refused
        return;
      }
      settle({ status: quitting || taken ? "closed" : "dismissed" });
    });
    window.webContents.on("will-navigate", (event) => event.preventDefault());
    window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    window.once("ready-to-show", () => {
      window.show();
      window.focus();
      app.focus({ steal: true });
    });
    window.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(askPage(question)));
  });
}

ipcMain.handle("ppma-ask:answer", async (event, answer) => {
  const open = asking.get(event.sender.id);
  if (!open || !answer || typeof answer !== "object") return { ok: false, error: t("This question is closed.") };
  const { question, submit } = open;
  if (answer.later === true) return submit({ status: "later" });
  if (answer.dismiss === true) return submit({ status: "dismissed" });
  if (Number.isInteger(answer.choice) && question.choices[answer.choice]) {
    return submit({ status: "answered", answer: question.choices[answer.choice].label });
  }
  if (question.freeText && typeof answer.text === "string" && answer.text.trim()) {
    return submit({ status: "answered", answer: answer.text.trim().slice(0, 4000) });
  }
  return { ok: false, error: t("That is not an answer this question takes.") };
});

ipcMain.handle("ppma-ask:activity", (event, draft) => {
  // #1043: the person is writing an answer; the watcher restarts its idle clock, and holds it
  // while unsent text is there (#1077 review F1).
  asking.get(event.sender.id)?.activity?.(draft !== false);
  return { ok: true };
});

/** Why the question was asked: PPMA's explanation of the decision, read as the owner. */
ipcMain.handle("ppma-ask:why", async (event) => {
  const open = asking.get(event.sender.id);
  const why = open?.question.why;
  if (!why) return explainText(null, null);
  if (why.decision_id) {
    const token = ownerToken(CONFIG_DIR, process.env);
    const trusted = token && (process.env.PPMA_TRUST_ATTACHED === "1" || (await verifyAttachedOwner(ORIGIN, token)));
    if (trusted) {
      try {
        const space = encodeURIComponent(why.space || "me");
        const response = await fetch(`${ORIGIN}/v0/spaces/${space}/decisions/${why.decision_id}/explain`, {
          headers: { Authorization: `Bearer ${token}` },
          signal: AbortSignal.timeout(5000),
        });
        if (response.ok) return explainText(await response.json(), why.rationale);
      } catch {
        /* fall back to the one-line reason */
      }
    }
  }
  return explainText(null, why.rationale);
});

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.setName("PPMA");
  app.on("second-instance", (_event, argv) => {
    if (argv.includes("--quit")) app.quit();
    else showWindow();
  });
  app.on("activate", showWindow);
  // Quit waits for the sidecar to stop (SIGKILL after a grace period), then quits for real.
  app.on("before-quit", (event) => {
    quitting = true;
    inbox?.stop();
    attention?.stop();
    if (notices) {
      notices.close().catch(() => {});
      notices = null;
    }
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
    inbox?.stop();
    attention?.stop();
    notices?.close().catch(() => {});
    stopping = stopping ?? stopSidecar(sidecar);
    stopping.then(() => app.exit(0));
  });

  app.whenReady().then(async () => {
    if (process.argv.includes("--quit")) {
      app.quit();
      return;
    }
    use(readPick() ?? systemLanguage()); // the tray speaks it before any window opens
    createTray();
    // A new install drops the old GUI's cached assets before any window loads /app/ (#1079).
    try {
      await freshenGuiCache({
        dir: app.getPath("userData"),
        stamp: buildStamp(config, app.getVersion()),
        clear: clearSession(session.defaultSession),
      });
    } catch (error) {
      console.error(`Could not clear the GUI cache: ${error?.message ?? error}`);
    }
    const hidden = process.argv.includes("--hidden") || app.getLoginItemSettings().wasOpenedAtLogin === true;
    if (!hidden) showStartup();
    const started = await ensurePpma();
    refreshTray(); // the sidecar (and its auth mode) is known only now
    if (!started.ok) {
      startupFailed = true;
      closeStartup();
      if (win && !win.isDestroyed()) win.destroy();
      win = null;
      showStartError(started);
      return;
    }
    ppmaReady = true;
    // The tray was built while the backend was still coming up, and a hidden start opens no
    // window whose page would rebuild it: nothing else would replace the neutral label (#2293 F2).
    refreshTray();
    try {
      notices = await startNotices({ notify: showNotice, ask: showAsk, claim: claimOnce, defer: (notice) => Boolean(notice.ref) && Notification.isSupported() });
    } catch (error) {
      // Connectors then use macOS's own dialogs; PPMA itself is unaffected.
      console.error(`Connector notices are off: ${error?.message ?? error}`);
    }
    // The feed (space `me`, the owner's) announced as PPMA notifications (#629, ADR-0038 point 4).
    // Its open questions also open the question window, answered through the feed (#738).
    inbox = watchInbox({
      read: readFeedWatchingBackend,
      announce: (notice) => (Notification.isSupported() ? showNotice(notice, () => openFeedItem(notice.itemId)) : false),
      // where notifications cannot show, claim nothing: the connector's own path still shows
      claim: (id) => Notification.isSupported() && claimOnce(id),
      ask: showAsk,
      answer: answerFeed,
      dismiss: dismissFeed,
      // #919: a reply to the owner's request is announced only while PPMA's window is not focused
      focused: () => Boolean(win && !win.isDestroyed() && win.isFocused()),
    });
    // The page's owner cards (missed events, imports to read again, things set aside) (#919).
    attention = watchAttention({
      read: readLocal,
      announce: (notice) => (Notification.isSupported() ? showNotice(notice, () => openFeedItem(notice.itemId)) : false),
    });
    // Started at login: stay in the tray. (Electron 44 dropped openAsHidden/wasOpenedAsHidden;
    // macOS reports wasOpenedAtLogin, Windows passes the --hidden arg we registered.)
    if (win && !win.isDestroyed()) {
      closeStartup();
      win.loadURL(HOME_URL);
    } else if (splash) createWindow({ behindStartup: true });
  }).catch((error) => {
    startupFailed = true;
    closeStartup();
    if (win && !win.isDestroyed()) win.destroy();
    win = null;
    showStartError({ reason: String(error) });
  });
}
