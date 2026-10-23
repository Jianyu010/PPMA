// PPMA's notices on this computer (#614, #621, ADR-0038): connectors hand their notifications and
// questions to the desktop app, so they appear as PPMA's own instead of Script Editor's.
//
// A loopback HTTP service on a random port, with a random bearer token. Both are written to
// ~/.local/share/ppma-desktop/notices.json (0600, folder 0700) while the app runs, and the file
// is removed on quit; a connector that finds no file, or no answer, uses macOS's own dialogs.
//
//   POST /v1/notify  {title, body, kind, app, ref?}                 -> 202 {status: "shown"}
//       ref: the command id the notice is for (#738). The feed lists that command too, so each
//       ref is shown once on this computer, whichever of the two paths came first (`claim`).
//   POST /v1/ask     {kind, heading, prompt, choices: [{label, effect}], free_text,
//                     later: {label, effect}, why: {space, decision_id, rationale},
//                     app, timeout_s}                                -> 200 {status, answer?}
//       status: "answered" (answer = a choice's label or the typed text), "later", "dismissed"
//       (the person closed the window on purpose: its ×, the Escape key or the OS close button,
//       #1043), "closed", "timeout". The request stays open until the person acts or the
//       question times out; a connector that gives up (closes the request) closes the window.
//
// Plain node: no Electron here, so it is tested by tests/api/test_desktop_notices.py. main.js
// passes the functions that show things. The shell's own words (a question's title, the default
// *Ask me later*) are in the shell's language (#1042); what the connector sent is shown as sent.

"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { t } = require("./i18n");

const DEFAULT_DISCOVERY = process.env.PPMA_NOTICES_PATH || path.join(os.homedir(), ".local", "share", "ppma-desktop", "notices.json");
const MAX_BODY = 256 * 1024;
const MAX_TIMEOUT_S = 3600;
const MAX_CHOICES = 50; // more is refused (422), so the connector falls back to a list dialog
const KINDS = ["decision", "question", "update", "attention"];
// The window's title per kind: English keys of i18n.js, translated when a question is parsed.
const KIND_TITLES = {
  decision: "PPMA needs your decision",
  question: "PPMA has a question",
  update: "PPMA update",
  attention: "PPMA: needs your attention",
};

const text = (value, max) => (typeof value === "string" ? value.slice(0, max) : "");
const kindOf = (value, fallback) => (KINDS.includes(value) ? value : fallback);

/** A notification request as the app shows it, or null when it is not one. */
function parseNotify(body) {
  if (!body || typeof body !== "object") return null;
  const title = text(body.title, 300).trim();
  if (!title) return null;
  const notice = { title, body: text(body.body, 4000), kind: kindOf(body.kind, "update"), app: text(body.app, 64) || null };
  const ref = text(body.ref, 64).trim();
  return ref ? { ...notice, ref } : notice;
}

/** A question as the window shows it, or null when it is not one. */
function parseAsk(body) {
  if (!body || typeof body !== "object") return null;
  const heading = text(body.heading, 4000).trim();
  if (!heading) return null;
  const choice = (item) =>
    item && typeof item === "object" && text(item.label, 200).trim()
      ? { label: text(item.label, 200).trim(), effect: text(item.effect, 600) }
      : null;
  const given = Array.isArray(body.choices) ? body.choices : [];
  if (given.length > MAX_CHOICES) return null; // never drop a choice the person could have picked
  const choices = given.map(choice).filter(Boolean);
  const freeText = body.free_text === true || choices.length === 0;
  const why = body.why && typeof body.why === "object"
    ? {
        space: text(body.why.space, 64) || null,
        decision_id: /^[0-9A-HJKMNP-TV-Z]{26}$/.test(body.why.decision_id ?? "") ? body.why.decision_id : null,
        rationale: text(body.why.rationale, 2000) || null,
      }
    : null;
  const seconds = Number(body.timeout_s);
  return {
    kind: kindOf(body.kind, freeText ? "question" : "decision"),
    title: t(KIND_TITLES[kindOf(body.kind, freeText ? "question" : "decision")]),
    heading,
    prompt: text(body.prompt, 20000),
    choices,
    freeText,
    // null: the connector found no wording a real choice doesn't already use, so no button.
    later: body.later === null
      ? null
      : (choice(body.later) ?? { label: t("Ask me later"), effect: t("Nothing happens now. You are asked again later.") }),
    why: why && (why.decision_id || why.rationale) ? why : null,
    app: text(body.app, 64) || null,
    timeoutS: Number.isFinite(seconds) ? Math.min(Math.max(Math.ceil(seconds), 1), MAX_TIMEOUT_S) : MAX_TIMEOUT_S,
  };
}

