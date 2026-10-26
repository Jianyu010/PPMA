// Token-only, advisory usage warnings (#677, #779). Existing /_local/status does not
// perform inference. The threshold is a per-browser UI preference, not a budget. #677: the
// rows split cached and uncached input (the tally's input_tokens includes the cached part),
// and the threshold applies to billable-equivalent tokens: uncached input plus output.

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
// The latest observed cumulative counts, shared with beginUsageSession() (#779). #677: the
// per-field counts ride along — input includes the cached part; cache_read and
// unreported_read are null when the backend does not report cache use.
let lastKnown = null;

// Quick values that fill the free-form threshold field. 0 disables the warning.
export const WARNING_LEVELS = [
  { tokens: 0, label: t("Off") },
  { tokens: 10000, label: t("10k") },
  { tokens: 20000, label: t("20k") },
  { tokens: 50000, label: t("50k") },
  { tokens: 100000, label: t("100k") },
];

// A non-negative safe-integer count, or null when unknown.
function count(value) {
  return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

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
  const split = completedLiveTokenSplit(snapshot);
  if (split === null) return null;
  const total = split.input + split.output;
  return Number.isSafeInteger(total) ? total : null;
}

// #677: Input and output tokens of the live side, separately; null when unknown.
export function completedLiveTokenSplit(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return null;
  const live = snapshot.live;
  if (!live || typeof live !== "object") return null;
  const input = live.input_tokens;
  const output = live.output_tokens;
  if (count(input) === null || count(output) === null) return null;
  return { input, output };
}

// Calls recorded in completed live calls from a status tally; null when unknown.
export function completedLiveCalls(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return null;
  const calls = snapshot.live?.calls;
  return count(calls);
}

// A counterfactual estimate, separate from actual use: only direct live local replies with
// no API attempt qualify. Older backends and malformed counters are unknown, never zero.
export function localSavings(snapshot) {
  const saved = snapshot?.local_savings;
  if (!saved || typeof saved !== "object") return null;
  const tokens = count(saved.estimated_api_tokens_saved);
  const replies = count(saved.local_only_answers);
  const unknown = count(saved.unestimated_answers);
  if (tokens === null || replies === null || unknown === null || unknown > replies) return null;
  return { tokens, replies, unknown };
}

// #677: Prompt-cache read tokens the live side's engines reported; null when the backend
// does not report cache use at all (an older backend). input_tokens includes these tokens.
export function completedLiveCacheRead(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return null;
  return count(snapshot.live?.cache_read_tokens);
}

// #677: Live asks whose engine did not report cache use; null when the backend does not
// report it. Their input is counted as new (uncached), never zero-filled.
export function completedLiveCacheUnreportedRead(snapshot) {
  if (!snapshot || typeof snapshot !== "object") return null;
  return count(snapshot.live?.cache_unreported?.read);
}

// #677: Input tokens not read from the prompt cache: the tally's input includes the cached
// part, so the uncached part is input minus the cache reads, never below zero. An unknown
// cache count counts the whole input as new (conservative).
export function uncachedInput(input, cacheRead) {
  if (count(input) === null) return null;
  return Math.max(0, input - (count(cacheRead) ?? 0));
}

// #677: Billable-equivalent tokens — uncached input plus output. Cached input is excluded
// because the provider reads it from its prompt cache at a fraction of the price.
export function billableTokens(input, output, cacheRead) {
  const uncached = uncachedInput(input, cacheRead);
  const out = count(output);
  return uncached === null || out === null ? null : uncached + out;
}

// #677: The live side's counts from a status tally, per field.
function liveCounts(tally) {
  const split = completedLiveTokenSplit(tally);
  return {
    tokens: completedLiveTokens(tally),
    calls: completedLiveCalls(tally),
    input: split?.input ?? null,
    output: split?.output ?? null,
    cache_read: completedLiveCacheRead(tally),
    unreported_read: completedLiveCacheUnreportedRead(tally),
    savings: localSavings(tally),
  };
}

// #677: The stored session baseline: the per-field counts ride along, so the session splits
// cached and uncached tokens. An older saved baseline carries only tokens and calls.
function baselineFrom(counts) {
  return {
    tokens: count(counts.tokens) ?? 0,
    calls: count(counts.calls),
    input: count(counts.input),
    output: count(counts.output),
    cache_read: count(counts.cache_read),
  };
}

// #779, #677: PPMA's counters restart at zero with PPMA itself: each count only grows while
// PPMA runs, so a baseline count above the same current count is from before that restart
// and the session counts from the restart — tokens, calls or any per-field count.
function baselineBeforeRestart(baseline, current) {
  const now = current ?? {};
  return [["tokens"], ["calls"], ["input"], ["output"], ["cache_read"]]
    .some(([field]) => {
      const before = count(baseline?.[field]);
      const seen = count(now[field]);
      return before !== null && seen !== null && before > seen;
    });
}

