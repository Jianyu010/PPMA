// The GUI's only door to PPMA. Every screen calls this module and nothing else.
//
// Three areas, one backend owner each (docs/specs/ppma-app.md):
//   engines  ->  HyperAgent   /_local/engines            (#289, shape from PR #325)
//   apps     ->  bridge       /_local/apps               (#290, proposed here)
//   feed     ->  bridge inbox /_local/feed               (#137/#286, megaentrance FeedItem shape)
//   imports  ->  bridge       /_local/imports            (#345, proposed here)
//   flow     ->  Core         /v0/spaces/me/flow         (ADR-0033, owner routes of the contract)
//                             /_local/flow/event-types   (#433, the manifests' event types)
//   backup   ->  Runtime      /_local/status, /_local/export  (ADR-0035, #461, #462, #464)
//   timezone ->  Core         /_local/timezone          (#668, the user's zone)
//   proactivity -> Core       /_local/proactivity       (#820, how readily PPMA acts)
//   holding  ->  Core         /v0/spaces/me/holding     (ADR-0039, #735: take_open per app)
//   writeScope -> Core        /v0/spaces/me/write-scope (ADR-0037 A2, #1094: what PPMA may change)
//   about    ->  API          /_local/about             (#1314, version and platform for About PPMA)
//   profiling -> Profiler     /_local/profiling         (#1530, the internal profiler's switch)
//
// Each area is "live" when PPMA answers its collection route, and falls back to "preview" (in-memory
// stand-in, labelled in the UI) when that route is missing (404/405) or PPMA is unreachable. Only
// the collection reads probe; once an area is live, a 404 from any other call is a real error
// (a missing card, an unknown app), never a reason to show preview data. Nothing in preview is
// ever sent anywhere. When a backend lands, its area turns live with no GUI change.

import * as preview from "./preview.js";
import { t } from "./i18n.js";

const SETUP_HEADER = "X-PPMA-Setup-Token";

let setupToken = null;

/**
 * The owner token (ADR-0030; the setup token of PR #325 is the same secret). The desktop shell
 * hands it over; never put it in a URL. It goes as `X-PPMA-Setup-Token` for the local routes and
 * as the bearer for the north contract's routes, where it makes the page the owner under
 * `ppma serve --auth strict`.
 */
/** The local setup token this page holds, or null (the Language sheet keeps it across a reload). */
export function heldSetupToken() {
  return setupToken;
}

export function setSetupToken(token) {
  setupToken = token || null;
}

/** Owner credentials are held in memory only, never URL or persistent storage. */
export function hasSetupToken() {
  return Boolean(setupToken);
}

const UNCHECKED = "not checked yet";
const CORE_AREAS = ["engines", "apps", "feed", "memory", "work"];

/** Which backend answered each area last: { mode: "live" | "preview", reason: string | null }. */
export const sources = {
  engines: { mode: "preview", reason: UNCHECKED },
  apps: { mode: "preview", reason: UNCHECKED },
  feed: { mode: "preview", reason: UNCHECKED },
  imports: { mode: "preview", reason: UNCHECKED },
  flow: { mode: "preview", reason: UNCHECKED },
  backup: { mode: "preview", reason: UNCHECKED },
  timezone: { mode: "preview", reason: UNCHECKED },
  proactivity: { mode: "preview", reason: UNCHECKED },
  holding: { mode: "preview", reason: UNCHECKED },
  writeScope: { mode: "preview", reason: UNCHECKED },
  memory: { mode: "preview", reason: UNCHECKED },
  work: { mode: "preview", reason: UNCHECKED },
  about: { mode: "preview", reason: UNCHECKED },
};

/**
 * The overall connection (#531): areas nobody has asked yet (a page the owner has not opened) are
 * unknown, not broken, so only the checked ones count.
 */
export function connection(areas = sources) {
  const checked = Object.values(areas).filter((s) => s.reason !== UNCHECKED);
  const live = checked.filter((s) => s.mode === "live").length;
  // Not Connected until the areas the home screen always probes have answered (no early green).
  const waiting = CORE_AREAS.some((area) => areas[area]?.reason === UNCHECKED);
  const all = !waiting && checked.length > 0 && live === checked.length;
  const label = all ? t("Connected") : live > 0 && !(waiting && live === checked.length) ? t("Partly connected") : t("Preview");
  return { live, checked: checked.length, label, all };
}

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

/** The route (or PPMA itself) isn't there. Becomes preview on a probe, a PpmaError otherwise. */
class Missing extends Error {
  constructor(message, status = 0, detail = null) {
    super(message);
    this.status = status;
    this.detail = detail; // the server's own words, shown when this isn't a probe
  }
}

async function detailOf(response) {
  try {
    const payload = await response.json();
    return typeof payload.detail === "string" ? payload.detail : JSON.stringify(payload.detail);
  } catch {
    return response.statusText;
  }
}

function headersFor(body, idempotencyKey) {
  const headers = { Accept: "application/json" };
  if (setupToken) {
    headers[SETUP_HEADER] = setupToken;
    headers.Authorization = `Bearer ${setupToken}`;
  }
  // FormData sets its own multipart Content-Type (with the boundary).
  if (body !== undefined && !(body instanceof FormData)) headers["Content-Type"] = "application/json";
  // Creating a saved connection is retried on a dropped reply, so the same key must
  // reach the server twice and mean "the same request" (#1464).
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  return headers;
}

