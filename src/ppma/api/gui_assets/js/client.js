// The GUI's only door to PPMA. Every screen calls this module and nothing else.
//
// Three areas, one backend owner each (docs/specs/ppma-app.md):
//   engines  ->  HyperAgent   /_local/engines            (#289, shape from PR #325)
//   apps     ->  bridge       /_local/apps               (#290, proposed here)
//   feed     ->  bridge inbox /_local/feed               (#137/#286, megaentrance FeedItem shape)
//
// Each area is "live" when PPMA answers its route, and falls back to "preview" (in-memory stand-in,
// labelled in the UI) when the route is missing (404) or PPMA is unreachable. Nothing in preview is
// ever sent anywhere. When a backend lands, its area turns live with no GUI change.

import * as preview from "./preview.js";

const SETUP_HEADER = "X-PPMA-Setup-Token";

let setupToken = null;

/** The local setup credential (PR #325). The desktop shell hands it over; never put it in a URL. */
export function setSetupToken(token) {
  setupToken = token || null;
}

/** Which backend answered each area last: { mode: "live" | "preview", reason: string | null }. */
export const sources = {
  engines: { mode: "preview", reason: "not checked yet" },
  apps: { mode: "preview", reason: "not checked yet" },
  feed: { mode: "preview", reason: "not checked yet" },
};

const listeners = new Set();

/** Re-render hook: called whenever an area switches between live and preview. */
export function onSourceChange(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function setSource(area, mode, reason = null) {
  const previous = sources[area];
  if (previous.mode === mode && previous.reason === reason) return;
  sources[area] = { mode, reason };
  for (const listener of listeners) listener(area, sources[area]);
}

/** A PPMA error the user should read (validation, refused kind, keychain locked, ...). */
export class PpmaError extends Error {
  constructor(status, detail) {
    super(detail);
    this.status = status;
  }
}

class Missing extends Error {}

async function call(method, path, body) {
  const headers = { Accept: "application/json" };
  if (setupToken) headers[SETUP_HEADER] = setupToken;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
    });
  } catch {
    throw new Missing("PPMA is not reachable");
  }
  if (response.status === 404 || response.status === 405) {
    throw new Missing("this PPMA does not serve " + path.split("/").slice(0, 3).join("/") + " yet");
  }
  if (response.status === 401 && !setupToken) {
    throw new Missing("open PPMA from its app to change settings (no setup token)");
  }
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const payload = await response.json();
      detail = typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail);
    } catch {
      /* keep statusText */
    }
    throw new PpmaError(response.status, detail);
  }
  return response.status === 204 ? null : response.json();
}

/** Try the live route; on Missing, mark the area as preview and run the stand-in instead. */
async function live(area, attempt, fallback) {
  try {
    const result = await attempt();
    setSource(area, "live");
    return result;
  } catch (error) {
    if (!(error instanceof Missing)) throw error;
    setSource(area, "preview", error.message);
    return fallback();
  }
}

// ------------------------------------------------------------------ engines (HyperAgent, #289)
//
// EngineView   { slot: "main"|"system1", kind, base_url, model, has_api_key,
//                status: "not_configured"|"untested"|"works"|"failing", detail }
// EngineUpdate { kind: Kind|null, base_url?, model?, api_key?, clear_api_key?, allow_insecure_http? }
// Kind         "claude-code" | "codex" | "opencode" | "openai"
//              (#325 serves claude-code and openai; codex and opencode arrive with #292 and are
//               refused with a 422 until then, which the page shows in plain words)

export const engines = {
  list: () => live("engines", () => call("GET", "/_local/engines"), preview.engines.list),
  update: (slot, change) =>
    live(
      "engines",
      () => call("PUT", `/_local/engines/${slot}`, change),
      () => preview.engines.update(slot, change),
    ),
  test: (slot) =>
    live(
      "engines",
      () => call("POST", `/_local/engines/${slot}/test`),
      () => preview.engines.test(slot),
    ),
};

// ------------------------------------------------------------------ apps (bridge, #290)
//
// AppLink      { app_id, name, kind: "native"|"connector", shares: string[],
//                status: "connected"|"disconnected"|"not_supported", status_detail,
//                contract_version, linked_at, last_seen_at }
// AppCandidate { candidate_id, name, kind, source: "this_machine"|"network"|"bridge",
//                description, contract_version, compatible: boolean, reason }
// LinkRequest  { candidate_id } | { address }

export const apps = {
  list: () => live("apps", () => call("GET", "/_local/apps"), preview.apps.list),
  available: () =>
    live("apps", () => call("GET", "/_local/apps/available"), preview.apps.available),
  link: (request) =>
    live(
      "apps",
      () => call("POST", "/_local/apps", request),
      () => preview.apps.link(request),
    ),
  unlink: (appId) =>
    live(
      "apps",
      () => call("DELETE", `/_local/apps/${encodeURIComponent(appId)}`),
      () => preview.apps.unlink(appId),
    ),
};

// ------------------------------------------------------------------ feed (bridge inbox, #286)
//
// FeedItem     { id, kind: "notification"|"question"|"brief", title, body,
//                status: "pending"|"answered"|"dismissed"|"expired"|"delivered",
//                severity: "info"|"warning"|"critical", decision_id, created_at,
//                options: string[]|null, allow_free_text, link, answer: {answer, option_index}|null }
// Explanation  { decision_id, rationale, basis: [{ kind, ref, note }] }   (north contract)

export const feed = {
  list: () => live("feed", () => call("GET", "/_local/feed"), preview.feed.list),
  answer: (id, answer) =>
    live(
      "feed",
      () => call("POST", `/_local/feed/${encodeURIComponent(id)}/answer`, answer),
      () => preview.feed.answer(id, answer),
    ),
  dismiss: (id) =>
    live(
      "feed",
      () => call("POST", `/_local/feed/${encodeURIComponent(id)}/dismiss`),
      () => preview.feed.dismiss(id),
    ),
  why: (id) =>
    live(
      "feed",
      () => call("GET", `/_local/feed/${encodeURIComponent(id)}/why`),
      () => preview.feed.why(id),
    ),

  /**
   * Keep `onItems(items)` current: the full list, oldest first. Live over SSE
   * (`/_local/feed/events`, each message the whole list); polls every 5 s if the stream drops.
   * Returns a stop function.
   */
  subscribe(onItems) {
    let stopped = false;
    let source = null;
    let timer = null;
    const poll = async () => {
      try {
        onItems(await feed.list());
      } catch {
        /* try again next tick */
      }
      if (!stopped) timer = window.setTimeout(poll, 5000);
    };
    (async () => {
      onItems(await feed.list().catch(() => []));
      if (stopped) return;
      if (sources.feed.mode === "preview") {
        preview.feed.watch(onItems);
        return;
      }
      source = new EventSource("/_local/feed/events");
      source.onmessage = (event) => {
        try {
          onItems(JSON.parse(event.data));
        } catch {
          /* ignore a malformed frame */
        }
      };
      source.onerror = () => {
        source?.close();
        source = null;
        if (!stopped && timer === null) poll();
      };
    })();
    return () => {
      stopped = true;
      source?.close();
      if (timer !== null) window.clearTimeout(timer);
      preview.feed.watch(null);
    };
  },
};
