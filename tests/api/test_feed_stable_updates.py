"""The Feed stays still while PPMA works in the background (#1528).

The blink this file pins: an app-list poll whose traffic timestamps changed called ``onCount`` with
the same number, the home screen redrew the whole Feed, every card was created afresh and
``.card { animation: rise }`` played again — a flash, a lost caret, a closed Details panel.

These tests run the real modules against a recording DOM that counts every structural write, so
"nothing changed" is a number: a background read must write **zero** nodes, keep the same
``<article>`` per item, and keep a free-text answer's node, text and open panels.
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="needs node for GUI interactions"
)

# One recording DOM for every case: it keeps parent/child links the way a browser does (so keyed
# moves are real moves) and counts every structural or attribute write.
HARNESS = r"""
import assert from "node:assert/strict";

let writes = 0;
const writeLog = [];
const wrote = (what) => { writes += 1; writeLog.push(what); };

class TestNode {
  constructor(tag, text = null) {
    this.tag = tag; this.text = text; this.children = []; this.parent = null;
    this.attrs = {}; this.events = {}; this.dataset = {}; this.style = {};
    this.className = ""; this.hidden = false; this.isConnected = true; this.value = "";
    this.scrollHeight = 40;
    const node = this;
    this.classList = {
      add: (name) => {
        const names = [...node.className.split(" ").filter(Boolean), name];
        node.className = [...new Set(names)].join(" ");
      },
      remove: (name) => {
        node.className = node.className.split(" ").filter((c) => c && c !== name).join(" ");
      },
      toggle: (name, on) => {
        const wanted = on === undefined ? !node.classList.contains(name) : on;
        if (wanted) node.classList.add(name); else node.classList.remove(name);
      },
      contains: (name) => node.className.split(" ").includes(name),
    };
  }
  append(child) { wrote("append"); child.parent = this; this.children.push(child); return child; }
  insertBefore(child, ref) {
    wrote("insertBefore");
    const from = child.parent?.children.indexOf(child) ?? -1;
    if (from >= 0) child.parent.children.splice(from, 1);
    const at = ref == null ? this.children.length : this.children.indexOf(ref);
    this.children.splice(at < 0 ? this.children.length : at, 0, child);
    child.parent = this;
    return child;
  }
  remove() {
    wrote("remove");
    const from = this.parent?.children.indexOf(this) ?? -1;
    if (from >= 0) this.parent.children.splice(from, 1);
    this.parent = null;
    return this;
  }
  replaceChildren() {
    wrote("replaceChildren");
    for (const child of this.children) child.parent = null;
    this.children = [];
  }
  setAttribute(k, v) { wrote("setAttribute:" + k); this.attrs[k] = String(v); }
  removeAttribute(k) { wrote("removeAttribute:" + k); delete this.attrs[k]; }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(k, fn) { (this.events[k] ??= []).push(fn); }
  removeEventListener(k, fn) { this.events[k] = (this.events[k] ?? []).filter((f) => f !== fn); }
  dispatch(type, event = {}) { for (const fn of this.events[type] ?? []) fn(event); }
  click() { this.dispatch("click", { currentTarget: this }); }
  focus() { document.activeElement = this; }
  setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
  scrollIntoView() {}
  get textContent() { return this.text ?? this.children.map((c) => c.textContent).join(""); }
  set textContent(value) { this.children = []; this.text = String(value); }
  flatten() { return [this, ...this.children.flatMap((c) => c.flatten())]; }
  matches(selector) {
    // ".card", "article", "input.input" — enough of CSS for what the page asks for.
    return selector.split(",").some((part) =>
      part.trim().split(/(?=[.#])/).every((bit) => {
        if (!bit) return true;
        if (bit.startsWith(".")) return this.classList.contains(bit.slice(1));
        if (bit.startsWith("#")) return this.attrs.id === bit.slice(1);
        return this.tag === bit;
      }));
  }
  querySelectorAll(selector) {
    return this.flatten().filter((n) => n !== this && n.matches(selector));
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
}

globalThis.Node = TestNode;
const pageEvents = new Map();
globalThis.document = {
  activeElement: null,
  hidden: false,
  body: new TestNode("body"),
  createElement: (tag) => new TestNode(tag),
  createElementNS: (_, tag) => new TestNode(tag),
  createTextNode: (text) => new TestNode("text", String(text)),
  addEventListener(type, fn) { pageEvents.set(type, [...(pageEvents.get(type) ?? []), fn]); },
  removeEventListener(type, fn) {
    pageEvents.set(type, (pageEvents.get(type) ?? []).filter((f) => f !== fn));
  },
  dispatch(type, event = {}) { for (const fn of pageEvents.get(type) ?? []) fn(event); },
};
const windowEvents = new Map();
globalThis.window = {
  location: { search: "" },
  localStorage: { getItem: () => "en", setItem() {}, removeItem() {} },
  setTimeout, clearTimeout, setInterval, clearInterval,
  addEventListener(type, fn) { windowEvents.set(type, [...(windowEvents.get(type) ?? []), fn]); },
  removeEventListener(type, fn) {
    windowEvents.set(type, (windowEvents.get(type) ?? []).filter((f) => f !== fn));
  },
  dispatch(type, event = {}) { for (const fn of windowEvents.get(type) ?? []) fn(event); },
  matchMedia: () => ({ matches: scenario.reducedMotion }),
  requestAnimationFrame: (fn) => setTimeout(() => fn(performance.now()), 0),
  cancelAnimationFrame: (id) => clearTimeout(id),
};
globalThis.requestAnimationFrame = window.requestAnimationFrame;
globalThis.cancelAnimationFrame = window.cancelAnimationFrame;

// What PPMA answers: the list the next read sees, and the stream a test pushes frames into.
const scenario = { items: [], apps: [], failList: false, failStream: false, listGate: null,
  reducedMotion: false, failArtifact: false };
const stream = { controller: null };
globalThis.why = null;
globalThis.fetch = async (url, init = {}) => {
  if (url === "/_local/feed") {
    const snapshot = scenario.items; // what this read will answer, even if it is held
    if (scenario.listGate) await scenario.listGate;
    if (scenario.failList) return Response.json({ detail: "PPMA is restarting" }, { status: 503 });
    return Response.json(snapshot);
  }
  if (url === "/_local/apps") return Response.json(scenario.apps);
  if (url === "/_local/feed/events") {
    if (scenario.failStream) throw new Error("stream refused");
    const body = new ReadableStream({ start(controller) { stream.controller = controller; } });
    return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }
  if (url.startsWith("/_local/feed/") && url.endsWith("/why")) {
    return Response.json(globalThis.why ?? { rationale: "Because you said so.", basis: [] });
  }
  if (url.startsWith("/_local/feed/")) return new Response(null, { status: 204 });
  // A task artifact is fetched by absolute URL (`downloadArtifact`), never by `/_local/feed`.
  if (String(url).includes("/_local/artifacts/")) {
    if (scenario.failArtifact) return Response.json({ detail: "gone" }, { status: 500 });
    return new Response(new Blob(["pdf"]), { status: 200 });
  }
  throw Error("Unexpected " + url);
};

const { setSetupToken, sources } = await import(__CLIENT__);
setSetupToken("owner");
const { renderFeed } = await import(__FEED__);
globalThis.sources = sources;
globalThis.renderFeed = renderFeed;

const settle = async () => {
  for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r));
};
const encode = (text) => new TextEncoder().encode(text);
const push = async (items) => {
  scenario.items = items;
  try { stream.controller?.enqueue(encode("data: " + JSON.stringify(items) + "\n\n")); } catch {}
  await settle();
};
const heartbeat = async () => {
  try { stream.controller?.enqueue(encode(": waiting\n\n")); } catch {}
  await settle();
};
globalThis.settle = settle;
globalThis.push = push;
globalThis.heartbeat = heartbeat;
// The page a test starts from: its first read answers `items` (the render asks for it at once).
globalThis.pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
// Another module of the same GUI, loaded from next to feed.js.
globalThis.importFromGui = (name) => import(new URL(name, __FEED__).href);
globalThis.start = async (first = [], { linked = () => 1, openApps = () => {} } = {}) => {
  scenario.items = first;
  const root = new TestNode("root");
  const app = renderFeed(root, { openApps, linked });
  await settle();
  return { root, app };
};
globalThis.probe = {
  get writes() { return writes; },
  get log() { return [...writeLog]; },
  // A short account of the writes, for assertion messages; the full log stays on `log`.
  get summary() {
    const head = writeLog.slice(0, 12).join(",");
    return writes + (writeLog.length > 12 ? ` writes (${head},…)` : ` writes (${head})`);
  },
  reset() { writes = 0; writeLog.length = 0; },
};
// Re-entering the panel must not pile up subscriptions or listeners (#1528 §11).
globalThis.listenerCounts = () => ({
  page: [...pageEvents.values()].reduce((n, list) => n + list.length, 0),
  window: [...windowEvents.values()].reduce((n, list) => n + list.length, 0),
});
globalThis.articles = (root) => root.flatten().filter((n) => n.tag === "article");
globalThis.articleOf = (root, id) => articles(root).find((n) => n.dataset.item === id);
globalThis.byText = (root, tag, text) =>
  root.flatten().find((n) => n.tag === tag && n.textContent === text);
