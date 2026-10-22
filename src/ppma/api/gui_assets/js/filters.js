// Configure app → What PPMA holds back (#1149): the intake filters (ADR-0042) that keep app events
// from PPMA before any model reads them, the ones the owner set and the ones PPMA learned. The app
// grid lists every filter under the app it belongs to (the app part of its match), each app folded
// until the owner opens it (#1176); an app's details list its own. Read from GET /_local/filters; Stop filtering is
// POST /_local/filters/{id}/lift, which the Core commits as one decision (ADR-0042 Amendment 2).
// The page never edits a filter itself.

import { intakeFilters, PpmaError } from "./client.js";
import { ago, fill, h } from "./dom.js";
import { t, tn } from "./i18n.js";
import { busyLabel } from "./pending.js";

export const MAX_REREAD = 50; // ppma.core.filters.MAX_REREAD

/** How long one filters read may hang before it is abandoned (#1190): a slow route must not
 *  stop the polls forever. */
export const FILTER_READ_TIMEOUT_MS = 30_000;

/** How long one filter lift may hang before it is abandoned (#1214): a stop that never answers
 *  must not freeze the section — polls skip and buttons stay disabled while the lift is busy. */
export const FILTER_LIFT_TIMEOUT_MS = 30_000;

/** The app a filter belongs to: the part of its match before the colon (`code:*` → `code`). */
export const appOf = (row) => String(row.match ?? "").split(":")[0];

/**
 * Render the filters into ``root`` and keep them current. With ``app``, only that app's filters;
 * without, every filter grouped by app, each group named by ``appName(app)``. Returns ``redraw``,
 * for when the names change, and ``reload``, which reads the filters again (skipped while a lift
 * is on its way, since the lift reloads when it answers, and while a read is pending, #1167).
 * Every read is bounded by ``readTimeoutMs`` (#1190), so even one that never answers lets go of
 * the polls; every lift by ``liftTimeoutMs`` (#1214), so even one that never answers lets go of
 * the section and says the stop may or may not have landed.
 */
