"""#480 point 4 / #778: *What PPMA knows* shows four sections as cards that open a full list.

Runs ``knows.js`` in node against a stubbed ``fetch`` (skipped without node).
"""

import json
import shutil
import subprocess
from typing import Any

import pytest

from ppma.api.gui import ASSETS

# The stub the module renders into: enough DOM for ``dom.js`` (createElement/textNode, append,
# replaceChildren, setAttribute, addEventListener, className, flatten). ``Node`` must be a
# constructor because ``dom.js`` checks ``child instanceof Node``.
PREFIX = """
class TestNode {
  constructor(tag, text = null) {
    this.tag = tag; this.text = text; this.children = []; this.events = {}; this.attrs = {};
    this.className = ""; this.isConnected = true;
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(name, cb) { this.events[name] = cb; }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children = []; }
  closest() { return null; }
  flatten() { return [this, ...this.children.flatMap((n) => (n.flatten ? n.flatten() : []))]; }
  get textContent() { return this.text ?? this.children.map((c) => c.textContent).join(""); }
}
globalThis.Node = TestNode;
globalThis.document = {
  createElement: (tag) => new TestNode(tag),
  createTextNode: (text) => new TestNode("text", text),
};
globalThis.window = { location: { search: "" } };
const settle = () => new Promise((r) => setTimeout(r, 0));
const boot = async () => {
  const client = await import(__CLIENT__);
  client.setSetupToken("owner-token");
  const { renderKnows } = await import(__KNOWS__);
  const root = new TestNode("root");
  renderKnows(root);
  for (let i = 0; i < 6; i++) await settle();
  return root;
};
const cards = (root) =>
  root.flatten().filter((n) => n.tag === "button" && n.className === "knows-card");
const cardOf = (root, title) =>
  cards(root).find((c) =>
    c.flatten().some((n) => n.className === "knows-card-title" && n.textContent === title));
const partOf = (card, cls) => card.flatten().find((n) => n.className === cls)?.textContent;
"""