async function call(method, path, body, { signal, idempotencyKey, bodyless = [] } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: headersFor(body, idempotencyKey),
      body: body === undefined || body instanceof FormData ? body : JSON.stringify(body),
      cache: "no-store",
      signal,
    });
  } catch (error) {
    // Intentional cancellation is not a connectivity failure. In particular,
    // read-only usage polling aborts on timeout or when the warning is turned off.
    // AbortSignal.timeout aborts as a TimeoutError; either way a slow read is not
    // "PPMA is not reachable", or a probe would flip its area to preview (#1137 F10).
    if (error?.name === "AbortError" || error?.name === "TimeoutError") throw error;
    throw new Missing(t("PPMA is not reachable"));
  }
  if (response.status === 404 || response.status === 405) {
    const area = path.split("/").slice(0, 3).join("/");
    const detail = await detailOf(response);
    throw new Missing(t("this PPMA does not serve {area} yet", { area }), response.status, detail);
  }
  if (response.status === 401 && !setupToken) {
    throw new Missing(t("PPMA desktop app is not ready to configure models"), 401);
  }
  if (response.status === 401 && path.startsWith("/_local/engines")) {
    throw new PpmaError(401, t("PPMA needs to reconnect. Restart the desktop app and try again."));
  }
  if (!response.ok) throw new PpmaError(response.status, await detailOf(response));
  if (response.status === 204) return null;
  // A delete whose credential cleanup the OS vault refused answers 202 with no body (#1464).
  if (bodyless.includes(response.status)) return { status: response.status };
  return response.json();
}

/**
 * Run the live call. A probe (an area's collection read) decides live vs preview. Any other call
 * uses the stand-in only while the area is already in preview; on a live area, Missing is an error.
 */
async function live(area, attempt, fallback, { probe = false } = {}) {
  if (!probe && sources[area].mode === "preview") return fallback();
  try {
    const result = await attempt();
    if (probe) setSource(area, "live");
    return result;
  } catch (error) {
    if (!(error instanceof Missing)) throw error;
    if (!probe) throw new PpmaError(error.status, error.detail || error.message);
    setSource(area, "preview", error.message);
    return fallback();
  }
}

const PROBE = { probe: true };

// Re-read a bounded set of kept app events after the owner clears an engine (#560).
// Never fall back to a preview for this mutation: it must be committed by the Core.
export const appEvents = {
  count: () => call("GET", "/_local/events/refusals"),
  again: () => call("POST", "/_local/events/read-again"),
};

// What PPMA holds back before reading (ADR-0042, #1149): the Core's intake filters. A lift is the
// owner's word, committed by the Core as one decision; never a preview. Both calls take a
// ``signal``, so a route that never answers is abandoned by its caller's bound (#1190, #1214).
export const intakeFilters = {
  list: ({ signal } = {}) => call("GET", "/_local/filters", undefined, { signal }),
  lift: (id, reread = 0, { signal } = {}) =>
    call("POST", `/_local/filters/${encodeURIComponent(id)}/lift`, { reread }, { signal }),
};

// ------------------------------------------------------------------ engines (HyperAgent, #289)
//
// EngineView   { slot: "main"|"system1", kind, base_url, model, has_api_key,
//                status: "not_configured"|"untested"|"works"|"failing", detail,
//                a2a_attested }   (#807: the owner attested the gateway's deployment)
// EngineUpdate { kind: Kind|null, base_url?, model?, api_key?, clear_api_key?,
//                allow_insecure_http?, a2a_attested? }
// Kind         "claude-code" | "codex" | "opencode" | "openai" | "jiuwenswarm-a2a"
// DispatchAgentView { id, kind, available, checked_in, detail, workspace, trust, cleared, trust_source, model }
// DispatchCheckIn   { checked_in, authorization?: { trust, cleared }, model?: string | null }

export const engines = {
  list: (signal) => live("engines", () => call("GET", "/_local/engines", undefined, { signal }), preview.engines.list, PROBE),
  health: (signal) => live("engines", () => call("GET", "/_local/engines/health", undefined, { signal }), preview.engines.list),
  purposes: {
    list: (signal) => live(
      "engines",
      () => call("GET", "/_local/engines/purposes", undefined, { signal }),
      preview.engines.purposes,
    ),
    set: async (purpose, change) => {
      if (sources.engines.mode === "preview") await engines.list();
      if (sources.engines.mode !== "live") {
        throw new PpmaError(503, t("Connect PPMA before saving advanced model routing."));
      }
      return call("PUT", `/_local/engines/purposes/${encodeURIComponent(purpose)}`, change);
    },
  },
  dispatch: {
    list: (signal) => live("engines", () => call("GET", "/_local/engines/dispatch", undefined, { signal }), preview.engines.dispatch),
    /** Check one dispatch agent in or out; the next dispatch PPMA runs uses it (#855). */
    set: async (id, change) => {
      if (sources.engines.mode === "preview") await engines.list();
      if (sources.engines.mode !== "live") {
        throw new PpmaError(503, t("PPMA is not ready. Open or restart its desktop app and try again."));
      }
      return call("PUT", `/_local/engines/dispatch/${encodeURIComponent(id)}`, change);
    },
  },
  models: (kind) => {
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("Connect PPMA before listing available CLI models."));
    }
    return call("GET", `/_local/engines/models?kind=${encodeURIComponent(kind)}`);
  },
  // Engine settings are security-sensitive and must never claim to save or test
  // against an in-memory preview. Retry discovery when the backend comes online.
  update: async (slot, change) => {
    if (sources.engines.mode === "preview") await engines.list();
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not ready. Open or restart its desktop app and retry Save."));
    }
    return call("PUT", `/_local/engines/${slot}`, change).then(enginesChanged);
  },
  /** Pin what this slot's engine may see: { trust: "local"|"approved-cloud"|"cloud"|null, cleared? }. */
  setTrust: async (slot, change) => {
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("HyperAgent is not connected. Open PPMA from its desktop app and retry."));
    }
    return call("PUT", `/_local/engines/${slot}/trust`, change);
  },
  probe: async (slot, change) => {
    if (sources.engines.mode === "preview") await engines.list();
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not connected. Open PPMA before testing the model."));
    }
    return call("POST", `/_local/engines/${slot}/probe`, change);
  },
  test: async (slot) => {
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not ready. Save your model in the desktop app before testing."));
    }
    return call("POST", `/_local/engines/${slot}/test`).then(enginesChanged);
  },
};

