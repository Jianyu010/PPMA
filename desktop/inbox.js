// PPMA's inbox on this computer (#629, ADR-0038 point 4): the desktop app announces new feed
// items as PPMA notifications, and a click opens PPMA at that item.
//
// The shell polls `POST /_local/interruptions/poll` as the owner every few seconds; the page
// keeps reading the complete GET feed. The Core releases only budgeted display candidates, and
// lists still-open questions it holds (quiet hours, or an allowance from an earlier day) so their
// windows stay open; only the released ones are announced. An item is
// news once: the ids of the items seen (every listed one, and the newest 1000 no longer listed) are
// kept per space in ~/.local/share/ppma-desktop/inbox-seen.json (0600, folder 0700), so a restart
// announces nothing twice. A budgeted release is news even on the first poll after a restart;
// legacy, unbudgeted snapshots still use the first look as their silent baseline.
// Ids, not the newest item: a notice is listed only once its app reported it delivered, so it can
// join the feed after a newer item and still be news.
// A publication the target withheld is listed `pending` and carries its `promotion`: it is news
// once, because activating it is the owner's next move (#2232, ADR-0053).
//
// A notification never answers a question. The feed owns the answer (one answer per command), so
// a question's notification only says there is one and opens the feed at it.
//
// Every place, once (#738, ADR-0038 Amendment 1): the feed lists a connector's notice too, and the
// connector passes its command id to notices.js, which defers it to this budgeted watcher.
// Unreferenced, app-local questions retain their separate app policy.
// A new open question also opens the question window (`ask`). Its answer is the feed's answer
// (`answer`, POST /_local/feed/{id}/answer as the owner). A question that stops being open in the
// feed (answered there, dismissed, expired) closes its window. *Ask me later* closes the window,
// keeps the item open in the feed, and opens the window again after ten minutes. An answer the
// feed did not take (PPMA restarting) opens the window again on the next look. The window's ×,
// the Escape key or the OS close button dismisses the question at once (`dismiss`, POST
// /_local/feed/{id}/dismiss as the owner): PPMA takes it as the person's ignore signal and never
// asks that question again, and its window never opens again for that id — even when the feed
// could not be told, in which case the question stays pending there, dismissable in PPMA (#1043).
//
// A window nobody touches goes away by itself (#1043): after IDLE_MS it closes — not a dismissal
// and not *Ask me later* (nothing is posted; the question stays pending in the feed, answerable
// there) and its window is never opened again for that id. Typed-but-unsent text keeps it open:
// the window reports the typing through `ask`'s activity callback. A window also closes at the
// question's `expires_at` (the item carries it), even while the feed cannot be read at all.
//
// PPMA's reply to the owner's own request (#919): the request box's `answer` item is announced
// too, but only while the PPMA window is not focused (`focused()`; a focused window shows it) and
// only while it is new (ANSWER_FRESH_MS): a reply restored after a restart is no arrival.
//
// Plain node: no Electron here, so it is tested by tests/api/test_desktop_inbox.py. main.js
// passes the function that reads the feed and the one that shows a notification. The shell's own
// words are in its language (#1042); an item's title, body and options are as PPMA wrote them.

"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { parseAsk } = require("./notices");
const { t } = require("./i18n");

const DEFAULT_SEEN = process.env.PPMA_INBOX_SEEN_PATH || path.join(os.homedir(), ".local", "share", "ppma-desktop", "inbox-seen.json");
const POLL_MS = 5000; // the page's own fallback poll (ppma-app.md §3.3)
const MAX_SEEN = 1000; // ids of items no longer listed kept per space (every listed one is kept)
const MAX_ANNOUNCED = 3; // more new items at once (PPMA was busy while the app was closed) get one summary
const LATER_MS = 10 * 60 * 1000; // *Ask me later* opens the window again after this
const ANSWER_FRESH_MS = 10 * 60 * 1000; // an older reply is not announced when first seen (#919)
const IDLE_MS = Number(process.env.PPMA_ASK_IDLE_MS) > 0 ? Number(process.env.PPMA_ASK_IDLE_MS) : 3 * 60 * 1000; // an untouched window closes after this (#1043)