def _run(script: str) -> str:
    script = script.replace(
        "__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri())
    ).replace("__KNOWS__", json.dumps((ASSETS / "js" / "knows.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_four_sections_are_cards_with_counts_that_open_a_full_list_and_come_back() -> None:
    """#778: cards at a glance; a card opens its whole list; Back returns to the cards."""
    script = (
        PREFIX
        + """
import assert from "node:assert/strict";
const st = (id, text, origin, confidence = 1) => ({
  id, text, origin, confidence, editable: false, updated_at: "2026-10-17T08:00:00Z",
});
const statements = [st("u1", "Vegetarian.", "user"), st("u2", "Prefers mornings.", "user")];
for (let i = 1; i <= 12; i++)
  statements.push(st("l" + i, "Learned fact " + i + ".", i % 2 ? "app" : "inferred", 0.7));
const disp = (id, status, title, when) => ({
  dispatch_id: id, status, title, created_at: "2026-10-17T08:00:00Z", updated_at: when,
});
const dispatches = [
  disp("d1", "running", "Find a slot", "2026-10-17T08:00:00Z"),
  disp("d2", "queued", "Hold a room", "2026-10-17T08:00:00Z"),
  disp("d3", "reviewing", "Check the draft", "2026-10-17T08:00:00Z"),
];
for (let i = 1; i <= 5; i++)
  dispatches.push(disp("done" + i, i === 5 ? "failed" : "completed",
    "Finished task " + i, "2026-10-17T0" + i + ":00:00Z"));
const request = { id: "r1", kind: "request", status: "working",
  body: "Plan my week", created_at: "2026-10-17T08:00:00Z" };
globalThis.fetch = async (path) => {
  let body = null;
  if (path === "/v0/spaces/me/memory/views") body = { views: [{ view: "about_me", version: 3 }] };
  else if (path === "/v0/spaces/me/memory/views/about_me")
    body = { view: "about_me", version: 3, statements };
  else if (path === "/v0/spaces/me/dispatches") body = { dispatches };
  else if (path === "/_local/feed") body = [request];
  return new Response(JSON.stringify(body), { status: 200 });
};
const root = await boot();
const titles = ["What you told PPMA", "What PPMA has worked out", "Work at hand", "Work done"];
assert.equal(cards(root).length, 4, "four cards shown together");
assert.deepEqual(cards(root).map((c) => partOf(c, "knows-card-title")), titles);
const counts = Object.fromEntries(
  titles.map((t) => [t, partOf(cardOf(root, t), "knows-card-count")]));
assert.deepEqual(counts, {
  "What you told PPMA": "2", "What PPMA has worked out": "12",
  "Work at hand": "4", "Work done": "5",
});
assert.equal(partOf(cardOf(root, "What you told PPMA"), "knows-card-preview"), "Vegetarian.");
assert.equal(partOf(cardOf(root, "What PPMA has worked out"), "knows-card-preview"),
  "Learned fact 1.");
assert.equal(partOf(cardOf(root, "Work at hand"), "knows-card-preview"),
  "You asked: Plan my week");
assert.equal(partOf(cardOf(root, "Work done"), "knows-card-preview"), "Finished task 5");

// Opening a card replaces the grid with that section's whole list.
cardOf(root, "What PPMA has worked out").events.click();
assert.equal(cards(root).length, 0, "cards give way to the open section");
const open = root.flatten().find((n) => n.tag === "section");
assert.ok(open, "the section is open");
assert.equal(open.flatten().filter((n) => n.tag === "li").length, 12, "the full list is shown");
assert.ok(open.textContent.includes("Learned fact 12."), "the last item is not cut off");
assert.equal(partOf(open, "knows-card-count"), "12");

// Back returns to the cards.
const back = root.flatten().find((n) => n.tag === "button" && n.textContent === "Back");
assert.ok(back, "the open list has a Back control");
back.events.click();
assert.equal(cards(root).length, 4, "Back returns to the four cards");
assert.equal(root.flatten().filter((n) => n.tag === "section").length, 0);
console.log("ok");
"""
    )
    assert _run(script) == "ok"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_missing_dispatch_route_does_not_hide_live_statements() -> None:
    """Review F1: the two reads have their own live/preview areas."""
    script = (
        PREFIX
        + """
const json = (body, status = 200) => new Response(JSON.stringify(body), { status });
const statements = [
  { id: "a", text: "Vegetarian.", confidence: 1, origin: "user", editable: false,
    updated_at: "2026-10-17T08:00:00Z" },
  { id: "b", text: "Race on Saturday.", confidence: 0.9, origin: "app", editable: false,
    updated_at: "2026-10-17T08:00:00Z" },
];
globalThis.fetch = async (path) => {
  if (path === "/v0/spaces/me/memory/views")
    return json({ views: [{ view: "about_me", version: 3 }] });
  if (path === "/v0/spaces/me/memory/views/about_me")
    return json({ view: "about_me", version: 3, statements });
  if (path === "/v0/spaces/me/dispatches") return json({}, 404);
  if (path === "/_local/feed") return json([]);
  return json({});
};
const root = await boot();
console.log(JSON.stringify({
  page: root.textContent,
  told: partOf(cardOf(root, "What you told PPMA"), "knows-card-preview"),
  learned: partOf(cardOf(root, "What PPMA has worked out"), "knows-card-preview"),
}));
"""
    )
    observed = json.loads(_run(script))
    assert observed["told"] == "Vegetarian."
    assert observed["learned"] == "Race on Saturday."
    assert "sample content" not in observed["page"]
    assert "Work isn't shown" in observed["page"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_failing_dispatch_read_keeps_the_statements() -> None:
    """Review F3: one read failing with a real error never discards the other's data."""
    script = (
        PREFIX
        + """
const json = (body, status = 200) => new Response(JSON.stringify(body), { status });
const statements = [
  { id: "a", text: "Vegetarian.", confidence: 1, origin: "user", editable: false,
    updated_at: "2026-10-17T08:00:00Z" },
];
globalThis.fetch = async (path) => {
  if (path === "/v0/spaces/me/memory/views")
    return json({ views: [{ view: "about_me", version: 3 }] });
  if (path === "/v0/spaces/me/memory/views/about_me")
    return json({ view: "about_me", version: 3, statements });
  if (path === "/v0/spaces/me/dispatches") return json({ detail: "store down" }, 500);
  if (path === "/_local/feed") return json([]);
  return json({});
};
const root = await boot();
console.log(JSON.stringify({
  page: root.textContent,
  told: partOf(cardOf(root, "What you told PPMA"), "knows-card-preview"),
}));
"""
    )
    observed = json.loads(_run(script))
    assert observed["told"] == "Vegetarian."
    assert "store down" in observed["page"]


PLANS = [
    {
        "id": "p1",
        "version": 2,
        "status": "active",
        "title": "Race on Saturday",
        "about": ["Half-marathon on Saturday 24 October."],
        "next_step": {"at": "2026-10-20T09:00:00Z", "what": "Did the easy run land?"},
        "steps": 3,
        "updated_at": "2026-10-17T08:00:00Z",
    },
    {
        "id": "p2",
        "version": 1,
        "status": "ended",
        "title": "Taper week",
        "about": [],
        "ends": "2026-10-16T09:00:00Z",
        "next_step": None,
        "steps": 4,
        "updated_at": "2026-10-16T09:00:00Z",
    },
]

PLANS_SCRIPT = """
const plans = __PLANS__;
const dispatches = __DISPATCHES__;
globalThis.fetch = async (path) => {
  let body = null;
  if (path === "/v0/spaces/me/memory/views") body = { views: [] };
  else if (path === "/v0/spaces/me/memory/views/about_me")
    body = { view: "about_me", version: 1, statements: [] };
  else if (path === "/v0/spaces/me/dispatches") body = { dispatches };
  else if (path === "/v0/spaces/me/plans") body = { space: "me", items: plans };
  else if (path === "/_local/feed") body = [];
  return new Response(JSON.stringify(body), { status: 200 });
};
const root = await boot();
const metas = {};
const opened = (title) => {
  cardOf(root, title).events.click();
  const section = root.flatten().find((n) => n.tag === "section");
  metas[title] = section.flatten().filter((n) => n.className === "knows-meta")
    .map((n) => n.textContent);
  const text = section.textContent;
  root.flatten().find((n) => n.tag === "button" && n.textContent === "Back").events.click();
  return text;
};
const hand = cardOf(root, "Work at hand");
console.log(JSON.stringify({
  handCount: partOf(hand, "knows-card-count"),
  handPreview: partOf(hand, "knows-card-preview"),
  atHand: opened("Work at hand"),
  done: opened("Work done"),
  handMetas: metas["Work at hand"],
}));
"""


def _plans_run(
    dispatches: list[dict[str, str]], plans: list[dict[str, object]] = PLANS
) -> dict[str, Any]:
    script = PREFIX + PLANS_SCRIPT.replace("__PLANS__", json.dumps(plans)).replace(
        "__DISPATCHES__", json.dumps(dispatches)
    )
    observed: dict[str, Any] = json.loads(_run(script))
    return observed


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_active_plans_are_work_at_hand_and_finished_plans_are_work_done() -> None:
    """#781: the Commander's plans join the work sections; only active plans are at hand."""
    running = {
        "dispatch_id": "d1",
        "status": "running",
        "title": "Find a slot",
        "updated_at": "2026-10-17T07:00:00Z",
    }
    observed = _plans_run([running])
    assert observed["handCount"] == "2"
    for text in ("Race on Saturday", "Did the easy run land?", "Due", "Planned", "Find a slot"):
        assert text in observed["atHand"], text
    for text in ("Taper week", "Done"):
        assert text in observed["done"], text
    assert "Race on Saturday" not in observed["done"]
    assert "Taper week" not in observed["atHand"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_work_at_hand_is_empty_only_without_plans_and_running_dispatches() -> None:
    """#781: an active plan keeps *Work at hand* from reading empty with no dispatch running."""
    observed = _plans_run([])
    assert observed["handCount"] == "1"
    assert observed["handPreview"] == "Race on Saturday"
    assert "Nothing in progress." not in observed["atHand"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_plan_titled_by_its_next_step_says_it_once() -> None:
    """#836 review F1: with no about entries the title is the next step; it is not repeated."""
    step = "Did the easy run land?"
    titled_by_step = {
        **PLANS[0],
        "title": step,
        "about": [],
        "next_step": {"at": "2026-10-20T09:00:00Z", "what": step},
    }
    observed = _plans_run([], [titled_by_step])
    assert observed["atHand"].count(step) == 1
    assert "Due" in observed["atHand"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_plan_without_updated_at_shows_no_date() -> None:
    """#836 review F3: ``updated_at`` is optional; a null one must not read as 1 January 1970."""
    observed = _plans_run([], [{**PLANS[0], "updated_at": None}])
    # The meta line is the status tag alone: no date in any timezone (#836 review F4).
    assert observed["handMetas"] == ["Planned"]
    assert "Race on Saturday" in observed["atHand"]


CORRECT_SCRIPT = """
import assert from "node:assert/strict";
const st = (id, text, origin, editable = true) => ({
  id, text, origin, confidence: origin === "user" ? 1 : 0.7, editable,
  updated_at: "2026-10-17T08:00:00Z",
});
let statements = [
  st("u1", "Vegetarian.", "user"), st("l1", "Runs at 07:00.", "inferred"),
  st("l2", "Prefers tea.", "inferred"), st("l3", "Holds issue 718.", "app", false),
  st("l4", "Race on Saturday. ", "app"), // trailing space: an app's text as reported (F17)
];
const sent = [];
let reads = 0;
globalThis.fetch = async (path, init = {}) => {
  let body = null;
  if (path === "/v0/spaces/me/memory/views/about_me") reads += 1;
  if (path === "/v0/spaces/me/memory/views") {
    if (!__LIVE__) return new Response("{}", { status: 404 });
    body = { views: [{ view: "about_me", version: 3 }] };
  }
  else if (path === "/v0/spaces/me/memory/views/about_me")
    body = { view: "about_me", version: 3, statements };
  else if (path === "/v0/spaces/me/dispatches") body = { dispatches: [] };
  else if (path === "/v0/spaces/me/plans") body = { space: "me", items: [] };
  else if (path === "/_local/feed") body = [];
  else if (path === "/_local/corrections" && init.method === "POST") {
    const posted = JSON.parse(init.body);
    sent.push(posted);
    return new Response(JSON.stringify({ id: "m" + sent.length, ...posted }), { status: 202 });
  }
  return new Response(JSON.stringify(body), { status: 200 });
};
const root = await boot();
const items = () => root.flatten().filter((n) => n.tag === "li");
const itemOf = (text) => items().find((li) => li.textContent.includes(text));
const buttonIn = (node, label) =>
  node.flatten().find((n) => n.tag === "button" && n.textContent === label);
const labels = (node) =>
  node.flatten().filter((n) => n.tag === "button").map((n) => n.textContent);
cardOf(root, "What PPMA has worked out").events.click();
__BODY__
console.log(JSON.stringify(sent));
"""


def _correct_run(body: str, *, live: bool = True) -> list[dict[str, Any]]:
    script = PREFIX + CORRECT_SCRIPT.replace("__LIVE__", json.dumps(live)).replace("__BODY__", body)
    sent: list[dict[str, Any]] = json.loads(_run(script))
    return sent


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_each_editable_statement_offers_edit_wrong_and_forget() -> None:
    """#1032: the three corrections on every editable statement; held work offers none."""
    sent = _correct_run(
        """
assert.deepEqual(labels(itemOf("Runs at 07:00.")), ["Edit", "That's wrong", "Forget this"]);
assert.deepEqual(labels(itemOf("Holds issue 718.")), [], "held work is corrected in its app");
// An app's record offers Forget this too (#1143): PPMA stops relying on it, the app keeps it.
assert.deepEqual(labels(itemOf("Race on Saturday.")), ["Edit", "That's wrong", "Forget this"]);
"""
    )
    assert sent == []


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_thats_wrong_sends_a_correction_naming_the_statement() -> None:
    sent = _correct_run(
        """
buttonIn(itemOf("Runs at 07:00."), "That's wrong").events.click();
for (let i = 0; i < 4; i++) await settle();
assert.ok(itemOf("Runs at 07:00.").textContent.includes("taking in your correction"));
// PPMA took it in: the next read no longer holds the statement, and the panel follows it.
statements = statements.filter((s) => s.id !== "l1");
statements.push(st("u2", "Not true: Runs at 07:00.", "user"));
// The re-read runs once a second: wait for it with a deadline, not a fixed sleep (review F10).
for (let i = 0; i < 200 && itemOf("Runs at 07:00."); i++) {
  await new Promise((r) => setTimeout(r, 50));
  await settle();
}
assert.equal(itemOf("Runs at 07:00."), undefined, "the corrected statement left the view");
"""
    )
    assert sent == [{"statement_id": "l1", "action": "wrong", "text": "Not true: Runs at 07:00."}]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_edit_saves_the_new_text_as_a_replacement() -> None:
    sent = _correct_run(
        """
buttonIn(itemOf("Runs at 07:00."), "Edit").events.click();
const field = root.flatten().find((n) => n.tag === "input");
assert.equal(field.attrs.value, "Runs at 07:00.");
field.events.input({ target: { value: "  Runs at 06:00.  " } });
buttonIn(root, "Save").events.click();
for (let i = 0; i < 4; i++) await settle();
"""
    )
    assert sent == [{"statement_id": "l1", "action": "replace", "text": "Runs at 06:00."}]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_forget_asks_first_and_cancel_sends_nothing() -> None:
    sent = _correct_run(
        """
buttonIn(itemOf("Prefers tea."), "Forget this").events.click();
assert.ok(itemOf("Prefers tea.").textContent.includes("no longer hold this"));
buttonIn(itemOf("Prefers tea."), "Cancel").events.click();
assert.deepEqual(labels(itemOf("Prefers tea.")), ["Edit", "That's wrong", "Forget this"]);
buttonIn(itemOf("Prefers tea."), "Forget this").events.click();
buttonIn(itemOf("Prefers tea."), "Forget this").events.click();
for (let i = 0; i < 4; i++) await settle();
"""
    )
    assert sent == [{"statement_id": "l2", "action": "forget", "text": "Forget: Prefers tea."}]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_preview_offers_no_corrections() -> None:
    """Without a live PPMA the panel shows samples: nothing to correct, nothing sent."""
    sent = _correct_run(
        """
assert.ok(root.textContent.includes("sample content"), "the panel is in preview");
assert.equal(root.flatten().filter((n) => n.textContent === "Edit").length, 0);
""",
        live=False,
    )
    assert sent == []


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_correction_that_never_shows_up_gives_the_actions_back() -> None:
    """Review F3: once the re-reads run out the item says so and offers the actions again."""
    sent = _correct_run(
        """
const later = globalThis.setTimeout;
globalThis.setTimeout = (fn) => later(fn, 0); // the re-reads, without the wait
buttonIn(itemOf("Runs at 07:00."), "That's wrong").events.click();
for (let i = 0; i < 400; i++) await settle();
const item = itemOf("Runs at 07:00.");
assert.ok(!item.textContent.includes("taking in"), "no longer Sent");
assert.ok(item.textContent.includes("hasn't taken this in yet"));
assert.deepEqual(labels(item), ["Edit", "That's wrong", "Forget this"]);
"""
    )
    assert len(sent) == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_re_reads_stop_once_the_panel_is_gone() -> None:
    """Review F9: a closed or replaced panel is neither read for nor drawn into."""
    sent = _correct_run(
        """
const later = globalThis.setTimeout;
globalThis.setTimeout = (fn) => later(fn, 0);
buttonIn(itemOf("Runs at 07:00."), "That's wrong").events.click();
for (let i = 0; i < 4; i++) await settle();
root.isConnected = false; // the user closed the panel
const before = reads;
for (let i = 0; i < 200; i++) await settle();
assert.equal(reads, before, "no read after the panel is gone");
"""
    )
    assert len(sent) == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_root_not_yet_attached_still_gets_its_first_read() -> None:
    """Review F11: only the re-reads check that the panel is still there."""
    script = (
        PREFIX
        + """
import assert from "node:assert/strict";
const statements = [{ id: "a", text: "Vegetarian.", confidence: 1, origin: "user",
  editable: true, updated_at: "2026-10-17T08:00:00Z" }];
globalThis.fetch = async (path) => {
  let body = null;
  if (path === "/v0/spaces/me/memory/views") body = { views: [{ view: "about_me", version: 1 }] };
  else if (path === "/v0/spaces/me/memory/views/about_me")
    body = { view: "about_me", version: 1, statements };
  else if (path === "/v0/spaces/me/dispatches") body = { dispatches: [] };
  else if (path === "/v0/spaces/me/plans") body = { space: "me", items: [] };
  else if (path === "/_local/feed") body = [];
  return new Response(JSON.stringify(body), { status: 200 });
};
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderKnows } = await import(__KNOWS__);
const root = new TestNode("root");
root.isConnected = false; // rendered first, attached after
renderKnows(root);
for (let i = 0; i < 6; i++) await settle();
assert.equal(partOf(cardOf(root, "What you told PPMA"), "knows-card-preview"), "Vegetarian.");
console.log("ok");
"""
    )
    assert _run(script) == "ok"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_corrected_apps_record_gives_its_place_to_the_users_word() -> None:
    """#1143: the app's record stays but is challenged; *Sent* ends once it is, the record
    leaves the panel and the user's statement says the app itself is unchanged."""
    sent = _correct_run(
        """
buttonIn(itemOf("Race on Saturday."), "That's wrong").events.click();
for (let i = 0; i < 4; i++) await settle();
assert.ok(itemOf("Race on Saturday.").textContent.includes("taking in"));
statements.push(st("u9", "Not true: Race on Saturday.", "user"));
statements.find((s) => s.id === "l4").challenged_by = "u9";
for (let i = 0; i < 200 && itemOf("Race on Saturday."); i++) {
  await new Promise((r) => setTimeout(r, 50));
  await settle();
}
assert.equal(itemOf("Race on Saturday."), undefined, "the challenged record is not shown");
buttonIn(root, "Back").events.click();
cardOf(root, "What you told PPMA").events.click();
const mine = itemOf("Not true: Race on Saturday.");
assert.ok(mine.textContent.includes("the app itself is unchanged"));
"""
    )
    assert sent == [
        {"statement_id": "l4", "action": "wrong", "text": "Not true: Race on Saturday."}
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_forget_on_an_apps_record_says_the_app_keeps_it() -> None:
    sent = _correct_run(
        """
buttonIn(itemOf("Race on Saturday."), "Forget this").events.click();
assert.ok(itemOf("Race on Saturday.").textContent.includes("The app itself keeps it"));
buttonIn(itemOf("Race on Saturday."), "Forget this").events.click();
for (let i = 0; i < 4; i++) await settle();
"""
    )
    assert sent == [{"statement_id": "l4", "action": "forget", "text": "Forget: Race on Saturday."}]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_enter_that_confirms_an_input_method_candidate_does_not_save() -> None:
    """Review F14: Enter while an input method composes picks a candidate; only a plain Enter
    saves."""
    sent = _correct_run(
        """
buttonIn(itemOf("Runs at 07:00."), "Edit").events.click();
const field = root.flatten().find((n) => n.tag === "input");
field.events.input({ target: { value: "每周一到六" } });
field.events.keydown({ key: "Enter", isComposing: true, keyCode: 229 });
for (let i = 0; i < 4; i++) await settle();
assert.equal(sent.length, 0, "nothing sent while composing");
field.events.input({ target: { value: "每周一到六早上六点跑步" } });
field.events.keydown({ key: "Enter", isComposing: false, keyCode: 13 });
for (let i = 0; i < 4; i++) await settle();
"""
    )
    assert sent == [{"statement_id": "l1", "action": "replace", "text": "每周一到六早上六点跑步"}]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_words_that_match_another_statement_do_not_end_a_correction_early() -> None:
    """Review F15: an edit whose text equals another user statement is done only once its own
    statement has left the view (the text shortcut is for an app's record alone)."""
    sent = _correct_run(
        """
const later = globalThis.setTimeout;
globalThis.setTimeout = (fn) => later(fn, 0);
buttonIn(itemOf("Runs at 07:00."), "Edit").events.click();
root.flatten().find((n) => n.tag === "input").events.input({ target: { value: "Vegetarian." } });
buttonIn(root, "Save").events.click();
for (let i = 0; i < 400; i++) await settle();
// "Vegetarian." is already a user statement, but l1 never left: never silently done.
assert.ok(itemOf("Runs at 07:00.").textContent.includes("hasn't taken this in yet"));
"""
    )
    assert sent == [{"statement_id": "l1", "action": "replace", "text": "Vegetarian."}]
