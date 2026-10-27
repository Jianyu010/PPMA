// How the shell starts PPMA and finds the owner token: plain functions, no Electron, so node can
// test them (tests/api/test_gui_auth.py).
//
// - A new install's sidecar runs `ppma serve --auth strict` (ADR-0030): the GUI is the owner, and
//   an app needs a token the owner minted. PPMA_AUTH or "auth" in desktop.json may say "dev" for
//   app development (any bearer token is the owner and every app); an install configured before
//   "auth" existed stays on dev.
// - The owner token is the one the server reads: PPMA_OWNER_TOKEN, else <config>/setup-token
//   (`ppma.api.auth.owner_token`, which creates the file on the server's first strict start).

"use strict";

const crypto = require("node:crypto");
const { execFile, spawn } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { t } = require("./i18n");

const AUTH_MODES = ["dev", "strict"];

/**
 * PPMA_AUTH, else desktop.json's "auth", else "strict" for a new install. A desktop.json written
 * before "auth" existed keeps the dev auth its sidecar always ran with, so an upgrade never cuts
 * off apps already posting to it. An unknown value is "strict".
 */
function authMode(config, env) {
  const wanted = env.PPMA_AUTH || config.auth;
  if (wanted === undefined && Object.keys(config).length > 0) return "dev";
  return AUTH_MODES.includes(wanted) ? wanted : "strict";
}

/** Legacy desktop.json files had an installer-pinned fake/Claude selection.
 * Treat only saved defaults as legacy; PPMA_AGENT remains an explicit override.
 */
function desktopAgent(config, env) {
  if (env.PPMA_AGENT) return env.PPMA_AGENT;
  const saved = config.agent;
  return ["fake", "claude-code", "configured"].includes(saved) ? null : saved || null;
}

/**
 * The `ppma` arguments of a sidecar: the default path (kept in ~/.local/share/ppma, ADR-0031),
 * always loopback, with the configured agent when there is one (else PPMA's own default).
 */
function serveArgs({ port, auth, agent, agentModel, agentTrust, agentClear, backupDir }) {
  const args = ["serve", "--host", "127.0.0.1", "--port", String(port), "--auth", auth];
  if (agent && agent !== "configured") args.push("--agent", agent);
  if (agent && agent !== "configured" && agentModel) args.push("--agent-model", agentModel);
  // What the engine may see of your data (ADR-0033); unset, PPMA's per-agent default applies.
  if (agentTrust) args.push("--agent-trust", agentTrust);
  if (agentClear !== null && agentClear !== undefined) {
    const labels = Array.isArray(agentClear) ? agentClear.join(",") : String(agentClear);
    args.push("--agent-clear", labels || "none");
  }
  // Where the automatic backup goes (#461); unset, ~/.local/share/ppma-backup; "none" turns it off.
  if (backupDir) args.push("--backup-dir", String(backupDir));
  return args;
}

/**
 * PATH for the sidecar. An app opened from Finder or a menu gets a minimal PATH, so the agent's
 * CLI (`claude` in ~/.local/bin or Homebrew) would not be found; the usual user bin directories go
 * first (after the directory the installer found the CLI in, desktop.json "path"), then whatever
 * PATH the shell had.
 */
function sidecarPath(home, currentPath, configured) {
  const windowsPaths = home.includes("\\") || /^[A-Za-z]:/.test(home);
  const delimiter = windowsPaths ? ";" : ":";
  const extra = windowsPaths
    ? [...(configured ? [configured] : []), `${home}\\.local\\bin`, `${home}\\AppData\\Local\\Programs\\Python\\Python312\\Scripts`]
    : [...(configured ? [configured] : []), `${home}/.local/bin`, "/opt/homebrew/bin", "/usr/local/bin"];
  const seen = new Set();
  return [...extra, ...(currentPath || "").split(delimiter)]
    .filter((entry) => entry && !seen.has(entry) && seen.add(entry))
    .join(delimiter);
}

/** The owner token the server uses, or null when there is none yet. */
function ownerToken(configDir, env) {
  const fromEnv = (env.PPMA_OWNER_TOKEN || "").trim();
  if (fromEnv) return fromEnv;
  try {
    return fs.readFileSync(path.join(configDir, "setup-token"), "utf8").trim() || null;
  } catch {
    return null;
  }
}