/** The feed's order (`core/feed.py`): created_at, then id. */
const key = (item) => [String(item.created_at ?? ""), String(item.id ?? "")];
const byFeedOrder = (a, b) => {
  const [x, y] = [key(a), key(b)];
  return x[0] === y[0] ? (x[1] < y[1] ? -1 : x[1] > y[1] ? 1 : 0) : x[0] < y[0] ? -1 : 1;
};

/**
 * Is this item something to tell the person about: an open question, a delivered notice, or
 * PPMA's reply to the owner's request (#919; the watcher still checks focus and age)?
 */
function announceable(item) {
  if (item.interruption === "held") return false;
  if (item.kind === "question") return item.status === "pending";
  // A publication the target withheld reads `pending`, not `delivered`: the next move is the
  // owner's activation, which is exactly what a banner is for (#2232, ADR-0053).
  if (item.kind === "notification" && item.status === "pending" && item.promotion === "pending")
    return true;
  return (item.kind === "notification" || item.kind === "brief" || item.kind === "answer") && item.status === "delivered";
}

/** Is a reply worth a banner now: the window is not focused and the reply is new (#919)? */
function replyNews(item, focused, at) {
  if (focused) return false;
  const when = Date.parse(String(item.created_at ?? ""));
  return Number.isFinite(when) && at - when <= ANSWER_FRESH_MS;
}

/** Is the feed still holding this question open, whatever the budget says about announcing it? */
const openQuestion = (item) => Boolean(item) && item.kind === "question" && item.status === "pending";

/**
 * The items not among `seen` (the ids seen so far) worth a notification, in the feed's order, and
 * the ids to remember now: released items (held ones remain unseen until released), and up to
 * MAX_SEEN of the newest seen before that are not listed now. A held item seen before by this
 * computer (a window open across quiet hours, a question left open across midnight) stays
 * remembered, so releasing it again is not news. An item that leaves the feed (an empty read
 * while PPMA starts) stays seen, and a listed item is never forgotten, however long the feed is.
 * With no `seen` yet (never looked), nothing is fresh; a first look at an empty feed still
 * remembers that it looked.
 */
function freshItems(items, seen) {
  const list = (Array.isArray(items) ? items : []).filter(
    (item) => item && typeof item === "object" && typeof item.id === "string" && item.id,
  );
  const known = seen ? new Set(seen) : null;
  const fresh = list.filter((item) => announceable(item) && (known ? !known.has(item.id) : item.interruption === "ready"));
  fresh.sort(byFeedOrder);
  const listed = new Set(list.map((item) => item.id));
  const departed = (seen ?? []).filter((id) => !listed.has(id)).slice(-MAX_SEEN);
  const remembered = [...list]
    .filter((item) => item.interruption !== "held" || (known !== null && known.has(item.id)))
    .sort(byFeedOrder)
    .map((item) => item.id);
  return { fresh, seen: [...departed, ...remembered] };
}

const clip = (value, max) => (typeof value === "string" ? value.slice(0, max) : "");

/** The notification for one item; `itemId` is what a click opens. */
function noticeFor(item) {
  const question = item.kind === "question";
  if (item.kind === "answer") {
    return { title: t("PPMA replied to your request"), body: clip(item.body, 4000), kind: "update", itemId: item.id };
  }
  return {
    title: clip(item.title, 300).trim() || (question ? t("PPMA has a question") : t("PPMA update")),
    subtitle: question ? t("Answer in PPMA") : undefined,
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
    {
      title: t("{n} more in PPMA", { n: more }),
      body: t("Open PPMA to see what it noticed and asked."),
      kind: "update",
      itemId: null,
    },
    ...shown.map(noticeFor),
  ];
}

/**
 * The question window for one open feed question (notices.parseAsk's shape), or null. It keeps
 * the feed's own options and, per button, the option's index there: a blank option is no button
 * and a long one is clipped, but the answer is still the feed's option at the feed's index.
 * `expiresAt` is the question's `expires_at` in ms, or null: the window closes at it (#1043).
 */
