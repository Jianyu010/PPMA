// What needs the owner but is no feed item (#919): the cards the page draws above the feed from
// /_local/* reads (`src/ppma/api/gui_assets/js/blocks.js`) reach Notification Center too.
//
// Two cards, as the page shows them:
// - `blocked`: "PPMA set some things aside". An engine refused work it is not cleared for
//   (ADR-0033) and is still not cleared for a label it had to refuse. PPMA has stopped thinking
//   about those events and imports until the owner chooses what it may see, so this is also the
//   "PPMA stopped working" banner (#789, #769: a lost clearance stopped intake for two days).
// - `again`: "Read missed app events again?" / "Read these imports again?". Shown only while
//   nothing is blocked, as on the page.
//
// The watcher reads the very sources the page reads (`/_local/status`'s flow.refused.recent,
// `/_local/engines`, `/_local/events/refusals`, `/_local/imports`), so the page and the banner
// agree without a second record of what needs the owner. A card is announced once when it first
// appears and again only when its count grows a lot (GROWTH times the announced count, and by at
// least MIN_GROWTH); a card that goes away is forgotten, so its next appearance is news. A read
// that fails leaves that card as it was: a PPMA restarting is not a card that went away. What was
// announced is kept in ~/.local/share/ppma-desktop/attention-seen.json (0600, folder 0700), so a
// restart announces nothing twice. A click opens PPMA at the card (`blocks:<card>`).
//
// Plain node: no Electron here, so it is tested by tests/api/test_desktop_attention.py. main.js
// passes the function that reads one /_local path as the owner and the one that shows a
// notification.

"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { t } = require("./i18n");

const DEFAULT_SEEN =
  process.env.PPMA_ATTENTION_SEEN_PATH || path.join(os.homedir(), ".local", "share", "ppma-desktop", "attention-seen.json");
const POLL_MS = 15_000; // the page's own poll of these cards (blocks.js)
const GROWTH = 2; // a card is news again once its count is twice what was announced…
const MIN_GROWTH = 10; // …and at least this many more
const CARDS = ["blocked", "again"];

const SOURCES = {
  status: "/_local/status?space=me",
  engines: "/_local/engines",
  events: "/_local/events/refusals",
  imports: "/_local/imports",
};

const norm = (text) => String(text ?? "").replaceAll("-", "_").toLowerCase();

/**
 * The refusals still holding PPMA back, as blocks.js's `stillBlocked`: a refusal applies while
 * the engine that refused it (or, unmatched, any engine) is not cleared for a label it missed.
 */
function stillBlocked(refused, views) {
  const kinds = (Array.isArray(views) ? views : []).filter((view) => view && view.kind);
  return (Array.isArray(refused) ? refused : []).filter((item) => {
    const missing = Array.isArray(item?.missing) ? item.missing : [];
    const own = kinds.filter((view) => Boolean(item.engine) && norm(view.kind) === norm(item.engine));
    const candidates = own.length ? own : kinds;
    return candidates.some((view) => missing.some((label) => !(view.cleared ?? []).includes(label)));
  });
}

/**
 * Each card's count from the reads (`undefined`: that read failed), or null when it cannot be
 * told now. `again` is held (null) while `blocked` shows or is unknown: the page draws one card.
 */
function cardsFrom({ status, engines, events, imports }) {
  const refused = status === undefined ? undefined : status?.flow?.refused?.recent ?? [];
  const blocked = refused === undefined || engines === undefined ? null : stillBlocked(refused, engines).length;
  let again = null;
  if (blocked === 0 && events !== undefined && imports !== undefined) {
    const missed = Number(events?.available) > 0 ? Number(events.available) : 0;
    const jobs = (Array.isArray(imports) ? imports : []).filter((job) => job && job.can_read_again).length;
    again = { count: missed + jobs, missed, jobs };
  }
  return { blocked: blocked === null ? null : { count: blocked }, again };
}

/** Is `count` news against `announced` (0: nothing shown now)? */
const isNews = (count, announced) =>
  count > 0 && (announced <= 0 || (count >= announced * GROWTH && count - announced >= MIN_GROWTH));

/** The notification for one card. */
function noticeFor(card, state) {
  if (card === "blocked") {
    return {
      title: t("PPMA has stopped reading some of your things"),
      body: t("An engine may not see some details, so PPMA set events and imports aside. Choose what it may see."),
      kind: "attention",
      itemId: "blocks:blocked",
    };
  }
  return {
    title: state.missed ? t("Read missed app events again?") : t("Read these imports again?"),
    body: state.missed
      ? t("Some app events were refused before the engine was cleared. PPMA kept them; open PPMA to read them again.")
      : t("PPMA's agent skipped part of what you imported. Open PPMA to read it again."),
    kind: "attention",
    itemId: "blocks:again",
  };
}

function readSeen(file) {
  try {
    const found = JSON.parse(fs.readFileSync(file, "utf8"));
    const cards = found && typeof found === "object" && found.cards && typeof found.cards === "object" ? found.cards : {};
    return Object.fromEntries(CARDS.map((card) => [card, Number(cards[card]) > 0 ? Number(cards[card]) : 0]));
  } catch {
    return Object.fromEntries(CARDS.map((card) => [card, 0]));
  }
}

function writeSeen(file, marks) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const temp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temp, JSON.stringify({ cards: marks }), { mode: 0o600 });
  fs.renameSync(temp, file);
}

/**
 * Watch the cards. `read(path)` resolves to the JSON at that /_local path as the owner, or null /
 * a throw when it cannot be read now; `announce(notice)` shows one notification.
 * Returns {tick(), stop()}; `tick` is one look (the timer calls it too).
 */
function watchAttention({ read, announce, seen = DEFAULT_SEEN, intervalMs = POLL_MS, timers = true }) {
  const marks = readSeen(seen);
  let timer = null;
  let running = null;
  let stopped = false;
  const fetchOne = async (where) => {
    try {
      const found = await read(where);
      return found === null || found === undefined ? undefined : found;
    } catch {
      return undefined;
    }
  };
  const look = async () => {
    const names = Object.keys(SOURCES);
    const values = await Promise.all(names.map((name) => fetchOne(SOURCES[name])));
    if (stopped) return;
    const cards = cardsFrom(Object.fromEntries(names.map((name, k) => [name, values[k]])));
    let changed = false;
    for (const card of CARDS) {
      const state = cards[card];
      if (state === null) continue; // unknown now, or hidden behind the other card: as it was
      if (isNews(state.count, marks[card])) {
        try {
          announce(noticeFor(card, state));
        } catch {
          /* a notification that cannot be shown is not retried every poll */
        }
        marks[card] = state.count;
        changed = true;
      } else if (state.count === 0 && marks[card] !== 0) {
        marks[card] = 0; // the card went away: its next appearance is news
        changed = true;
      }
    }
    if (changed) {
      try {
        writeSeen(seen, marks);
      } catch {
        /* kept in memory; a restart may then announce the card again */
      }
    }
  };
  const tick = () => {
    running ??= look().finally(() => {
      running = null;
    });
    return running;
  };
  const schedule = () => {
    if (stopped || !timers) return;
    timer = setTimeout(() => tick().then(schedule), intervalMs);
  };
  if (timers) tick().then(schedule);
  return {
    tick,
    stop: () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    },
  };
}

module.exports = { DEFAULT_SEEN, GROWTH, MIN_GROWTH, SOURCES, cardsFrom, isNews, noticeFor, readSeen, stillBlocked, watchAttention };
