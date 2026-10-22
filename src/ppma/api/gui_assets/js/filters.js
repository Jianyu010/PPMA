// Privacy → What PPMA holds back (#1149): the intake filters (ADR-0042) that keep app events from
// PPMA before any model reads them, the ones the owner set and the ones PPMA learned. Read from
// GET /_local/filters; Stop filtering is POST /_local/filters/{id}/lift, which the Core commits as
// one decision (ADR-0042 Amendment 2). The page never edits a filter itself.

import { intakeFilters, PpmaError } from "./client.js";
import { ago, fill, h } from "./dom.js";
import { t, tn } from "./i18n.js";
import { busyLabel } from "./pending.js";

export const MAX_REREAD = 50; // ppma.core.filters.MAX_REREAD

/** Render the filters section into ``root`` and keep it current. */
export function renderFilters(root) {
  const state = { loaded: false, rows: [], error: null, busy: null, reread: {}, message: null };

  const load = async () => {
    try {
      state.rows = (await intakeFilters.list())?.filters ?? [];
      state.error = null;
    } catch (error) {
      state.error = describe(error);
    }
    state.loaded = true;
    draw();
  };

  const draw = () => {
    const active = state.rows.filter((row) => row.status === "active");
    const lifted = state.rows.filter((row) => row.status !== "active");
    fill(
      root,
      h("h3", { class: "slot-title" }, t("What PPMA holds back")),
      !state.loaded
        ? h("p", { class: "slot-sub" }, t("Reading the filters…"))
        : state.error
          ? h("p", { class: "slot-sub" }, t("PPMA could not show its filters: {reason}", { reason: state.error }))
          : active.length === 0
            ? h("p", { class: "slot-sub" }, t("Nothing is held back. PPMA reads every event your apps send."))
            : h("p", { class: "slot-sub" }, t("PPMA does not read these events when they come in. Stop a filter to have PPMA read them again.")),
      active.map(activeRow),
      message(),
      lifted.length > 0 &&
        h(
          "details",
          { class: "pick-group", "data-filters": "lifted" },
          h("summary", {}, tn(lifted.length, "{n} stopped filter", "{n} stopped filters")),
          lifted.map(liftedRow),
        ),
    );
  };

  const heldCount = (row) => row.held?.held ?? 0;

  const activeRow = (row) => {
    const held = heldCount(row);
    const busy = state.busy !== null;
    const mine = state.busy === row.filter_id;
    return h(
      "div",
      { class: "ask-row", "data-filter": row.filter_id },
      h("p", { class: "ask-title" }, t("Holding back {what}", { what: row.holds ?? row.match })),
      row.except?.length > 0 && h("p", { class: "hint" }, t("Still reads {what}", { what: row.except.join(t(", ")) })),
      row.reason && h("p", { class: "hint" }, t("Why: {reason}", { reason: row.reason })),
      h(
        "p",
        { class: "hint" },
        row.set_by === "user" ? t("Set by you") : t("Learned by PPMA"),
        " · ",
        t("set {when}", { when: ago(row.installed_at) }),
        " · ",
        tn(held, "held {n} event", "held {n} events"),
      ),
      held > 0 &&
        h(
          "label",
          { class: "check" },
          h("input", {
            type: "checkbox",
            checked: Boolean(state.reread[row.filter_id]),
            disabled: busy,
            onchange: (event) => {
              state.reread[row.filter_id] = event.target.checked;
            },
          }),
          h("span", {}, tn(Math.min(held, MAX_REREAD), "Read the held event again", "Read the newest {n} held events again")),
        ),
      h(
        "div",
        { class: "row" },
        h(
          "button",
          {
            class: "btn",
            type: "button",
            "aria-label": t("Stop holding back {what}", { what: row.holds ?? row.match }),
            disabled: busy,
            onclick: () => lift(row),
          },
          busyLabel(mine, t("Stop filtering"), t("Stopping…")),
        ),
      ),
    );
  };

  const liftedRow = (row) =>
    h(
      "div",
      { class: "row", "data-filter": row.filter_id },
      h(
        "span",
        {},
        t("{what}: stopped {when}", { what: row.holds ?? row.match, when: row.lifted_at ? ago(row.lifted_at) : "" }),
        row.lifted_reason ? ` (${row.lifted_reason})` : "",
      ),
    );

  const message = () =>
    state.message ? h("p", { class: `message ${state.message.tone}` }, state.message.text) : null;

  const lift = async (row) => {
    const reread = state.reread[row.filter_id] ? Math.min(heldCount(row), MAX_REREAD) : 0;
    state.busy = row.filter_id;
    state.message = null;
    draw();
    try {
      const result = await intakeFilters.lift(row.filter_id, reread);
      const what = row.holds ?? row.match;
      state.message = {
        tone: "ok",
        text: result.released
          ? tn(result.released, "PPMA reads {what} again, starting with {n} held event.", "PPMA reads {what} again, starting with {n} held events.", { what })
          : t("PPMA reads {what} again from now on.", { what }),
      };
      delete state.reread[row.filter_id];
    } catch (error) {
      state.message = { tone: "error", text: describe(error) };
    }
    state.busy = null;
    await load();
  };

  draw();
  load();
}

function describe(error) {
  if (error instanceof PpmaError) return error.message;
  return String(error?.message ?? error);
}
