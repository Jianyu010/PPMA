// Model readiness is separate from reaching PPMA's HTTP API (#679).
import { engines, sources } from "./client.js";
import { t } from "./i18n.js";

const listeners = new Set();
let state = "unknown";

export function modelState() { return state; }
export function onModelChange(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function classifyModel(views, live) {
  if (!live) return "preview";
  const main = views?.find((view) => view.slot === "main");
  if (!main) return "unknown";
  return main.kind && main.status === "works" ? "ready"
    : !main.kind || main.status === "failing" || main.status === "not_configured" ? "waiting"
    : "unknown";
}

export function modelCopy() {
  if (state === "waiting") return {
    title: t("PPMA is waiting for its model."),
    detail: t("Events are still recorded and will be processed when its model is back."),
  };
  if (state === "preview") return {
    title: t("PPMA preview."), detail: t("Connect PPMA to receive and process events from your apps."),
  };
  if (state === "unknown") return {
    title: t("Model status unavailable."), detail: t("Check your connection and model settings."),
  };
  return null;
}

/** Non-generating health reads only; no overlapping polls and bounded fetch lifetime. */
export function watchModel() {
  let stopped = false;
  let timer = null;
  let controller = null;
  let busy = false;
  let again = false;
  const publish = (next) => {
    document.body.dataset.modelState = next;
    if (state === next) return;
    state = next;
    for (const listener of listeners) listener();
  };
  const refresh = async () => {
    if (stopped) return;
    if (busy) { again = true; return; }
    busy = true;
    clearTimeout(timer);
    controller = new AbortController();
    const timeout = setTimeout(() => controller?.abort(), 8000);
    try {
      await engines.list(controller.signal);
      const views = sources.engines.mode === "live"
        ? await engines.health(controller.signal) : [];
      if (!stopped) publish(classifyModel(views, sources.engines.mode === "live"));
    } catch {
      if (!stopped) publish("unknown");
    } finally {
      clearTimeout(timeout);
      busy = false;
      controller = null;
      if (!stopped) {
        timer = setTimeout(refresh, again ? 0 : 3000);
        again = false;
      }
    }
  };
  document.body.dataset.modelState = state;
  window.addEventListener("ppma:engines-changed", refresh);
  refresh();
  return () => {
    stopped = true;
    clearTimeout(timer);
    controller?.abort();
    window.removeEventListener("ppma:engines-changed", refresh);
  };
}