/**
 * Verify that an already-running loopback server knows the local PPMA owner token.
 * Crucially the token is NOT sent to the server until it proves possession.
 * Older or unrelated servers fail closed; this is not a defense against a
 * malicious process with access to the same user's owner-token file.
 */
function verifyAttachedOwner(origin, token) {
  if (!token) return Promise.resolve(false);
  const challenge = crypto.randomBytes(32).toString("hex");
  const expected = crypto.createHmac("sha256", token).update(Buffer.from(challenge, "hex")).digest();
  return new Promise((resolve) => {
    let settled = false;
    const finish = (valid) => {
      if (settled) return;
      settled = true;
      resolve(valid);
    };
    const url = new URL("/_local/engines/owner-proof", origin);
    url.searchParams.set("challenge", challenge);
    const request = http.get(url, { timeout: 1500 }, (response) => {
      if (response.statusCode !== 200) {
        response.resume();
        finish(false);
        return;
      }
      let body = "";
      response.setEncoding("utf8");
      response.on("data", (chunk) => {
        body += chunk;
        if (body.length > 512) {
          finish(false);
          response.destroy();
        }
      });
      response.on("error", () => finish(false));
      response.on("end", () => {
        try {
          const proof = JSON.parse(body).proof;
          if (typeof proof !== "string" || !/^[0-9a-f]{64}$/.test(proof)) {
            finish(false);
            return;
          }
          finish(crypto.timingSafeEqual(Buffer.from(proof, "hex"), expected));
        } catch {
          finish(false);
        }
      });
    });
    request.on("timeout", () => { finish(false); request.destroy(); });
    request.on("error", () => finish(false));
  });
}

/**
 * Stop the sidecar: SIGTERM, then SIGKILL if it is still alive after `graceMs`. The server ends
 * open app streams and gives up on stuck requests after 5 s (`ppma.cli.GRACEFUL_SHUTDOWN`), so
 * the kill is a backstop: quitting must never leave an orphan holding the data directory's lock.
 * Resolves once the process has exited (at once when it already has).
 */
function stopSidecar(child, { graceMs = 8000 } = {}) {
  // No pid: it never started (spawn failed), so there is nothing to wait for.
  if (!child || child.pid === undefined || child.exitCode !== null || child.signalCode !== null) {
    return Promise.resolve();
  }
  if (process.platform === "win32") {
    // The uv launcher may spawn Python grandchildren: stop precisely this process tree.
    // The watchdog bounds a broken taskkill invocation; the caller checks the port again.
    return new Promise((resolve) => {
      let finished = false;
      const finish = () => {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        resolve();
      };
      const force = () => { try { child.kill("SIGKILL"); } catch {} };
      const timer = setTimeout(() => { force(); finish(); }, graceMs);
      child.once("exit", finish);
      let killer;
      try {
        killer = spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], {
          windowsHide: true, stdio: "ignore",
        });
      } catch {
        force();
        finish();
        return;
      }
      killer.once("error", () => { force(); finish(); });
      killer.once("exit", (code) => {
        if (code !== 0) force();
        if (child.exitCode !== null || child.signalCode !== null) finish();
      });
    });
  }
  return new Promise((resolve) => {
    const timer = setTimeout(() => child.kill("SIGKILL"), graceMs);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
    child.kill("SIGTERM");
  });
}

/**
 * When a sidecar refused to start because an earlier PPMA still holds the data directory (an
 * orphan that no longer listens: the port was free), a reason that says so; else null.
 */
function staleLockReason(output, port) {
  const match = /another PPMA server(?: \(pid (\d+)\))? is using (.+?); stop it first/.exec(output || "");
  if (!match) return null;
  const [, pid, dir] = match;
  return pid
    ? t("An earlier PPMA (process {pid}) is still running and holds PPMA's data in {dir}, but it no longer answers on port {port}. Quit it (`kill {pid}`, or Activity Monitor), then reopen PPMA.", { pid, dir, port })
    : t("An earlier PPMA is still running and holds PPMA's data in {dir}, but it no longer answers on port {port}. Quit it, then reopen PPMA.", { dir, port });
}

