"""The internal profiler's GUI (#1530): the switch shows the server's state, never its own guess.

The page module runs in node against stubbed ``document``/``window`` and a fake ``fetch`` (skipped
without node), like the other page tests. One test reads the sources: the General row, the PAGES
entry, the client's routes and the 简体中文 catalog.
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS
from scripts import i18n_report

PROFILE = ASSETS / "js" / "profiling.js"

PRELUDE = r"""
import assert from "node:assert/strict";

class TestNode {
  constructor(tag, text = null) {
    this.tag = tag; this.text = text; this.children = []; this.attrs = {};
    this.events = {}; this.dataset = {}; this.className = "";
  }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children = []; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(k, fn) { this.events[k] = fn; }
  flatten() {
    const kids = this.children.flatMap((c) =>
      typeof c.flatten === "function" ? c.flatten() : []);
    return [this, ...kids];
  }
  get textContent() { return this.text ?? this.children.map((c) => c.textContent).join(""); }
}
globalThis.Node = TestNode;
globalThis.document = {
  createElement: (tag) => new TestNode(tag),
  createTextNode: (text) => new TestNode("text", text),
};
// English assertions: the node process may default to another locale, as the other page tests note.
globalThis.window = { location: { search: "" }, localStorage: { getItem: () => "en" } };

const flush = async () => {
  for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setImmediate(resolve));
};
const mount = async () => {
  const { renderProfiling } = await import(__PROFILING__);
  const root = new TestNode("root");
  renderProfiling(root);
  await flush();
  return root;
};
const nodes = (root) => root.flatten();
const switchInput = (root) =>
  nodes(root).find((n) => n.attrs["data-profiling-switch"] !== undefined);
const checked = (root) => switchInput(root)?.attrs.checked !== undefined;
const text = (root, key) => nodes(root).find((n) => n.attrs[key] !== undefined)?.textContent;
const has = (root, key) => nodes(root).some((n) => n.attrs[key] !== undefined);
const sent = [];
const status = (over = {}) => ({
  enabled_requested: false, enabled_effective: false, state: "off", settings_revision: 3,
  dropped_records: 0, last_error_code: null, log_path: "/tmp/profile.jsonl", active_traces: 0,
  ...over,
});
"""


def _run(script: str) -> None:
    source = (PRELUDE + script).replace("__PROFILING__", json.dumps(PROFILE.as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=source,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_the_switch_shows_the_servers_state_and_puts_the_revision_it_read() -> None:
    _run(r"""
let current = status();
globalThis.fetch = async (url, init) => {
  sent.push([init.method, url, init.body ?? null]);
  if (init.method === "PUT") {
    const body = JSON.parse(init.body);
    current = status({
      enabled_requested: body.enabled, enabled_effective: body.enabled,
      state: body.enabled ? "on" : "off", settings_revision: current.settings_revision + 1,
      dropped_records: body.enabled ? 2 : 0,
    });
  }
  return Response.json(current);
};
const root = await mount();
assert.deepEqual(sent, [["GET", "/_local/profiling", null]]);
assert.equal(checked(root), false);
assert.equal(switchInput(root).attrs.disabled, undefined);
assert.equal(text(root, "data-profiling-state"), "Off");
assert.equal(text(root, "data-profiling-effective"), "not running");
assert.equal(text(root, "data-profiling-dropped"), "0");
assert.equal(text(root, "data-profiling-log"), "/tmp/profile.jsonl");
assert.equal(text(root, "data-profiling-error"), undefined);
assert.equal(has(root, "data-profiling-unsupported"), false);

switchInput(root).events.change({ target: { checked: true } });
await flush();
assert.equal(sent.length, 2);
assert.equal(sent[1][0], "PUT");
// Only the switch and the revision the page read travel: no prompt, no path, no model name.
assert.deepEqual(JSON.parse(sent[1][2]), { enabled: true, expected_revision: 3 });
assert.deepEqual(Object.keys(JSON.parse(sent[1][2])).sort(), ["enabled", "expected_revision"]);
assert.equal(checked(root), true);
assert.equal(text(root, "data-profiling-state"), "On");
assert.equal(text(root, "data-profiling-effective"), "running");
assert.equal(text(root, "data-profiling-dropped"), "2");
assert.equal(text(root, "data-profiling-message"), "Saved.");

