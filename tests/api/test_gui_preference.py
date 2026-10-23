"""The engine preference card (#773): one dial, two named ends, and what it actually saves.

The page has no bundler and no DOM in CI, so the card is checked twice: the strings it renders are
read from the sources, and its arithmetic and its behaviour run under ``node`` with a stub DOM.
``preference.js`` imports nothing, so its rules are checked without a stub at all.
"""

import json
import shutil
import subprocess
from typing import Any, cast

import pytest

from ppma.api.gui import ASSETS

ASSET = ASSETS / "js"


def _run_node(script: str) -> dict[str, Any]:
    """Run an ES module body under node and read the JSON object it prints last."""
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return cast("dict[str, Any]", json.loads(result.stdout.strip().splitlines()[-1]))


def test_the_model_page_offers_the_engine_preference() -> None:
    """#773 §9: the dial, its two ends and the sentence that says it is not a permission."""
    local = (ASSET / "local.js").read_text(encoding="utf-8")
    for text in (
        '"Model preference"',
        '"Local first"',
        '"API first"',
        '"Also use the local model"',
        "If one engine fails or its answer isn't good enough, PPMA may switch to the other one. ",
        "What each engine may see is set separately.",
        '"data-preference-note"',
        '"data-routing-enabled"',
        'type: "range"',
        "min: String(DIAL_MIN)",
        "max: String(DIAL_MAX)",
        'step: "1"',
        '"aria-valuetext"',
    ):
        assert text in local, text
    model = (ASSET / "model.js").read_text(encoding="utf-8")
    assert "localCard(" in model
    assert "saveRouting" in model
    client = (ASSET / "client.js").read_text(encoding="utf-8")
    assert '"/_local/routing"' in client


def test_the_preference_card_speaks_the_owners_language() -> None:
    """#946: the fixed sentence, the ends and the states are in the 简体中文 catalog."""
    zh = (ASSET / "i18n" / "zh.js").read_text(encoding="utf-8")
    for text in (
        '"模型偏好"',
        '"本地优先"',
        '"API 优先"',
        # The translation itself: the fullwidth punctuation is the wording, not a typo.
        "故障或质量不足时，可能切换到另一模型；数据权限独立生效。",  # noqa: RUF001
        '"同时使用本地模型"',
    ):
        assert text in zh, text


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to check the dial's rules")
def test_the_dial_keeps_a_whole_number_between_its_ends() -> None:
    """A saved position shows as an integer in 0-100; a non-number shows as nothing at all."""
    module = (ASSET / "preference.js").as_uri()
    script = f"""
      const dial = await import({json.dumps(module)});
      const positions = {{}};
      for (const value of [0, 49, 50, 51, 99, 100, "60", 50.6, 150, -5, "", null, true, NaN])
        positions[String(value)] = dial.dialPosition(value);
      const ends = {{}};
      for (const position of [0, 49, 50, 100])
        ends[String(position)] = dial.preferredEngine(position);
      console.log(JSON.stringify({{ positions, ends, min: dial.DIAL_MIN, max: dial.DIAL_MAX }}));
    """
    answer = _run_node(script)
    assert answer["min"] == 0
    assert answer["max"] == 100
    assert answer["positions"] == {
        "0": 0,
        "49": 49,
        "50": 50,
        "51": 51,
        "99": 99,
        "100": 100,
        "60": 60,
        "50.6": 51,
        "150": 100,
        "-5": 0,
        "": None,
        "null": None,
        "true": None,
        "NaN": None,
    }
    # Below 50 the local model is asked first; a tie is the API's (§10.3).
    assert answer["ends"] == {"0": "local", "49": "local", "50": "api", "100": "api"}


