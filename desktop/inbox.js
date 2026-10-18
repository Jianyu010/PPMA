// PPMA's inbox on this computer (#629, ADR-0038 point 4): the desktop app announces new feed
// items as PPMA notifications, and a click opens PPMA at that item.
//
// The shell reads `GET /_local/feed` as the owner, like the page, every few seconds. An item is
// news once: the ids of the items seen (every listed one, and the newest 1000 no longer listed) are
// kept per space in ~/.local/share/ppma-desktop/inbox-seen.json (0600, folder 0700), so a restart
// announces nothing twice, and the first look at a space announces nothing (what is already there
// is not news).
// Ids, not the newest item: a notice is listed only once its app reported it delivered, so it can
// join the feed after a newer item and still be news.
//
// A notification never answers a question. The feed owns the answer (one answer per command), so
// a question's notification only says there is one and opens the feed at it.
//
// Plain node: no Electron here, so it is tested by tests/api/test_desktop_inbox.py. main.js
// passes the function that reads the feed and the one that shows a notification.

"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const DEFAULT_SEEN = path.join(os.homedir(), ".local", "share", "ppma-desktop", "inbox-seen.json");
const POLL_MS = 5000; // the page's own fallback poll (ppma-app.md §3.3)
const MAX_SEEN = 1000; // ids of items no longer listed kept per space (every listed one is kept)
const MAX_ANNOUNCED = 3; // more new items at once (PPMA was busy while the app was closed) get one summary

/** The feed's order (`core/feed.py`): created_at, then id. */
const key = (item) => [String(item.created_at ?? ""), String(item.id ?? "")];
const byFeedOrder = (a, b) => {
  const [x, y] = [key(a), key(b)];
  return x[0] === y[0] ? (x[1] < y[1] ? -1 : x[1] > y[1] ? 1 : 0) : x[0] < y[0] ? -1 : 1;
};

// Apps whose notices only the feed shows. Any other app's notice (a connector's) is in the feed
// too (#738), but the connector already showed it as a PPMA notification through notices.js.
const FEED_ONLY_APPS = ["inbox", "megaentrance"];

/** Is this item something to tell the person about: an open question, or a delivered notice? */
function announceable(item) {
  if (item.kind === "question") return item.status === "pending";
  if (typeof item.app === "string" && !FEED_ONLY_APPS.includes(item.app)) return false;
  return (item.kind === "notification" || item.kind === "brief") && item.status === "delivered";
}

/**
 * The items not among `seen` (the ids seen so far) worth a notification, in the feed's order, and
 * the ids to remember now: every item listed, announced or not, and up to MAX_SEEN of the newest
 * seen before that are not listed now. An item that leaves the feed (an empty read while PPMA
 * starts) stays seen, and a listed item is never forgotten, however long the feed is.
 * With no `seen` yet (never looked), nothing is fresh; a first look at an empty feed still
 * remembers that it looked.
 */
function freshItems(items, seen) {
  const list = (Array.isArray(items) ? items : []).filter(
    (item) => item && typeof item === "object" && typeof item.id === "string" && item.id,
  );
  const known = seen ? new Set(seen) : null;
  const fresh = known ? list.filter((item) => !known.has(item.id) && announceable(item)) : [];
  fresh.sort(byFeedOrder);
  const listed = new Set(list.map((item) => item.id));
  const departed = (seen ?? []).filter((id) => !listed.has(id)).slice(-MAX_SEEN);
  return { fresh, seen: [...departed, ...[...list].sort(byFeedOrder).map((item) => item.id)] };
}

const clip = (value, max) => (typeof value === "string" ? value.slice(0, max) : "");

/** The notification for one item; `itemId` is what a click opens. */
function noticeFor(item) {
  const question = item.kind === "question";
  return {
    title: clip(item.title, 300).trim() || (question ? "PPMA has a question" : "PPMA update"),
    subtitle: question ? "Answer in PPMA" : undefined,
    body: clip(item.body, 4000),
    kind: question ? "question" : item.severity === "warning" || item.severity === "critical" ? "attention" : "update",
    itemId: item.id,
  };
}

/** What to show for `fresh`: up to MAX_ANNOUNCED notices, and one that says how many more. */
function noticesFor(fresh) {
  if (fresh.length <= MAX_ANNOUNCED) return fresh.map(noticeFor);
  const shown = fresh.slice(-(MAX_ANNOUNCED - 1)); // the newest ones
  const more = fresh.length - shown.length;
  return [
    { title: `${more} more in PPMA`, body: "Open PPMA to see what it noticed and asked.", kind: "update", itemId: null },
    ...shown.map(noticeFor),
  ];
}

function readSeen(file) {
  try {
    const found = JSON.parse(fs.readFileSync(file, "utf8"));
    const spaces = found && typeof found === "object" && found.spaces && typeof found.spaces === "object" ? found.spaces : {};
    const marks = {};
    for (const [space, mark] of Object.entries(spaces)) {
      if (mark && Array.isArray(mark.ids)) marks[space] = mark.ids.filter((id) => typeof id === "string");
    }
    return marks;
  } catch {
    return {};
  }
}

function writeSeen(file, marks) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const temp = `${file}.${process.pid}.tmp`;
  const spaces = Object.fromEntries(Object.entries(marks).map(([space, ids]) => [space, { ids }]));
  fs.writeFileSync(temp, JSON.stringify({ spaces }), { mode: 0o600 });
  fs.renameSync(temp, file);
}

/**
 * Watch the feed. `read(space)` resolves to the space's FeedItem list or null (could not read it:
 * try again next time, nothing is marked seen); `announce(notice)` shows one notification.
 * Returns {tick(), stop()}; `tick` is one look at every space (the timer calls it too).
 */
function watchInbox({ read, announce, spaces = ["me"], seen = DEFAULT_SEEN, intervalMs = POLL_MS, timers = true }) {
  const marks = readSeen(seen);
  let timer = null;
  let running = null;
  let stopped = false;
  const look = async () => {
    let changed = false;
    for (const space of spaces) {
      let items;
      try {
        items = await read(space);
      } catch {
        items = null;
      }
      if (stopped || !Array.isArray(items)) continue;
      const { fresh, seen: now } = freshItems(items, marks[space] ?? null);
      for (const notice of noticesFor(fresh)) {
        try {
          announce(notice, space);
        } catch {
          /* one notification that cannot be shown does not stop the others */
        }
      }
      if (marks[space] === undefined || marks[space].join("\n") !== now.join("\n")) {
        marks[space] = now;
        changed = true;
      }
    }
    if (changed) {
      try {
        writeSeen(seen, marks);
      } catch {
        /* kept in memory; a restart may then announce these items again */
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

module.exports = { DEFAULT_SEEN, MAX_ANNOUNCED, MAX_SEEN, announceable, freshItems, noticeFor, noticesFor, readSeen, watchInbox };