export function renderFilters(
  root,
  { app = null, appName = (id) => id, readTimeoutMs = FILTER_READ_TIMEOUT_MS, liftTimeoutMs = FILTER_LIFT_TIMEOUT_MS } = {},
) {
  const state = {
    loaded: false,
    rows: [],
    error: null,
    busy: null,
    reread: {},
    message: null,
    // Whether the owner opened the stopped filters (#1156 F3): a redraw keeps it open.
    openLifted: false,
    // The apps whose filters the owner opened under the tiles (#1176): the rest stay folded.
    openApps: new Set(),
    // The newest read (#1156 F4): an older read that answers later is dropped.
    reads: 0,
    seen: null,
    // The read a poll waits for (#1167): a slow route never stacks reads. A lift's read starts
    // anyway and takes its place, so a hung older read does not stop the polls after it; each
    // read is bounded (#1190), so even one that never answers lets go of the polls in time.
    pending: null,
  };

  // Reads the filters; draws only when they changed, so a poll never rebuilds what the owner is
  // using (F3). ``force`` draws anyway: a lift's answer is shown with the rows it changed.
  const load = async ({ force = false } = {}) => {
    const read = ++state.reads;
    state.pending = read;
    let rows = state.rows;
    let error = null;
    try {
      const found = (await intakeFilters.list({ signal: AbortSignal.timeout(readTimeoutMs) }))?.filters ?? [];
      rows = app === null ? found : found.filter((row) => appOf(row) === app);
    } catch (failure) {
      error = describe(failure);
    } finally {
      if (state.pending === read) state.pending = null;
    }
    if (read !== state.reads) return;
    const seen = JSON.stringify([rows, error]);
    if (!force && state.loaded && seen === state.seen) return;
    state.rows = rows;
    state.error = error;
    state.seen = seen;
    state.loaded = true;
    draw();
  };

  const intro = (active) => {
    if (!state.loaded) return t("Reading the filters…");
    if (state.error) return t("PPMA could not show its filters: {reason}", { reason: state.error });
    if (active.length > 0) return t("PPMA does not read these events when they come in. Stop a filter to have PPMA read them again.");
    return app === null
      ? t("Nothing is held back. PPMA reads every event your apps send.")
      : t("Nothing from {name} is held back.", { name: appName(app) });
  };

  const draw = () => {
    // #1188: the toggle event is a queued task, so a poll can redraw between the owner's click
    // and it. Read each group's open state from the DOM before rebuilding, or that redraw would
    // fold the group back to where the last toggle event left it.
    for (const group of root.querySelectorAll?.(".filter-app") ?? []) {
      const name = group.getAttribute?.("data-filters-app");
      if (!name) continue;
      if (group.open) state.openApps.add(name);
      else state.openApps.delete(name);
    }
    // #1214: the stopped fold races the same way; its flag is only written by the queued toggle
    // task, so a redraw in between would fold it back.
    for (const fold of root.querySelectorAll?.(".filter-lifted") ?? []) {
      state.openLifted = Boolean(fold.open);
    }
    const active = state.rows.filter((row) => row.status === "active");
    const lifted = state.rows.filter((row) => row.status !== "active");
    const groups = [...new Set(active.map(appOf))].sort();
    fill(
      root,
      h("h3", { class: "slot-title" }, t("What PPMA holds back")),
      h("p", { class: "slot-sub" }, intro(active)),
      app !== null
        ? active.map(activeRow)
        : groups.map((group) => appGroup(group, active.filter((row) => appOf(row) === group))),
      message(),
      lifted.length > 0 &&
        h(
          "details",
          {
            class: "pick-group filter-lifted",
            "data-filters": "lifted",
            open: state.openLifted,
            ontoggle: (event) => {
              state.openLifted = event.target.open;
            },
          },
          h("summary", {}, tn(lifted.length, "{n} stopped filter", "{n} stopped filters")),
          lifted.map(liftedRow),
        ),
    );
  };

  const appGroup = (group, rows) =>
    h(
      "details",
      {
        class: "filter-app",
        "data-filters-app": group,
        open: state.openApps.has(group),
        ontoggle: (event) => {
          if (event.target.open) state.openApps.add(group);
          else state.openApps.delete(group);
        },
      },
      h(
        "summary",
        {},
        h("span", { class: "menu-label" }, appName(group)),
        h("span", { class: "hint" }, tn(rows.length, "{n} filter", "{n} filters")),
      ),
      rows.map(activeRow),
    );

  const heldCount = (row) => row.held?.held ?? 0;

  const activeRow = (row) => {
    const held = heldCount(row);
    const busy = state.busy !== null;
    const mine = state.busy === row.filter_id;
    return h(
      "div",
      { class: "ask-row filter-text", "data-filter": row.filter_id },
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
        { class: "filter-text" },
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
      const result = await intakeFilters.lift(row.filter_id, reread, { signal: AbortSignal.timeout(liftTimeoutMs) });
      const what = row.holds ?? row.match;
      state.message = {
        tone: "ok",
        text: result.released
          ? tn(result.released, "PPMA reads {what} again, starting with {n} held event.", "PPMA reads {what} again, starting with {n} held events.", { what })
          : t("PPMA reads {what} again from now on.", { what }),
      };
      delete state.reread[row.filter_id];
    } catch (error) {
      // #1214: a lift that ran out of its bound may still land on PPMA's side, so the message
      // says what it does not know; the re-read below shows where things stand.
      state.message = timedOut(error)
        ? { tone: "error", text: t("PPMA did not confirm this stop in time. It may or may not have landed; the filters are read again now.") }
        : { tone: "error", text: describe(error) };
    }
    state.busy = null;
    // #1225: the re-read can hang for its whole bound, so let go of the section first — the
    // buttons work again and the message shows while it is still on its way.
    draw();
    await load({ force: true });
  };

  draw();
  load();
  return {
    redraw: draw,
    reload: () => {
      if (state.busy === null && state.pending === null) load();
    },
  };
}

/** Whether `error` is a read or lift abandoned by its bound (#1190, #1214): a TimeoutError or an
 * AbortError from the abort signal, never PPMA's own word for anything. */
const timedOut = (error) => error?.name === "TimeoutError" || error?.name === "AbortError";

function describe(error) {
  if (error instanceof PpmaError) return error.message;
  // #1214: the browser's own DOMException text ("The operation was aborted due to timeout")
  // is not something to show inside a translated sentence.
  if (timedOut(error)) return t("PPMA did not answer in time");
  return String(error?.message ?? error);
}