function enginesChanged(result) {
  window.dispatchEvent?.(new Event("ppma:engines-changed"));
  return result;
}

// ------------------------------------------------------- engine preference (HyperAgent, #773)
//
// RoutingView   { settings: { enabled, policy_version, interactive_deadline_seconds,
//                 max_target_switches, shadow: { enabled, warmup_sample_rate, steady_sample_rate } },
//                 local: LocalEngineView, api_ready, shared_engine, migration_required,
//                 legacy_policy_version }
// LocalEngineView { deployment_mode: "none"|"managed"|"external", provider, base_url, model,
//                 status: "not_installed"|"untested"|"works"|"failing"|"stopped", detail,
//                 trust, cleared, catalog_selection }
// RoutingUpdate { enabled?, interactive_deadline_seconds?, max_target_switches? }
//
// `settings.shadow` is read-only and always off: it is what an old file says, not a switch this
// page can set (#773 §8.3.2, §8.3.4). The one switch is a preference, not a clearance: saving it
// never changes what an engine may see (#773, ADR-0033). No preview stands in for it: an invented
// position would claim a setting this PPMA does not have, so a page that is not connected gets
// null and offers nothing to save.
export const preference = {
  read: async (signal) => {
    if (sources.engines.mode !== "live") return null;
    return live("engines", () => call("GET", "/_local/routing", undefined, { signal }), () => null);
  },
  save: async (change) => {
    if (sources.engines.mode === "preview") await engines.list();
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not ready. Open or restart its desktop app and try again."));
    }
    return call("PUT", "/_local/routing", change);
  },
  // RoutingCounts { asks, first_api, first_local, answered_api, answered_local, switched,
  //                 not_asked, failed, reasons: {reason: n}, last_reason, last_at,
  //                 last_latency_ms }
  //
  // Counts of what routing did since this PPMA started: integers, one timestamp and one duration
  // in milliseconds, no request id, label, prompt or answer. They describe and never decide, so a failed read is answered with
  // null — the card then shows no numbers rather than numbers it does not have. Never cached:
  // a count that only updates on reload would be a stale claim about what just happened.
  diagnostics: async (signal) => {
    if (sources.engines.mode !== "live") return null;
    try {
      return await call("GET", "/_local/routing/diagnostics", undefined, { signal });
    } catch {
      return null;
    }
  },
};

// ---------------------------------------------------------------- local model install (#773 §8.4)
//
// CandidateList { snapshot: {snapshot_id, platform, machine, cpu_count, memory_bytes,
//                 free_disk_bytes, accelerator}, catalog_revision, candidates: [Candidate],
//                 api_only, note }
// Candidate    { catalog_id, label, model, digest, download_bytes, memory_bytes, context_tokens,
//                tier, evidence: "unprofiled"|"measured", reason,
//                trial_peak: {version, context_tokens, slots, weights_bytes, kv_bytes,
//                             runtime_bytes, slot_bytes, total_bytes}|null }
// InstallStart { catalog_id, snapshot_id, idempotency_key }
// InstallJob   { schema_version, job_id, idempotency_key, catalog_id, model, digest, snapshot_id,
//                catalog_revision, install_volume, phase, resume_phase, completed_bytes,
//                total_bytes, advertised_context_tokens, probe_seconds, profile, error,
//                error_detail, created_at, updated_at }
// BenchmarkProfile { checks: [CheckResult], verdict: "ready"|"slow"|"limited"|"unsuitable",
//                memory: "unknown"|"none_observed"|"named_by_runtime"|"service_lost",
//                cold_seconds, warm_seconds, advice }
// CheckResult  { check: "text"|"json"|"truncation"|"window", cold, outcome:
//                "answered"|"unproven"|"refused"|"failed", seconds, prompt_tokens, output_tokens,
//                stopped_at_token_cap, detail }
//
// probe_seconds is the first, cold answer of the same run that filled `profile`, so the two can
// never disagree. `profile` is absent until the checks have been judged, and its `advice` is a
// sentence for a log or an API caller: the card renders the verdict and the check notes instead,
// which are enums and can be translated.
//
// Installing is skippable and never a precondition: reading candidates inspects the machine and
// filters the reviewed catalog, and nothing is downloaded, started or probed until the owner opens
// a job. An app that never installs anything answers from the API engine exactly as before, so
// every read here answers null rather than inventing a list for a PPMA that cannot see the machine.
export const localInstall = {
  candidates: async (signal) => {
    if (sources.engines.mode !== "live") return null;
    try {
      return await call("GET", "/_local/routing/local/candidates", undefined, { signal });
    } catch {
      return null;
    }
  },
  // The record of a job that was already running when the page opened: PPMA keeps it in its data
  // directory, so a reopened page shows the same download instead of a fresh empty card.
  recent: async (signal) => {
    if (sources.engines.mode !== "live") return null;
    try {
      return await call("GET", "/_local/routing/local/install", undefined, { signal });
    } catch {
      return null;
    }
  },
  // Accepted, not created: the download outlives the request, and the answer is the job (§8.4).
  start: async (start) => {
    if (sources.engines.mode === "preview") await engines.list();
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not ready. Open or restart its desktop app and try again."));
    }
    return call("POST", "/_local/routing/local/install", start);
  },
  job: async (jobId, signal) => call(
    "GET", `/_local/routing/local/install/${encodeURIComponent(jobId)}`, undefined, { signal },
  ),
  cancel: async (jobId) => call(
    "POST", `/_local/routing/local/install/${encodeURIComponent(jobId)}/cancel`,
  ),
  resume: async (jobId) => call(
    "POST", `/_local/routing/local/install/${encodeURIComponent(jobId)}/resume`,
  ),
  // The flow's last step: bind the verified model and switch routing on, in one save (§8.5). The
  // answer is the routing view the rest of the card already renders, so nothing is guessed here.
  attach: async (jobId) => call(
    "POST", `/_local/routing/local/install/${encodeURIComponent(jobId)}/attach`,
  ),
  // Start again a runtime PPMA itself started and no longer finds (§8.1). The answer is the local
  // engine alone, so one card can update it without re-reading the whole preference. An engine the
  // owner runs has no handle on any install record, so PPMA never starts it.
  startLocal: async () => {
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not ready. Open or restart its desktop app and try again."));
    }
    return call("POST", "/_local/routing/local/start");
  },
  // A start says a process answered; it never says the model can answer. The probe is the second
  // question, and it does not generate, so asking it costs no tokens (§8.4).
  probeLocal: async () => call("POST", "/_local/routing/local/probe"),
  // Delete the model PPMA installed and go back to the API alone (§8.2). A refusal is PPMA's
  // answer, not a failure to retry: a model the owner already had is theirs and stays.
  deleteModel: async () => {
    if (sources.engines.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not ready. Open or restart its desktop app and try again."));
    }
    return call("DELETE", "/_local/routing/local/model");
  },
};