function sameToken(given, token) {
  const a = Buffer.from(String(given ?? ""));
  const b = Buffer.from(`Bearer ${token}`);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

function readBody(request) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    request.on("data", (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY) {
        reject(new Error("too large"));
        request.destroy();
        return;
      }
      chunks.push(chunk);
    });
    request.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    request.on("error", reject);
  });
}

function writeDiscovery(file, port, token) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const temp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temp, JSON.stringify({ port, token, pid: process.pid }), { mode: 0o600 });
  fs.renameSync(temp, file);
}

/**
 * Start the service. `notify(n)` shows a notification and returns true when it could; `claim(ref)`
 * is true the first time a command id is shown on this computer (shared with inbox.js);
 * `ask(q, signal)` shows a question and resolves to {status, answer?}; `signal` aborts when the
 * connector stops waiting. Resolves to {port, token, close()}.
 */
function startNotices({ notify, ask, claim = () => true, defer = () => false, discovery = DEFAULT_DISCOVERY, host = "127.0.0.1" }) {
  const token = crypto.randomBytes(32).toString("hex");
  const reply = (response, status, body) => {
    response.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" });
    response.end(JSON.stringify(body));
  };
  const server = http.createServer(async (request, response) => {
    if (request.method !== "POST") return reply(response, 405, { error: "POST only" });
    if (!sameToken(request.headers.authorization, token)) return reply(response, 401, { error: "unauthorized" });
    let body;
    try {
      body = JSON.parse(await readBody(request));
    } catch {
      return reply(response, 400, { error: "send JSON" });
    }
    if (request.url === "/v1/notify") {
      const notice = parseNotify(body);
      if (!notice) return reply(response, 422, { error: "a notification needs a title" });
      // Referenced Core notices are already in the feed; its budgeted watcher owns display.
      if (defer(notice)) return reply(response, 202, { status: "shown" });
      if (notice.ref && !claim(notice.ref)) return reply(response, 202, { status: "shown" }); // the feed's copy was
      return (await notify(notice)) ? reply(response, 202, { status: "shown" }) : reply(response, 503, { error: "notifications are not available" });
    }
    if (request.url === "/v1/ask") {
      const question = parseAsk(body);
      if (!question) return reply(response, 422, { error: "a question needs a heading" });
      const controller = new AbortController();
      response.on("close", () => {
        if (!response.writableEnded) controller.abort();
      });
      let timer;
      const timeout = new Promise((resolve) => {
        timer = setTimeout(() => resolve({ status: "timeout" }), question.timeoutS * 1000);
      });
      let result;
      try {
        result = await Promise.race([ask(question, controller.signal), timeout]);
      } catch {
        result = null;
      } finally {
        clearTimeout(timer);
        controller.abort(); // closes the window when it timed out
      }
      if (!result) return reply(response, 503, { error: "the question could not be shown" });
      return reply(response, 200, result);
    }
    return reply(response, 404, { error: "not found" });
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, host, () => {
      const { port } = server.address();
      try {
        writeDiscovery(discovery, port, token);
      } catch (error) {
        // No file, no connector can find us: stop listening and let the caller say so.
        server.close();
        reject(error);
        return;
      }
      resolve({
        port,
        token,
        close: () => {
          try {
            const found = JSON.parse(fs.readFileSync(discovery, "utf8"));
            if (found.token === token) fs.unlinkSync(discovery);
          } catch {
            /* already gone */
          }
          server.closeAllConnections?.();
          return new Promise((done) => server.close(() => done()));
        },
      });
    });
  });
}

module.exports = { DEFAULT_DISCOVERY, KIND_TITLES, MAX_TIMEOUT_S, parseAsk, parseNotify, startNotices };
