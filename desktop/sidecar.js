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

const fs = require("node:fs");
const path = require("node:path");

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
function serveArgs({ port, auth, agent, agentModel, agentTrust, agentClear }) {
  const args = ["serve", "--host", "127.0.0.1", "--port", String(port), "--auth", auth];
  if (agent && agent !== "configured") args.push("--agent", agent);
  if (agent && agent !== "configured" && agentModel) args.push("--agent-model", agentModel);
  // What the engine may see of your data (ADR-0033); unset, PPMA's per-agent default applies.
  if (agentTrust) args.push("--agent-trust", agentTrust);
  if (agentClear !== null && agentClear !== undefined) {
    const labels = Array.isArray(agentClear) ? agentClear.join(",") : String(agentClear);
    args.push("--agent-clear", labels || "none");
  }
  return args;
}

/**
 * PATH for the sidecar. An app opened from Finder or a menu gets a minimal PATH, so the agent's
 * CLI (`claude` in ~/.local/bin or Homebrew) would not be found; the usual user bin directories go
 * first (after the directory the installer found the CLI in, desktop.json "path"), then whatever
 * PATH the shell had.
 */
function sidecarPath(home, currentPath, configured) {
  const extra = [...(configured ? [configured] : []), `${home}/.local/bin`, "/opt/homebrew/bin", "/usr/local/bin"];
  const seen = new Set();
  return [...extra, ...(currentPath || "").split(":")]
    .filter((entry) => entry && !seen.has(entry) && seen.add(entry))
    .join(":");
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

module.exports = { AUTH_MODES, authMode, desktopAgent, serveArgs, sidecarPath, ownerToken };