// ------------------------------------------------- saved connections (HyperAgent, #1464)
//
// ProfileView      { id, revision, name, kind, base_url, model, allow_insecure_http,
//                    created_at, updated_at, credential_state: "present"|"absent"|"unavailable",
//                    credential_checked_at, used_by }   — never a key or a credential reference
// ActiveProfileView { slot, id, name, revision, outdated }
// ProfileList      { revision, items, active, pending_cleanup, problems }
// CredentialSource { kind: "provided", api_key } | { kind: "slot", slot, expected_slot_revision }
//                  | { kind: "profile", profile_id, expected_profile_revision } | { kind: "none" }
//
// Saving is never using: only `activate` switches a slot, and only the server says which
// connection that slot is running (`EngineView.profile_*`), never the selector.

function savedConnections() {
  if (sources.engines.mode !== "live") {
    throw new PpmaError(503, t("PPMA is not ready. Open or restart its desktop app and try again."));
  }
}

function randomKey() {
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let index = 0; index < bytes.length; index += 1) bytes[index] = Math.floor(Math.random() * 256);
  }
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

// The key of a request that is still being retried, by action and by what it would send: a lost
// reply must replay, while an edited form is a different request and gets a key of its own
// (#1464 F10).
const actionKeys = new Map();

/**
 * The idempotency key for `action` with `body`: unchanged while that same request is retried, new
 * once the request changed. Call it beside the body it describes.
 *
 * `stamp` names the request when the body cannot: the save form's body carries the owner's typed
 * key, and this map outlives the form, so the key itself must never be what is remembered here
 * (#1464 F25).
 */
export function actionKey(action, body, stamp = JSON.stringify(body ?? null)) {
  const known = action ? actionKeys.get(action) : null;
  if (known && known.stamp === stamp) return known.key;
  const key = randomKey();
  if (action) actionKeys.set(action, { key, stamp });
  return key;
}

/** Forget an action's key once the server answered: the next one is a new request. */
export function finishAction(action) {
  actionKeys.delete(action);
}

export const profiles = {
  /** Live only: a stand-in list could show a connection nobody can actually save. */
  list: async (signal) => {
    savedConnections();
    return call("GET", "/_local/engine-profiles", undefined, { signal });
  },
  /** Save a new named connection; `change` never becomes the running one. */
  create: async (change, key) => {
    savedConnections();
    return call("POST", "/_local/engine-profiles", change, { idempotencyKey: key }).then(enginesChanged);
  },
  update: async (id, change) => {
    savedConnections();
    return call("PUT", `/_local/engine-profiles/${encodeURIComponent(id)}`, change).then(enginesChanged);
  },
  rename: async (id, name, expectedRevision) => {
    savedConnections();
    return call("PATCH", `/_local/engine-profiles/${encodeURIComponent(id)}`, {
      name, expected_revision: expectedRevision,
    }).then(enginesChanged);
  },
  /** Delete a saved connection; a 202 means only the vault cleanup is still pending. */
  remove: async (id, expectedRevision) => {
    savedConnections();
    return call(
      "DELETE",
      `/_local/engine-profiles/${encodeURIComponent(id)}?expected_revision=${expectedRevision}`,
      undefined,
      { bodyless: [202] },
    ).then(enginesChanged);
  },
  /** Switch one slot to a saved connection: the only call that changes what runs. */
  activate: async (slot, id, profileRevision, slotRevision, key) => {
    savedConnections();
    return call("POST", `/_local/engines/${slot}/activate-profile`, {
      profile_id: id,
      expected_profile_revision: profileRevision,
      expected_slot_revision: slotRevision,
    }, { idempotencyKey: key }).then(enginesChanged);
  },
};

// ------------------------------------------------------------------ inference usage (read-only status, #677)
// The existing owner-only local status route reports completed live calls and tokens.
// Reading it costs no model tokens and changes no Core state.
export const inference = {
  localResources: async (signal) => (await call("GET", "/_local/metrics/local-runtime", undefined, { signal }))?.local_runtime ?? null,
  tally: async (signal) => (await call("GET", "/_local/status?space=me", undefined, { signal }))?.inference ?? null,
};

