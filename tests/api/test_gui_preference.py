"""The engine preference card (#773): one dial, two named ends, and what it actually saves.

The page has no bundler and no DOM in CI, so the card is checked twice: the strings it renders are
read from the sources, and its arithmetic and its behaviour run under ``node`` with a stub DOM.
``preference.js`` imports nothing, so its rules are checked without a stub at all.
"""

import json
import shutil
import subprocess
from typing import Any, cast, get_args

import pytest

from ppma.api.gui import ASSETS
from ppma.hyper_agent.ports.settings import SwitchReason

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
      this.className = ""; this.dataset = {}; this.textContent = ""; this.parent = null;
      this.style = { setProperty: (key, value) => { this.attrs["style:" + key] = value; } };
      this.classList = { toggle: () => {} };
    }
    setAttribute(key, value) { this.attrs[key] = value; }
    addEventListener(name, cb) { (this.events[name] ??= []).push(cb); }
    append(child) { this.children.push(child); if (child) child.parent = this; }
    replaceChildren() { this.children = []; }
    // A browser's `textContent` replaces the node's children, and the follow path leans on that:
    // `followEnds` rewrites the sentence beside the thumb without a redraw. Stored as a plain
    // field, the stub kept reporting the words the card was first built with, so the one thing a
    // description must do — change with the value — could not be seen.
    get textContent() { return this.children.map((child) => child.text ?? "").join(""); }
    set textContent(value) {
      this.children = [];
      if (value === "" || value === undefined || value === null) return;
      this.append(new StubText(String(value)));
    }
    // The tree matters as much as the nodes: a thumb that follows itself looks up the card around
    // it (`closest`) and rewrites the ends and the summary beside it, so the stub answers both
    // lookups a browser would. Until the drag path had a test, nothing ever called them.
    closest(selector) {
      const name = selector.replace(/^\./, "");
      for (let node = this; node; node = node.parent) {
        if (String(node.className).split(/\s+/).includes(name)) return node;
      }
      return null;
    }
    querySelectorAll(selector) {
      const attr = selector.replace(/^\[|\]$/g, "");
      return walk(this).filter((node) => node !== this && attr in node.attrs);
    }
    querySelector(selector) {
      const [head, tag] = selector.split(/\s+/);
      const attr = head.replace(/^\[|\]$/g, "");
      for (const root of walk(this).filter((node) => attr in node.attrs)) {
        const found = walk(root).find((node) => node !== root && node.tagName === tag);
        if (found) return found;
      }
      return null;
    }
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
def test_one_engine_in_both_slots_is_not_shown_as_a_fallback() -> None:
    """E05: the card says the two roles are one target instead of promising a backup (§7).

    §7: "the two roles must not pass the same endpoint/model off as independent backups." So the
    same view that reports ``shared_engine`` gets a sentence, and a view that does not gets none.
    """
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const view = (shared) => ({{
        settings: {{ enabled: true, strictness: 100, policy_version: "dual-fallback-v1" }},
        local: {{ deployment_mode: "external", base_url: "http://127.0.0.1:11434/v1",
                  model: "qwen3:4b", status: "works" }},
        api_ready: true,
        shared_engine: shared,
      }});
      const hint = (shared) => {{
        const nodes = walk(localCard(view(shared), {{}}));
        const found = nodes.find((node) => "data-routing-same-engine" in node.attrs);
        return found ? text(found) : null;
      }};
      console.log(JSON.stringify({{ shared: hint(true), apart: hint(false) }}));
    """
    answer = _run_node(script)
    assert answer["apart"] is None
    assert answer["shared"] == (
        "The local model and the API engine are the same endpoint and model, so neither backs "
        "the other up. Point them at different engines to get a real fallback."
    )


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
    assert answer["state"] == (
        "Current local model Installed by PPMA: Connected, answering as qwen3:4b. Refresh status"
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_the_dial_is_a_native_control_a_keyboard_and_a_reader_can_use() -> None:
    """#773 §20 A07: the keys and the announcement are the browser's, not PPMA's own.

    A07 asks that the dial be usable from the keyboard and readable by a screen reader, and that
    moving it stay a draft until the saved value comes back. The row recorded the second half and
    said the first was inherited rather than tested: the thumb is a native range, so it answers
    arrows, Home and End without a handler, and it carries its own announced value — but nothing
    checked either claim, and nothing checked the draft at all. The eager-follow path
    (``oninput`` ⇒ ``followEnds``) had no test: its only reason to exist is the comment above it,
    that rebuilding the input mid-drag would end the drag and lose the ``change`` that saves.

    So this drives the two events a browser sends for one key press: ``input`` while the thumb
    moves and one ``change`` when it stops. Nothing is saved while only ``input`` has arrived, the
    ended value is shown and announced as it moves, and the single ``change`` saves one integer —
    the same path a pointer drag takes, because a keyboard user must not need a second one.
    """
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const view = {{
        settings: {{ enabled: true, strictness: 100, policy_version: "dual-fallback-v1" }},
        local: {{ deployment_mode: "none", status: "not_installed" }},
        api_ready: true,
      }};
      const changes = [];
      const card = localCard(view, {{ onChange: (change) => changes.push(change) }});
      const nodes = walk(card);
      const range = nodes.find((node) => node.attrs.type === "range");
      const ends = nodes.filter((node) => "data-preference-end" in node.attrs);
      const summary = nodes.find((node) => "data-preference-summary" in node.attrs);
      const strong = walk(summary).find((node) => node.tagName === "strong");
      const shown = () => ({{
        spoken: range.attrs["aria-valuetext"],
        fill: range.attrs["style:--fill"],
        end: strong.textContent,
      }});
      const before = shown();
      // One key press on a range: `input` while the thumb moves, one `change` when it settles.
      range.value = "0";
      range.events.input[0]({{ target: range }});
      const moving = shown();
      const savedWhileMoving = changes.length;
      range.events.change[0]({{ target: range }});
      const settled = changes.slice();

      const busyCard = localCard(
        {{ ...view, settings: {{ ...view.settings, strictness: 0 }} }},
        {{ busy: true }},
      );
      const busyNodes = walk(busyCard);
      const busyRange = busyNodes.find((node) => node.attrs.type === "range");
      const busyEnds = busyNodes.filter((node) => "data-preference-end" in node.attrs);

      console.log(JSON.stringify({{
        control: {{
          tag: range.tagName,
          type: range.attrs.type,
          min: range.attrs.min,
          max: range.attrs.max,
          step: range.attrs.step,
          keyHandlers: Object.keys(range.events).filter((name) => name.startsWith("key")),
          disabledWhenIdle: "disabled" in range.attrs,
          label: range.attrs["aria-label"],
          ends: ends.map((node) => [node.tagName, node.attrs.type, "click" in node.events]),
        }},
        before,
        moving,
        savedWhileMoving,
        settled,
        busy: {{ thumb: "disabled" in busyRange.attrs,
                 ends: busyEnds.map((node) => "disabled" in node.attrs) }},
      }}));
    """
    answer = _run_node(script)

    # The control the browser already knows how to work from a keyboard: a whole-number range.
    assert answer["control"] == {
        "tag": "input",
        "type": "range",
        "min": "0",
        "max": "100",
        "step": "1",
        # No key handler of PPMA's own, so arrows, Home and End stay the browser's behaviour.
        "keyHandlers": [],
        "disabledWhenIdle": False,
        "label": "Which engine PPMA tries first",
        # Both ends are buttons, so Tab plus Enter reaches what a pointer can click.
        "ends": [["button", "button", True], ["button", "button", True]],
    }

    # A screen reader hears the end the thumb asks for, never the bare number.
    assert answer["before"]["spoken"] == "API first"

    # Moving the thumb is a draft: the ends and the announcement follow it, and nothing is saved.
    assert answer["moving"] == {
        "spoken": "Local first",
        "fill": "0%",
        "end": "Local first. ",
    }
    assert answer["savedWhileMoving"] == 0, "a thumb that moves is not a setting yet"

    # The one `change` a key press ends with saves one integer — the pointer's path, not a second.
    assert answer["settled"] == [{"strictness": 0}]

    # While a save is in flight the dial is off for the keyboard too: no second move is queued.
    assert answer["busy"] == {"thumb": True, "ends": [True, True]}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_a_reader_reaches_the_sentence_that_says_what_happens_when_the_engine_fails() -> None:
    """#773 §20 A07: the sentence beside the thumb is announced with it, and only the new half.

    The dial announces its value — "API first" — and says nothing about what follows when that
    engine fails, which is the point of the preference. The sentence that says it sits in the
    ``<p>`` under the thumb, so until now only someone browsing the page could read it: a reader
    who tabbed to the control heard the label, the value, and then nothing. Two other ways were
    rejected before this one — a live region (``role="status"``) would read the whole sentence
    again on every arrow key, and folding the sentence into ``aria-valuetext`` would turn every
    value into a paragraph. A description is read once, when the control takes focus.

    So this checks that the reference resolves and that what it carries is the consequence alone:
    the end's name is already the value, and hearing it twice is the noise the other two designs
    were rejected for. It moves the thumb afterwards because the same node has to stay the one the
    description names — ``followEnds`` rewrites the text without a redraw, so a description bound
    to a stale node would keep announcing the old direction.
    """
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const card = localCard(
        {{
          settings: {{ enabled: true, strictness: 100, policy_version: "dual-fallback-v1" }},
          local: {{ deployment_mode: "none", status: "not_installed" }},
          api_ready: true,
        }},
        {{}},
      );
      const nodes = walk(card);
      const range = nodes.find((node) => node.attrs.type === "range");
      const summary = nodes.find((node) => "data-preference-summary" in node.attrs);
      // A reader follows the reference by id, so a name that resolves to nothing is the defect.
      const described = () =>
        nodes.find((node) => node.attrs.id === range.attrs["aria-describedby"]);
      const read = () => ({{
        value: range.attrs["aria-valuetext"],
        id: range.attrs["aria-describedby"],
        described: described() ? text(described()) : null,
      }});
      const api = read();
      range.value = "0";
      range.events.input[0]({{ target: range }});
      const moved = read();
      console.log(JSON.stringify({{ api, moved, live: "role" in summary.attrs }}));
    """
    answer = _run_node(script)
    api, moved = answer["api"], answer["moved"]

    # The value names the end; the description names what happens when that end fails.
    assert api["value"] == "API first"
    assert api["id"] == "engine-preference-help"
    assert api["described"] == "If the API engine fails, PPMA goes to the local model."

    # A thumb that moves keeps the same described node, and the description turns with it.
    assert moved["id"] == api["id"]
    assert moved["value"] == "Local first"
    assert moved["described"] == "If the local model fails, PPMA goes to the API engine."
    assert "Local first" not in moved["described"]

    # Not a live region: the sentence is read once on focus, not again on every arrow key.
    assert answer["live"] is False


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
        switched: 2, not_asked: 1, failed: 0, reasons: {{ timeout: 2 }}, last_reason: "timeout",
      }});
      console.log(JSON.stringify({{
        full: full.map((item) => [item.key, item.vars]),
        quiet: dial.activityItems({{ asks: 0, switched: 0, failed: 0 }}),
        missing: dial.activityItems(null),
        unanswered: dial.activityItems({{ asks: 1, failed: 1, last_reason: "error" }})
          .map((item) => [item.key, item.vars]),
        unknown: dial.activityItems({{ asks: 1, last_reason: "something-new" }})
          .map((item) => [item.key, item.vars]),
        skipped: dial.activityItems({{ asks: 2, first_local: 2, answered_api: 2, switched: 2,
          not_asked: 2, failed: 0, reasons: {{ "text-dropped": 2 }}, last_reason: "text-dropped" }})
          .map((item) => [item.key, item.vars]),
        filtered_failure: dial.activityItems({{ asks: 1, first_local: 1, answered_api: 0,
          switched: 0, not_asked: 1, failed: 1, reasons: {{ error: 1 }}, last_reason: "error" }})
          .map((item) => [item.key, item.vars]),
        timed: dial.activityItems({{ asks: 1, answered_local: 1, last_latency_ms: 2400 }})
          .map((item) => [item.key, item.vars]),
      }}));
    """
    answer = _run_node(script)
    assert answer["full"] == [
        ["Since PPMA started: {n} went through routing.", {"n": 4}],
        ["The local model answered {n} of them.", {"n": 2}],
        ["The local model was not asked for {n} of them.", {"n": 1}],
        ["{n} switched to the other engine.", {"n": 2}],
        ["Last failure: no answer in time.", {}],
    ], "no duration was reported, so the card claims none"
    # §16's full reply duration: the last ask's own time, said after the reason and in seconds,
    # because a duration is not a count and "0 s" would be a lie about a fast local reply.
    assert answer["timed"] == [
        ["Since PPMA started: {n} went through routing.", {"n": 1}],
        ["The local model answered {n} of them.", {"n": 1}],
        ["The last ask took {n} s.", {"n": "2.4"}],
    ]
    # No routed reply yet, or no readable counts: no line at all, rather than a row of zeroes.
    assert answer["quiet"] == []
    assert answer["missing"] == []
    assert answer["unanswered"] == [
        ["Since PPMA started: {n} went through routing.", {"n": 1}],
        ["{n} got no answer from either engine.", {"n": 1}],
        ["Last failure: returned an error.", {}],
    ]
    # A reason this build does not know is named, never hidden — and it is not called a failure
    # either, because whether it was one cannot be known from a name this build cannot read.
    assert answer["unknown"] == [
        ["Since PPMA started: {n} went through routing.", {"n": 1}],
        ["Unknown routing reason: something-new.", {}],
    ]
    # The counts a filter really produces: `first` is the dial's target, so the API answering it is
    # a switch and nothing failed, and the local model was never handed the ask — the line says
    # that rather than "Last failure" (§16, §20 R13).
    assert answer["skipped"] == [
        ["Since PPMA started: {n} went through routing.", {"n": 2}],
        ["The local model was not asked for {n} of them.", {"n": 2}],
        ["{n} switched to the other engine.", {"n": 2}],
        ["The local model was not asked: the text is longer than one message shows.", {}],
    ]
    # The case no reason list could report: a filter dropped the local leg and the API then failed,
    # so the reason recorded is the failure. The skip is still true and is still counted.
    assert answer["filtered_failure"] == [
        ["Since PPMA started: {n} went through routing.", {"n": 1}],
        ["The local model was not asked for {n} of them.", {"n": 1}],
        ["{n} got no answer from either engine.", {"n": 1}],
        ["Last failure: returned an error.", {}],
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to check the counts' lines")
def test_the_first_line_counts_asks_and_not_answers() -> None:
    """#773 §16: an ask nobody answered is still one that went through routing.

    ``record`` files every routed ask under exactly one of ``answered_local``, ``answered_api`` and
    ``failed``, so ``asks`` is those three added up. The line that counts them therefore cannot say
    "replies answered": with one answer and one ask that got none it would report two replies, and
    the sentence below it would report no answer for one of the same two asks.
    """
    module = (ASSET / "preference.js").as_uri()
    script = f"""
      const dial = await import({json.dumps(module)});
      const render = (counts) => dial.activityItems(counts)
        .map((item) => Object.entries(item.vars).reduce(
          (line, pair) => line.split("{{" + pair[0] + "}}").join(String(pair[1])), item.key));
      console.log(JSON.stringify({{
        mixed: render({{ asks: 2, answered_local: 1, failed: 1, reasons: {{ error: 1 }},
          last_reason: "error" }}),
        one: render({{ asks: 1, answered_api: 1 }}),
        unanswered: render({{ asks: 1, failed: 1, last_reason: "error" }}),
      }}));
    """
    answer = _run_node(script)
    # Two asks, one answered: the first line says two, and a later line says one got no answer.
    # Both are true of the same set, which is what every "of them" below refers to.
    assert answer["mixed"] == [
        "Since PPMA started: 2 went through routing.",
        "The local model answered 1 of them.",
        "1 got no answer from either engine.",
        "Last failure: returned an error.",
    ]
    # Count before verb, so one ask needs no plural noun to disagree with it.
    assert answer["one"] == ["Since PPMA started: 1 went through routing."]
    # Nothing of this ask was answered, and no line here says it was.
    assert answer["unanswered"] == [
        "Since PPMA started: 1 went through routing.",
        "1 got no answer from either engine.",
        "Last failure: returned an error.",
    ]
    assert not any("answered" in line for line in answer["unanswered"])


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
      const skipped = localCard(view, {{ diagnostics: {{
        asks: 2, first_local: 2, answered_api: 2, switched: 2, failed: 0,
        reasons: {{ "too-large": 2 }}, last_reason: "too-large",
      }} }});
      const block = (card) => {{
        const node = walk(card).find((item) => "data-routing-activity" in item.attrs);
        return node ? text(node) : null;
      }};
      console.log(JSON.stringify({{
        shown: block(counting), quiet: block(quiet), unread: block(unread),
        skipped: block(skipped),
      }}));
    """
    answer = _run_node(script)
    assert answer["shown"] == (
        "What PPMA did Since PPMA started: 3 went through routing. "
        "The local model answered 2 of them. "
        "2 switched to the other engine. "
        "Last failure: was not cleared to answer."
    )
    assert answer["quiet"] is None
    assert answer["unread"] is None
    # The card itself must read the filter sentence as a decision, not as a failure: this is the
    # line an owner sees when the ask was too big for the local window and the API answered it,
    # with no engine broken anywhere in the story.
    assert answer["skipped"] == (
        "What PPMA did Since PPMA started: 2 went through routing. "
        "2 switched to the other engine. "
        "The local model was not asked: the ask is bigger than the window it reads."
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to read the reason's words")
def test_every_switch_reason_has_words_and_only_a_failure_is_called_one() -> None:
    """#773 §16: all nine reasons are worded, in the two buckets the counters already keep."""
    module = (ASSET / "preference.js").as_uri()
    script = f"""
      const dial = await import({json.dumps(module)});
      const names = [...Object.keys(dial.FAILURE_WORDS), ...Object.keys(dial.FILTER_WORDS)];
      console.log(JSON.stringify({{
        failures: Object.keys(dial.FAILURE_WORDS).sort(),
        filters: Object.keys(dial.FILTER_WORDS).sort(),
        sentences: Object.fromEntries(names.map((name) => [name, dial.reasonSentence(name)])),
      }}));
    """
    answer = _run_node(script)
    # The port is the list to keep up with: a tenth reason added there fails here, not in the card.
    assert set(answer["failures"]) | set(answer["filters"]) == set(get_args(SwitchReason))
    # §16's own split — five transport causes, four step-2 filters — and no name in both buckets.
    assert answer["failures"] == ["error", "not-cleared", "out-of-time", "timeout", "unreachable"]
    assert answer["filters"] == ["no-media", "text-dropped", "too-large", "too-slow"]
    for name, sentence in answer["sentences"].items():
        assert sentence.endswith("."), name
        # A filter is a decision taken before anything is sent, so only a failure may say so.
        assert sentence.startswith("Last failure: ") == (name in answer["failures"]), name
    # No machine spelling reaches the owner: the four filter names are hyphenated and never appear
    # as themselves in any sentence, their own included ("was too long for the local model" was).
    for sentence in answer["sentences"].values():
        assert not any(name in sentence for name in answer["filters"]), sentence
    # Nine reasons, nine sentences: two that read alike would hide one of them behind the other.
    assert len(set(answer["sentences"].values())) == 9


def test_the_skipped_local_model_is_explained_in_chinese() -> None:
    """#946: the four filter sentences are translated, and the failure wording of one is gone."""
    zh = (ASSET / "i18n" / "zh.js").read_text(encoding="utf-8")
    pairs = [
        (
            "The local model was not asked: the ask is bigger than the window it reads.",
            "没有交给本地模型：这条问题超过了它能读入的窗口。",  # noqa: RUF001
        ),
        (
            "The local model was not asked: it does not read this kind of file.",
            "没有交给本地模型：这种文件它读不了。",  # noqa: RUF001
        ),
        (
            "The local model was not asked: its own answers take longer than one attempt.",
            "没有交给本地模型：它自己的回答比一次尝试能等的时间还长。",  # noqa: RUF001
        ),
        (
            "The local model was not asked: the text is longer than one message shows.",
            "没有交给本地模型：文本比一条消息能显示的更长。",  # noqa: RUF001
        ),
    ]
    for key, value in pairs:
        assert f'"{key}": "{value}"' in zh, key
    # `too-large` used to be worded as a failure here; a filter is not one, so that entry is gone
    # rather than left beside the sentence that replaced it.
    assert "Last failure: was too long for the local model to read whole." not in zh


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
        '"自本次启动以来，路由处理了 {n} 条。"',  # noqa: RUF001
        '"其中 {n} 条由本地模型回答。"',
        '"其中 {n} 条没有交给本地模型。"',
        # Nothing here says "after a failure": a switch the counters record may be a filter that
        # kept the local model from being asked at all, and that is not a failure (§16).
        '"有 {n} 条由另一个模型回答。"',
        '"有 {n} 条两个模型都没能回答。"',
        # The fullwidth punctuation is the wording, not a typo.
        "最近一次失败：没有及时回答。",  # noqa: RUF001
        "最近一次失败：时间用尽。",  # noqa: RUF001
    ):
        assert text in zh, text


