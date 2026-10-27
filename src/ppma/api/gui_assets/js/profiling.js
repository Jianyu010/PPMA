// Settings → General → Performance profiling (#1530): the internal profiler's switch and what is
// really on. It keeps a diagnostic log of PPMA's own steps, is off by default and records no
// prompt, answer or file path. The page shows only the server's answer: a failed write re-reads
// the status instead of keeping an optimistic switch, and a server without the route says so.
//
// ProfileStatus { enabled_requested, enabled_effective, state: "off"|"on"|"degraded"|"error",
//                 settings_revision, dropped_records, last_error_code, log_path, active_traces }

import { profiling } from "./client.js";
import { fill, h } from "./dom.js";
import { t } from "./i18n.js";

const STATES = { off: t("Off"), on: t("On"), degraded: t("Degraded"), error: t("Error") };

/** A route this PPMA doesn't serve (404/405): unsupported, never a made-up state. */
const missingRoute = (error) => error?.status === 404 || error?.status === 405;

/** What a failed write says. A 503 carries no code, so the status read afterwards supplies it. */
function failureText(error, status) {
  if (missingRoute(error)) return t("This PPMA doesn't have a profiler, so there is nothing to switch.");
  if (error?.status === 409) return t("The profiling preference changed elsewhere. The status was read again.");
  if (error?.status === 422) return t("PPMA rejected the request, so nothing changed.");
  if (error?.status === 403) return t("PPMA refused this request from another site.");
  if (error?.status === 503)
    return status?.last_error_code
      ? t("The change was not saved. Last error: {code}.", { code: status.last_error_code })
      : t("The change was not saved.");
  return error?.message ? String(error.message) : t("The change was not saved.");
}

export function renderProfiling(root) {
  const state = { status: null, unsupported: false, loaded: false, busy: false, message: null };
  let gone = false;

  /** The server's answer, or why there is none: `unsupported`, a read error, or an unknown. */
  const read = async () => {
    try {
      return { status: await profiling.status(), unsupported: false, error: null };
    } catch (error) {
      return { status: null, unsupported: missingRoute(error), error: missingRoute(error) ? null : error };
    }
  };

  const apply = (found) => {
    state.status = found.status;
    state.unsupported = found.unsupported;
  };

  const toggle = async (enabled) => {
    if (state.busy || !state.status) return;
    const revision = state.status.settings_revision;
    state.busy = true;
    state.message = null;
    draw();
    let error = null;
    try {
      // The answer is the server's own status, never the value the switch was moved to.
      state.status = await profiling.set(enabled, revision);
      state.unsupported = false;
      state.message = { tone: "ok", text: t("Saved.") };
    } catch (caught) {
      error = caught;
    }
    if (gone) return;
    if (error) {
      // Whatever failed, read again: the switch must show what the server now says, not the guess.
      apply(await read());
      if (gone) return;
      state.message = { tone: "error", text: failureText(error, state.status) };
    }
    state.busy = false;
    draw();
  };

  const rows = (status) => [
    h("dt", {}, t("State")),
    h("dd", { "data-profiling-state": "" }, STATES[status.state] ?? String(status.state ?? "")),
    h("dt", {}, t("Collecting")),
    h("dd", { "data-profiling-effective": "" }, status.enabled_effective ? t("running") : t("not running")),
    h("dt", {}, t("Dropped records")),
    h("dd", { "data-profiling-dropped": "" }, String(status.dropped_records ?? "—")),
    h("dt", {}, t("Log file")),
    h("dd", { "data-profiling-log": "" }, String(status.log_path ?? "—")),
    ...(status.last_error_code
      ? [h("dt", {}, t("Last error")), h("dd", { "data-profiling-error": "" }, String(status.last_error_code))]
      : []),
  ];

  const draw = () => {
    if (!state.loaded) {
      fill(root, h("p", { class: "panel-intro" }, t("Reading the profiler's state…")));
      return;
    }
    const status = state.status;
    fill(
      root,
      h("p", { class: "panel-intro" }, t("A diagnostic log of PPMA's own steps. It is off by default and records no prompts, answers or file paths.")),
      h(
        "section",
        { class: "slot", "data-profiling": "" },
        h(
          "label",
          { class: "check" },
          h("input", {
            type: "checkbox",
            "data-profiling-switch": "",
            checked: Boolean(status?.enabled_requested),
            disabled: state.busy || state.unsupported || !status,
            onchange: (event) => toggle(event.target.checked),
          }),
          h("span", {}, t("Collect profiling records")),
        ),
        state.unsupported && h("p", { class: "note", "data-profiling-unsupported": "" }, t("This PPMA doesn't have a profiler, so there is nothing to switch.")),
        status && status.enabled_requested && !status.enabled_effective && h("p", { class: "note warning" }, t("Saved as on, but PPMA is not collecting right now.")),
        status && h("dl", { class: "facts", "data-profiling-status": "" }, ...rows(status)),
        state.busy && h("p", { class: "message", role: "status" }, t("Saving…")),
        state.message && h("p", { class: `message ${state.message.tone}`, role: "status", "data-profiling-message": "" }, state.message.text),
      ),
    );
  };

  const load = async () => {
    const found = await read();
    if (gone) return;
    apply(found);
    state.loaded = true;
    if (found.error) state.message = { tone: "error", text: found.error?.message ? String(found.error.message) : t("PPMA's profiler state could not be read.") };
    draw();
  };

  draw();
  load();
  return () => {
    gone = true;
  };
}