// ------------------------------------------------------------------ flow policy (Core, ADR-0033)
//
// FlowPolicy   { space, clearances: [{label, target, level: "full"|"deny"|"ask", set_at}],
//                labels: [{type, sensitivity, set_at}],
//                pending: [{label, target, first_held_at, last_held_at, held, example}] }
// EventType    { app, app_name, type, description, declared: Sensitivity|null }
// The page is the owner (ADR-0030). Like engine settings, a privacy choice is never "saved" to a
// preview: writes need the live Core.

export const FLOW_SPACE = "me"; // ppma.api.local.LOCAL_SPACE
const flowPath = `/v0/spaces/${FLOW_SPACE}/flow`;

async function liveFlow() {
  if (sources.flow.mode === "preview") await flow.get();
  if (sources.flow.mode !== "live") {
    throw new PpmaError(503, t("PPMA is not connected. Open PPMA from its desktop app and retry."));
  }
}

export const flow = {
  get: () => live("flow", () => call("GET", flowPath), preview.flow.get, PROBE),
  eventTypes: () => live("flow", () => call("GET", "/_local/flow/event-types"), preview.flow.eventTypes),
  setClearance: async (label, target, level) => {
    await liveFlow();
    const path = `${flowPath}/clearances/${encodeURIComponent(label)}/${encodeURIComponent(target)}`;
    return call("PUT", path, { level });
  },
  setLabel: async (type, sensitivity) => {
    await liveFlow();
    return call("PUT", `${flowPath}/labels/${encodeURIComponent(type)}`, { sensitivity });
  },
};

// ------------------------------------------------------------------ who holds the work (Core, ADR-0039)
//
// HoldingPolicy   { space, default_take_open: boolean,
//                   apps: [{app, take_open, pinned, set_at, acts_as: "user"|"own_account"|null}] }
// take_open true is a teammate (PPMA may claim work nobody holds), false a delegate (only what
// the user hands over). The owner pins it per app; preview shows the shape and saves nothing.

const holdingPath = `/v0/spaces/${FLOW_SPACE}/holding`;

export const holding = {
  get: () => live("holding", () => call("GET", holdingPath), preview.holding.get, PROBE),
  /** Pin whether PPMA may take open work in `app`. Needs the live Core: preview saves nothing. */
  setTakeOpen: async (app, takeOpen) => {
    if (sources.holding.mode !== "live") await holding.get();
    if (sources.holding.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not connected, so nothing was saved. Open PPMA from its desktop app and retry."));
    }
    return call("PUT", `${holdingPath}/${encodeURIComponent(app)}`, { take_open: takeOpen });
  },
};

// ------------------------------------------------------------------ what PPMA may change (Core, ADR-0037 A2)
//
// WriteScope { space, apps: [{app, targets: [{id, title, group, allowed, pinned, set_at}]}] }
// An app reports its targets (a calendar connector: each calendar, grouped by account); the owner
// switches each on, and every one is off until then. Preview shows the shape and saves nothing.

const writeScopePath = `/v0/spaces/${FLOW_SPACE}/write-scope`;

export const writeScope = {
  get: () => live("writeScope", () => call("GET", writeScopePath), preview.writeScope.get, PROBE),
  /** Switch whether PPMA may change items in one target of `app`. Needs the live Core. */
  set: async (app, target, allowed) => {
    if (sources.writeScope.mode !== "live") await writeScope.get();
    if (sources.writeScope.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not connected, so nothing was saved. Open PPMA from its desktop app and retry."));
    }
    return call("PUT", `${writeScopePath}/${encodeURIComponent(app)}/targets/${encodeURIComponent(target)}`, { allowed });
  },
};

// ------------------------------------------------------------------ backup and export (ADR-0035)
//
// BackupStatus { location, interval_s, last: {at, outcome: "ok"|"failed", copy, ppma_version,
//                error} | null, last_ok_at }   (the `backup` field of /_local/status; null = off)
// The export is a plaintext zip of the space (docs/specs/export-format.md). Neither has a preview
// stand-in: a preview shows no backup and downloads nothing.

export const backup = {
  /** The automatic backup's state: `null` when this PPMA runs no backup (or in preview). */
  status: () =>
    live(
      "backup",
      async () => (await call("GET", `/_local/status?space=${FLOW_SPACE}`)).backup ?? null,
      () => null,
      PROBE,
    ),
  /** The export zip as a Blob and the file name PPMA gave it. Needs the live route. */
  export: async () => {
    if (sources.backup.mode !== "live") await backup.status();
    if (sources.backup.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not connected, so there is nothing to export. Open PPMA from its desktop app and retry."));
    }
    let response;
    try {
      response = await fetch(`/_local/export?space=${FLOW_SPACE}`, { headers: headersFor(), cache: "no-store" });
    } catch {
      throw new PpmaError(0, t("PPMA is not reachable."));
    }
    if (response.status === 404 || response.status === 405) {
      throw new PpmaError(response.status, t("This PPMA can't export yet."));
    }
    if (!response.ok) throw new PpmaError(response.status, await detailOf(response));
    const disposition = response.headers.get("Content-Disposition") ?? "";
    const name = /filename="([^"]+)"/.exec(disposition)?.[1] ?? "ppma-export.zip";
    return { blob: await response.blob(), name };
  },
};

// ------------------------------------------------------------------ timezone (Core, #668)
//
// UserZone { zone, source: "pinned"|"detected"|"default", detected, detected_at, pinned, pinned_at }
// The page reports the browser's zone on every load (`detected`), so PPMA follows the user when
// they travel; a pinned zone wins. Preview keeps nothing and sends nothing.

const previewZone = (detected = null) => ({
  zone: detected ?? "UTC",
  source: detected ? "detected" : "default",
  detected,
  detected_at: null,
  pinned: null,
  pinned_at: null,
});