# ------------------------------------------------- the optional install (#773 §8.2, §8.4, §8.5)

TWO_CANDIDATES: dict[str, Any] = {
    "snapshot": {
        "snapshot_id": "snap-1",
        "platform": "darwin",
        "machine": "arm64",
        "cpu_count": 12,
    },
    "catalog_revision": "2026-10-23.2",
    "candidates": [
        {
            "catalog_id": "llama32-3b",
            "label": "lightweight",
            "model": "llama3.2:3b",
            "digest": None,
            "download_bytes": 2 * 1024**3,
            "memory_bytes": 4 * 1024**3,
            "context_tokens": 131_072,
            "tier": "lightweight",
            "evidence": "unprofiled",
            "reason": "",
        },
        {
            "catalog_id": "qwen3-8b",
            "label": "stronger",
            "model": "qwen3:8b",
            "digest": f"sha256:{'500a1f06' * 8}",
            "download_bytes": 5_225_388_164,
            "memory_bytes": 9 * 1024**3,
            "context_tokens": 40_960,
            "tier": "stronger",
            "evidence": "unprofiled",
            "reason": "",
        },
    ],
    "api_only": False,
    "note": None,
}


def _job(**changes: Any) -> dict[str, Any]:
    """One install record as PPMA answers it, with only the field under test changed."""
    job: dict[str, Any] = {
        "schema_version": 1,
        "job_id": "job-1",
        "idempotency_key": "key-1",
        "catalog_id": "qwen3-8b",
        "model": "qwen3:8b",
        "digest": f"sha256:{'500a1f06' * 8}",
        "snapshot_id": "snap-1",
        "catalog_revision": "2026-10-23.2",
        "install_volume": "/data",
        "phase": "downloading",
        "completed_bytes": 2_000_000_000,
        "total_bytes": 5_225_388_164,
        "advertised_context_tokens": None,
        "probe_seconds": None,
        "profile": None,
        "error": None,
        "error_detail": None,
        "created_at": "2026-10-24T00:00:00Z",
        "updated_at": "2026-10-24T00:00:00Z",
    }
    return {**job, **changes}