// #779, #677: The session counts from the session's start; the total is the cumulative
// count. ``current`` is the latest tally's counts (``{tokens, calls, input, output,
// cache_read, unreported_read}``; the per-field counts may be null when the backend does
// not report them) and ``baseline`` the session's start (``{tokens, calls, input, output,
// cache_read}``; an older saved baseline carries only tokens and calls, so the session's
// split is unknown). Either count may be null (unknown).
export function usageCounters(current, baseline) {
  const now = current ?? {};
  const totalTokens = count(now.tokens);
  if (totalTokens === null) return null;
  const totalCalls = count(now.calls);
  const base = baseline ?? {};
  // No session yet counts from zero; a session begun while a count was unknown cannot count
  // it, so it stays unknown, never the total (#838 review F8).
  let baseTokens = count(base.tokens) ?? 0;
  let baseCalls = baseline == null ? 0 : count(base.calls);
  let baseInput = baseline == null ? 0 : count(base.input);
  let baseOutput = baseline == null ? 0 : count(base.output);
  let baseCacheRead = baseline == null ? 0 : count(base.cache_read);
  // A baseline from before a PPMA restart counts the session from the restart (#779 review).
  if (baselineBeforeRestart(base, now)) {
    baseTokens = 0;
    baseCalls = 0;
    baseInput = 0;
    baseOutput = 0;
    baseCacheRead = 0;
  }
  const totalInput = count(now.input);
  const totalOutput = count(now.output);
  const totalCacheRead = count(now.cache_read);
  const totalSplit = totalInput !== null && totalOutput !== null && totalCacheRead !== null;
  // The session's split exists only when both sides carry the per-field counts: a
  // tokens-only baseline (an older saved session) leaves it unknown.
  const split = totalSplit
    && baseInput !== null && baseOutput !== null && baseCacheRead !== null;
  const sessionInput = split ? Math.max(0, totalInput - baseInput) : null;
  const sessionOutput = split ? Math.max(0, totalOutput - baseOutput) : null;
  const sessionCacheRead = split ? Math.max(0, totalCacheRead - baseCacheRead) : null;
  const sessionUncached = split ? Math.max(0, sessionInput - sessionCacheRead) : null;
  const sessionTokens = Math.max(0, totalTokens - baseTokens);
  return {
    session: {
      tokens: sessionTokens,
      calls: totalCalls === null || baseCalls === null ? null : Math.max(0, totalCalls - baseCalls),
      input: sessionInput,
      output: sessionOutput,
      cache_read: sessionCacheRead,
      uncached: sessionUncached,
      // The warning's billable-equivalent tokens: an unknown split counts the whole session
      // as uncached (conservative).
      billable: split ? sessionUncached + sessionOutput : sessionTokens,
      split,
    },
    total: {
      tokens: totalTokens,
      calls: totalCalls,
      input: totalInput,
      output: totalOutput,
      cache_read: totalCacheRead,
      uncached: totalSplit ? uncachedInput(totalInput, totalCacheRead) : null,
      split: totalSplit,
    },
    // Live asks whose engine did not report cache use: their input is counted as new.
    unreported_read: count(now.unreported_read),
  };
}

// #779, #677: The integer multiple of the threshold the session's billable-equivalent tokens
// have reached (1, 2, …), or 0 below it.
export function warningMultiple(threshold, sessionBillable) {
  if (!Number.isSafeInteger(threshold) || threshold <= 0) return 0;
  if (!Number.isSafeInteger(sessionBillable) || sessionBillable < threshold) return 0;
  return Math.floor(sessionBillable / threshold);
}

// #779: Warn when a new multiple is reached; a dismissed multiple stays silent until the next one.
export function shouldWarn(threshold, sessionBillable, acknowledgedMultiple) {
  const multiple = warningMultiple(threshold, sessionBillable);
  if (multiple < 1) return false;
  const acknowledged = Number.isSafeInteger(acknowledgedMultiple) && acknowledgedMultiple > 0
    ? acknowledgedMultiple
    : 0;
  return multiple > acknowledged;
}

// #779: The multiple to remember once the warning for this session is dismissed.
export function acknowledgedMultipleFor(threshold, sessionBillable) {
  return Math.max(1, warningMultiple(threshold, sessionBillable));
}