switchInput(root).events.change({ target: { checked: false } });
await flush();
assert.deepEqual(JSON.parse(sent[2][2]), { enabled: false, expected_revision: 4 });
assert.equal(checked(root), false);
assert.equal(text(root, "data-profiling-effective"), "not running");
console.log("ok");
""")


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_a_stale_revision_reads_the_status_again_instead_of_keeping_the_guess() -> None:
    _run(r"""
let current = status();
let puts = 0;
globalThis.fetch = async (url, init) => {
  sent.push([init.method, url, init.body ?? null]);
  if (init.method === "PUT") {
    puts += 1;
    current = status({
      enabled_requested: true, enabled_effective: true, state: "on", settings_revision: 7,
    });
    return Response.json(
      { detail: "Profiling settings changed; read them and try again" },
      { status: 409 },
    );
  }
  return Response.json(current);
};
const root = await mount();
switchInput(root).events.change({ target: { checked: true } });
await flush();
assert.equal(puts, 1);
assert.deepEqual(sent.map((r) => r[0]), ["GET", "PUT", "GET"]);
assert.equal(checked(root), true);
assert.equal(text(root, "data-profiling-state"), "On");
assert.equal(
  text(root, "data-profiling-message"),
  "The profiling preference changed elsewhere. The status was read again.",
);
console.log("ok");
""")


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_an_unsaved_change_and_a_rejected_request_show_the_real_state() -> None:
    _run(r"""
let current = status();
let reply = null;
let bodies = [];
globalThis.fetch = async (url, init) => {
  sent.push([init.method, url, init.body ?? null]);
  if (init.method === "PUT") {
    bodies.push(JSON.parse(init.body));
    return reply();
  }
  return Response.json(current);
};
const toggle = async (root, on) => {
  switchInput(root).events.change({ target: { checked: on } });
  await flush();
};

// 503: not saved, and the status read afterwards carries the server's error code.
reply = () => {
  current = status({ state: "error", last_error_code: "unwritable" });
  return Response.json({ detail: "Profiling settings could not be saved" }, { status: 503 });
};
const root = await mount();
await toggle(root, true);
assert.equal(checked(root), false);
assert.equal(text(root, "data-profiling-state"), "Error");
assert.equal(text(root, "data-profiling-effective"), "not running");
assert.equal(text(root, "data-profiling-error"), "unwritable");
assert.equal(
  text(root, "data-profiling-message"),
  "The change was not saved. Last error: unwritable.",
);
assert.deepEqual(bodies.at(-1), { enabled: true, expected_revision: 3 });

// 422: rejected, and the switch returns to what the server still reports.
current = status({ enabled_requested: false, enabled_effective: false, state: "off" });
reply = () => Response.json({ detail: "bad body" }, { status: 422 });
const rejected = await mount();
await toggle(rejected, true);
assert.equal(checked(rejected), false);
assert.equal(text(rejected, "data-profiling-state"), "Off");
assert.equal(
  text(rejected, "data-profiling-message"),
  "PPMA rejected the request, so nothing changed.",
);
console.log("ok");
""")


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_a_server_without_the_route_shows_an_unsupported_switch_not_a_state() -> None:
    _run(r"""
globalThis.fetch = async (url, init) => {
  sent.push([init.method, url, init.body ?? null]);
  return new Response("", { status: 404 });
};
const root = await mount();
assert.deepEqual(sent.map((r) => r[0]), ["GET"]);
assert.equal(checked(root), false);
assert.equal(switchInput(root).attrs.disabled, "");
assert.equal(has(root, "data-profiling-status"), false);
assert.equal(has(root, "data-profiling-state"), false);
assert.equal(has(root, "data-profiling-log"), false);
assert.equal(has(root, "data-profiling-unsupported"), true);
assert.ok(root.textContent.includes("doesn't have a profiler"));
console.log("ok");
""")


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_the_switch_is_busy_and_refuses_a_second_write_while_one_is_in_flight() -> None:
    _run(r"""
