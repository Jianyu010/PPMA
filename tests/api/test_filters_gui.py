"""#1149: Privacy → What PPMA holds back — the intake filters (ADR-0042) and Stop filtering.

Runs ``filters.js`` in node against a stubbed ``fetch`` (skipped without node): the section lists
active filters in plain words with who set them and what they held, shows stopped ones collapsed,
and Stop filtering posts the owner's lift with the chosen re-read.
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
  rows[0].lifted_reason = "the owner stopped this filter on the Privacy page";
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
