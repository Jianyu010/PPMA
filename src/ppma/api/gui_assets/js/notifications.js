// Can PPMA reach you? (#908, #891) Only in the desktop app.
//
// The computer can hide PPMA's notifications and still tell PPMA they were shown, so the owner
// checks: the shell (desktop/notifycheck.js) sends a test notification and the page asks "Did you
// see it?". Settings › Notifications holds the check; a card above the feed offers it while the
// answer is No, or never given once PPMA has something in the feed.

import { feed } from "./client.js";
import { fill, h } from "./dom.js";
import { t } from "./i18n.js";
import { busyLabel } from "./pending.js";

const POLL_MS = 60_000;

/** Show the home card? `status` is the shell's check, `items` the feed's list (or null). */
export function cardShown(status, items) {
  if (status === "off") return true;
  return status === "unknown" && Array.isArray(items) && items.length > 0;
}

const STATUS_TEXT = {
  ok: t("You saw PPMA's test notification, so its notifications reach you."),
  off: t("You didn't see PPMA's test notification. Your computer is probably hiding PPMA's notifications."),
  unknown: t("Not checked yet."),
};

/**
 * The check: a test button, then "Did you see it?". `onChange(check)` after an answer.
 * Returns { node(), load() }; `node()` draws the current step.
 */
function checkFlow(shell, { onChange = () => {}, redraw }) {
  const state = { check: null, step: "idle", busy: false, error: null };

  const load = async () => {
    state.check = await shell.notifyCheck().catch(() => null);
    redraw();
    return state.check;
  };

  const test = async () => {
    state.busy = true;
    state.error = null;
    redraw();
    const result = await shell.notifyTest().catch(() => null);
    state.busy = false;
    if (result?.shown) state.step = "asking";
    else state.error = t("This computer can't show notifications from PPMA.");
    redraw();
  };

  const answer = async (seen) => {
    state.busy = true;
    redraw();
    const check = await shell.notifyAnswer(seen).catch(() => null);
    state.busy = false;
    if (check) state.check = check;
    state.step = seen ? "idle" : "fix";
    redraw();
    onChange(state.check);
  };

  const settingsButton = () =>
    state.check?.can_open_settings &&
    h("button", { class: "btn", type: "button", onclick: () => shell.openNotifySettings().catch(() => {}) }, t("Open notification settings"));

  const node = () => {
    if (state.step === "asking") {
      return h(
        "div",
        { "data-notify": "asking" },
        h("p", { class: "card-body" }, t("PPMA just sent a test notification. Did you see it?")),
        h(
          "div",
          { class: "card-actions" },
          h("button", { class: "btn btn-primary", type: "button", disabled: state.busy, onclick: () => answer(true) }, t("Yes, I saw it")),
          h("button", { class: "btn", type: "button", disabled: state.busy, onclick: () => answer(false) }, t("No")),
        ),
      );
    }
    const fix = state.step === "fix" || state.check?.status === "off";
    return h(
      "div",
      { "data-notify": fix ? "fix" : "idle" },
      fix &&
        h("p", { class: "card-body" }, t("Turn on notifications for PPMA in your computer's notification settings, then send another test.")),
      h(
        "div",
        { class: "card-actions" },
        h(
          "button",
          { class: fix ? "btn" : "btn btn-primary", type: "button", disabled: state.busy, onclick: test },
          busyLabel(state.busy, t("Send a test notification"), t("Sending…")),
        ),
        fix && settingsButton(),
      ),
      state.error && h("p", { class: "message error" }, state.error),
    );
  };

  return { node, load, state };
}

/** Settings › Notifications. */
export function renderNotifications(root) {
  const shell = window.ppmaShell;
  const draw = () => {
    fill(
      root,
      h(
        "p",
        { class: "panel-intro" },
        t("PPMA tells you what it noticed and asks with your computer's notifications. Your computer can hide them without telling PPMA, so check that they reach you."),
      ),
      h(
        "section",
        { class: "slot", "data-notify": "settings" },
        h("h3", { class: "slot-title" }, t("Notifications")),
        h("p", { class: "slot-sub" }, flow.state.check ? STATUS_TEXT[flow.state.check.status] ?? STATUS_TEXT.unknown : t("Checking…")),
        flow.node(),
      ),
    );
  };
  const flow = checkFlow(shell, { redraw: () => draw() });
  draw();
  flow.load();
}

/** The home card while PPMA's notifications may be hidden. Returns { refresh(), stop() }. */
export function renderNotifyCard(root) {
  const shell = window.ppmaShell;
  if (!shell?.notifyCheck) return { refresh: () => {}, stop: () => {} };
  let items = null;
  const draw = () => {
    if (!cardShown(flow.state.check?.status, items) && flow.state.step !== "asking") {
      fill(root, []);
      return;
    }
    fill(
      root,
      h(
        "article",
        { class: "card notice-card", "data-notify": "card" },
        h("h3", { class: "card-title" }, t("Can PPMA reach you?")),
        h(
          "p",
          { class: "card-body" },
          t("Your computer may be hiding PPMA's notifications, so you could miss what it notices and asks. Send a test to check."),
        ),
        flow.node(),
      ),
    );
  };
  const flow = checkFlow(shell, { redraw: () => draw() });
  const refresh = async () => {
    items = await feed.list().catch(() => items);
    await flow.load();
  };
  refresh();
  const timer = setInterval(refresh, POLL_MS);
  return { refresh, stop: () => clearInterval(timer) };
}