let current = status();
let release;
const gate = new Promise((resolve) => { release = resolve; });
globalThis.fetch = async (url, init) => {
  sent.push([init.method, url, init.body ?? null]);
  if (init.method === "PUT") {
    await gate;
    current = status({
      enabled_requested: true, enabled_effective: true, state: "on", settings_revision: 4,
    });
  }
  return Response.json(current);
};
const root = await mount();
const input = switchInput(root);
input.events.change({ target: { checked: true } });
input.events.change({ target: { checked: true } });
await flush();
assert.equal(sent.filter((r) => r[0] === "PUT").length, 1);
assert.equal(switchInput(root).attrs.disabled, "");
assert.ok(root.textContent.includes("Saving…"));
release();
await flush();
assert.equal(checked(root), true);
assert.equal(switchInput(root).attrs.disabled, undefined);
assert.equal(sent.filter((r) => r[0] === "PUT").length, 1);
console.log("ok");
""")


def test_the_page_opens_from_general_and_is_translated_into_chinese() -> None:
    general = (ASSETS / "js" / "general.js").read_text(encoding="utf-8")
    row = (
        'settingsItem("spark", t("Performance profiling"), '
        't("PPMA\'s own steps, off by default"), () => open("profiling"))'
    )
    assert row in general

    main = (ASSETS / "js" / "main.js").read_text(encoding="utf-8")
    assert 'import { renderProfiling } from "./profiling.js";' in main
    assert (
        'profiling: { title: t("Performance profiling"), render: renderProfiling, '
        'parent: "general" }'
    ) in main

    client = (ASSETS / "js" / "client.js").read_text(encoding="utf-8")
    assert 'call("GET", "/_local/profiling"' in client
    assert "{ enabled, expected_revision: expectedRevision }" in client

    page = PROFILE.read_text(encoding="utf-8")
    assert "const revision = state.status.settings_revision" in page
    assert "profiling.set(enabled, revision)" in page
    assert "fetch(" not in page  # only client.js talks to PPMA

    zh = i18n_report.catalog("zh")
    assert zh["Performance profiling"] == "性能剖析"
    assert zh["Collect profiling records"] == "采集性能剖析记录"
    for key in (
        "PPMA's own steps, off by default",
        "A diagnostic log of PPMA's own steps. It is off by default and records "
        "no prompts, answers or file paths.",
        "Reading the profiler's state…",
        "This PPMA doesn't have a profiler, so there is nothing to switch.",
        "Saved as on, but PPMA is not collecting right now.",
        "State",
        "Collecting",
        "running",
        "not running",
        "Dropped records",
        "Log file",
        "Last error",
        "The change was not saved.",
        "The change was not saved. Last error: {code}.",
        "The profiling preference changed elsewhere. The status was read again.",
        "PPMA rejected the request, so nothing changed.",
    ):
        assert key in zh, key


def test_the_log_path_wraps_inside_its_cell_instead_of_widening_the_sheet() -> None:
    """#1842: the value is one unbreakable path, so it wraps rather than running past the sheet.

    The page tests above render into a stubbed ``document`` and assert text, never layout, so this
    reads the stylesheet and the page source. The wrapping comes from the shared ``.facts`` value
    rule: the only wrapping rule used to be ``.about .facts dd``, which the profiler's list (like
    the Apps detail's) never matched, and a ``1fr`` column takes an unbreakable value's min-content
    width as its minimum, so the whole sheet grew a horizontal scrollbar.
    """
    styles = (ASSETS / "styles.css").read_text(encoding="utf-8")
    rule = styles[styles.index("\n.facts dd {") :].split("}", 1)[0]
    assert "overflow-wrap: anywhere;" in rule

    # The page keeps the shared list class, so that rule is the one reaching its Log file value.
    page = PROFILE.read_text(encoding="utf-8")
    assert 'h("dl", { class: "facts", "data-profiling-status": "" }' in page
    assert 'h("dd", { "data-profiling-log": "" }' in page

    # The Apps detail builds the same list from `fact(...)`, whose values are also `dd`s, so the
    # same rule covers a list of app names that is one unbreakable token.
    detail = (ASSETS / "js" / "apps.js").read_text(encoding="utf-8")
    assert '{ class: "facts" },' in detail
    assert '[h("dt", {}, term), h("dd", props, value)]' in detail