// #779: "20k" for round thousands, else the plain localized number.
export function formatTokenCount(value) {
  if (!Number.isFinite(value) || value < 0) return String(value);
  if (value >= 1000 && value % 1000 === 0) return t("{n}k", { n: value / 1000 });
  return Math.round(value).toLocaleString(locale());
}

// #677: Compact counts for the usage rows: "340k", "1.2M", "990" — one decimal at most.
// Locale-independent (no grouping), unlike the full totals the fallback rows show.
export function formatCompact(value) {
  if (!Number.isFinite(value) || value < 0) return String(value);
  if (value < 1000) return String(Math.round(value));
  // The suffix the value itself reaches, so 950,000 is "950k", not "1M" (#1051 F3); only a
  // value that rounds up to 1000 of it moves to the next suffix, so 999,950 is "1M", never
  // "1000k" or the raw digits (F2).
  const scales = [["k", 1e3], ["M", 1e6], ["B", 1e9]];
  let index = scales.findLastIndex(([, scale]) => value >= scale);
  let scaled = Math.round((value / scales[index][1]) * 10) / 10;
  if (scaled >= 1000 && index < scales.length - 1) {
    index += 1;
    scaled = Math.round((value / scales[index][1]) * 10) / 10;
  }
  return `${scaled % 1 === 0 ? scaled : scaled.toFixed(1)}${scales[index][0]}`;
}