/** Run a lookup command; its stdout, or "" when it fails, is missing or takes too long. */
function runQuiet(program, args) {
  return new Promise((resolve) => {
    execFile(program, args, { timeout: 3000, windowsHide: true, maxBuffer: 1 << 20 }, (error, stdout) => {
      resolve(error && !stdout ? "" : String(stdout || ""));
    });
  });
}

/**
 * The pid listening on `port` in `netstat -ano -p TCP` output, or null. The state column is in the
 * system's language (LISTENING, ABHÖREN, ÉCOUTE, …), so a listener is told by its wildcard foreign
 * address instead, and the pid is the last column whatever the state says.
 */
function netstatListener(output, port) {
  for (const line of (output || "").split(/\r?\n/)) {
    const columns = line.trim().split(/\s+/);
    const [proto, local, foreign] = columns;
    const pid = columns[columns.length - 1];
    if (
      proto === "TCP"
      && local && local.endsWith(`:${port}`)
      && ["0.0.0.0:0", "[::]:0"].includes(foreign)
      && columns.length >= 5
      && /^\d+$/.test(pid)
    ) {
      return Number(pid);
    }
  }
  return null;
}

/**
 * What is listening on `port` (#1600): {pid, command}, or null when the lookup tools are missing
 * or cannot see the process (another user's, without admin rights). `lsof` and `ps` on macOS and
 * Linux, `netstat` and `tasklist` on Windows. `run(program, args)` resolves to stdout; tests pass
 * their own. The command is cut to 160 characters so a long command line keeps the dialog short.
 */
async function portHolder(port, { platform = process.platform, run = runQuiet } = {}) {
  let pid = null;
  let command = "";
  if (platform === "win32") {
    pid = netstatListener(await run("netstat", ["-ano", "-p", "TCP"]), port);
    if (pid === null) return null;
    const row = (await run("tasklist", ["/FI", `PID eq ${pid}`, "/FO", "CSV", "/NH"])).trim();
    const match = /^"([^"]+)"/.exec(row);
    command = match ? match[1] : "";
  } else {
    const found = (await run("lsof", ["-nP", `-iTCP:${port}`, "-sTCP:LISTEN", "-t"])).trim().split(/\s+/)[0];
    if (!/^\d+$/.test(found || "")) return null;
    pid = Number(found);
    command = (await run("ps", ["-o", "command=", "-p", String(pid)])).trim();
  }
  if (command.length > 160) command = `${command.slice(0, 157)}...`;
  return { pid, command: command || null };
}

/** Why the shell cannot start PPMA on a port that another program answers on. */
function portBusyReason(port, holder, platform = process.platform) {
  if (!holder) {
    return t('Another program (or an older PPMA without the app) is using port {port}. Stop it, or set "port" in ~/.config/ppma/desktop.json.', { port });
  }
  const values = { port, pid: holder.pid, command: holder.command || "?" };
  return platform === "win32"
    ? t('Port {port} is used by another program: {command} (process {pid}). Quit it (Task Manager, or `taskkill /PID {pid}`), or set "port" in ~/.config/ppma/desktop.json.', values)
    : t('Port {port} is used by another program: {command} (process {pid}). Quit it (`kill {pid}`, or Activity Monitor), or set "port" in ~/.config/ppma/desktop.json.', values);
}

/**
 * desktop.json's settings: the parsed object, or `{}` when the text is not a JSON object (`null`,
 * a string, a list, or no JSON at all), so a hand-edited or truncated file never stops the shell
 * from starting. Moving the backup still refuses to rewrite such a file (backup.writeBackupDir).
 */
function parseConfig(text) {
  try {
    const parsed = JSON.parse(text);
    return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

module.exports = {
  AUTH_MODES,
  parseConfig,
  authMode,
  netstatListener,
  portBusyReason,
  portHolder,
  desktopAgent,
  serveArgs,
  sidecarPath,
  ownerToken,
  staleLockReason,
  stopSidecar,
  verifyAttachedOwner,
};
