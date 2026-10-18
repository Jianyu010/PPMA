// Token-only, advisory usage warnings (#677). Existing /_local/status does not
// perform inference. The threshold is a per-browser UI preference, not a budget.
import { inference } from "./client.js";
import { fill, h } from "./dom.js";

const KEY = "ppma:usage-warning-tokens:v1";
const DEFAULT = 20000;
const POLL_MS = 30000;
const REQUEST_TIMEOUT_MS = 5000;
let fallback = DEFAULT;

export const WARNING_LEVELS = [
  { tokens: 0, label: "Off" },
  { tokens: 10000, label: "10,000 tokens" },
  { tokens: 20000, label: "20,000 tokens" },
  { tokens: 50000, label: "50,000 tokens" },
  { tokens: 100000, label: "100,000 tokens" },
];

export function usageThreshold() {
  try {
    const saved = window.localStorage?.getItem(KEY);
    if (saved !== null && saved !== undefined) {
      const value = Number(saved);
      if (WARNING_LEVELS.some((level) => level.tokens === value)) return value;
    }
  } catch {
    // Private/incognito contexts can refuse localStorage access.
  }
  return fallback;
}

export function setUsageThreshold(value) {
  if (!WARNING_LEVELS.some((level) => level.tokens === value)) return;
  fallback = value;
  try {
    window.localStorage?.setItem(KEY, String(value));
  } catch {
    // A writable browser store is not required to configure this session.
  }
  window.dispatchEvent?.(new Event("ppma:usage-threshold"));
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

export function renderUsageWarning(root, openSettings) {
  let stopped = false;
  let polling = false;
  let pendingRefresh = false;
  let timer = null;
  let activeController = null;
  let lastTally = null;

  // A change to the threshold applies instantly, even during a slow status request.
  // Use the latest value at render time, never a limit captured before an await.
  const show = (tally) => {
    if (stopped) return;
    const limit = usageThreshold();
    const count = completedLiveTokens(tally);
    if (!limit || count === null || count < limit) {
      fill(root);
      return;
    }
    const calls = tally.live?.calls;
    fill(root, h("div", { class: "usage-alert", role: "status", "data-usage-warning": "" },
      h("strong", {}, "Model usage warning"),
      h("span", {},
        ` ${count.toLocaleString()} tokens in completed live calls since PPMA started ` +
        `(warning at ${limit.toLocaleString()}).`),
      Number.isSafeInteger(calls) && calls >= 0
        ? h("span", {}, ` ${calls.toLocaleString()} calls recorded.`)
        : null,
      h("button", { class: "btn", type: "button", onclick: openSettings },
        "Adjust warning")));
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
      if (!usageThreshold()) {
        show(null);
        return;
      }
      const controller = new AbortController();
      activeController = controller;
      // The browser fetch accepts this signal, so a stalled server cannot
      // wedge the warning loop indefinitely or prevent preference changes.
      const timeout = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
      try {
        const tally = await inference.tally(controller.signal);
        if (!stopped) {
          lastTally = tally;
          show(tally);
        }
      } catch {
        if (!stopped) {
          lastTally = null;
          fill(root); // Unknown is not zero usage; do not display stale evidence.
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

  const onThresholdChange = () => {
    if (stopped) return;
    show(lastTally);
    if (!usageThreshold()) {
      pendingRefresh = false;
      activeController?.abort();
    } else if (polling) {
      // The in-flight request will render using the latest threshold. Make
      // one additional read if changes arrived during its lifetime.
      pendingRefresh = true;
    } else {
      refresh();
    }
  };

  window.addEventListener?.("ppma:usage-threshold", onThresholdChange);
  refresh();
  return () => {
    stopped = true;
    activeController?.abort();
    if (timer !== null) window.clearTimeout(timer);
    window.removeEventListener?.("ppma:usage-threshold", onThresholdChange);
  };
}