// #779: Whether a *saved* Backend change differs from the previously saved one: the backend
// kind, model, API URL and key presence -- anything in the model box. An unsaved edit never
// reaches here, and a save of identical settings is not a change.
function backendSignature(settings) {
  const view = settings ?? {};
  const kind = view.kind ?? null;
  if (kind === null) return "none";
  const model = String(view.model ?? "").trim() || null;
  // A JiuwenSwarm gateway is URL-addressed like an API endpoint, so its URL is part of the
  // signature too (#807); a CLI has none.
  const keyed = kind === "openai" || kind === "jiuwenswarm-a2a";
  return JSON.stringify({
    kind,
    model,
    base_url: keyed ? (view.base_url ?? null) : null,
    allow_insecure_http: keyed ? Boolean(view.allow_insecure_http) : false,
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
      // #677: an older saved baseline has only tokens and calls; its missing per-field
      // counts stay unknown (null), never zero.
      return {
        tokens: count(parsed.tokens) ?? 0,
        calls: count(parsed.calls),
        input: count(parsed.input),
        output: count(parsed.output),
        cache_read: count(parsed.cache_read),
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
 * #779, #677: Begin a new current session at the latest observed cumulative counts. A saved
 * Backend change calls this; an unsaved edit does not. The acknowledged multiple resets to
 * zero so the warning can fire again from the new session's first threshold. Called with
 * the counts object (the default, straight from the last tally) the baseline stores the
 * per-field counts too, so the session splits cached and uncached tokens; a bare token
 * number stores a tokens-only baseline whose split is unknown until the next session
 * begins.
 */
export function beginUsageSession(counts = lastKnown, calls = undefined) {
  let baseline = null;
  if (counts !== null && typeof counts === "object") {
    if (count(counts.tokens) !== null) baseline = baselineFrom(counts);
  } else if (count(counts) !== null) {
    baseline = {
      tokens: counts,
      calls: calls !== undefined ? count(calls) : count(lastKnown?.calls),
    };
  }
  // Counts not read yet: the next poll's counts become the baseline, never zero.
  writeRaw(SESSION_KEY, JSON.stringify(baseline ?? { pending: true }));
  writeAcknowledged(0);
  window.dispatchEvent?.(new Event("ppma:usage-session"));
}

/**
 * #779, #870, #677: Draw session/total counts and the dismissible warning in one fixed
 * dock. Each row splits the cache when the counts carry it: "<uncached> new · <cached>
 * cached · <output> out · <calls> calls" in compact numbers; without the cache fields (an
 * older backend, or a session whose baseline is tokens-only) a row keeps the single total.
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

  // An unknown call count is left out, never shown as zero (#838 review F4). Whole sentences
  // with placeholders, so a language can order the words its own way (#946).
  const splitRow = (label, counts) => {
    const vars = {
      uncached: formatCompact(counts.uncached),
      cached: formatCompact(counts.cache_read),
      output: formatCompact(counts.output),
    };
    return h("div", { class: "usage-display-row" },
      h("span", { class: "usage-display-label" }, label),
      h("span", { class: "usage-display-value" },
        Number.isSafeInteger(counts.calls)
          ? t("{uncached} new · {cached} cached · {output} out · {calls} calls",
            { ...vars, calls: counts.calls.toLocaleString(locale()) })
          : t("{uncached} new · {cached} cached · {output} out", vars)));
  };
  const totalRow = (label, counts) =>
    h("div", { class: "usage-display-row" },
      h("span", { class: "usage-display-label" }, label),
      h("span", { class: "usage-display-value" },
        Number.isSafeInteger(counts.calls)
          ? t("{tokens} tokens · {calls} calls", {
            tokens: counts.tokens.toLocaleString(locale()),
            calls: counts.calls.toLocaleString(locale()),
          })
          : t("{tokens} tokens", { tokens: counts.tokens.toLocaleString(locale()) })));
  const usageRow = (label, counts) => (counts.split ? splitRow : totalRow)(label, counts);

  const dismiss = () => {
    if (stopped || session === null) return;
    const limit = usageThreshold();
    if (!shouldWarn(limit, session.billable, readAcknowledged())) return;
    writeAcknowledged(acknowledgedMultipleFor(limit, session.billable));
    paint();
  };

  const paint = () => {
    if (stopped) return;
    const limit = usageThreshold();
    let baseline = readSession();
    if (baseline?.pending && count(lastKnown?.tokens) !== null) {
      baseline = baselineFrom(lastKnown);
      writeRaw(SESSION_KEY, JSON.stringify(baseline));
    } else if (baseline !== null && !baseline.pending && baselineBeforeRestart(baseline, lastKnown)) {
      // PPMA restarted and its counters with it: a new session from the restart, so a warning
      // dismissed before it does not silence this one (#838 review F1). The zero baseline
      // carries the per-field counts, so the restarted session splits the cache too (#677).
      baseline = { tokens: 0, calls: 0, input: 0, output: 0, cache_read: 0 };
      writeRaw(SESSION_KEY, JSON.stringify(baseline));
      writeAcknowledged(0);
    }
    const counters = usageCounters(lastKnown, baseline?.pending ? null : baseline);
    session = counters?.session ?? null;
    if (display) {
      // A failed read keeps the last counts, marked as not current (#838 review F3). The box
      // takes no pointer events (it never blocks the page), so the mark is a visible line, not a
      // tooltip (F5); with no counts the box is empty and hidden (F6).
      display.setAttribute("data-stale", stale ? "true" : "false");
      fill(display, counters === null
        ? null
        : [
            usageRow(t("Session"), counters.session),
            usageRow(t("Total"), counters.total),
            lastKnown?.savings && h("div", {
              class: "usage-display-row usage-display-local", "data-local-savings": "",
            },
              h("span", { class: "usage-display-label" }, t("Local saved")),
              h("span", { class: "usage-display-value" }, t("{tokens} API tokens (estimate)", {
                tokens: formatCompact(lastKnown.savings.tokens),
              }))),
            lastKnown?.savings && h("div", { class: "usage-display-note" },
              t("{count} direct local replies since PPMA started; fallback and shadow runs excluded. Local tokenization estimates API work, not actual billing.", {
                count: lastKnown.savings.replies.toLocaleString(locale()),
              })),
            lastKnown?.savings?.unknown > 0 && h("div", { class: "usage-display-note" },
              t("Local replies not estimated: {count} (usage unknown or multiple calls).", {
                count: lastKnown.savings.unknown.toLocaleString(locale()),
              })),
            (counters.session.split || counters.total.split)
              // Why cached input is cheap, as a visible line: the dock takes no pointer events,
              // so a title tooltip would never show (#1051 F1).
              ? h("div", { class: "usage-display-note" },
                  t("Cached input is read from the provider's prompt cache, at a small fraction of the price of new input."))
              : null,
            counters.unreported_read !== null && counters.unreported_read > 0
              ? h("div", { class: "usage-display-note" },
                  t("Cache use not reported for {count} asks since PPMA started: their input is counted as new",
                    { count: counters.unreported_read.toLocaleString(locale()) }))
              : null,
            stale && h("div", { class: "usage-display-note" }, t("Not current: PPMA's usage could not be read just now")),
          ]);
    }
    if (!warning) return;
    if (counters !== null && shouldWarn(limit, counters.session.billable, readAcknowledged())) {
      fill(warning, h("div", { class: "usage-warning", role: "status", "data-usage-warning": "" },
        h("span", { class: "usage-warning-text" },
          t("Usage warning: billable token usage (uncached input + output, cached excluded) passed threshold of {limit}",
            { limit: formatTokenCount(limit) })),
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
          lastKnown = liveCounts(tally);
          stale = false;
          paint();
        }
      } catch {
        if (!stopped) {
          // Keep the last counts on screen, marked stale: usage only grows, so they are a floor,
          // never a claim of zero (#838 review F3). The next poll replaces them.
          stale = lastKnown !== null && lastKnown.tokens !== null;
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
