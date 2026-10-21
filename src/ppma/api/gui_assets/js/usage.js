// Token-only, advisory usage warnings (#677, #779). Existing /_local/status does not
// perform inference. The threshold is a per-browser UI preference, not a budget.

import { inference } from "./client.js";
import { fill, h } from "./dom.js";
import { locale, t } from "./i18n.js";

const THRESHOLD_KEY = "ppma:usage-warning-tokens:v1";
const SESSION_KEY = "ppma:usage-session:v1";
const ACK_KEY = "ppma:usage-warning-ack:v1";
const DEFAULT = 20000;
const POLL_MS = 30000;
const REQUEST_TIMEOUT_MS = 5000;
let fallback = DEFAULT;
// The latest observed cumulative counts, shared with beginUsageSession() (#779).
let lastKnownTokens = null;
let lastKnownCalls = null;

// Quick values that fill the free-form threshold field. 0 disables the warning.
export const WARNING_LEVELS = [
  { tokens: 0, label: t("Off") },
  { tokens: 10000, label: t("10k") },
  { tokens: 20000, label: t("20k") },
  { tokens: 50000, label: t("50k") },
  { tokens: 100000, label: t("100k") },
];

// Any non-negative integer is a valid threshold; floats round to the nearest whole number.
// Empty, negative, non-finite and non-numeric input is rejected (null), so a mistyped field
// keeps the value that was already saved.
export function normalizeThreshold(value) {
  if (value === null || value === undefined) return null;
  if (typeof value === "string" && value.trim() === "") return null;
  const number = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(number) || number < 0) return null;
  const rounded = Math.round(number);
  return Number.isSafeInteger(rounded) ? rounded : null;
}

function readRaw(key) {
  try {
    return window.localStorage?.getItem(key) ?? null;
  } catch {
    // Private/incognito contexts can refuse localStorage access.
    return null;
  }
}

function writeRaw(key, value) {
  try {
    window.localStorage?.setItem(key, value);
  } catch {
    // A writable browser store is not required to configure this session.
  }
}

export function usageThreshold() {
  const saved = readRaw(THRESHOLD_KEY);
  if (saved !== null && saved !== undefined) {
    const value = normalizeThreshold(saved);
    if (value !== null) return value;
  }
  return fallback;
}

export function setUsageThreshold(value) {
  const applied = normalizeThreshold(value);
  if (applied === null) return false;
  fallback = applied;
  writeRaw(THRESHOLD_KEY, String(applied));
  window.dispatchEvent?.(new Event("ppma:usage-threshold"));
  return true;
}

export function completedLiveTokens(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return null;
  const live = snapshot.live;
  if (!live || typeof live !== "object") return null;
  const input = live.input_tokens;
  const output = live.output_tokens;
  if (!Number.isSafeInteger(input) || input < 0 ||
      !Number.isSafeInteger(output) || output < 0) return null;
  const total = input + output;
  return Number.isSafeInteger(total) ? total : null;
}

// Calls recorded in completed live calls from a status tally; null when unknown.
export function completedLiveCalls(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return null;
  const calls = snapshot.live?.calls;
  return Number.isSafeInteger(calls) && calls >= 0 ? calls : null;
}

// #779: The session counts from the session's start; the total is the cumulative count.
// ``current`` and ``baseline`` are ``{tokens, calls}``; either count may be null (unknown).
export function usageCounters(current, baseline) {
  const now = current ?? {};
  const totalTokens = Number.isSafeInteger(now.tokens) && now.tokens >= 0 ? now.tokens : null;
  if (totalTokens === null) return null;
  const totalCalls = Number.isSafeInteger(now.calls) && now.calls >= 0 ? now.calls : null;
  const base = baseline ?? {};
  let baseTokens = Number.isSafeInteger(base.tokens) && base.tokens >= 0 ? base.tokens : 0;
  // No session yet counts from zero; a session begun while the call count was unknown cannot
  // count its calls, so they stay unknown, never the total (#838 review F8).
  let baseCalls = baseline == null ? 0
    : Number.isSafeInteger(base.calls) && base.calls >= 0 ? base.calls : null;
  // PPMA's counters restart at zero with PPMA: a baseline above the count is from before that
  // restart, so the session counts from the restart (#779 review).
  if (baseTokens > totalTokens
      || (totalCalls !== null && baseCalls !== null && baseCalls > totalCalls)) {
    baseTokens = 0;
    baseCalls = 0;
  }
  return {
    session: {
      tokens: Math.max(0, totalTokens - baseTokens),
      calls: totalCalls === null || baseCalls === null ? null : Math.max(0, totalCalls - baseCalls),
    },
    total: { tokens: totalTokens, calls: totalCalls },
  };
}