function questionFor(item, space) {
  const options = Array.isArray(item.options) ? item.options.map(String) : [];
  const kept = options.map((label, index) => ({ label, index })).filter((option) => option.label.trim());
  const when = Date.parse(String(item.expires_at ?? ""));
  const question = parseAsk({
    heading: clip(item.title, 4000).trim() || t("PPMA has a question"),
    prompt: clip(item.body, 20000),
    choices: kept.map(({ label }) => ({ label, effect: t("Answers PPMA: {answer}", { answer: label.trim().slice(0, 200) }) })),
    free_text: item.allow_free_text === true,
    later: { label: t("Ask me later"), effect: t("It stays open in PPMA. The window comes back in 10 minutes.") },
    why: { space, decision_id: item.decision_id ?? null },
  });
  return question && {
    ...question,
    options,
    optionIndexes: kept.map(({ index }) => index),
    expiresAt: Number.isFinite(when) ? when : null,
  };
}

/** The feed answer for what the person did in the window, or null when it is no answer. */
function answerFor(question, result) {
  if (!result || result.status !== "answered" || typeof result.answer !== "string") return null;
  const button = question.choices.findIndex((choice) => choice.label === result.answer);
  if (button < 0) return { answer: result.answer, option_index: null };
  const index = question.optionIndexes?.[button] ?? button;
  return { answer: question.options?.[index] ?? result.answer, option_index: index };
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
 * try again next time, nothing is marked seen); `announce(notice)` shows one notification;
 * `claim(id)` is true the first time an id is shown on this computer (shared with notices.js);
 * `ask(question, signal, deliver, activity)` opens the question window and resolves to
 * {status, answer?}, calling `activity(draft)` when the person types (draft: unsent text is
 * there); the idle clock restarts at each call and holds while there is a draft; `answer(
 * space, id, {answer, option_index})` gives the feed its answer; `dismiss(space, id)` dismisses
 * the question (the person closed its window on purpose: ×, Escape or the OS close button,
 * #1043). Without `ask`, no window opens. `focused()` is true while the PPMA window has focus:
 * a reply to the owner's request is then not announced (#919).
 * Returns {tick(), stop()}; `tick` is one look at every space (the timer calls it too).
 */
function watchInbox({
  read,
  announce,
  claim = () => true,
  ask = null,
  answer = async () => false,
  dismiss = async () => false,
  focused = () => false,
  now = Date.now,
  spaces = ["me"],
  seen = DEFAULT_SEEN,
  intervalMs = POLL_MS,
  idleMs = IDLE_MS,
  timers = true,
}) {
  const marks = readSeen(seen);
  const windows = new Map(); // `${space}\n${id}` -> {controller, at, expires, draft} of its open question window
  const later = new Map(); // `${space}\n${id}` -> when *Ask me later* shows the window again
  const ignored = new Set(); // `${space}\n${id}` keys whose window never opens again: idle-closed or dismissed (#1043)
  let timer = null;
  let running = null;
  let stopped = false;
  const open = (space, item) => {
    const key = `${space}\n${item.id}`;
    if (ignored.has(key)) return; // an idle-closed or dismissed question's window is not opened again
    const question = ask && !windows.has(key) ? questionFor(item, space) : null;
    if (!question) return;
    later.delete(key);
    const controller = new AbortController();
    windows.set(key, { controller, at: now(), expires: question.expiresAt, draft: false });
    // The idle clock runs from the last interaction; unsent text holds it (#1077 review F1).
    const touch = (draft = true) => {
      const win = windows.get(key);
      if (!win) return;
      win.at = now();
      win.draft = draft !== false;
    };
    const deliver = async (result) => {
      const body = answerFor(question, result);
      if (!body) return false;
      try {
        return await answer(space, item.id, body);
      } catch {
        return false;
      }
    };
    Promise.resolve()
      // The window may deliver the answer itself, to show "Received" or why not (#739).
      .then(() => ask(question, controller.signal, deliver, touch))
      .then(async (result) => {
        if (windows.get(key)?.controller === controller) windows.delete(key);
        if (result?.status === "later" && !stopped) later.set(key, now() + LATER_MS);
        // #1043: the person dismissed the question in the window (×, Escape or the OS close
        // button): tell the feed at once — its immediate ignore signal — and never open this id's
        // window again. A dismissal the feed did not take (PPMA restarting) stays simple: the
        // question is pending in the feed, dismissable there, and nothing reopens here.
        if (result?.status === "dismissed") {
          ignored.add(key);
          try {
            await dismiss(space, item.id);
          } catch {
            /* the feed has the question; that is where it can be dismissed */
          }
          return;
        }
        if (result?.delivered || !answerFor(question, result)) return;
        const taken = await deliver(result);
        // Not taken (PPMA restarting, or the feed answered first): while the question is still
        // open in the feed, the window comes back on the next look, so the answer is not lost.
        if (!taken && !stopped) later.set(key, now());
      })
      .catch(() => {
        if (windows.get(key)?.controller === controller) windows.delete(key);
      });
  };
  // #1043: an unattended window goes away by itself, reads or no reads. One with no interaction
  // closes after idleMs (the question stays pending in the feed; its id is never opened again);
  // one whose question expired closes at its expiresAt. Typed text holds the idle close.
  const sweep = () => {
    const at = now();
    for (const [key, win] of windows) {
      const expired = win.expires !== null && win.expires <= at;
      if (!expired && (win.draft || at - win.at < idleMs)) continue;
      windows.delete(key);
      if (!expired) ignored.add(key);
      win.controller.abort();
    }
  };
  const sync = (space, items, fresh) => {
    // Held questions stay in view: a window open across quiet hours, or a pending question whose
    // allowance was taken on an earlier day, is not closed just because its announcement is held.
    const pending = new Map(
      items.filter((item) => openQuestion(item)).map((item) => [item.id, item]),
    );
    for (const [key, win] of windows) {
      const [where, id] = key.split("\n");
      if (where === space && !pending.has(id)) {
        windows.delete(key);
        win.controller.abort(); // answered in the feed, dismissed or expired: close the window
      }
    }
    for (const key of later.keys()) {
      const [where, id] = key.split("\n");
      if (where === space && !pending.has(id)) later.delete(key);
    }
    for (const item of fresh) if (item.kind === "question") open(space, item);
    for (const [key, at] of later) {
      const [where, id] = key.split("\n");
      if (where === space && at <= now() && pending.has(id) && announceable(pending.get(id))) open(space, pending.get(id));
    }
  };
  const look = async () => {
    let changed = false;
    sweep();
    for (const space of spaces) {
      let items;
      try {
        items = await read(space);
      } catch {
        items = null;
      }
      if (stopped || !Array.isArray(items)) continue;
      const { fresh, seen: ids } = freshItems(items, marks[space] ?? null);
      let inFocus = false;
      try {
        inFocus = Boolean(focused());
      } catch {
        /* no window to ask: not focused */
      }
      const at = now();
      const shown = fresh.filter((item) => {
        if (item.kind === "answer" && !replyNews(item, inFocus, at)) return false; // seen, not shown
        try {
          return claim(item.id);
        } catch {
          return true;
        }
      });
      for (const notice of noticesFor(shown)) {
        try {
          announce(notice, space);
        } catch {
          /* one notification that cannot be shown does not stop the others */
        }
      }
      sync(space, items, fresh);
      if (marks[space] === undefined || marks[space].join("\n") !== ids.join("\n")) {
        marks[space] = ids;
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
      for (const { controller } of windows.values()) controller.abort();
      windows.clear();
    },
  };
}

module.exports = {
  ANSWER_FRESH_MS,
  DEFAULT_SEEN,
  IDLE_MS,
  LATER_MS,
  MAX_ANNOUNCED,
  MAX_SEEN,
  announceable,
  answerFor,
  freshItems,
  noticeFor,
  noticesFor,
  questionFor,
  readSeen,
  watchInbox,
};
