// Click feedback (#739, docs/specs/gui-click-feedback.md). Every control that starts work shows
// it at once: the button turns busy (a spinner and a "…ing" label) until its step is done, and
// work that outlives the panel it started in (a Google sign-in, a connector download) is tracked
// here, outside any panel, and shown on the home screen until it ends.

import { fill, h, icon } from "./dom.js";
import { t } from "./i18n.js";

const DONE_SHOWN_MS = 8000;

/** A small spinning ring; screen readers hear the label next to it, not the ring. */
export function spinner() {
  return h("span", { class: "spinner", "aria-hidden": "true" });
}

/** A button's children: `working` with a spinner while busy, else `idle`. */
export function busyLabel(busy, idle, working) {
  return busy ? [spinner(), working] : idle;
}

/**
 * A scoped button's accessible name (#1507): `working` and aria-busy while busy, else `idle`. A
 * static aria-label would hide the busy text busyLabel shows, so it changes with it.
 */
export function busyName(busy, idle, working) {
  return busy ? { "aria-label": working, "aria-busy": "true" } : { "aria-label": idle };
}

/** Props for a button that is busy: disabled, marked busy, and kept readable (not faded). */
export function busyProps(busy) {
  return busy ? { disabled: true, "aria-busy": "true" } : {};
}

/**
 * Mark a button that is not redrawn busy until `run()` settles, then restore it. Returns what
 * `run()` returns (or throws what it throws).
 */
export async function pressing(button, working, run) {
  const children = [...button.childNodes];
  const wasDisabled = button.disabled;
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  fill(button, spinner(), working);
  try {
    return await run();
  } finally {
    button.disabled = wasDisabled;
    button.removeAttribute("aria-busy");
    fill(button, children);
  }
}

// ------------------------------------------------------------------ work that outlives a panel

// key -> { key, state: "working" | "done" | "failed", text, detail, action: { label, run } }
const activities = new Map();
const listeners = new Set();
const timers = new Map();

const changed = () => {
  for (const listener of listeners) listener([...activities.values()]);
};

/**
 * Show (or replace) one piece of background work. `state` "working" spins; "done" shows a check
 * and clears itself after a few seconds unless it offers an action; "failed" stays until closed.
 */
export function setActivity(key, { state = "working", text, detail = null, action = null }) {
  if (timers.has(key)) clearTimeout(timers.get(key));
  timers.delete(key);
  activities.set(key, { key, state, text, detail, action });
  if (state === "done" && !action) timers.set(key, setTimeout(() => clearActivity(key), DONE_SHOWN_MS));
  changed();
}

export function clearActivity(key) {
  if (timers.has(key)) clearTimeout(timers.get(key));
  timers.delete(key);
  if (activities.delete(key)) changed();
}

export function activity(key) {
  return activities.get(key) ?? null;
}

/** Call `listener(list)` on every change; returns the unsubscribe. */
export function onActivity(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The home screen's strip of background work: one row per activity, newest last. */
export function renderActivity(root) {
  const draw = (list) =>
    fill(
      root,
      list.map((entry) =>
        h(
          "div",
          { class: `activity is-${entry.state}`, dataset: { activity: entry.key }, "aria-busy": entry.state === "working" ? "true" : "false" },
          entry.state === "working" ? spinner() : h("span", { class: "activity-icon" }, icon(entry.state === "done" ? "check" : "close", 14)),
          h("span", { class: "activity-text" }, h("span", {}, entry.text), entry.detail && h("span", { class: "activity-detail" }, entry.detail)),
          entry.action && h("button", { class: "btn", type: "button", onclick: () => entry.action.run() }, entry.action.label),
          // Closing a working entry only hides it here: the work itself goes on (#965 review F2).
          h("button", { class: "icon-btn", type: "button", "aria-label": t("Close"), onclick: () => clearActivity(entry.key) }, icon("close", 14)),
        ),
      ),
    );
  draw([...activities.values()]);
  return onActivity(draw);
}

/**
 * Run `run()` as background work under `key`: it spins on the home screen while it runs, so
 * closing the panel that started it loses nothing. When it ends, `visible()` says whether the
 * panel still shows the outcome itself; if not, the strip shows `done(result)` (a text, or
 * { state, text, detail }) or `failed`.
 */
export async function track(key, { text, detail = null, done, failed, action = null, visible = () => false }, run) {
  setActivity(key, { state: "working", text, detail });
  const working = activity(key);
  // Closed from the strip while it ran, or taken over by another entry: say nothing more.
  const mine = () => activity(key) === working;
  try {
    const result = await run();
    const outcome = typeof done === "function" ? done(result) : done;
    if (!mine()) return result;
    if (visible()) clearActivity(key);
    // `done` may name a state of its own ({ state, text, detail }): a test that ran but failed.
    else if (outcome && typeof outcome === "object") setActivity(key, { action, ...outcome });
    else setActivity(key, { state: "done", text: outcome, action });
    return result;
  } catch (error) {
    if (!mine()) throw error;
    if (visible()) clearActivity(key);
    else setActivity(key, { state: "failed", text: failed, detail: String(error?.message ?? error), action });
    throw error;
  }
}