export const timezone = {
  get: () => live("timezone", () => call("GET", "/_local/timezone"), () => previewZone(), PROBE),
  /** Report the zone this page runs in; the answer is the zone PPMA now writes in. */
  detected: (zone) =>
    live("timezone", () => call("POST", "/_local/timezone/detected", { zone }), () => previewZone(zone), PROBE),
  /** Pin `zone`, or `null` for automatic. Needs the live route: preview saves nothing. */
  pin: async (zone) => {
    if (sources.timezone.mode !== "live") await timezone.get();
    if (sources.timezone.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not connected, so nothing was saved. Open PPMA from its desktop app and retry."));
    }
    return call("PUT", "/_local/timezone", { zone });
  },
};

// ------------------------------------------------------------------ about (#1314)
//
// About { version, commit, install: { channel, ref, version, commit } | null, contracts,
//         os: { name, version }, arch, python }   (names and versions only, never a secret)
// Preview shows sample values with ?sample=1 and nothing otherwise.

export const about = {
  get: () => live("about", () => call("GET", "/_local/about"), preview.about, PROBE),
};

// ------------------------------------------------------------------ proactivity (Core, #820)
//
// Proactivity { value, level, pinned, set_at, levels: [{value, level, summary}], window_days,
//               counts: {asks, notifications, actions, missions, held} }
// PUT snaps the value to the nearest stop. Preview shows Balanced and sends nothing.

const PREVIEW_LEVELS = [
  { value: 0, level: "off", summary: t("PPMA only answers what you ask it. It starts nothing on its own.") },
  { value: 0.25, level: "quiet", summary: t("PPMA answers you and finishes work already under way, but opens nothing new.") },
  { value: 0.5, level: "balanced", summary: t("PPMA acts when acting clearly helps you now.") },
  { value: 0.75, level: "active", summary: t("PPMA looks for next steps and takes or suggests them rather than wait.") },
  { value: 1, level: "eager", summary: t("PPMA moves every open matter forward, and asks you whenever a choice is yours.") },
];

const previewProactivity = () => ({
  value: 0.5,
  level: "balanced",
  pinned: false,
  set_at: null,
  levels: PREVIEW_LEVELS,
  window_days: 7,
  counts: { asks: 0, notifications: 0, actions: 0, missions: 0, held: 0 },
});

export const proactivity = {
  get: () => live("proactivity", () => call("GET", "/_local/proactivity"), previewProactivity, PROBE),
  /** Set the dial; needs the live route: preview saves nothing. */
  set: async (value) => {
    if (sources.proactivity.mode !== "live") await proactivity.get();
    if (sources.proactivity.mode !== "live") {
      throw new PpmaError(503, t("PPMA is not connected, so nothing was saved. Open PPMA from its desktop app and retry."));
    }
    return call("PUT", "/_local/proactivity", { value });
  },
};

// ------------------------------------------------------------------ apps (bridge, #290)
//
// AppLink      { app_id, name, kind: "native"|"connector", shares: string[],
//                status: "connected"|"disconnected"|"not_supported", status_detail,
//                contract_version, linked_at, last_seen_at }
// AppCandidate { candidate_id, name, kind, source: "this_machine"|"network"|"bridge",
//                description, contract_version, compatible: boolean, reason }
// LinkRequest  { candidate_id } | { address }

/** Tell the page the linked apps changed (the home screen's orbit redraws at once). */
const appsChanged = (result) => {
  if (typeof globalThis.dispatchEvent === "function") globalThis.dispatchEvent(new Event("ppma:apps-changed"));
  return result;
};

export const apps = {
  list: (signal) => live("apps", () => call("GET", "/_local/apps", undefined, { signal }), preview.apps.list, PROBE),
  available: () =>
    live("apps", () => call("GET", "/_local/apps/available"), preview.apps.available, PROBE),
  link: (request) =>
    live(
      "apps",
      () => call("POST", "/_local/apps", request),
      () => preview.apps.link(request),
    ).then(appsChanged),
  unlink: (appId) =>
    live(
      "apps",
      () => call("DELETE", `/_local/apps/${encodeURIComponent(appId)}`),
      () => preview.apps.unlink(appId),
    ).then(appsChanged),
  // Folders { label, folders: string[] }: what a linked app watches (the code connector's
  // repositories, #663). A 404 means it has none PPMA can change; a preview has none. Paths travel
  // in the body, never in the URL.
  folders: (appId) =>
    live("apps", () => call("GET", `/_local/apps/${encodeURIComponent(appId)}/folders`), () => null),
  addFolder: (appId, path) =>
    live(
      "apps",
      () => call("POST", `/_local/apps/${encodeURIComponent(appId)}/folders`, { path }),
      () => null,
    ),
  removeFolder: (appId, path) =>
    live(
      "apps",
      () => call("POST", `/_local/apps/${encodeURIComponent(appId)}/folders/remove`, { path }),
      () => null,
    ),
};

// ------------------------------------------------------------------ connectors (bridge, #543)
//
// ConnectorOffer { app, distribution, version, description, installed, installed_version,
//                  compatible: boolean, reason, source: "shipped" | "download" }
// DownloadState  { state: "available" | "rolling" | "no_release" | "no_access" | "offline"
//                         | "unverified", release }
// AccountStatus  { app, state: "none"|"waiting"|"connected"|"failed", account, has_client, url,
//                  detail }
// The connectors this install ships, and those its own release offers as signed downloads. Adding
// one installs it in the bridge; it then shows up among the apps to link once its account is
// connected. Connecting starts Google's sign-in in the system browser and returns at once; the
// status says when it is done.