// #779: The integer multiple of the threshold the session has reached (1, 2, …), or 0 below it.
export function warningMultiple(threshold, sessionTokens) {
  if (!Number.isSafeInteger(threshold) || threshold <= 0) return 0;
  if (!Number.isSafeInteger(sessionTokens) || sessionTokens < threshold) return 0;
  return Math.floor(sessionTokens / threshold);
}

// #779: Warn when a new multiple is reached; a dismissed multiple stays silent until the next one.
export function shouldWarn(threshold, sessionTokens, acknowledgedMultiple) {
  const multiple = warningMultiple(threshold, sessionTokens);
  if (multiple < 1) return false;
  const acknowledged = Number.isSafeInteger(acknowledgedMultiple) && acknowledgedMultiple > 0
    ? acknowledgedMultiple
    : 0;
  return multiple > acknowledged;
}

// #779: The multiple to remember once the warning for this session is dismissed.
export function acknowledgedMultipleFor(threshold, sessionTokens) {
  return Math.max(1, warningMultiple(threshold, sessionTokens));
}

// #779: "20k" for round thousands, else the plain localized number.
export function formatTokenCount(value) {
  if (!Number.isFinite(value) || value < 0) return String(value);
  if (value >= 1000 && value % 1000 === 0) return t("{n}k", { n: value / 1000 });
  return Math.round(value).toLocaleString(locale());
}

// #779: Whether a *saved* Backend change differs from the previously saved one: the backend
// kind, model, API URL and key presence -- anything in the model box. An unsaved edit never
// reaches here, and a save of identical settings is not a change.
function backendSignature(settings) {
  const view = settings ?? {};
  const kind = view.kind ?? null;
  if (kind === null) return "none";
  const model = String(view.model ?? "").trim() || null;
  return JSON.stringify({
    kind,
    model,
    base_url: kind === "openai" ? (view.base_url ?? null) : null,
    allow_insecure_http: kind === "openai" ? Boolean(view.allow_insecure_http) : false,
    api_key: Boolean(view.api_key) || Boolean(view.has_api_key),
  });
}

export function backendSettingsChanged(previous, next) {
  return backendSignature(previous) !== backendSignature(next);
}

function readSession() {
  const raw = readRaw(SESSION_KEY);
  if (raw === null) return null;
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object") {
      if (parsed.pending === true) return { pending: true };
      return {
        tokens: Number.isSafeInteger(parsed.tokens) && parsed.tokens >= 0 ? parsed.tokens : 0,
        calls: Number.isSafeInteger(parsed.calls) && parsed.calls >= 0 ? parsed.calls : null,
      };
    }
  } catch {
    // A malformed value counts as no baseline: the session starts at zero.
  }
  return null;
}

function readAcknowledged() {
  const value = Number.parseInt(readRaw(ACK_KEY) ?? "", 10);
  return Number.isSafeInteger(value) && value > 0 ? value : 0;
}

function writeAcknowledged(multiple) {
  writeRaw(ACK_KEY, String(multiple));
}

/**
 * #779: Begin a new current session at the latest observed cumulative counts. A saved Backend
 * change calls this; an unsaved edit does not. The acknowledged multiple resets to zero so the
 * warning can fire again from the new session's first threshold.
 */
export function beginUsageSession(cumulative = lastKnownTokens, calls = lastKnownCalls) {
  // Counts not read yet: the next poll's counts become the baseline, never zero.
  writeRaw(SESSION_KEY, JSON.stringify(
    Number.isSafeInteger(cumulative) && cumulative >= 0
      ? { tokens: cumulative, calls: Number.isSafeInteger(calls) && calls >= 0 ? calls : null }
      : { pending: true },
  ));
  writeAcknowledged(0);
  window.dispatchEvent?.(new Event("ppma:usage-session"));
}

/**
 * #779, #870: Draw session/total counts and the dismissible warning in one fixed dock.
 * ``display`` and ``warning`` are the two host nodes; either may be null in a unit test.
 */