globalThis.items = {
  notice: { id: "n1", kind: "notification", app: "mail", decision_id: "d1",
    created_at: "2026-10-26T09:00:00Z", title: "Two mails from your tutor", body: "Nothing to do.",
    status: "done", severity: "info", options: null, allow_free_text: false, link: null,
    answer: null },
  other: { id: "n2", kind: "brief", app: "calendar", decision_id: null,
    created_at: "2026-10-26T08:00:00Z", title: "Your day", body: "Three meetings.",
    status: "done", severity: "warning", options: null, allow_free_text: false, link: null,
    answer: null },
  question: { id: "q1", kind: "question", app: "inbox", decision_id: "d2",
    created_at: "2026-10-26T10:00:00Z", title: "Move the review?",
    body: "A long explanation. " + "y".repeat(260), status: "pending", severity: "warning",
    options: ["Move it", "Keep it"], allow_free_text: true, link: null, answer: null },
};
"""


def run(body: str, *, timeout: int = 40) -> str:
    """Run one case against the real modules in node; the harness is shared."""
    script = HARNESS.replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
    script = script.replace("__FEED__", json.dumps((ASSETS / "js" / "feed.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script + body],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_a_background_read_with_nothing_new_writes_nothing() -> None:
    """F01/F02/F04: the same list, a heartbeat and an explicit redraw touch no node."""
    run(
        r"""
      const { root, app } = await start([items.notice, items.question]);
      const notice = articleOf(root, "n1");
      const question = articleOf(root, "q1");
      assert.ok(notice && question, "the first list drew the cards");

      probe.reset();
      await heartbeat();                       // ": waiting", no data
      await push([items.notice, items.question]); // a poll that found the same list
      await push([items.notice, items.question]);
      app.redraw();                            // what a linked-count change used to do
      app.redraw();
      assert.equal(probe.writes, 0, "a background read wrote nodes: " + probe.summary);
      assert.equal(articleOf(root, "n1"), notice, "the same article");
      assert.equal(articleOf(root, "q1"), question, "the same article");
      assert.equal(articles(root).filter((n) => n.classList.contains("is-new")).length, 0,
        "history never plays the entry animation");

      // The same items with the JSON keys in another order and unknown fields added: a different
      // string, the same picture.
      const reordered = [
        { unknown: "x", answer: null, title: items.notice.title, id: "n1", kind: "notification",
          app: "mail", decision_id: "d1", created_at: items.notice.created_at,
          body: items.notice.body,
          status: "done", severity: "info", options: null, allow_free_text: false, link: null },
        { extra: 1, ...items.question },
      ];
      await push(reordered);
      assert.equal(probe.writes, 0, "key order or unknown fields rebuilt a card: " + probe.summary);
      assert.equal(articleOf(root, "n1"), notice);
      assert.equal(articleOf(root, "q1"), question);
      app.dispose();
      console.log("ok");
    """
    )


def test_a_new_message_enters_once_and_never_again() -> None:
    """F05/F06: one new item animates alone; later updates patch it without re-entering."""
    run(
        r"""
      const { root, app } = await start([items.notice]);
      const first = articleOf(root, "n1");
      assert.ok(first);

      probe.reset();
      await push([items.notice, items.other]);
      const second = articleOf(root, "n2");
      assert.ok(second, "the new message is on the page");
      assert.ok(second.classList.contains("is-new"), "and enters once");
      assert.ok(!articleOf(root, "n1").classList.contains("is-new"),
        "the old card does not re-enter");
      assert.equal(articleOf(root, "n1"), first, "the old card is the same node");
      assert.equal(articles(root).filter((n) => n.classList.contains("is-new")).length, 1,
        "only the new card animates");

      second.dispatch("animationend");  // the animation ends
      assert.ok(!second.classList.contains("is-new"));
      const neighbour = articleOf(root, "n1").flatten();
      probe.reset();
      await push([items.notice, {...items.other, title: "Your day, edited"}]);
      assert.equal(articleOf(root, "n2"), second, "the same article, patched in place");
      assert.ok(second.textContent.includes("Your day, edited"), "with the new title");
      assert.ok(!second.classList.contains("is-new"), "and no second entrance");
      assert.equal(articleOf(root, "n1"), first, "the neighbour is still the same node");
      assert.deepEqual(articleOf(root, "n1").flatten(), neighbour,
        "and kept every node of its own");
      assert.ok(!probe.log.includes("replaceChildren"), "no card was rebuilt");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_changed_card_does_not_disturb_its_neighbours() -> None:
    """F07: a title, body, severity or options change patches one card only."""
    run(
        r"""
      const { root, app } = await start([items.notice, items.other, items.question]);
      const [notice, other, question] =
        [articleOf(root, "n1"), articleOf(root, "n2"), articleOf(root, "q1")];
      probe.reset();
      await push([
        {...items.notice, title: "Three mails", severity: "critical"},
        items.other,
        {...items.question, options: ["Move it", "Keep it", "Ask later"]},
      ]);
      assert.equal(articleOf(root, "n1"), notice, "the changed card keeps its node");
      assert.ok(notice.textContent.includes("Three mails"));
      assert.ok(notice.classList.contains("sev-critical"), "the severity class follows");
      assert.equal(articleOf(root, "n2"), other, "the untouched neighbour is untouched");
      assert.equal(articleOf(root, "q1"), question, "so is the question");
      assert.ok(question.textContent.includes("Ask later"), "the new option was added");
      assert.ok(probe.log.every((entry) => entry !== "replaceChildren"), "no card was rebuilt");
      app.dispose();
      console.log("ok");
    """
    )


