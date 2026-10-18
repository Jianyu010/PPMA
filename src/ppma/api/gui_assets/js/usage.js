// Token-only, advisory usage warnings (#677). Existing /_local/status does not
// perform inference. The threshold is a per-browser UI preference, not a budget.
import { inference } from "./client.js";
import { fill, h } from "./dom.js";

const KEY = "ppma:usage-warning-tokens:v1";
const DEFAULT = 20000;
const POLL_MS = 30000;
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
  return input + output;
}

export function renderUsageWarning(root, openSettings) {
  let stopped = false;
  let polling = false;
  let timer = null;

  const refresh = async () => {
    if (stopped || polling) return;
    polling = true;
    if (timer !== null) window.clearTimeout(timer);
    timer = null;
    try {
      const limit = usageThreshold();
      if (!limit) {
        fill(root);
        return;
      }
      const tally = await inference.tally();
      if (stopped) return;
      const count = completedLiveTokens(tally);
      if (count === null || count < limit) {
        fill(root);
        return;
      }
      const calls = tally.live?.calls;
      fill(root, h("div", { class: "usage-alert", role: "status", "data-usage-warning": "" },
        h("strong", {}, "Model usage warning"),
        h("span", {},
          ` ${count.toLocaleString()} tokens in completed live calls since PPMA started ` +
          `(warning at ${limit.toLocaleString()}).`),
        Number.isSafeInteger(calls)
          ? h("span", {}, ` ${calls.toLocaleString()} calls recorded.`)
          : null,
        h("button", { class: "btn", type: "button", onclick: openSettings },
          "Adjust warning")));
    } catch {
      // An unavailable status endpoint must not claim usage is under the threshold.
      fill(root);
    } finally {
      polling = false;
      if (!stopped) timer = window.setTimeout(refresh, POLL_MS);
    }
  };

  window.addEventListener?.("ppma:usage-threshold", refresh);
  refresh();
  return () => {
    stopped = true;
    if (timer !== null) window.clearTimeout(timer);
    window.removeEventListener?.("ppma:usage-threshold", refresh);
  };
}