STUB = r"""
  class StubNode {
    constructor(tag) {
      this.tagName = tag; this.children = []; this.attrs = {}; this.events = {};
      this.className = ""; this.dataset = {}; this.textContent = "";
      this.style = { setProperty: (key, value) => { this.attrs["style:" + key] = value; } };
      this.classList = { toggle: () => {} };
    }
    setAttribute(key, value) { this.attrs[key] = value; }
    addEventListener(name, cb) { (this.events[name] ??= []).push(cb); }
    append(child) { this.children.push(child); }
    replaceChildren() { this.children = []; }
    closest() { return null; }
    querySelector() { return null; }
    querySelectorAll() { return []; }
  }
  class StubText extends StubNode { constructor(text) { super("#text"); this.text = text; } }
  globalThis.window = {
    localStorage: { getItem: (key) => (key === "ppma.language" ? "en" : null) },
  };
  globalThis.Node = StubNode;
  globalThis.document = {
    createElement: (tag) => new StubNode(tag),
    createTextNode: (text) => new StubText(text),
  };
  const walk = (node, out = []) => {
    out.push(node);
    for (const child of node.children ?? []) walk(child, out);
    return out;
  };
  const text = (node) => walk(node).map((item) => item.text ?? "").join(" ")
    .replace(/\s+/g, " ").trim();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_the_card_shows_the_engine_the_dial_asks_for_first() -> None:
    """At 0 the card says local first, at 100 the API; both ends keep the other engine."""
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const view = (strictness) => ({{
        settings: {{ enabled: true, strictness, policy_version: "dual-fallback-v1" }},
        local: {{ deployment_mode: "none", status: "not_installed" }},
        api_ready: true,
      }});
      const shown = (strictness) => {{
        const card = localCard(view(strictness), {{}});
        const nodes = walk(card);
        const range = nodes.find((node) => node.attrs.type === "range");
        const summary = nodes.find((node) => "data-preference-summary" in node.attrs);
        const ends = nodes.filter((node) => "data-preference-end" in node.attrs);
        return {{
          value: range.attrs.value,
          fill: range.attrs["style:--fill"],
          spoken: range.attrs["aria-valuetext"],
          summary: text(summary),
          marked: ends.filter((node) => node.className.includes("is-current"))
            .map((node) => node.attrs["data-preference-end"]),
          ends: ends.map((node) => text(node)),
        }};
      }};
      console.log(JSON.stringify({{ local: shown(0), middle: shown(50), api: shown(100) }}));
    """
    answer = _run_node(script)
    local, middle, api = answer["local"], answer["middle"], answer["api"]
    assert local["value"] == "0"
    assert local["fill"] == "0%"
    assert local["spoken"] == "Local first"
    assert local["summary"] == "Local first. If the local model fails, PPMA goes to the API engine."
    assert local["marked"] == ["0"]
    assert local["ends"] == ["Local first", "API first"]
    # A tie goes to the API, so the middle already reads as the API's.
    assert middle["spoken"] == "API first"
    assert middle["marked"] == ["100"]
    assert middle["summary"] == "API first. If the API engine fails, PPMA goes to the local model."
    assert api["value"] == "100"
    assert api["fill"] == "100%"
    assert api["marked"] == ["100"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_the_card_saves_the_whole_number_and_the_switch() -> None:
    """The dial saves an integer position, the switch a flag, and an end jumps the thumb to it."""
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const changes = [];
      const card = localCard({{
        settings: {{ enabled: false, strictness: 20 }},
        local: {{ deployment_mode: "managed", status: "works", model: "qwen3:4b" }},
        api_ready: true,
      }}, {{ onChange: (change) => changes.push(change) }});
      const nodes = walk(card);
      const range = nodes.find((node) => node.attrs.type === "range");
      range.events.change[0]({{ target: {{ value: "73" }} }});
      nodes.find((node) => "data-routing-enabled" in node.attrs)
        .events.change[0]({{ target: {{ checked: true }} }});
      nodes.find((node) => node.attrs["data-preference-end"] === "100").events.click[0]();
      const state = nodes.find((node) => "data-local-state" in node.attrs);
      console.log(JSON.stringify({{ changes, state: text(state), checked: false }}));
    """
    answer = _run_node(script)
    assert answer["changes"] == [
        {"strictness": 73},
        {"enabled": True},
        {"strictness": 100},
    ]
    # The local model's state is a technical fact, in the owner's words.
    assert answer["state"] == "Local model Installed by PPMA: Connected, answering as qwen3:4b."


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_nothing_is_offered_while_ppma_is_not_connected() -> None:
    """A PPMA that is not connected answers no routing view: the card offers nothing to save."""
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const changes = [];
      const card = localCard(null, {{ onChange: (change) => changes.push(change) }});
      const nodes = walk(card);
      console.log(JSON.stringify({{
        controls: nodes.filter((node) => ["input", "button"].includes(node.tagName)).length,
        hint: text(card),
        changes,
      }}));
    """
    answer = _run_node(script)
    assert answer["controls"] == 0
    assert answer["hint"] == (
        "Model preference Which engine PPMA tries first. The other one stays available. "
        "Connect PPMA to set which engine answers first."
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to check the counts' lines")
def test_the_counts_become_sentences_in_order() -> None:
    """#773 §16: what routing did, as counts — no ids, no labels, and nothing invented."""
    module = (ASSET / "preference.js").as_uri()
    script = f"""
      const dial = await import({json.dumps(module)});
      const full = dial.activityItems({{
        asks: 4, first_api: 3, first_local: 1, answered_api: 2, answered_local: 2,
        switched: 2, failed: 0, reasons: {{ timeout: 2 }}, last_reason: "timeout",
      }});
      console.log(JSON.stringify({{
        full: full.map((item) => [item.key, item.vars]),
        quiet: dial.activityItems({{ asks: 0, switched: 0, failed: 0 }}),
        missing: dial.activityItems(null),
        unanswered: dial.activityItems({{ asks: 1, failed: 1, last_reason: "error" }})
          .map((item) => [item.key, item.vars]),
        unknown: dial.activityItems({{ asks: 1, last_reason: "something-new" }})
          .map((item) => [item.key, item.vars]),
      }}));
    """
    answer = _run_node(script)
    assert answer["full"] == [
        ["Since PPMA started: {n} replies answered.", {"n": 4}],
        ["The local model answered {n} of them.", {"n": 2}],
        ["{n} switched to the other engine.", {"n": 2}],
        ["Last failure: no answer in time.", {}],
    ]
    # No routed reply yet, or no readable counts: no line at all, rather than a row of zeroes.
    assert answer["quiet"] == []
    assert answer["missing"] == []
    assert answer["unanswered"] == [
        ["Since PPMA started: {n} replies answered.", {"n": 1}],
        ["{n} got no answer from either engine.", {"n": 1}],
        ["Last failure: returned an error.", {}],
    ]
    # A reason this build does not know is named, never hidden.
    assert answer["unknown"] == [
        ["Since PPMA started: {n} replies answered.", {"n": 1}],
        ["Last failure: something-new.", {}],
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_the_card_shows_what_routing_did_beside_the_dial() -> None:
    """The card says both what it is set to do and what it actually did since PPMA started."""
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const view = {{
        settings: {{ enabled: true, strictness: 30 }},
        local: {{ deployment_mode: "managed", status: "works", model: "qwen3:4b" }},
        api_ready: true,
      }};
      const counting = localCard(view, {{ diagnostics: {{
        asks: 3, answered_api: 1, answered_local: 2, switched: 2, failed: 0,
        reasons: {{ "not-cleared": 2 }}, last_reason: "not-cleared",
      }} }});
      const quiet = localCard(view, {{ diagnostics: {{ asks: 0 }} }});
      const unread = localCard(view, {{}});
      const block = (card) => {{
        const node = walk(card).find((item) => "data-routing-activity" in item.attrs);
        return node ? text(node) : null;
      }};
      console.log(JSON.stringify({{
        shown: block(counting), quiet: block(quiet), unread: block(unread),
      }}));
    """
    answer = _run_node(script)
    assert answer["shown"] == (
        "What PPMA did Since PPMA started: 3 replies answered. "
        "The local model answered 2 of them. "
        "2 switched to the other engine. "
        "Last failure: was not cleared to answer."
    )
    assert answer["quiet"] is None
    assert answer["unread"] is None


def test_the_page_reads_the_counts_and_never_caches_them() -> None:
    """A count that only moved on reload would be a stale claim about what just happened."""
    client = (ASSET / "client.js").read_text(encoding="utf-8")
    assert '"/_local/routing/diagnostics"' in client
    # Not through `live()`: the shared cache answers the value it read first, not the current one.
    block = client[client.index("diagnostics: async (signal)") :]
    assert 'call("GET", "/_local/routing/diagnostics"' in block.split("},", 1)[0]
    assert not block.split("},", 1)[0].count("live(")
    model = (ASSET / "model.js").read_text(encoding="utf-8")
    assert "preference.diagnostics()" in model
    assert "diagnostics: state.diagnostics," in model
    local = (ASSET / "local.js").read_text(encoding="utf-8")
    assert '"data-routing-activity"' in local
    assert "activityItems(" in local


def test_the_counts_line_speaks_the_owners_language() -> None:
    """#946: every new sentence of the activity line is in the 简体中文 catalog."""
    zh = (ASSET / "i18n" / "zh.js").read_text(encoding="utf-8")
    for text in (
        '"What PPMA did"',
        '"自本次启动以来，已回答 {n} 条。"',  # noqa: RUF001
        '"其中 {n} 条由本地模型回答。"',
        '"有 {n} 条在失败后改用了另一个模型。"',
        '"有 {n} 条两个模型都没能回答。"',
        # The fullwidth punctuation is the wording, not a typo.
        "最近一次失败：没有及时回答。",  # noqa: RUF001
        "最近一次失败：时间用尽。",  # noqa: RUF001
    ):
        assert text in zh, text