export const connectors = {
  list: () => live("apps", () => call("GET", "/_local/connectors"), preview.connectors.list),
  downloads: () =>
    live("apps", () => call("GET", "/_local/connectors/downloads"), preview.connectors.downloads),
  add: (app) =>
    live(
      "apps",
      () => call("POST", `/_local/connectors/${encodeURIComponent(app)}`),
      () => preview.connectors.add(app),
    ),
  remove: (app) =>
    live(
      "apps",
      () => call("DELETE", `/_local/connectors/${encodeURIComponent(app)}`),
      () => preview.connectors.remove(app),
    ),
  account: (app) =>
    live(
      "apps",
      () => call("GET", `/_local/connectors/${encodeURIComponent(app)}/account`),
      () => preview.connectors.account(app),
    ),
  /** { account, test_account: true, client: <the Desktop OAuth client JSON> | null } */
  connect: (app, request) =>
    live(
      "apps",
      () => call("POST", `/_local/connectors/${encodeURIComponent(app)}/account`, request),
      () => preview.connectors.connect(app, request),
    ),
  /** Stops a sign-in under way (#658): Google never calls back after refusing an account. */
  cancel: (app) =>
    live(
      "apps",
      () => call("DELETE", `/_local/connectors/${encodeURIComponent(app)}/account`),
      () => preview.connectors.cancel(app),
    ),
};

// ------------------------------------------------------------------ imports (bridge, #345)
//
// ImportFormat { format_id, label, extensions: string[], description }
// ImportJob    { import_id, file_name, format_id, status: "queued"|"importing"|"done"|"failed",
//                detail, events: number|null, created_at, finished_at }
// An import never writes memory directly: the importer posts the file's facts as events on the
// one ingestion path, with their original occurred_at (docs/specs/ppma-app.md §3.4).

export const imports = {
  formats: () =>
    live("imports", () => call("GET", "/_local/imports/formats"), preview.imports.formats, PROBE),
  list: () => live("imports", () => call("GET", "/_local/imports"), preview.imports.list, PROBE),
  /** One import of one or more files: PPMA keeps them and reads them as one import session. */
  upload: (files, formatId = null, sensitivity = null) => {
    const list = [...files];
    const form = new FormData();
    for (const file of list) form.append("file", file, file.name);
    if (formatId) form.append("format_id", formatId);
    return live(
      "imports",
      () => call("POST", sensitivity ? `/_local/imports?sensitivity=${encodeURIComponent(sensitivity)}` : "/_local/imports", form),
      () => preview.imports.upload(list, formatId),
    );
  },
  /** Read a past import's kept files again as a new import (#530); nothing is uploaded. */
  again: (importId) =>
    live(
      "imports",
      () => call("POST", `/_local/imports/${encodeURIComponent(importId)}/again`),
      () => preview.imports.again(importId),
    ),
};

// ------------------------------------------------------------------ what PPMA set aside (#530)
//
// /_local/status's flow.refused.recent: the engine refusals the tally keeps
// ({ at, task, engine, level, missing: label[] }). A diagnostic read, not an area of its own: it
// never changes the connection light, and a PPMA without it reads as "nothing set aside".

export async function refusals() {
  try {
    const status = await call("GET", "/_local/status?space=me");
    return status?.flow?.refused?.recent ?? [];
  } catch {
    return preview.refusals();
  }
}

// ------------------------------------------------------------------ feed (bridge inbox, #286)
//
// FeedItem     { id, kind: "notification"|"question"|"brief", title, body,
//                status: "pending"|"answered"|"dismissed"|"expired"|"delivered",
//                severity: "info"|"warning"|"critical", decision_id, created_at,
//                options: string[]|null, allow_free_text, link, answer: {answer, option_index}|null,
//                expires_at: string|null (questions; the desktop window closes at it, #1043) }
// Explanation  { decision_id, rationale, basis: [{ kind, ref, note }] }   (north contract)

export const feed = {
  // Once the Feed has been live, a read failure is an error the caller shows, never a fallback to
  // preview samples: real messages are never swapped for stand-ins (#1528 §8.3).
  list: () =>
    sources.feed.mode === "live"
      ? call("GET", "/_local/feed")
      : live("feed", () => call("GET", "/_local/feed"), preview.feed.list, PROBE),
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
  /** Answer an app's own confirmation (#1650): action allow|dont_allow|dismiss, with the
   *  `digest` of the words shown, so the app refuses (409) an answer to words since changed. */
  confirm: (id, action, digest) =>
    live(
      "feed",
      () => call("POST", `/_local/feed/${encodeURIComponent(id)}/confirm`, { action, digest }),
      () => preview.feed.confirm(id, action),
    ),
  why: (id) =>
    live(
      "feed",
      () => call("GET", `/_local/feed/${encodeURIComponent(id)}/why`),
      () => preview.feed.why(id),
    ),
  /** Activate one publication the target withheld (#2211, #2223): the owner's own click after
   *  their policy asked. The committed record, not this reply, is what the Feed shows next. */
  activate: (delivery) =>
    live(
      "feed",
      () => call("POST", `/_local/deliveries/${encodeURIComponent(delivery)}/promote`),
      () => preview.feed.activate(delivery),
    ),
  /** Ask PPMA to do something (#653): the inbox posts it as a `user.request`; → { id, text }. */
  ask: (text, { signal } = {}) =>
    live("feed", () => call("POST", "/_local/requests", { text }, { signal }), () => preview.feed.ask(text)),

  /**
   * Keep `onItems(items)` current: the full list, oldest first. Live over SSE
   * (`/_local/feed/events`, each `data:` frame the whole list), read with fetch so the setup token
   * header goes along (EventSource can't send headers, and the token never goes in a URL). Polls
   * every 5 s while the stream is down. A read that fails calls `onError(error)` and changes
   * nothing: the page keeps the last real messages instead of an empty list (#1528 §8.3).
   * Returns a stop function.
   */
  subscribe(onItems, { onError = () => {} } = {}) {
    const abort = new AbortController();
    let timer = null;
    const stopped = () => abort.signal.aborted;
    // One read that either lands or reports; an early failure must not look like an empty Feed.
    const deliver = async () => {
      try {
        onItems(await feed.list());
      } catch (error) {
        if (stopped()) return;
        onError(error);
      }
    };
    const poll = async () => {
      await deliver();
      if (!stopped()) timer = window.setTimeout(connect, 5000);
    };
    const connect = async () => {
      timer = null;
      try {
        // A dropped or refused stream is not a Feed failure: polling takes over, quietly.
        await readEvents("/_local/feed/events", onItems, abort.signal);
      } catch {
        /* fall through to polling */
      }
      if (!stopped()) poll();
    };
    (async () => {
      await deliver();
      if (stopped()) return;
      if (sources.feed.mode === "preview") preview.feed.watch(onItems);
      else connect();
    })();
    return () => {
      abort.abort();
      if (timer !== null) window.clearTimeout(timer);
      preview.feed.watch(null);
    };
  },
};

