// PPMA's inbox on this computer (#629, ADR-0038 point 4): the desktop app announces new feed
// items as PPMA notifications, and a click opens PPMA at that item.
//
// The shell reads `GET /_local/feed` as the owner, like the page, every few seconds. An item is
// news once: the newest item seen is remembered per space in
// ~/.local/share/ppma-desktop/inbox-seen.json (0600, folder 0700), so a restart announces nothing
// twice, and the first look at a space announces nothing (what is already there is not news).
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
const MAX_ANNOUNCED = 3; // more new items at once (PPMA was busy while the app was closed) get one summary

/** The feed's order (`core/feed.py`): created_at, then id. */
const key = (item) => [String(item.created_at ?? ""), String(item.id ?? "")];
const newer = (item, mark) => {
  const [at, id] = key(item);
  return at > mark.created_at || (at === mark.created_at && id > mark.id);
};

/** Is this item something to tell the person about: an open question, or a delivered notice? */
function announceable(item) {
  if (item.kind === "question") return item.status === "pending";
  return (item.kind === "notification" || item.kind === "brief") && item.status === "delivered";
}

/** The mark of a look that found the feed empty: every later item is newer than it. */
const EMPTY = Object.freeze({ created_at: "", id: "" });

/**
 * The items newer than `mark` worth a notification, oldest first, and the new mark (the newest
 * item in the list, announced or not). With no mark yet (never looked), nothing is fresh; a first
 * look at an empty feed still leaves a mark, so the first item after it is news.
 */
function freshItems(items, mark) {
  const list = (Array.isArray(items) ? items : []).filter(
    (item) => item && typeof item === "object" && typeof item.id === "string" && item.id,
  );
  let newest = mark ?? (list.length === 0 ? EMPTY : null);
  for (const item of list) {
    if (!newest || newer(item, newest)) newest = { created_at: key(item)[0], id: item.id };
  }
  const fresh = mark ? list.filter((item) => newer(item, mark) && announceable(item)) : [];
  fresh.sort((a, b) => {
    const [x, y] = [key(a), key(b)];
    return x[0] === y[0] ? (x[1] < y[1] ? -1 : x[1] > y[1] ? 1 : 0) : x[0] < y[0] ? -1 : 1;
  });
  return { fresh, mark: newest };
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
      if (mark && typeof mark.created_at === "string" && typeof mark.id === "string") marks[space] = mark;
    }
    return marks;
  } catch {
    return {};
  }
}

function writeSeen(file, marks) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const temp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(temp, JSON.stringify({ spaces: marks }), { mode: 0o600 });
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
      const { fresh, mark } = freshItems(items, marks[space] ?? null);
      for (const notice of noticesFor(fresh)) {
        try {
          announce(notice, space);
        } catch {
          /* one notification that cannot be shown does not stop the others */
        }
      }
      if (mark && (marks[space]?.id !== mark.id || marks[space]?.created_at !== mark.created_at)) {
        marks[space] = mark;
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

module.exports = { DEFAULT_SEEN, MAX_ANNOUNCED, announceable, freshItems, noticeFor, noticesFor, readSeen, watchInbox };