export function renderUsage({ display = null, warning = null } = {}) {
  let stopped = false;
  let polling = false;
  let pendingRefresh = false;
  let timer = null;
  let activeController = null;
  let session = null;
  let stale = false;

  // An unknown call count is left out, never shown as zero (#838 review F4).
  const counterRow = (label, tokens, calls) =>
    h("div", { class: "usage-display-row" },
      h("span", { class: "usage-display-label" }, label),
      h("span", { class: "usage-display-value" },
        Number.isSafeInteger(calls)
          ? t("{tokens} tokens · {calls} calls", {
            tokens: tokens.toLocaleString(locale()), calls: calls.toLocaleString(locale()),
          })
          : t("{tokens} tokens", { tokens: tokens.toLocaleString(locale()) })));

  const dismiss = () => {
    if (stopped || session === null) return;
    const limit = usageThreshold();
    if (!shouldWarn(limit, session.tokens, readAcknowledged())) return;
    writeAcknowledged(acknowledgedMultipleFor(limit, session.tokens));
    paint();
  };

  const paint = () => {
    if (stopped) return;
    const limit = usageThreshold();
    let baseline = readSession();
    if (baseline?.pending && lastKnownTokens !== null) {
      baseline = { tokens: lastKnownTokens, calls: lastKnownCalls };
      writeRaw(SESSION_KEY, JSON.stringify(baseline));
    } else if (baseline !== null && lastKnownTokens !== null && (baseline.tokens > lastKnownTokens
        || (lastKnownCalls !== null && baseline.calls !== null && baseline.calls > lastKnownCalls))) {
      // PPMA restarted and its counters with it: a new session from the restart, so a warning
      // dismissed before it does not silence this one (#838 review F1).
      baseline = { tokens: 0, calls: 0 };
      writeRaw(SESSION_KEY, JSON.stringify(baseline));
      writeAcknowledged(0);
    }
    const counters = usageCounters(
      { tokens: lastKnownTokens, calls: lastKnownCalls },
      baseline?.pending ? null : baseline,
    );
    session = counters?.session ?? null;
    if (display) {
      // A failed read keeps the last counts, marked as not current (#838 review F3). The box
      // takes no pointer events (it never blocks the page), so the mark is a visible line, not a
      // tooltip (F5); with no counts the box is empty and hidden (F6).
      display.setAttribute("data-stale", stale ? "true" : "false");
      fill(display, counters === null
        ? null
        : [
            counterRow(t("Session"), counters.session.tokens, counters.session.calls),
            counterRow(t("Total"), counters.total.tokens, counters.total.calls),
            stale && h("div", { class: "usage-display-note" }, t("Not current: PPMA's usage could not be read just now")),
          ]);
    }
    if (!warning) return;
    if (counters !== null && shouldWarn(limit, counters.session.tokens, readAcknowledged())) {
      fill(warning, h("div", { class: "usage-warning", role: "status", "data-usage-warning": "" },
        h("span", { class: "usage-warning-text" },
          t("Usage warning: token usage passed threshold of {limit}", { limit: formatTokenCount(limit) })),
        h("button", {
          class: "usage-warning-dismiss", type: "button",
          "aria-label": t("Dismiss usage warning"), onclick: dismiss,
        }, "×")));
    } else {
      fill(warning);
    }
  };

  const refresh = async () => {
    if (stopped) return;
    if (polling) {
      pendingRefresh = true;
      return;
    }
    polling = true;
    if (timer !== null) window.clearTimeout(timer);
    timer = null;
    try {
      const controller = new AbortController();
      activeController = controller;
      // The browser fetch accepts this signal, so a stalled server cannot
      // wedge the display loop indefinitely.
      const timeout = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
      try {
        const tally = await inference.tally(controller.signal);
        if (!stopped) {
          lastKnownTokens = completedLiveTokens(tally);
          lastKnownCalls = completedLiveCalls(tally);
          stale = false;
          paint();
        }
      } catch {
        if (!stopped) {
          // Keep the last counts on screen, marked stale: usage only grows, so they are a floor,
          // never a claim of zero (#838 review F3). The next poll replaces them.
          stale = lastKnownTokens !== null;
          paint();
        }
      } finally {
        window.clearTimeout(timeout);
        activeController = null;
      }
    } finally {
      polling = false;
      if (!stopped) {
        if (pendingRefresh) {
          pendingRefresh = false;
          refresh();
        } else {
          timer = window.setTimeout(refresh, POLL_MS);
        }
      }
    }
  };

  // A threshold change or a new session only repaints: the tally is unchanged.
  const onThresholdChange = () => {
    if (stopped) return;
    paint();
  };
  const onSessionChange = () => {
    if (stopped) return;
    paint();
  };

  window.addEventListener?.("ppma:usage-threshold", onThresholdChange);
  window.addEventListener?.("ppma:usage-session", onSessionChange);
  refresh();
  return () => {
    stopped = true;
    activeController?.abort();
    if (timer !== null) window.clearTimeout(timer);
    window.removeEventListener?.("ppma:usage-threshold", onThresholdChange);
    window.removeEventListener?.("ppma:usage-session", onSessionChange);
  };
}
