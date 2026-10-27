// What PPMA set aside (#530): a card above the feed when the privacy gate kept PPMA from thinking.
//
// An engine refuses a request it is not cleared for (ADR-0033), and nothing is sent. The card shows
// while an engine is still not cleared for a label it had to refuse: what was set aside, why, and
// a button to Privacy. Once the owner clears the engine it changes to offering to read the
// refused imports again (the kept files, as a new import). Read-only until a button is pressed.
// Pressing *Read again* takes that row away at once (#611): the server then offers it on the new
// import only, and only if that read fails too, so a failed re-read brings the card back.

import { appEvents, engines, imports, refusals } from "./client.js";
import { ago, fill, h } from "./dom.js";
import { listOf, t, tn } from "./i18n.js";
import { busyLabel, busyName } from "./pending.js";

const POLL_MS = 15_000;
const STATUS_MS = 8_000;
const SLOT_TEXT = { main: t("Your main agent"), system1: t("Your System-1 model") };
const LABEL_TEXT = { health: t("health"), financial: t("financial"), personal: t("personal") };

/** Render the card into ``root``; ``openPrivacy()`` opens Privacy at the engines. */
export function renderBlocks(root, { openPrivacy }) {
  let refused = [];
  let views = [];
  let jobs = [];
  let eventCount = 0;
  let pendingCount = 0;
  let message = null;
  let readingEvents = false; // the app events' Read again is on its way (#739)
  let shown = null;
  // Imports read again from here → the new import (null until posted): hidden until the server
  // stops offering them, or the new import ends and the server still offers the old one (#611).
  const sent = new Map();
  let statusTimer = null;

  const refresh = async () => {
    const [r, e, j, a] = await Promise.allSettled([
      refusals(), engines.list(), imports.list(), appEvents.count(),
    ]);
    if (r.status === "fulfilled") refused = r.value;
    if (a.status === "fulfilled") {
      eventCount = a.value.available ?? 0;
      // Events already queued for re-reading are pending, not missed (#902): the card stays
      // away while a re-read runs and only returns for events still refused afterwards.
      pendingCount = a.value.pending ?? 0;
    }
    if (e.status === "fulfilled") views = e.value.filter((view) => view.kind);
    if (j.status === "fulfilled") {
      jobs = j.value;
      const ended = (id) => jobs.some((job) => job.import_id === id && (job.status === "done" || job.status === "failed"));
      for (const [id, next] of sent) {
        if (!jobs.some((job) => job.import_id === id && job.can_read_again) || (next && ended(next))) sent.delete(id);
      }
    }
    const json = JSON.stringify([refused, eventCount, pendingCount, views.map((v) => [v.slot, v.cleared]), jobs.map((x) => [x.import_id, x.can_read_again])]);
    if (json !== shown) {
      shown = json;
      draw();
    }
  };

  // A refusal still applies while the engine that refused it (or, unmatched, any engine) is not
  // cleared for one of the labels it was missing.
  const stillBlocked = () => {
    const blocked = [];
    for (const item of refused) {
      const own = views.filter((view) => sameEngine(view, item.engine));
      const candidates = own.length ? own : views;
      const view = candidates.find((v) => item.missing.some((label) => !v.cleared.includes(label)));
      if (view) blocked.push({ ...item, view, labels: item.missing.filter((label) => !view.cleared.includes(label)) });
    }
    return blocked;
  };

  const draw = () => {
    const blocked = stillBlocked();
    const again = jobs.filter((job) => job.can_read_again && !sent.has(job.import_id));
    // Claimed events are pending, not missed (#902): the card shows only events still unclaimed.
    const missed = eventCount > 0;
    const status = message && h("p", { class: `message ${message.tone}`, "data-blocks": "status" }, message.text);
    if (blocked.length) fill(root, blockedCard(blocked));
    else if (again.length || missed) fill(root, againCard(again, missed, status));
    else fill(root, status || []);
  };

  const blockedCard = (blocked) => {
    const bySlot = new Map();
    for (const item of blocked) {
      const entry = bySlot.get(item.view.slot) ?? new Set();
      for (const label of item.labels) entry.add(label);
      bySlot.set(item.view.slot, entry);
    }
    const latest = blocked.map((item) => item.at).sort().at(-1);
    return h(
      "article",
      { class: "card notice-card", "data-blocks": "blocked" },
      h("h3", { class: "card-title" }, t("PPMA set some things aside")),
      [...bySlot].map(([slot, labels]) =>
        h(
          "p",
          { class: "card-body" },
          t("{slot} may not see {labels} details, so nothing was sent to it.", { slot: SLOT_TEXT[slot] ?? slot, labels: listOf([...labels].sort().map((l) => LABEL_TEXT[l] ?? l), "or") }),
        ),
      ),
      h(
        "p",
        { class: "card-body muted" },
        tn(blocked.length, "Once recently, latest {ago}. Your apps' events and imports are kept; PPMA just couldn't think about them.", "{n} times recently, latest {ago}. Your apps' events and imports are kept; PPMA just couldn't think about them.", { ago: ago(latest) }),
      ),
      h(
        "div",
        { class: "card-actions" },
        h("button", { class: "btn btn-primary", type: "button", onclick: openPrivacy }, t("Choose what it may see")),
      ),
    );
  };

  const againCard = (again, missed, status) =>
    h(
      "article",
      { class: "card notice-card", "data-blocks": "again" },
      h("h3", { class: "card-title" }, missed ? t("Read missed app events again?") : tn(again.length, "Read this import again?", "Read these imports again?")),
      h(
        "p",
        { class: "card-body" },
        missed
          ? t("Some app events were refused before the engine was cleared. PPMA kept the events; reading them again may add what it missed.")
          : t("PPMA's agent skipped part of what you imported, so PPMA may have missed what is in it. PPMA still has the files, so nothing needs uploading."),
      ),
      missed && h(
        "div", { class: "again-row" },
        h(
          "span",
          { class: "again-name" },
          pendingCount
            ? t("{n} app event(s) from the last 7 days ({m} more still being re-read)", { n: eventCount, m: pendingCount })
            : t("{n} app event(s) from the last 7 days", { n: eventCount }),
        ),
        h("button", { class: "btn", type: "button", ...busyName(readingEvents, t("Read again: app events"), t("Reading again: app events…")), disabled: readingEvents, onclick: readEventsAgain },
          busyLabel(readingEvents, t("Read again"), t("Reading again…"))),
      ),
      again.map((job) =>
        h(
          "div",
          { class: "again-row" },
          h(
            "span",
            { class: "again-name" },
            job.file_name,
            h("span", { class: "rule-sub", title: (job.reasons ?? []).join("\n") }, job.detail),
          ),
          h("button", { class: "btn", type: "button", "aria-label": t("Read again: {name}", { name: job.file_name }), onclick: () => readAgain(job) }, t("Read again")),
        ),
      ),
      status,
    );

  const say = (tone, text) => {
    message = { tone, text };
    const mine = message;
    clearTimeout(statusTimer);
    statusTimer = setTimeout(() => {
      if (message === mine) {
        message = null;
        draw();
      }
    }, STATUS_MS);
  };

  const readEventsAgain = async () => {
    if (readingEvents) return;
    readingEvents = true;
    draw();
    try {
      const result = await appEvents.again();
      say("ok", t("Queued {n} app event(s) for re-reading.", { n: result.queued }));
    } catch (error) {
      say("error", t("Couldn't read app events again: {error}", { error: String(error?.message ?? error) }));
    }
    readingEvents = false;
    shown = null;
    await refresh();
  };

  const readAgain = async (job) => {
    sent.set(job.import_id, null);
    say("ok", t("Reading {name} again.", { name: job.file_name }));
    draw();
    try {
      const posted = await imports.again(job.import_id);
      if (sent.has(job.import_id)) sent.set(job.import_id, posted?.import_id ?? null);
    } catch (error) {
      sent.delete(job.import_id);
      say("error", t("Couldn't read {name} again: {error}", { name: job.file_name, error: String(error?.message ?? error) }));
    }
    shown = null;
    await refresh();
  };

  refresh();
  const timer = setInterval(refresh, POLL_MS);
  return () => {
    clearInterval(timer);
    clearTimeout(statusTimer);
  };
}

/** The tally names an engine by its agent id (``claude_code``); a slot's view by its kind. */
function sameEngine(view, engine) {
  const norm = (text) => String(text ?? "").replaceAll("-", "_").toLowerCase();
  return Boolean(engine) && norm(view.kind) === norm(engine);
}