/** Read a server-sent event stream with fetch; calls onData(JSON) per `data:` event until it ends. */
async function readEvents(path, onData, signal) {
  const headers = headersFor();
  headers.Accept = "text/event-stream";
  const response = await fetch(path, { headers, signal, cache: "no-store" });
  if (!response.ok || !response.body) throw new PpmaError(response.status, "stream unavailable");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value.replace(/\r\n?/g, "\n");
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const data = block
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).replace(/^ /, ""))
        .join("\n");
      if (!data) continue; // heartbeat or comment
      try {
        onData(JSON.parse(data));
      } catch {
        /* ignore a malformed frame */
      }
    }
  }
}

// ------------------------------------------------------------------ what PPMA knows (Core, #480)
//
// The owner's read of the space: the about_me memory view (statements with their origin), the
// dispatches and the plans (work at hand, work done). All are owner-only routes of the north
// contract. The one write is a correction of a statement (#1032): the inbox posts it as a
// user.correction, and the Core decides what it does to memory.

const MEMORY_SPACE = "me";

export const memory = {
  /** The about_me statements, or [] while the space holds nothing yet. */
  aboutMe: async () => {
    const list = await live("memory", () => call("GET", `/v0/spaces/${MEMORY_SPACE}/memory/views`), preview.memory.views, PROBE);
    if (!list.views.some((view) => view.view === "about_me")) return { statements: [], updated_at: null };
    return live(
      "memory",
      () => call("GET", `/v0/spaces/${MEMORY_SPACE}/memory/views/about_me`),
      preview.memory.aboutMe,
    );
  },
  /**
   * Correct one statement: action "replace" (text is what is true instead), "wrong" or "forget".
   * Only on a live PPMA: a preview has nothing to correct, and sends nothing.
   */
  correct: (statementId, action, text) =>
    call("POST", "/_local/corrections", { statement_id: statementId, action, text }),
  dispatches: () =>
    // Its own area: a backend without the dispatch route must not turn about_me into preview.
    live("work", () => call("GET", `/v0/spaces/${MEMORY_SPACE}/dispatches`), preview.memory.dispatches, PROBE).then(
      (list) => list.dispatches,
    ),
  /**
   * The Commander's plans, or [] on a backend that doesn't serve the route yet. Its own read, not
   * gated on the dispatches probe, so the panel reads it beside the others (#836 review F2); with
   * no PPMA to reach it shows the samples, like the rest of the page.
   */
  plans: async () => {
    try {
      const result = await call("GET", `/v0/spaces/${MEMORY_SPACE}/plans`);
      return result?.items ?? [];
    } catch (error) {
      if (!(error instanceof Missing)) throw error;
      if (error.status === 404 || error.status === 405) return [];
      return (await preview.memory.plans()).items ?? [];
    }
  },
  /**
   * Missions the Core decided but holds for the owner's answers (#839), or [] on a backend that
   * doesn't serve the route yet. Like the plans, its own read beside the others.
   */
  heldMissions: async () => {
    try {
      const result = await call("GET", `/v0/spaces/${MEMORY_SPACE}/held-missions`);
      return result?.items ?? [];
    } catch (error) {
      if (!(error instanceof Missing)) throw error;
      if (error.status === 404 || error.status === 405) return [];
      return (await preview.memory.heldMissions()).items ?? [];
    }
  },
};


/** Fetch only a PPMA task-artifact link with owner auth; never put the token in a URL. */
export async function downloadArtifact(path) {
  const url = new URL(path, location.origin);
  if (url.origin !== location.origin || !/^\/_local\/artifacts\/[^/]+\/[0-9a-f]{64}$/.test(url.pathname)) {
    throw new PpmaError(400, "Invalid task artifact link.");
  }
  const response = await fetch(url.href, { headers: headersFor(), cache: "no-store" });
  if (!response.ok) throw new PpmaError(response.status, await detailOf(response));
  return response.blob();
}
// Interruption settings have no writable preview: only the owner can pin the real policy.
export const interruptions = {
  get: () => call("GET", "/_local/interruptions"),
  set: (setting) => call("PUT", "/_local/interruptions", setting),
};

// ------------------------------------------------------------------ internal profiler (#1530)
//
// ProfileStatus { enabled_requested, enabled_effective, state: "off"|"on"|"degraded"|"error",
//                 settings_revision, dropped_records, last_error_code, log_path, active_traces }
// The saved preference and what is really on. There is no preview stand-in: a server without the
// route (404/405) is unsupported, not "off", and a write sends only the switch and the revision
// the page read, so a 409 means someone else changed it and the page must read it again.

export const profiling = {
  status: ({ signal } = {}) => call("GET", "/_local/profiling", undefined, { signal }),
  set: (enabled, expectedRevision, { signal } = {}) =>
    call("PUT", "/_local/profiling", { enabled, expected_revision: expectedRevision }, { signal }),
};