def test_the_linked_count_is_idempotent() -> None:
    """F03: the same number twice changes nothing; a real change does."""
    run(
        r"""
      const { root, app } = await start([]);
      probe.reset();
      app.setLinked(1);
      app.setLinked(1);
      assert.equal(probe.writes, 0, "an unchanged linked count wrote: " + probe.summary);
      app.setLinked(0);
      assert.ok(probe.writes > 0, "a real change reaches the empty state");
      assert.ok(root.textContent.includes("Configure app"),
        "no app linked, so it offers to link one");
      app.dispose();
      console.log("ok");
    """
    )


def test_open_details_open_why_and_a_typed_answer_survive_background_updates() -> None:
    """F08/F09: the disclosure, the reasons panel, the textarea, its text and its focus stay."""
    run(
        r"""
      const { root, app } = await start([items.question, items.notice]);
      const card = articleOf(root, "q1");
      byText(card, "button", "Details").click();
      byText(card, "button", "Why?").click();
      await settle();
      assert.ok(card.textContent.includes("Because you said so."), "the reasons arrived");

      const area = card.querySelector("textarea");
      assert.ok(area, "the free-text answer is there");
      area.value = "A draft I am still writing";
      area.dispatch("input", { target: area });
      area.focus();
      const caret = [area.value.length, area.value.length];
      area.setSelectionRange(...caret);

      probe.reset();
      await push([items.question, items.notice]);          // the same list again
      await push([items.question, {...items.notice, title: "Another title"}]);
      app.redraw();
      assert.equal(articleOf(root, "q1"), card, "the card is the same node");
      assert.equal(card.querySelector("textarea"), area, "so is the textarea");
      assert.equal(area.value, "A draft I am still writing", "with the text still in it");
      assert.equal(document.activeElement, area, "and the caret still in focus");
      assert.ok(card.textContent.includes("Because you said so."),
        "the reasons panel is still open");
      assert.equal(byText(card, "button", "Show less") !== undefined, true,
        "Details is still open");
      assert.ok(card.textContent.includes("A long explanation."), "and the full message is shown");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_card_moves_between_sections_without_being_recreated() -> None:
    """F14: answering moves the question from Needs you to Earlier, same article."""
    run(
        r"""
      const { root, app } = await start([items.question, items.notice]);
      const card = articleOf(root, "q1");
      const shown = () =>
        root.flatten().filter((n) => n.classList.contains("feed-section") && !n.hidden);
      assert.equal(shown().length, 2, "Needs you and Earlier");
      assert.ok(shown()[0].textContent.includes("Needs you"));
      assert.ok(shown()[1].textContent.includes("Earlier"));
      const home = card.parent;
      probe.reset();
      await push([
        {...items.question, status: "answered", answer: { answer: "Move it", option_index: 0 }},
        items.notice,
      ]);
      assert.equal(articleOf(root, "q1"), card, "the same article, moved");
      assert.ok(!card.classList.contains("is-new"), "a move is not an entrance");
      assert.equal(shown().length, 1, "nothing needs you, so that section goes");
      assert.ok(shown()[0].textContent.includes("Latest"), "and the rest is the latest");
      assert.ok(shown()[0].textContent.includes("Move the review?"), "holding the same card");
      assert.equal(byText(card, "button", "Dismiss"), undefined,
        "an answered question is not actionable");
      assert.notEqual(card.parent, home, "it is in the other section's list now");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_failed_read_keeps_the_last_messages_and_says_so() -> None:
    """F10: an HTTP failure changes no card, shows one short line, and never shows preview data."""
    run(
        r"""
      const { root, app } = await start([items.notice, items.other]);
      const notice = articleOf(root, "n1");
      assert.equal(sources.feed.mode, "live", "the Feed is live");
      probe.reset();
      scenario.failList = true;
      app.focus("n1");                        // any read: it fails
      await settle();
      assert.equal(articleOf(root, "n1"), notice, "the last messages are still there");
      assert.ok(articleOf(root, "n2"), "both of them");
      assert.ok(root.textContent.includes("Could not refresh. Showing the last messages."),
        "one short line says why nothing is moving");
      assert.equal(sources.feed.mode, "live", "a live Feed never falls back to preview samples");
      assert.equal(probe.log.filter((entry) => entry === "remove").length, 0,
        "nothing was removed");
      scenario.failList = false;
      await push([items.notice, items.other]);
      assert.ok(!root.textContent.includes("Could not refresh."),
        "the line goes when a read works");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_first_read_that_fails_is_loading_not_an_empty_feed() -> None:
    """F10b: a failure before the first list says so instead of confirming "nothing new"."""
    run(
        r"""
      scenario.failList = true;
      scenario.failStream = true;
      const { root, app } = await start([]);
      assert.ok(root.textContent.includes("Could not refresh. Showing the last messages."));
      assert.ok(!root.textContent.includes("Nothing new yet."), "a failed read claims nothing");
      assert.ok(!root.textContent.includes("Configure app"), "and does not claim there is no app");
      assert.ok(root.flatten().some((n) => n.attrs["aria-busy"] === "true"),
        "the page says it is waiting");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_malformed_or_duplicated_frame_keeps_the_page() -> None:
    """F10c: a frame with no usable ids (or the same id twice) is refused, not drawn."""
    run(
        r"""
      const { root, app } = await start([items.notice]);
      const notice = articleOf(root, "n1");
      probe.reset();
      await push([items.notice, items.notice]);
      assert.equal(articleOf(root, "n1"), notice, "a duplicate id changed nothing");
      assert.ok(root.textContent.includes("unreadable"), "and is reported");
      await push([null]);
      assert.equal(articleOf(root, "n1"), notice, "a broken item changed nothing");
      assert.ok(root.textContent.includes("unreadable"));
      await push([items.notice]);
      assert.ok(!root.textContent.includes("unreadable"), "a good frame clears the line");
      assert.equal(articleOf(root, "n1"), notice, "still the same article");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_stale_read_never_overwrites_a_newer_frame() -> None:
    """F12: a read that a newer frame has overtaken is dropped."""
    run(
        r"""
      let release;
      const { root, app } = await start([items.notice]);
      assert.equal(articleOf(root, "n1") !== undefined, true);

      scenario.listGate = new Promise((resolve) => { release = resolve; });
      app.focus("n1");                         // starts a read; it is held
      await settle();
      await push([items.notice, items.other]); // a newer frame lands first
      assert.ok(articleOf(root, "n2"), "the newer frame is on the page");
      release();
      await settle();
      assert.ok(articleOf(root, "n2"), "an older read does not erase it");
      assert.ok(articleOf(root, "n1"));
      app.dispose();
      console.log("ok");
    """
    )


def test_the_relative_time_updates_without_a_new_card() -> None:
    """F15: a minute passing rewrites one text node, never the card."""
    run(
        r"""
      // Pin the clock: the card's age text follows the wall clock, so a real clock would make
      // this assertion depend on when the suite happened to run.
      const realNow = Date.now;
      const base = Date.parse("2026-10-26T10:00:00Z"); // one hour after the notice
      Date.now = () => base;
      const { root, app } = await start([items.notice]);
      const card = articleOf(root, "n1");
      assert.ok(card.textContent.includes("1 h ago"), "the card says when it arrived");
      Date.now = () => base + 3 * 60 * 60 * 1000; // three hours later
      const structure = card.children.slice();
      probe.reset();
      document.dispatch("visibilitychange"); // the page wakes and the minute text catches up
      Date.now = realNow;
      assert.equal(articleOf(root, "n1"), card, "the card is the same node");
      assert.ok(card.textContent.includes("4 h ago"), "the time follows");
      assert.equal(card.children.length, structure.length, "the card kept its shape");
      card.children.forEach((node, index) => assert.equal(node, structure[index], "and its nodes"));
      assert.ok(probe.log.every((entry) => entry !== "insertBefore" && entry !== "remove"),
        "only the text was rewritten: " + probe.summary);
      app.dispose();
      console.log("ok");
    """
    )


def test_dispose_stops_every_writer() -> None:
    """F16: after dispose, frames, redraws, a new count and a focus do nothing."""
    run(
        r"""
      const { root, app } = await start([items.notice]);
      probe.reset();
      app.dispose();
      app.dispose();                            // idempotent
      await push([items.notice, items.other]);
      app.redraw();
      app.setLinked(0);
      app.focus("n2");
      await settle();
      assert.equal(probe.writes, 0, "a disposed Feed still wrote: " + probe.summary);
      assert.equal(articleOf(root, "n2"), undefined);
      console.log("ok");
    """
    )


def test_a_hundred_identical_snapshots_write_nothing() -> None:
    """F01: a hundred reads of the same two messages leave the page, the request box and the
    answer field exactly as they were."""
    run(
        r"""
      const { root, app } = await start([items.notice, items.question]);
      const card = articleOf(root, "q1");
      const area = card.querySelector("textarea");
      const ask = root.querySelector("input.input");
      assert.ok(area && ask, "the question and the request box are drawn");
      probe.reset();
      for (let i = 0; i < 100; i += 1) {
        // Every read is a new object graph (as JSON.parse makes), with the keys in another order.
        await push(JSON.parse(JSON.stringify([
          { body: items.notice.body, title: items.notice.title, id: "n1", kind: "notification",
            app: "mail", decision_id: "d1", created_at: items.notice.created_at, status: "done",
            severity: "info", options: null, allow_free_text: false, link: null, answer: null },
          { answer: null, link: null, options: items.question.options, id: "q1", kind: "question",
            app: "inbox", decision_id: "d2", created_at: items.question.created_at,
            title: items.question.title, body: items.question.body, status: "pending",
            severity: "warning", allow_free_text: true },
        ])));
      }
      assert.equal(probe.writes, 0, "a hundred reads wrote: " + probe.summary);
      assert.equal(articleOf(root, "q1"), card, "the same question card");
      assert.equal(card.querySelector("textarea"), area, "the same answer field");
      assert.equal(root.querySelector("input.input"), ask, "the same request box");
      app.dispose();
      console.log("ok");
    """
    )


def test_an_answered_question_never_reopens_from_a_stale_snapshot() -> None:
    """F07: once terminal, an older pending snapshot cannot bring the buttons back."""
    run(
        r"""
      const { root, app } = await start([items.question]);
      const card = articleOf(root, "q1");
      assert.ok(byText(card, "button", "Move it"), "the question is answerable");
      await push([
        {...items.question, status: "answered", answer: { answer: "Move it", option_index: 0 }},
      ]);
      assert.ok(!byText(card, "button", "Move it"), "answering took the buttons away");
      await push([items.question]);                     // a snapshot older than the answer
      assert.equal(articleOf(root, "q1"), card, "the same card");
      assert.ok(!byText(card, "button", "Move it"), "a stale snapshot cannot reopen it");
      assert.ok(!byText(card, "button", "Dismiss"), "nor offer Dismiss again");
      assert.ok(card.textContent.includes("Move it"), "it still shows the answer given");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_slow_why_answer_cannot_overwrite_a_panel_that_closed() -> None:
    """F08: reasons that arrive after the panel closed are dropped, and asked for once."""
    run(
        r"""
      const { root, app } = await start([items.notice]);
      const card = articleOf(root, "n1");
      let asked = 0;
      globalThis.why = null;
      const realFetch = globalThis.fetch;
      globalThis.fetch = async (url, init) => {
        if (url.endsWith("/why")) {
          asked += 1;
          await pause(30);           // a slow answer
          return Response.json({ rationale: "A late rationale.", basis: [] });
        }
        return realFetch(url, init);
      };
      byText(card, "button", "Why?").click();
      await pause(5);
      byText(card, "button", "Why?").click();  // the toggle closes it while the answer is in flight
      assert.ok(!card.textContent.includes("A late rationale."), "nothing is shown yet");
      await pause(80);
      assert.ok(!card.textContent.includes("A late rationale."),
        "a slow answer does not reopen a panel the owner closed");
      byText(card, "button", "Why?").click();
      await pause(80);
      assert.ok(card.textContent.includes("A late rationale."), "asking again shows it");
      assert.equal(asked, 1, "the same item's reasons are asked for once");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_new_answer_updates_its_request_and_leaves_the_rest_alone() -> None:
    """F13: an answer card changes its request's status text; no other card moves."""
    run(
        r"""
      const request = { id: "r1", kind: "request", app: "inbox", decision_id: null,
        created_at: "2026-10-26T11:00:00Z", title: "Received", body: "Book the lab.",
        status: "working", severity: "info", options: null, allow_free_text: false, link: null,
        answer: null };
      const answer = { id: "a1", kind: "answer", app: "inbox", decision_id: null,
        created_at: "2026-10-26T11:01:00Z", title: "Answer", body: "Booked for Thursday.",
        status: "done", severity: "info", options: null, allow_free_text: false, link: null,
        answer: null, request_id: "r1" };
      const { root, app } = await start([request, items.notice]);
      const asked = articleOf(root, "r1");
      const neighbour = articleOf(root, "n1");
      assert.ok(asked.textContent.includes("PPMA is thinking about it"),
        "the request says PPMA is still working");
      await push([request, {...answer, request_id: "r1"}, items.notice]);
      const replied = articleOf(root, "r1");
      assert.equal(replied, asked, "the request card is the same node");
      assert.ok(replied.textContent.includes("Answered above"),
        "and it now says the answer is above");
      assert.ok(articleOf(root, "a1"), "the answer is its own card");
      assert.equal(articleOf(root, "n1"), neighbour, "the other card is untouched");
      app.dispose();
      console.log("ok");
    """
    )


def test_only_an_explicit_focus_scrolls_the_feed() -> None:
    """F15: a new card never moves the viewport; only a notification's click scrolls to its card."""
    run(
        r"""
      const { root, app } = await start([items.notice]);
      let scrolled = 0;
      const real = TestNode.prototype.scrollIntoView;
      TestNode.prototype.scrollIntoView = function () { scrolled += 1; };
      await push([items.notice, items.other]);         // a new card arrives
      await push([items.notice, items.other, items.question]);
      assert.equal(scrolled, 0, "a new card does not move the viewport");
      app.focus("n2");                                 // what a notification's click asks for
      await settle();
      assert.equal(scrolled, 1, "an explicit focus scrolls to it once");
      app.dispose();
      TestNode.prototype.scrollIntoView = real;
      console.log("ok");
    """
    )


def test_the_orbit_announces_its_count_once_and_keeps_the_final_zero() -> None:
    """F02/F03: a poll that changed only traffic stamps announces nothing, and the count still
    reaches 0 when the last app's exit animation ends."""
    run(
        r"""
      scenario.reducedMotion = true;      // exits land at once, so the final 0 is observable
      const { renderOrbit } = await importFromGui("orbit.js");
      const link = (stamp) => [{ app_id: "mail", name: "Mail", status: "connected",
        traffic_known: true, last_event_at: stamp, last_command_at: null }];
      scenario.apps = link("2026-10-26T09:00:00Z");
      const root = new TestNode("root");
      const counts = [];
      const stop = renderOrbit(root, { openApps: () => {}, onCount: (n) => counts.push(n) });
      await settle();
      assert.deepEqual(counts, [1], "the first app list announces the count once");
      // The app list keeps changing its traffic stamps while the count stays 1: the chain that
      // used to redraw the whole Feed on every poll.
      scenario.apps = link("2026-10-26T09:05:00Z");
      window.dispatch("ppma:apps-changed");
      await settle();
      scenario.apps = link("2026-10-26T09:09:00Z");
      window.dispatch("ppma:apps-changed");
      await settle();
      assert.deepEqual(counts, [1], "a poll with the same count announces nothing: " + counts);
      // The last app leaves; its exit ends, and only then does the home screen hear 0.
      scenario.apps = [];
      window.dispatch("ppma:apps-changed");
      await pause(30);
      assert.deepEqual(counts, [1, 0], "the last app leaving announces 0 exactly once: " + counts);
      window.dispatch("ppma:apps-changed");
      await pause(30);
      assert.deepEqual(counts, [1, 0], "and not again: " + counts);
      stop();
      console.log("ok");
    """
    )


def test_a_card_animates_only_when_it_is_new() -> None:
    """F05 visual half: the stylesheet moves the entrance onto `.card.is-new`."""
    styles = (ASSETS / "styles.css").read_text()
    card = styles.split(".card {", 1)[1].split("}", 1)[0]
    assert "animation" not in card, "a card must not animate on being placed"
    assert ".card.is-new { animation: rise 0.35s ease both; }" in styles
    # Reduced motion already turns every animation off; the class is all that is left to gate.
    assert "prefers-reduced-motion: reduce" in styles
    module = (ASSETS / "js" / "feed-cards.js").read_text()
    assert "function syncChildren" in module, "the keyed placement lives in one place"


def test_card_projection_ignores_key_order_and_unknown_fields() -> None:
    """F04: the display projection is a fixed field order, so JSON key order cannot redraw."""
    cards = (ASSETS / "js" / "feed-cards.js").as_uri()
    script = r"""
      import assert from "node:assert/strict";
      const { cardProjection } = await import(__CARDS__);
      const base = { id: "a", kind: "question", title: "T", body: "B", status: "pending",
        severity: "info", created_at: "2026-10-26T09:00:00Z", options: ["x"] };
      const reordered = { options: ["x"], created_at: "2026-10-26T09:00:00Z", severity: "info",
        status: "pending", body: "B", title: "T", kind: "question", id: "a", unknown: 1,
        link: "z" };
      assert.equal(cardProjection(base), cardProjection(reordered),
        "key order and fields the card does not show cannot change the projection");
      assert.notEqual(cardProjection(base), cardProjection({ ...base, title: "U" }));
      assert.notEqual(cardProjection(base), cardProjection({ ...base, status: "answered" }));
      assert.notEqual(cardProjection(base, { whyOpen: true }), cardProjection(base));
      console.log("ok");
    """.replace("__CARDS__", json.dumps(cards))
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_a_sent_request_still_expires_while_identical_snapshots_arrive() -> None:
    """F11: deduplication must not skip an expiry (#965 review F1, #1528 §5.3)."""
    run(
        r"""
      let answerPost = null;
      const realFetch = globalThis.fetch;
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/requests") return new Promise((r) => { answerPost = r; });
        return realFetch(url, init);
      };
      const { root } = await start([items.notice]);
      const box = () => root.flatten().find((n) => n.tag === "form"
        && n.className === "request-box");
      const input = () => box().flatten().find((n) => n.tag === "input");
      const notice = articleOf(root, "n1");

      input().dispatch("input", { target: { value: "Plan my week" } });
      box().dispatch("submit", { preventDefault() {} });
      answerPost(Response.json({ id: "01REQ", text: "Plan my week" }, { status: 202 }));
      await settle();
      assert.ok(articleOf(root, "01REQ"), "the sent request shows at once");

      probe.reset();
      await push([items.notice]);   // the same list, well inside the minute
      assert.equal(probe.writes, 0, "an identical frame wrote nothing: " + probe.summary);
      assert.ok(articleOf(root, "01REQ"), "and the request is still kept");

      const realNow = Date.now;
      Date.now = () => realNow() + 61000;
      await push([items.notice]);   // still the same list, past the minute
      Date.now = realNow;
      assert.equal(articleOf(root, "01REQ"), undefined, "the minute is up, dedupe or not");
      assert.equal(articleOf(root, "n1"), notice, "the other card keeps its node");
      console.log("ok");
    """
    )


def test_entering_the_panel_twenty_times_leaves_nothing_behind() -> None:
    """§11: exit and re-enter 20 times; one subscription each, and a disposed panel is mute."""
    run(
        r"""
      const realFetch = globalThis.fetch;
      let opens = 0;
      let reads = 0;
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/feed/events") opens += 1;
        if (url === "/_local/feed") reads += 1;
        return realFetch(url, init);
      };
      const before = listenerCounts();
      for (let i = 0; i < 20; i++) {
        const { root, app } = await start([items.notice]);
        assert.ok(articleOf(root, "n1"), "the panel drew");
        app.dispose();
        await settle();
      }
      assert.equal(opens, 20, "one stream per entry, no reconnect after dispose: " + opens);
      assert.equal(reads, 20, "one first read per entry: " + reads);
      const after = listenerCounts();
      assert.deepEqual(after, before, "listeners do not pile up: " + JSON.stringify(after));
      probe.reset();
      await push([items.notice]);
      assert.equal(probe.writes, 0, "a disposed panel writes nothing: " + probe.summary);
      console.log("ok");
    """,
        timeout=60,
    )


def test_a_dropped_stream_polls_and_reconnects_without_redrawing() -> None:
    """F04: the stream drops, a poll answers the same list, the stream returns — nothing writes."""
    run(
        r"""
      const scheduled = [];
      const realTimeout = window.setTimeout;
      window.setTimeout = (fn, ms) => {
        if (ms === 5000) { scheduled.push(fn); return -2000 - scheduled.length; }
        return realTimeout(fn, ms);
      };
      const { root, app } = await start([items.notice, items.question]);
      const notice = articleOf(root, "n1");
      const question = articleOf(root, "q1");
      const first = stream.controller;
      assert.ok(first, "the stream is open");
      probe.reset();
      first.close();                       // the connection drops
      await settle();
      await pause(20);
      assert.equal(probe.writes, 0, "the poll after the drop wrote: " + probe.summary);
      const reconnect = scheduled.find(Boolean);
      assert.ok(reconnect, "a reconnect is scheduled");
      reconnect();                          // five seconds later the stream comes back
      await settle();
      await pause(20);
      assert.ok(stream.controller && stream.controller !== first, "a new stream is open");
      await push([items.notice, items.question]);   // the same full list on the new stream
      assert.equal(probe.writes, 0, "the reconnect wrote: " + probe.summary);
      assert.equal(articleOf(root, "n1"), notice, "the same article");
      assert.equal(articleOf(root, "q1"), question, "the same article");
      assert.equal(articles(root).filter((n) => n.classList.contains("is-new")).length, 0,
        "reconnecting is not news, so nothing animates");
      // The control: a genuinely new item must still arrive through the reconnected stream, or
      // the zero above would only prove the stream was dead.
      await push([items.notice, items.question, items.other]);
      assert.ok(articleOf(root, "n2"), "the reconnected stream still delivers frames");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_send_that_never_answers_still_warns_after_thirty_seconds() -> None:
    """F11: the 30 s send wait expires even while identical snapshots keep arriving."""
    run(
        r"""
      const timers = [];
      const realTimeout = window.setTimeout;
      window.setTimeout = (fn, ms) => {
        if (ms === 30000 || ms === 90000) {
          timers.push({ fn, ms });
          return -3000 - timers.length;
        }
        return realTimeout(fn, ms);
      };
      const realFetch = globalThis.fetch;
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/feed/q1/answer") return new Promise(() => {});  // never lands
        return realFetch(url, init);
      };
      const { root, app } = await start([items.question]);
      const card = articleOf(root, "q1");
      const area = card.querySelector("textarea");
      area.value = "Thursday";
      area.dispatch("input", { target: area });
      card.querySelector("form.free-text").dispatch("submit", { preventDefault() {} });
      await settle();
      assert.ok(card.textContent.includes("Sending your reply"),
        "the card says it is sending: " + card.textContent);
      const armed = timers.find((t) => t.ms === 30000);
      assert.ok(armed, "a 30 s send wait is armed");
      await push([items.question]);        // identical frames while the POST hangs
      await push([items.question]);
      assert.equal(articleOf(root, "q1"), card, "the card is still the same node");
      armed.fn();                          // the wait expires
      await settle();
      assert.ok(card.textContent.includes("Reply status unknown"),
        "the wait expired: " + card.textContent);
      assert.equal(card.querySelector("textarea")?.value, "Thursday",
        "the typed answer is kept for a retry");
      app.dispose();
      console.log("ok");
    """
    )


def test_an_accepted_reply_still_warns_after_ninety_seconds() -> None:
    """F11: after the POST succeeds, the 90 s confirmation wait is armed and still expires."""
    run(
        r"""
      const timers = [];
      const realTimeout = window.setTimeout;
      window.setTimeout = (fn, ms) => {
        if (ms === 30000 || ms === 90000) {
          timers.push({ fn, ms });
          return -4000 - timers.length;
        }
        return realTimeout(fn, ms);
      };
      const realFetch = globalThis.fetch;
      globalThis.fetch = async (url, init = {}) => {
        if (url === "/_local/feed/q1/answer") return new Response(null, { status: 204 });
        return realFetch(url, init);
      };
      const { root, app } = await start([items.question]);
      const card = articleOf(root, "q1");
      const area = card.querySelector("textarea");
      area.value = "Thursday";
      area.dispatch("input", { target: area });
      card.querySelector("form.free-text").dispatch("submit", { preventDefault() {} });
      await settle();
      assert.ok(card.textContent.includes("Received. PPMA is acting on your reply"),
        "the POST landed: " + card.textContent);
      const waiting = timers.filter((t) => t.ms === 90000).at(-1);
      assert.ok(waiting, "a 90 s confirmation wait is armed");
      await push([items.question]);        // a frame still carrying the pending question
      assert.equal(articleOf(root, "q1"), card, "the card is still the same node");
      waiting.fn();
      await settle();
      assert.ok(card.textContent.includes("has not confirmed it"),
        "the confirmation wait expired: " + card.textContent);
      app.dispose();
      console.log("ok");
    """
    )


def test_a_card_that_leaves_the_feed_takes_its_controls_with_it() -> None:
    """F12: an item that expires or is dismissed leaves no card and no stale controls."""
    run(
        r"""
      const { root, app } = await start([items.notice, items.question]);
      const notice = articleOf(root, "n1");
      assert.ok(articleOf(root, "q1")?.querySelector("textarea"), "the question is actionable");
      probe.reset();
      await push([items.notice]);          // the question expired or was deleted server-side
      assert.equal(articleOf(root, "q1"), undefined, "its card is gone");
      assert.equal(articleOf(root, "n1"), notice, "the other card keeps its node");
      assert.equal(probe.log.filter((entry) => entry === "remove").length, 1,
        "exactly the departed card was removed: " + probe.summary);
      assert.equal(articles(root).length, 1, "no card was re-created");
      assert.ok(probe.log.every((entry) => entry !== "insertBefore"),
        "no card moved: " + probe.summary);
      await push([items.notice, { ...items.question, status: "dismissed" }]);
      assert.equal(articleOf(root, "q1"), undefined, "a dismissed question has no card");
      assert.equal(articleOf(root, "n1"), notice, "and the neighbour is still the same node");
      assert.equal(root.flatten().filter((n) => n.dataset.draft === "q1").length, 0,
        "no draft box for a card that is gone");
      app.dispose();
      console.log("ok");
    """
    )


def test_dismissing_a_delivered_notice_keeps_its_neighbours_and_stays_gone() -> None:
    """#647 + F07: the click removes one card; a stale "delivered" frame cannot revive it."""
    run(
        r"""
      const notice = { ...items.notice, status: "delivered" };
      const brief = { ...items.other, status: "delivered" };
      const { root, app } = await start([notice, brief]);
      const first = articleOf(root, "n1");
      const second = articleOf(root, "n2");
      assert.ok(first && second, "both delivered cards drew");
      const dismiss = byText(first, "button", "Dismiss");
      assert.ok(dismiss, "a delivered notice has Dismiss: " + first.textContent);
      probe.reset();
      dismiss.click();
      await settle();
      assert.equal(articleOf(root, "n1"), undefined, "the notice left the Feed");
      assert.equal(articleOf(root, "n2"), second, "its neighbour kept its node");
      assert.equal(probe.log.filter((entry) => entry === "remove").length, 1,
        "exactly one card was removed: " + probe.summary);
      await push([notice, brief]);         // a read that still carries it "delivered"
      assert.equal(articleOf(root, "n1"), undefined, "a stale frame did not revive it");
      assert.equal(articleOf(root, "n2"), second, "and the neighbour is still the same node");
      assert.equal(articles(root).length, 1, "no card was re-created");
      app.dispose();
      console.log("ok");
    """
    )


def test_the_reasons_button_says_whether_its_panel_is_open() -> None:
    """Review F1: the Why button's aria-expanded tracks the panel it toggles."""
    run(
        r"""
      const { root, app } = await start([items.notice]);
      const card = articleOf(root, "n1");
      const closed = byText(card, "button", "Why?");
      assert.ok(closed, "the card offers its reasons: " + card.textContent);
      assert.equal(closed.attrs["aria-expanded"], "false", "closed to begin with");
      closed.click();
      await settle();
      const opened = byText(card, "button", "Why?");
      assert.equal(opened.attrs["aria-expanded"], "true", "the button says the panel is open");
      assert.ok(card.textContent.includes("Because you said so."), "and the reasons arrived");
      opened.click();
      await settle();
      const again = byText(card, "button", "Why?");
      assert.equal(again.attrs["aria-expanded"], "false", "and says so again once closed");
      assert.ok(!card.textContent.includes("Because you said so."), "the panel went away");
      assert.equal(articleOf(root, "n1"), card, "the card itself was never re-created");
      app.dispose();
      console.log("ok");
    """
    )


def test_a_disposed_feed_reads_nothing_even_when_asked_to_focus() -> None:
    """Review F2: `focus()` on a disposed Feed must not reach the network either."""
    run(
        r"""
      let reads = 0;
      const request = globalThis.fetch;
      globalThis.fetch = (url, init) => {
        if (url === "/_local/feed") reads += 1;
        return request(url, init);
      };
      const { root, app } = await start([items.notice]);
      await settle();
      assert.ok(reads >= 1, "the first read happened");
      app.dispose();
      const before = reads;
      probe.reset();
      app.redraw();
      app.setLinked(4);
      app.focus("n1");                           // what opening a card does
      await push([items.other]);
      await heartbeat();
      await pause(30);                           // a read already in flight would land here
      assert.equal(reads, before, "a disposed Feed read " + (reads - before) + " more times");
      assert.equal(probe.writes, 0, "and wrote nothing: " + probe.summary);
      assert.equal(articleOf(root, "n2"), undefined);
      console.log("ok");
    """
    )


def test_a_download_button_gives_its_label_back() -> None:
    """Review F3: the busy label of an artifact button is undone, on success and on failure."""
    run(
        r"""
      // The download schedules a 60 s object-URL revoke; drop it so this case can exit.
      const later = globalThis.setTimeout;
      globalThis.setTimeout = (fn, ms, ...rest) => later(fn, ms >= 60000 ? 0 : ms, ...rest);
      globalThis.location = { origin: "http://127.0.0.1:8765", search: "" };
      let revoked = 0;
      URL.revokeObjectURL = () => { revoked += 1; };
      const path = "/_local/artifacts/task1/" + "a".repeat(64);
      const report = { ...items.notice, id: "a1", title: "Your report",
        body: "Here it is: [report.pdf](" + path + ")." };
      const { root, app } = await start([report]);
      const card = articleOf(root, "a1");
      const button = byText(card, "button", "Download report.pdf");
      assert.ok(button, "the artifact link became a button: " + card.textContent);
      assert.equal(button.attrs["aria-busy"], undefined, "not busy to begin with");
      button.click();
      assert.equal(button.textContent, "Downloading…", "the busy label shows while it runs");
      await settle();
      assert.equal(button.textContent, "Download report.pdf", "and comes back when it is done");
      assert.equal(button.disabled, false, "the button works again");
      assert.equal(button.attrs["aria-busy"], undefined, "and no longer says busy");
      await pause(10);                           // the release is a timer, not a microtask
      assert.equal(revoked, 1, "the object URL was released");
      scenario.failArtifact = true;
      button.click();
      await settle();
      assert.equal(byText(card, "button", "Download report.pdf"), button, "the same button");
      assert.equal(button.textContent, "Download report.pdf", "a failure restores it too");
      assert.ok(card.textContent.includes("gone"), "and says why: " + card.textContent);
      app.dispose();
      console.log("ok");
    """
    )