VIEW = """
  const view = {
    settings: { enabled: true, strictness: 100 },
    local: { deployment_mode: "none", status: "not_installed" },
    api_ready: true,
  };
"""


def test_the_model_page_offers_the_install_flow() -> None:
    """#773 §8.4, §8.5: candidates, one job, and the two actions a job actually has."""
    local = (ASSET / "local.js").read_text(encoding="utf-8")
    for text in (
        '"Choose a local model"',
        '"data-local-model-select"',
        '"data-local-install"',
        '"data-install-candidate"',
        '"data-install-start"',
        '"data-install-job"',
        '"data-install-progress"',
        '"Download and check"',
        '"Stop the download"',
        '"Continue"',
        '"data-install-attach"',
        '"Install and enable"',
    ):
        assert text in local, text
    client = (ASSET / "client.js").read_text(encoding="utf-8")
    for path in (
        "/_local/routing/local/candidates",
        "/_local/routing/local/install",
        "/cancel`",
        "/resume`",
        "/attach`",
    ):
        assert path in client, path
    model = (ASSET / "model.js").read_text(encoding="utf-8")
    # The page owns the polling: the POST answers a job, and the record is the progress.
    assert "localInstall.start(" in model
    assert "localInstall.job(" in model
    assert "watchInstall()" in model
    assert "INSTALL_POLL_MS" in model
    # A record that stopped answering ends the poll: a page must not keep a stale percentage.
    assert "clearInterval(installTimer)" in model


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_a_candidate_is_a_name_with_its_cost_not_a_recommendation() -> None:
    """§8.2: the numbers are the publisher's, and nothing here was measured on this machine."""
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      {VIEW}
      const candidates = {json.dumps(TWO_CANDIDATES)};
      const cards = candidates.candidates.map(candidate =>
        localCard(view, {{ candidates, selectedModel: candidate.model }}));
      const nodes = cards.flatMap(card => walk(card));
      const rows = nodes.filter((node) => "data-install-candidate" in node.attrs);
      const starts = nodes.filter((node) => "data-install-start" in node.attrs);
      console.log(JSON.stringify({{
        rows: rows.map((node) => text(node)),
        ids: rows.map((node) => node.attrs["data-install-candidate"]),
        disabled: starts.map((node) => "disabled" in node.attrs),
      }}));
    """
    answer = _run_node(script)
    assert answer["ids"] == ["llama32-3b", "qwen3-8b"]
    assert answer["rows"] == [
        # An unpinned digest is stated, not offered: the install would refuse this candidate.
        "Lightweight · llama3.2:3b About 2 GB to download. "
        "The publisher suggests 4 GB of memory. Not tried on this machine yet. "
        "This build has not pinned that download, so PPMA cannot install it yet. "
        "Download and check",
        "Stronger · qwen3:8b About 4.9 GB to download. The publisher suggests 9 GB of memory. "
        "Not tried on this machine yet. Download and check",
    ]
    assert answer["disabled"] == [True, False]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_a_measured_footprint_replaces_the_publishers_figure() -> None:
    """D05: the file size is not the footprint, so the peak the trial would take is what is said."""
    module = (ASSET / "local.js").as_uri()
    priced = json.loads(json.dumps(TWO_CANDIDATES))
    # llama3.2:3b at the 8192-token trial window: weights + 0.875 GiB of cache + buffers.
    priced["candidates"][0]["trial_peak"] = {
        "version": "peak@1",
        "context_tokens": 8192,
        "slots": 1,
        "weights_bytes": 2 * 1024**3,
        "kv_bytes": 939_524_096,
        "runtime_bytes": 512 * 1024**2,
        "slot_bytes": 256 * 1024**2,
        "total_bytes": 3_764_223_653,
    }
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      {VIEW}
      const candidates = {json.dumps(priced)};
      const cards = candidates.candidates.map(candidate =>
        localCard(view, {{ candidates, selectedModel: candidate.model }}));
      const nodes = cards.flatMap(card => walk(card));
      const rows = nodes.filter((node) => "data-install-candidate" in node.attrs);
      console.log(JSON.stringify({{ rows: rows.map((node) => text(node)) }}));
    """
    rows = _run_node(script)["rows"]
    assert rows == [
        "Lightweight · llama3.2:3b About 2 GB to download. "
        "Needs about 3.5 GB of memory at 8192 tokens. Not tried on this machine yet. "
        "This build has not pinned that download, so PPMA cannot install it yet. "
        "Download and check",
        # No geometry means no estimate: the publisher's figure is still the honest sentence.
        "Stronger · qwen3:8b About 4.9 GB to download. The publisher suggests 9 GB of memory. "
        "Not tried on this machine yet. Download and check",
    ]
    # The sentence is a sentence, not a hard-coded English one: the Chinese catalog holds it.
    zh = (ASSET / "i18n" / "zh.js").read_text(encoding="utf-8")
    assert '"在 {context} tokens 的窗口下约需 {peak} 内存。"' in zh


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_a_running_install_says_its_phase_and_its_bytes() -> None:
    """§8.4, §8.5: a download with a total and one without are two different honest answers."""
    module = (ASSET / "local.js").as_uri()
    jobs = {
        "counted": _job(),
        "unknownTotal": _job(completed_bytes=1_200_000_000, total_bytes=None),
        "paused": _job(phase="paused", resume_phase="downloading"),
    }
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      {VIEW}
      const shown = (job) => {{
        const card = localCard(view, {{ candidates: {json.dumps(TWO_CANDIDATES)}, job }});
        const nodes = walk(card);
        const block = nodes.find((node) => "data-install-job" in node.attrs);
        const bar = nodes.find((node) => "data-install-progress" in node.attrs);
        const actions = nodes.filter((node) => ["data-install-cancel", "data-install-resume"]
          .some((key) => key in node.attrs));
        return {{
          text: text(block),
          bar: bar ? [bar.attrs["aria-valuenow"], bar.attrs["style:--fill"]] : null,
          actions: actions.map((node) => node.attrs["data-install-cancel"] !== undefined
            ? "cancel" : "resume"),
        }};
      }};
      const jobs = {json.dumps(jobs)};
      console.log(JSON.stringify(Object.fromEntries(
        Object.entries(jobs).map(([key, job]) => [key, shown(job)]),
      )));
    """
    answer = _run_node(script)
    counted = answer["counted"]
    assert counted["text"] == (
        "qwen3:8b · Downloading the model 1.9 GB of 4.9 GB downloaded (38%). Stop the download"
    )
    assert counted["bar"] == ["38", "38%"]
    assert counted["actions"] == ["cancel"]
    # A manifest without a size leaves the card saying what landed, not drawing a bar of nothing.
    unknown = answer["unknownTotal"]
    assert unknown["text"] == (
        "qwen3:8b · Downloading the model 1.1 GB downloaded so far. Stop the download"
    )
    assert unknown["bar"] is None
    # Paused is not running: the one action left is to go on.
    paused = answer["paused"]
    assert paused["text"] == "qwen3:8b · Paused Continue"
    assert paused["actions"] == ["resume"]


# The view as it looks once this model is the local engine (§8.5's last step has happened).
ATTACHED_VIEW = """
  const attachedView = {
    settings: { enabled: true, strictness: 100 },
    local: { deployment_mode: "external", model: "qwen3:8b", base_url: "http://127.0.0.1:11434" },
    api_ready: true,
  };
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_a_finished_install_does_not_claim_to_be_in_use() -> None:
    """§8.4, §8.5: "downloaded" is not "in use", and a failure names one bounded reason."""
    module = (ASSET / "local.js").as_uri()
    jobs = {
        "ready": _job(phase="ready_unprofiled", probe_seconds=4.21),
        "failed": _job(
            phase="failed", error="verify-failed", error_detail="The digest does not match."
        ),
        "unknownError": _job(phase="failed", error="something-new"),
        "stopped": _job(phase="cancelled", error="cancelled"),
    }
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      {VIEW}
      {ATTACHED_VIEW}
      const shown = (job, shownView = view) => {{
        const card = localCard(shownView, {{ candidates: {json.dumps(TWO_CANDIDATES)}, job }});
        const nodes = walk(card);
        const block = nodes.find((node) => "data-install-job" in node.attrs);
        return {{
          text: text(block),
          buttons: nodes.filter((node) => ["data-install-cancel", "data-install-resume"]
            .some((key) => key in node.attrs)).length,
          attach: nodes.filter((node) => "data-install-attach" in node.attrs)
            .map((node) => text(node)),
        }};
      }};
      const jobs = {json.dumps(jobs)};
      console.log(JSON.stringify({{
        ...Object.fromEntries(Object.entries(jobs).map(([key, job]) => [key, shown(job)])),
        attached: shown(jobs.ready, attachedView),
      }}));
    """
    answer = _run_node(script)
    # The one lie this card could tell: that a downloaded model answers the owner's questions.
    assert answer["ready"]["text"] == (
        "qwen3:8b · Downloaded and checked It answered the test question in 4.2 s. "
        "It is not attached to routing yet, so answers still come from your saved preference."
    )
    # Not in use yet, and the one action that would make it so is named for what it does.
    assert answer["ready"]["buttons"] == 0
    assert answer["ready"]["attach"] == ["Use this model"]
    # Once it is the local engine the row says so and offers nothing: the step is not repeatable.
    assert answer["attached"]["text"] == (
        "qwen3:8b · Downloaded and checked It answered the test question in 4.2 s. "
        "This is your local engine."
    )
    assert answer["attached"]["attach"] == []
    assert answer["failed"]["text"] == (
        "qwen3:8b · Did not finish What was downloaded does not match the manifest. "
        "The digest does not match."
    )
    # A reason this build does not know is named as PPMA's own, never hidden.
    assert answer["unknownError"]["text"] == "qwen3:8b · Did not finish It did not finish."
    assert answer["stopped"]["text"] == "qwen3:8b · Stopped You stopped it."


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_an_installed_model_is_still_offered_after_the_page_is_reopened() -> None:
    """§8.5: a finished job leaves the poll but not the card, so its last step stays reachable.

    The page keeps a *walking* job in view and lets a terminal one go, which is right: a failure
    from last week is not today's state. But "downloaded" is not "in use", so a job that ended at
    ``ready_unprofiled`` still owes the owner one press. If the card only ever drew the job it was
    watching, reopening PPMA would leave a checked model with no way to become the local engine:
    the install would look finished and do nothing.
    """
    module = (ASSET / "local.js").as_uri()
    installed = _job(phase="ready_unprofiled", probe_seconds=4.21)
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const viewOf = (model) => ({{
        settings: {{ enabled: true, strictness: 100 }},
        local: {{ deployment_mode: "external", model }},
        api_ready: true,
      }});
      const installed = {json.dumps(installed)};
      const shown = (model) => {{
        // No job at all: the page was reopened after the install finished, so nothing is walked.
        const card = localCard(viewOf(model), {{
          candidates: {json.dumps(TWO_CANDIDATES)},
          installs: [installed],
          selectedModel: "qwen3:8b",
        }});
        const nodes = walk(card);
        const row = nodes.find((node) => "data-install-job" in node.attrs);
        return {{
          options: nodes.filter((node) => node.tagName === "option").map((node) => text(node)),
          row: row ? text(row) : null,
          attach: nodes.filter((node) => "data-install-attach" in node.attrs)
            .map((node) => text(node)),
          offer: nodes.filter((node) => "data-install-start" in node.attrs).length,
        }};
      }};
      console.log(JSON.stringify({{
        elsewhere: shown("custom:local"),
        itself: shown("qwen3:8b"),
      }}));
    """
    answer = _run_node(script)

    # The record is matched to the candidate by its digest, and only that match says "Installed":
    # a tag is not evidence, so a changed digest would leave the owner no step to take.
    assert answer["elsewhere"]["options"] == [
        "llama3.2:3b · Not installed",
        "qwen3:8b · Installed",
        "custom:local · Current",
    ]
    # The row survives the reload: it is drawn from the record, not from the job being watched.
    assert answer["elsewhere"]["row"] == (
        "qwen3:8b · Downloaded and checked It answered the test question in 4.2 s. "
        "It is not attached to routing yet, so answers still come from your saved preference."
    )
    # One press is what is left, and it is offered once — not beside a second download.
    assert answer["elsewhere"]["attach"] == ["Use this model"]
    assert answer["elsewhere"]["offer"] == 0
    # Once the model is the local engine the same reload offers nothing: the step is done (§8.5).
    assert answer["itself"]["attach"] == []
    assert answer["itself"]["row"] == (
        "qwen3:8b · Downloaded and checked It answered the test question in 4.2 s. "
        "This is your local engine."
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_a_paused_download_stays_visible_while_another_model_is_current() -> None:
    """§8.5: a download that stopped is unfinished work, not the state of one model's card.

    ``watchedInstall`` keeps a paused job in the poll on purpose: that phase stopped without
    ending, so it is the one thing on this page that still owes the owner a press. But the card
    only ever drew the job it was watching, or one whose model happened to be the selected one,
    so reopening PPMA with another model current left a paused download with no row and no
    "Continue": the bytes stayed on disk and the page offered no way to go on with them. A
    stopped download is not last week's failure — it has a next step, so it is drawn as one.
    """
    module = (ASSET / "local.js").as_uri()
    paused = _job(phase="paused", completed_bytes=2_000_000_000)
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const viewOf = (model) => ({{
        settings: {{ enabled: true, strictness: 100 }},
        local: {{ deployment_mode: "external", model }},
        api_ready: true,
      }});
      const paused = {json.dumps(paused)};
      const shown = (model) => {{
        // The page was reopened: ``watchedInstall`` seeds the job from the records, and it keeps a
        // paused one — that phase stopped without ending, so the poll has something to go on with.
        const card = localCard(viewOf(model), {{
          candidates: {json.dumps(TWO_CANDIDATES)},
          installs: [paused],
          selectedModel: model,
          job: paused,
        }});
        const nodes = walk(card);
        const row = nodes.find((node) => "data-install-job" in node.attrs);
        return {{
          row: row ? text(row) : null,
          resume: nodes.filter((node) => "data-install-resume" in node.attrs)
            .map((node) => text(node)),
          cancel: nodes.filter((node) => "data-install-cancel" in node.attrs).length,
          attach: nodes.filter((node) => "data-install-attach" in node.attrs).length,
        }};
      }};
      console.log(JSON.stringify({{
        elsewhere: shown("custom:local"),
        itself: shown("qwen3:8b"),
      }}));
    """
    answer = _run_node(script)

    # Another model is current, and the paused download is still on the page with its one action.
    assert answer["elsewhere"]["row"] is not None, "a paused download must not vanish"
    assert answer["elsewhere"]["row"].startswith("qwen3:8b · Paused")
    assert answer["elsewhere"]["resume"] == ["Continue"]
    # Nothing is running, so nothing offers to stop it, and half a model is never attached.
    assert answer["elsewhere"]["cancel"] == 0
    assert answer["elsewhere"]["attach"] == 0
    # Drawn for its own model the record reads the same: the row is the record, not the view.
    assert answer["itself"]["row"] == answer["elsewhere"]["row"]
    assert answer["itself"]["resume"] == ["Continue"]


def _check(kind: str, outcome: str = "answered", **changes: Any) -> dict[str, Any]:
    """One check of the install test as the job record carries it."""
    check: dict[str, Any] = {
        "check": kind,
        "cold": False,
        "outcome": outcome,
        "seconds": 0.4,
        "prompt_tokens": None,
        "output_tokens": None,
        "stopped_at_token_cap": None,
        "detail": None,
    }
    return {**check, **changes}


HEALTHY_CHECKS = (
    _check("text", cold=True, prompt_tokens=32, output_tokens=2),
    _check("text", prompt_tokens=32, output_tokens=2),
    _check("json", prompt_tokens=48, output_tokens=12),
    _check("truncation", prompt_tokens=40, output_tokens=16, stopped_at_token_cap=True),
    _check("window", prompt_tokens=1141, output_tokens=1),
)


def _profile(*checks: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """A benchmark profile as the job record carries it, healthy unless a check says otherwise."""
    profile: dict[str, Any] = {
        "checks": list(checks or HEALTHY_CHECKS),
        "verdict": "ready",
        "memory": "none_observed",
        "cold_seconds": 1.13,
        "warm_seconds": 0.21,
        "advice": None,
    }
    return {**profile, **changes}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_the_card_says_what_the_install_test_found() -> None:
    """§8.4, D13: the profile is shown as measurements and a verdict, never as a quality score."""
    module = (ASSET / "local.js").as_uri()
    jobs = {
        "ready": _job(phase="ready_unprofiled", probe_seconds=1.13, profile=_profile()),
        "advertised": _job(
            phase="ready_unprofiled",
            probe_seconds=1.13,
            advertised_context_tokens=8192,
            profile=_profile(),
        ),
        "slow": _job(
            phase="ready_unprofiled",
            probe_seconds=1.13,
            profile=_profile(warm_seconds=15.5, verdict="slow"),
        ),
        "limited": _job(
            phase="ready_unprofiled",
            probe_seconds=1.13,
            profile=_profile(
                _check("text", cold=True, prompt_tokens=32, output_tokens=2),
                _check("text", prompt_tokens=32, output_tokens=2),
                _check("json", "refused", prompt_tokens=48, output_tokens=12),
                _check("truncation", "unproven", prompt_tokens=40, output_tokens=16),
                _check("window", prompt_tokens=1141, output_tokens=1),
                verdict="limited",
            ),
        ),
        "stoppedAfterFailing": _job(
            phase="failed",
            error="benchmark-failed",
            error_detail="The JSON check did not pass.",
            profile=_profile(_check("text", "failed"), verdict="unsuitable", advice="Too slow."),
        ),
    }
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      {VIEW}
      const jobs = {json.dumps(jobs)};
      const shown = (job) => {{
        const card = localCard(view, {{ candidates: {json.dumps(TWO_CANDIDATES)}, job }});
        return text(walk(card).find((node) => "data-install-job" in node.attrs));
      }};
      console.log(JSON.stringify(Object.fromEntries(
        Object.entries(jobs).map(([key, job]) => [key, shown(job)]),
      )));
    """
    answer = _run_node(script)
    # The warm number is the one a reply can afford; the cold one is shown as the probe line.
    assert answer["ready"] == (
        "qwen3:8b · Downloaded and checked It answered the test question in 1.1 s. "
        "A second answer, with the model already loaded, took 0.2 s. "
        "The long-input test read about 1141 tokens. It works on this machine. "
        "It is not attached to routing yet, so answers still come from your saved preference."
    )
    # What the publisher advertises is shown next to what the check actually read.
    assert "read about 1141 tokens; the publisher advertises 8192." in answer["advertised"]
    # Slow is a recommendation, and the sentence that recommends also refuses to download for you.
    assert answer["slow"] == (
        "qwen3:8b · Downloaded and checked It answered the test question in 1.1 s. "
        "A second answer, with the model already loaded, took 15.5 s. "
        "The long-input test read about 1141 tokens. "
        "It works, but a warm answer is slow here. "
        "A lighter model would answer sooner. PPMA downloads another one only if you choose it. "
        "It is not attached to routing yet, so answers still come from your saved preference."
    )
    # A check that did not pass says which one and why; "unproven" is never shown as a pass.
    assert answer["limited"] == (
        "qwen3:8b · Downloaded and checked It answered the test question in 1.1 s. "
        "A second answer, with the model already loaded, took 0.2 s. "
        "The long-input test read about 1141 tokens. It did not return a JSON object. "
        "This service does not say whether an answer was cut off. "
        "It works, but not for every question. "
        "Another model may suit this machine better. "
        "PPMA downloads one only if you choose it. "
        "It is not attached to routing yet, so answers still come from your saved preference."
    )
    # A job that failed says why once: the checks that did complete still show, and the run gets no
    # verdict on top of the reason it stopped.
    assert answer["stoppedAfterFailing"] == (
        "qwen3:8b · Did not finish "
        "A second answer, with the model already loaded, took 0.2 s. "
        "The test on this machine failed. The JSON check did not pass."
    )
    assert "Too slow." not in answer["stoppedAfterFailing"]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to read a job's numbers")
def test_the_install_arithmetic_reads_only_what_a_job_has() -> None:
    """Sizes, percentages and phases: pure, so a job's numbers are checked without a page."""
    module = (ASSET / "preference.js").as_uri()
    script = f"""
      const rules = await import({json.dumps(module)});
      const sizes = [0, 1023, 1024, 1536, 2 * 1024 ** 3, 5225388164, 12.5 * 1024 ** 3]
        .map((bytes) => rules.installSize(bytes));
      console.log(JSON.stringify({{
        sizes,
        missing: [rules.installSize(-1), rules.installSize("12"), rules.installSize(null)],
        percents: [
          rules.installPercent({{ completed_bytes: 50, total_bytes: 100 }}),
          rules.installPercent({{ completed_bytes: 200, total_bytes: 100 }}),
          rules.installPercent({{ completed_bytes: 5, total_bytes: 0 }}),
          rules.installPercent({{ completed_bytes: 5 }}),
          rules.installPercent({{ completed_bytes: "7", total_bytes: 100 }}),
          rules.installPercent(null),
        ],
        running: rules.INSTALL_WALKING.map((phase) => rules.installRunning(phase)),
        done: ["ready_unprofiled", "cancelled", "failed", "paused", undefined]
          .map((phase) => rules.installRunning(phase)),
        resumable: ["paused", "downloading", undefined]
          .map((phase) => rules.installResumable(phase)),
        watched: [
          rules.watchedInstall([{{ phase: "ready_unprofiled" }}, {{ phase: "failed" }}]),
          rules.watchedInstall([{{ phase: "ready_unprofiled" }}, {{ phase: "paused" }}]),
          rules.watchedInstall([]),
          rules.watchedInstall(null),
        ],
      }}));
    """
    answer = _run_node(script)
    assert answer["sizes"] == ["0 B", "1023 B", "1 KB", "1.5 KB", "2 GB", "4.9 GB", "13 GB"]
    assert answer["missing"] == [None, None, None]
    # Null is not zero: an unknown total is shown as bytes, never as 0%.
    assert answer["percents"] == [50, 100, None, None, 7, None]
    assert answer["running"] == [True] * 5
    assert answer["done"] == [False] * 5
    assert answer["resumable"] == [True, False, False]
    # Only a job PPMA is still walking or paused in is worth reopening the page for.
    assert answer["watched"] == [None, {"phase": "paused"}, None, None]


def test_the_install_block_speaks_the_owners_language() -> None:
    """#946: the install's phases, its reasons and its two actions are in the 简体中文 catalog."""
    zh = (ASSET / "i18n" / "zh.js").read_text(encoding="utf-8")
    for text in (
        '"添加本地模型"',
        '"轻量"',
        '"更强"',
        '"下载并检查"',
        '"停止下载"',
        '"继续"',
        '"下载模型"',
        '"已下载并检查"',
        '"已暂停"',
        # The fullwidth punctuation is the wording, not a typo.
        "此版本还没有固定该下载的校验值，因此暂时无法安装。",  # noqa: RUF001
        "它还没有接入路由，回答仍按你保存的偏好进行。",  # noqa: RUF001
        # The test's own lines: the verdict is a recommendation, and it says PPMA will not fetch.
        '"问它几个测试问题"',
        '"它能在这台机器上运行。"',
        '"它能运行，但这里的正常回答较慢。"',  # noqa: RUF001
        "更轻的模型会回答得更快。除非你选择，PPMA 不会自动下载另一个模型。",  # noqa: RUF001
        "这个服务不会说明回答是否被截断。",
    ):
        assert text in zh, text


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_a_stopped_local_runtime_offers_one_way_to_start_it_again() -> None:
    """§8.1: PPMA started this engine before, so only PPMA's own engine gets the button."""
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const started = [];
      const card = (local) => localCard({{
        settings: {{ enabled: true, strictness: 0 }},
        local,
        api_ready: true,
      }}, {{ onStart: () => started.push(true) }});
      const stopped = card({{
        deployment_mode: "managed",
        status: "stopped",
        model: "qwen3:4b",
        detail: "PPMA started this runtime before, but could not start it again.",
      }});
      const nodes = walk(stopped);
      const button = nodes.find((node) => "data-local-start" in node.attrs);
      button.events.click[0]();
      const offered = (view) =>
        walk(card(view)).some((node) => "data-local-start" in node.attrs);
      console.log(JSON.stringify({{
        label: text(button),
        started,
        working: offered({{ deployment_mode: "managed", status: "works", model: "qwen3:4b" }}),
        // An engine the owner runs is never started by PPMA, so a click there would do nothing.
        external: offered({{ deployment_mode: "external", status: "stopped", model: "qwen3:4b" }}),
        none: offered({{ deployment_mode: "none", status: "not_installed" }}),
      }}));
    """
    answer = _run_node(script)
    assert answer["label"] == "Start it again"
    assert answer["started"] == [True]
    assert answer["working"] is False
    assert answer["external"] is False
    assert answer["none"] is False


def test_the_restart_button_reaches_the_start_route() -> None:
    """The one button on a stopped engine posts the start route, not a probe or a re-save."""
    model = (ASSET / "model.js").read_text(encoding="utf-8")
    assert "onStart: startLocal" in model
    assert "localInstall.startLocal()" in model
    client = (ASSET / "client.js").read_text(encoding="utf-8")
    assert '"/_local/routing/local/start"' in client
    zh = (ASSET / "i18n" / "zh.js").read_text(encoding="utf-8")
    assert '"Start it again": "重新启动"' in zh


def test_the_delete_button_reaches_the_delete_route() -> None:
    """The second click sends one DELETE to the model route, and the card says what happened."""
    model = (ASSET / "model.js").read_text(encoding="utf-8")
    assert "onDelete: deleteModel" in model
    assert "onDeleteAsk: askDelete" in model
    assert "localInstall.deleteModel()" in model
    client = (ASSET / "client.js").read_text(encoding="utf-8")
    assert 'call("DELETE", "/_local/routing/local/model")' in client
    zh = (ASSET / "i18n" / "zh.js").read_text(encoding="utf-8")
    assert '"Delete it for good": "永久删除"' in zh
    assert '"Keep it": "保留"' in zh


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_deleting_the_model_takes_two_clicks_and_says_what_it_costs() -> None:
    """§8.2: deleting is permanent, so the first click only asks and the second one does it."""
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const asked = [];
      const deleted = [];
      const kept = [];
      const card = (local, options = {{}}) => localCard({{
        settings: {{ enabled: true, strictness: 0 }},
        local,
        api_ready: true,
      }}, {{
        onDeleteAsk: () => asked.push(true),
        onDelete: () => deleted.push(true),
        onDeleteKeep: () => kept.push(true),
        ...options,
      }});
      const installed = {{
        deployment_mode: "managed",
        status: "works",
        model: "qwen3:8b",
        installed_model: "qwen3:8b",
        removable: true,
        reclaimable_bytes: 4.9 * 1024 ** 3,
      }};
      const nodes = walk(card(installed));
      const button = nodes.find((node) => "data-local-delete" in node.attrs);
      button.events.click[0]();
      const armed = walk(card(installed, {{ confirmDelete: true }}));
      const confirm = armed.find((node) => "data-local-delete-confirm" in node.attrs);
      const keep = armed.find((node) => "data-local-delete-keep" in node.attrs);
      confirm.events.click[0]();
      keep.events.click[0]();
      const foreign = walk(card({{
        ...installed,
        removable: false,
      }}));
      console.log(JSON.stringify({{
        label: text(button),
        asked,
        deleted,
        kept,
        // The armed step names the consequence instead of asking the same question twice.
        confirmLabel: text(confirm),
        keepLabel: text(keep),
        armedOffersFirst: armed.some((node) => "data-local-delete" in node.attrs),
        // An unavailable action gets no redundant ownership block or warning.
        foreignButton: foreign.some((node) => "data-local-delete" in node.attrs),
        foreignNote: foreign.some((node) => "data-local-foreign" in node.attrs),
        foreignBlock: foreign.some((node) => "data-local-removable" in node.attrs),
        // Nothing installed means no row at all.
        empty: walk(card({{ deployment_mode: "none", status: "not_installed" }}))
          .some((node) => "data-local-removable" in node.attrs),
      }}));
    """
    answer = _run_node(script)
    assert answer["label"] == "Delete the model (4.9 GB)"
    assert answer["asked"] == [True]
    assert answer["deleted"] == [True]
    assert answer["kept"] == [True]
    assert answer["confirmLabel"] == "Delete it for good"
    assert answer["keepLabel"] == "Keep it"
    # The armed step replaces the first button rather than adding a second way to delete.
    assert answer["armedOffersFirst"] is False
    assert answer["foreignButton"] is False
    assert answer["foreignNote"] is False
    assert answer["foreignBlock"] is False
    assert answer["empty"] is False


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_the_card_says_when_no_api_engine_can_answer() -> None:
    """§16's connection state: with no API engine saved, the card says why nothing answers.

    Every other test of this card passes ``api_ready: true``, so the one branch that tells the
    owner why PPMA is silent had never been rendered - and §16 asks the diagnostics to report the
    connection state, which on this card means exactly this sentence. Both halves are asked,
    because a hint shown on every card would satisfy the first one on its own and would be wrong in
    the case that matters: a working install being told it cannot answer.
    """
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const seen = (view) => {{
        const node = walk(localCard(view, {{}})).find((item) => "data-api-missing" in item.attrs);
        return node ? text(node) : null;
      }};
      const base = {{
        settings: {{ enabled: true, strictness: 0 }},
        local: {{ deployment_mode: "none", status: "not_installed" }},
      }};
      console.log(JSON.stringify({{
        missing: seen({{ ...base, api_ready: false }}),
        ready: seen({{ ...base, api_ready: true }}),
      }}));
    """
    answer = _run_node(script)
    assert answer["missing"] == (
        "No API engine is configured, so PPMA cannot answer until you save one above."
    ), "an install with no API engine is told what is wrong and what to do"
    assert answer["ready"] is None, "a connected install is not told it cannot answer"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to render the card")
def test_a_preference_saved_by_an_older_ppma_is_shown_and_can_be_saved_again() -> None:
    """§16's install state: a preference written by an older PPMA says so, and saves its meaning.

    The note is not decoration. It is the only place the owner is told that the number in front of
    them has been read in today's meaning rather than the one it was saved with, and the button
    beside it is what makes that reading durable. What the button must save is today's meaning and
    nothing else: an empty change. A button that sent the position the stale number happens to sit
    at would rewrite a preference nobody chose, which is the defect this test is here to keep out.
    """
    module = (ASSET / "local.js").as_uri()
    script = f"""
      {STUB}
      const {{ localCard }} = await import({json.dumps(module)});
      const changes = [];
      const base = {{
        settings: {{ enabled: true, strictness: 20 }},
        local: {{ deployment_mode: "none", status: "not_installed" }},
        api_ready: true,
      }};
      const nodes = walk(localCard({{ ...base, migration_required: true }},
        {{ onChange: (change) => changes.push(change) }}));
      const note = nodes.find((node) => "data-routing-migration" in node.attrs);
      const save = nodes.find((node) => "data-routing-save" in node.attrs);
      save.events.click[0]();
      const quiet = walk(localCard(base, {{}}))
        .find((node) => "data-routing-migration" in node.attrs);
      console.log(JSON.stringify({{
        note: text(note),
        label: text(save),
        disabled: save.attrs.disabled ?? false,
        changes,
        quiet: quiet ? text(quiet) : null,
      }}));
    """
    answer = _run_node(script)
    assert "Saved by an older PPMA." in answer["note"]
    assert "The preference is shown in today's meaning." in answer["note"]
    assert answer["label"] == "Save this preference"
    assert answer["disabled"] is False, "nothing is in flight, so the one way out is offered"
    assert answer["changes"] == [{}], (
        "the button saves today's meaning, not the position the stale number sits at"
    )
    assert answer["quiet"] is None, "a preference in today's shape is not shown a note"
