// How the shell starts PPMA and finds the owner token: plain functions, no Electron, so node can
// test them (tests/api/test_gui_auth.py).
//
// - The sidecar runs `ppma serve --auth strict` (ADR-0030): the GUI is the owner, and an app needs
//   a token the owner minted. PPMA_AUTH or "auth" in desktop.json may say "dev" for app
//   development (any bearer token is the owner and every app).
// - The owner token is the one the server reads: PPMA_OWNER_TOKEN, else <config>/setup-token
//   (`ppma.api.auth.owner_token`, which creates the file on the server's first strict start).

"use strict";

const fs = require("node:fs");
const path = require("node:path");

const AUTH_MODES = ["dev", "strict"];

/** "strict" unless PPMA_AUTH or desktop.json's "auth" names another known mode. */
function authMode(config, env) {
  const wanted = env.PPMA_AUTH || config.auth;
  return AUTH_MODES.includes(wanted) ? wanted : "strict";
}

/** The `ppma` arguments of a sidecar: always loopback. */
function serveArgs({ profile, port, auth }) {
  return ["serve", "--profile", profile, "--host", "127.0.0.1", "--port", String(port), "--auth", auth];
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

module.exports = { AUTH_MODES, authMode, serveArgs, ownerToken };
