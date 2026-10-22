"""#1149: Configure app → What PPMA holds back — the intake filters (ADR-0042), Stop filtering.

Runs ``filters.js`` and ``apps.js`` in node against a stubbed ``fetch`` (skipped without node):
the section lists active filters in plain words under their app, with who set them and what they
held, shows stopped ones collapsed, and Stop filtering posts the owner's lift with the chosen
re-read. Under the app tiles every app's filters show; an app's details show only its own.
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS

PAGE = """
class TestNode {
  constructor(tag, text = null) {
    this.tag = tag; this.text = text; this.children = []; this.events = {}; this.attrs = {};
    this.dataset = {};
    this.isConnected = true;
  }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(name, cb) { this.events[name] = cb; }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children = []; }
  closest() { return null; }
  flatten() { return [this, ...this.children.flatMap((n) => n.flatten ? n.flatten() : [])]; }
  get textContent() { return this.text ?? this.children.map((c) => c.textContent).join(""); }
}
globalThis.Node = TestNode;
globalThis.document = {
  createElement: (tag) => new TestNode(tag),
  createTextNode: (text) => new TestNode("text", text),
};
globalThis.window = { location: { search: "" } };
const hour = new Date(Date.now() - 3 * 3600 * 1000).toISOString();
const rows = [
  { filter_id: "routine-code", match: "code:*", holds: "code events",
    exceptions: ["code:*|label=nightly-failure"], except: ["code events labelled nightly-failure"],
    reason: "you asked to hear only of nightly failures", status: "active", set_by: "user",
    installed_at: hour, held: { filter_id: "routine-code", held: 72, seen: 72, probes: 0 } },
  { filter_id: "shop-promos", match: "gmail:gmail.message_received|sender_domain=shop.example",
    holds: "gmail.message_received events from shop.example", exceptions: [], except: [],
    reason: "promotions", status: "active", set_by: "ppma", installed_at: hour, held: null },
  { filter_id: "old", match: "notes:notes.saved", holds: "notes.saved events", exceptions: [],
    except: [], reason: "drafts", status: "lifted", set_by: "ppma", installed_at: hour,
    lifted_at: hour, lifted_reason: "the user plans to write again", held: null },
];
const calls = [];
globalThis.fetch = async (path, init) => {
  calls.push({ path, method: init.method, body: init.body ?? null });
  if (path === "/_local/filters")
    return new Response(JSON.stringify({ space: "me", filters: rows }));
  rows[0].status = "lifted"; rows[0].lifted_at = new Date().toISOString();
  rows[0].lifted_reason = "the owner stopped this filter in Configure app";
  return new Response(JSON.stringify(
    { space: "me", filter_id: "routine-code", decision_id: "01DEC", released: 50 }));
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderFilters } = await import(__FILTERS__);
const root = new TestNode("section");
renderFilters(root);
await settle(); await settle();
const before = root.textContent;
const row = root.flatten().find((n) => n.attrs["data-filter"] === "routine-code");
const box = row.flatten().find((n) => n.tag === "input");
await box.events.change({ target: { checked: true } });
const stop = row.flatten().find((n) => n.tag === "button");
await stop.events.click();
await settle(); await settle();
const lifted = root.flatten().find((n) => n.attrs["data-filters"] === "lifted");
console.log(JSON.stringify({ before, after: root.textContent, calls,
  stopped: lifted ? lifted.textContent : null,
  shopHasBox: root.flatten().filter((n) => n.attrs["data-filter"] === "shop-promos")
    .some((n) => n.flatten().some((m) => m.tag === "input")) }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_section_lists_filters_and_stop_filtering_posts_the_owners_lift() -> None:
    script = PAGE.replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
    script = script.replace("__FILTERS__", json.dumps((ASSETS / "js" / "filters.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    before = seen["before"]
    assert "Holding back code events" in before
    assert "Still reads code events labelled nightly-failure" in before
    assert "Why: you asked to hear only of nightly failures" in before
    assert "Set by you" in before
    assert "Learned by PPMA" in before
    assert "set 3 h ago" in before
    assert "held 72 events" in before
    assert "Read the newest 50 held events again" in before
    assert "1 stopped filter" in before
    assert not seen["shopHasBox"], "a filter that held nothing offers no re-read"
    writes = [(c["method"], c["path"], c["body"]) for c in seen["calls"] if c["method"] == "POST"]
    assert writes == [("POST", "/_local/filters/routine-code/lift", '{"reread":50}')]
    after = seen["after"]
    assert "PPMA reads code events again, starting with 50 held events." in after
    assert "Holding back code events" not in after
    assert "2 stopped filters" in after
    assert "code events: stopped just now" in seen["stopped"]
    assert "the user plans to write again" in seen["stopped"]


APPS = (
    PAGE.split("const calls = [];")[0]
    + """
document.createElementNS = (_ns, tag) => new TestNode(tag);
const calls = [];
globalThis.fetch = async (path, init) => {
  calls.push({ path, method: init.method });
  let body = [];
  if (path === "/_local/filters") body = { space: "me", filters: rows };
  else if (path === "/_local/apps") body = [
    { app_id: "code", name: "Git & GitHub", status: "connected", kind: "native", shares: [] }];
  else if (path.startsWith("/v0/spaces/me/holding")) body = { space: "me", apps: [] };
  else if (path.includes("/folders")) body = null;
  return new Response(JSON.stringify(body), { status: 200 });
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderApps } = await import(__APPS__);
const root = new TestNode("div");
root.querySelector = () => null;
const stop = renderApps(root);
for (let i = 0; i < 5; i++) await settle();
const all = root.flatten().find((n) => n.attrs["data-apps"] === "filters");
const groups = all.flatten().map((n) => n.attrs["data-filters-app"]).filter(Boolean);
const grid = all.textContent;
// #1176: each app's filters fold away; opening one survives a redraw.
const group = (app) => all.flatten().find((n) => n.attrs["data-filters-app"] === app);
const folded = { tag: group("code").tag, closed: !("open" in group("code").attrs),
  summary: group("code").children.find((n) => n.tag === "summary")?.textContent ?? null };
const tile = root.flatten()
  .find((n) => n.tag === "button" && n.textContent.includes("Git & GitHub"));
await tile.events.click();
for (let i = 0; i < 5; i++) await settle();
const own = root.flatten().find((n) => n.attrs["data-apps"] === "app-filters");
const detail = own ? own.textContent : null;
// The code filter is stopped meanwhile; Unlink lands back on the grid, which reads them again.
rows[0].status = "lifted"; rows[0].lifted_at = new Date().toISOString();
const unlink = root.flatten().find((n) => n.tag === "button" && n.textContent === "Unlink");
await unlink.events.click();
for (let i = 0; i < 5; i++) await settle();
const back = root.flatten().find((n) => n.attrs["data-apps"] === "filters");
const regrid = back ? back.textContent : null;
console.log(JSON.stringify({ grid, groups, folded, detail, regrid }));
if (typeof stop === "function") stop();
process.exit(0);
"""
)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_configure_app_lists_filters_under_their_app_and_in_its_details() -> None:
    script = APPS.replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
    script = script.replace("__APPS__", json.dumps((ASSETS / "js" / "apps.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    assert seen["groups"] == ["code", "gmail"], "one group per app, by the app part of the match"
    assert "Git & GitHub" in seen["grid"], "a linked app's group carries its name"
    assert "Holding back code events" in seen["grid"]
    assert "Holding back gmail.message_received events from shop.example" in seen["grid"]
    folded = seen["folded"]
    assert folded["tag"] == "details", "#1176: each app's filters fold away"
    assert folded["closed"], "folded until the owner opens them, so the last app stays in reach"
    assert folded["summary"] == "Git & GitHub1 filter", "the fold names the app and its count"
    assert seen["detail"] is not None, "an app's details show what PPMA holds back from it"
    assert "Holding back code events" in seen["detail"]
    assert "shop.example" not in seen["detail"], "only the app's own filters"
    # Review F2: the grid reached without the back link reads the filters again.
    assert "Holding back code events" not in seen["regrid"]
    assert "2 stopped filters" in seen["regrid"]


RACE = (
    PAGE.split("const calls = [];")[0]
    + """
const fresh = () => JSON.parse(JSON.stringify(rows));
let held = null; // a poll read that answers late, with the rows from before the lift
let lifted = false;
globalThis.fetch = async (path, init) => {
  if (init.method === "POST") {
    lifted = true;
    const answer = { filter_id: "routine-code", decision_id: "D", released: 0 };
    return new Response(JSON.stringify(answer));
  }
  const body = fresh();
  if (lifted) body[0].status = "lifted";
  if (held === "wait") {
    held = null;
    await new Promise((resolve) => { held = resolve; });
  }
  return new Response(JSON.stringify({ space: "me", filters: body }));
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderFilters } = await import(__FILTERS__);
const root = new TestNode("section");
const shown = renderFilters(root);
await settle(); await settle();
const details = () => root.flatten().find((n) => n.attrs["data-filters"] === "lifted");
const first = details();
await first.events.toggle({ target: { open: true } });
shown.reload(); // nothing changed: the section is not rebuilt (F3)
await settle(); await settle();
const kept = details() === first;
// #1176: an app's group the owner opened stays open across a redraw; the others stay folded.
const groupOf = (app) => root.flatten().find((n) => n.attrs["data-filters-app"] === app);
await groupOf("code").events.toggle({ target: { open: true } });
shown.redraw();
const appOpen = { code: "open" in groupOf("code").attrs, gmail: "open" in groupOf("gmail").attrs };
held = "wait";
shown.reload(); // this read answers only after the lift's own read (F4)
await settle();
const row = root.flatten().find((n) => n.attrs["data-filter"] === "routine-code");
await row.flatten().find((n) => n.tag === "button").events.click();
await settle(); await settle();
held();
await settle(); await settle();
const open = "open" in details().attrs;
console.log(JSON.stringify({ kept, appOpen, open, text: root.textContent }));
"""
)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_poll_keeps_the_section_and_a_late_read_never_undoes_a_lift() -> None:
    """Review F3 and F4: an unchanged read redraws nothing; a late older read is dropped."""
    script = RACE.replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
    script = script.replace("__FILTERS__", json.dumps((ASSETS / "js" / "filters.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    assert seen["kept"], "a poll that finds nothing new leaves the section as it is"
    assert seen["open"], "the stopped filters stay open across redraws"
    assert seen["appOpen"] == {"code": True, "gmail": False}, "#1176: an opened app stays open"
    assert "Holding back code events" not in seen["text"], "the late read did not undo the lift"
    assert "2 stopped filters" in seen["text"]


STACK = (
    PAGE.split("const calls = [];")[0]
    + """
let reads = 0;
let lifted = false;
const never = new Promise(() => {});
globalThis.fetch = async (path, init) => {
  if (init.method === "POST") {
    lifted = true;
    const answer = { filter_id: "routine-code", decision_id: "D", released: 0 };
    return new Response(JSON.stringify(answer));
  }
  reads += 1;
  if (!lifted) await never; // a slow route: the poll's read never answers
  const body = JSON.parse(JSON.stringify(rows));
  body[0].status = "lifted";
  return new Response(JSON.stringify({ space: "me", filters: body }));
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderFilters } = await import(__FILTERS__);
const root = new TestNode("section");
const shown = renderFilters(root);
await settle();
for (let i = 0; i < 5; i++) { shown.reload(); await settle(); }
const polled = reads;
// That section never got rows to lift, so the lift runs in a second one whose first read answers.
lifted = true;
const other = new TestNode("section");
const second = renderFilters(other);
await settle(); await settle();
lifted = false;
const before = reads;
second.reload(); // a poll read that never answers
await settle();
const row = other.flatten().find((n) => n.attrs["data-filter"] === "shop-promos");
await row.flatten().find((n) => n.tag === "button").events.click();
await settle(); await settle();
const afterLift = reads - before;
second.reload(); // the lift's read answered: polls run again even though the old read hangs
await settle(); await settle();
const resumed = reads - before;
console.log(JSON.stringify({ polled, afterLift, resumed, text: other.textContent }));
"""
)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_poll_starts_no_second_read_while_one_is_pending() -> None:
    """#1167: a slow route never stacks reads; a lift still reads and shows its result."""
    script = STACK.replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
    script = script.replace("__FILTERS__", json.dumps((ASSETS / "js" / "filters.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    assert seen["polled"] == 1, "five polls over a pending read start no second read"
    assert seen["afterLift"] == 2, "the poll's read, then the lift's own read despite it"
    assert seen["resumed"] == 3, "once the lift's read answered, a poll reads again"
    assert "Holding back code events" not in seen["text"], "the lift's read is shown"


def test_the_filters_under_the_tiles_keep_their_distance() -> None:
    """#1176: the filters section does not touch the last row of app tiles."""
    css = (ASSETS / "styles.css").read_text()
    assert '.slot[data-apps="filters"] { margin-top:' in css


def test_a_long_filter_wraps_inside_the_panel() -> None:
    """#1172: a stopped filter's text sits in a flex row; without min-width 0 and a wrap
    anywhere, a long unbroken match (a sender domain, a query) runs past the panel."""
    styles = (ASSETS / "styles.css").read_text(encoding="utf-8")
    filters = (ASSETS / "js" / "filters.js").read_text(encoding="utf-8")
    rule = styles.split(".filter-text {", 1)[1].split("}", 1)[0]
    assert "min-width: 0" in rule
    assert "overflow-wrap: anywhere" in rule
    lifted = filters.split("const liftedRow", 1)[1].split("const message", 1)[0]
    assert '"span",\n        { class: "filter-text" }' in lifted
    active = filters.split("const activeRow", 1)[1].split("const liftedRow", 1)[0]
    assert '{ class: "ask-row filter-text", "data-filter": row.filter_id }' in active
