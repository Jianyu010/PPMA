// Fast, read-only runtime metrics, independent of the slower token/status poll (#773).
import { inference } from "./client.js";
import { h } from "./dom.js";
import { locale, t } from "./i18n.js";

const POLL_MS = 2000;
const TIMEOUT_MS = 1500;

function nonnegative(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

function memoryText(value) {
  if (value === null) return "—";
  const gib = value / 1024 ** 3;
  return gib >= 1 ? `${gib.toFixed(1)} GB` : `${Math.round(value / 1024 ** 2)} MB`;
}

export function watchLocalResources(changed) {
  let current = null;
  let stopped = false;
  let timer = null;
  let controller = null;
  let requestTimeout = null;
  let revision = 0;

  const row = () => {
    if (!current) return null;
    const fresh = current.status === "ok";
    const cpu = fresh ? nonnegative(current.cpu_percent) : null;
    const memory = fresh ? nonnegative(current.memory_bytes) : null;
    const speed = current.status === "stale" || current.speed_source !== "ollama_eval"
      ? null : nonnegative(current.tokens_per_second);
    return [h("div", {
      class: "usage-display-row usage-display-local", "data-local-resources": "",
      "data-current": String(fresh),
    },
      h("span", { class: "usage-display-label" }, t("Local runtime")),
      h("span", { class: "usage-display-value" }, t("CPU {cpu} · RAM {memory}", {
        cpu: cpu === null ? "—" : `${cpu.toLocaleString(locale(), { maximumFractionDigits: 1 })}%`,
        memory: memoryText(memory),
      }))),
      h("div", { class: "usage-display-row usage-display-local", "data-local-speed": "" },
        h("span", { class: "usage-display-label" }, t("Local speed")),
        h("span", { class: "usage-display-value" },
          `${speed === null ? "—" : speed.toLocaleString(locale(), { maximumFractionDigits: 1 })} tokens/s`)),
    ];
  };

  const refresh = async () => {
    if (stopped) return;
    if (timer !== null) window.clearTimeout(timer);
    if (requestTimeout !== null) window.clearTimeout(requestTimeout);
    controller?.abort();
    const ownRevision = ++revision;
    const ownController = new AbortController();
    controller = ownController;
    const timeout = window.setTimeout(() => ownController.abort(), TIMEOUT_MS);
    requestTimeout = timeout;
    try {
      const next = await inference.localResources(ownController.signal);
      if (!stopped && ownRevision === revision) {
        current = next && typeof next.model === "string" ? next : null;
        changed();
      }
    } catch {
      if (!stopped && ownRevision === revision && current) {
        // A resource gauge cannot reuse an old number as current, unlike a cumulative counter.
        current = { ...current, status: "stale" };
        changed();
      }
    } finally {
      window.clearTimeout(timeout);
      if (!stopped && ownRevision === revision) {
        controller = null;
        requestTimeout = null;
        timer = window.setTimeout(refresh, POLL_MS);
      }
    }
  };
  const onEngineChange = () => {
    current = null;
    changed();
    refresh();
  };
  window.addEventListener?.("ppma:engines-changed", onEngineChange);
  refresh();
  return {
    row,
    stop() {
      stopped = true;
      controller?.abort();
      if (timer !== null) window.clearTimeout(timer);
      if (requestTimeout !== null) window.clearTimeout(requestTimeout);
      window.removeEventListener?.("ppma:engines-changed", onEngineChange);
    },
  };
}
