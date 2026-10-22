"""#433: the app's Privacy area — the manifests' event types, and the page's owner calls.

The route test runs the default path with the fake agent. The page test runs ``privacy.js`` in
node against a stubbed ``fetch`` (skipped without node).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ppma.api.gui import ASSETS
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_flow_policy import _manifest


@pytest.mark.anyio
async def test_event_types_list_every_manifests_events_with_their_declared_label(
    tmp_path: Path,
) -> None:
    async with v0.v0_backend(tmp_path, FakeAgent(clock=v0.utcnow)) as app:
        await v0.register(app, _manifest("diet", "diet.meal_logged", "health"))
        await v0.register(app, _manifest("calendar", "calendar.block_added", None))
        response = await helpers.request(
            app, "GET", "/_local/flow/event-types", headers=helpers.AUTH
        )
        assert response.status == 200, response.body
        assert response.json() == [
            {
                "app": "calendar",
                "app_name": "Calendar",
                "type": "calendar.block_added",
                "description": "An event.",
                "declared": None,
            },
            {
                "app": "diet",
                "app_name": "Diet",
                "type": "diet.meal_logged",
                "description": "An event.",
                "declared": "health",
            },
        ]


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
const calls = [];
const policy = {
  space: "me", clearances: [], labels: [],
  pending: [{ label: "health", target: "calendar", first_held_at: "2026-10-17T08:00:00Z",
    last_held_at: "2026-10-17T09:00:00Z", held: 2, example: "calendar.add_block" },
    { label: "financial", target: "calendar", first_held_at: "2026-10-17T08:00:00Z",
    last_held_at: "2026-10-17T09:30:00Z", held: 1, example: "calendar.add_block" }],
};
const engine = { slot: "main", kind: "claude-code", model: null, status: "works",
  trust: "cloud", cleared: [], trust_source: "default" };
globalThis.fetch = async (path, init) => {
  calls.push({ path, method: init.method, body: init.body ?? null,
    bearer: init.headers.Authorization ?? null });
  let body = null;
  if (path === "/v0/spaces/me/flow") body = policy;
  else if (path === "/_local/flow/event-types")
    body = [{ app: "calendar", app_name: "Calendar", type: "calendar.block_added",
      description: "A block.", declared: null }];
  else if (path === "/_local/engines") body = [engine, { slot: "system1", kind: null }];
  else if (path === "/_local/filters") body = { space: "me", filters: [] };
  else if (path.startsWith("/v0/spaces/me/flow/clearances/")) {
    policy.pending = [];
    body = { label: "health", target: "calendar", level: "full", set_at: "2026-10-17T10:00:00Z" };
  } else if (path === "/_local/engines/main/trust")
    body = { ...engine, trust: "local", cleared: ["financial", "health", "personal"],
      trust_source: "owner" };
  return new Response(JSON.stringify(body), { status: 200 });
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderPrivacy } = await import(__PRIVACY__);
const root = new TestNode("root");
renderPrivacy(root);
await settle(); await settle();
const text = () => root.textContent;
const button = (label) => root.flatten().find((n) => n.tag === "button" && n.textContent === label);
const filtered = text().includes("What PPMA holds back")
  && text().includes("Nothing is held back.");
const asked = text().includes(
  "Let PPMA use your health and financial information when acting in Calendar?")
  && text().includes("calendar.add_block") && !text().includes("Allow health details");
await button("Allow all").events.click();
await settle(); await settle();
const answered = text().includes(
  "PPMA may now use your health and financial information when acting in Calendar.");
const trust = root.flatten().find((n) => n.tag === "select"
  && n.children.some((o) => o.attrs && o.attrs.value === "approved-cloud"));
await trust.events.change({ target: { value: "local" } });
const save = root.flatten().filter((n) => n.tag === "button" && n.textContent === "Save").pop();
await save.events.click();
await settle();
console.log(JSON.stringify({ asked, answered, calls, filtered,
  saved: text().includes("Main agent: local, may see financial, health, personal.") }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_page_asks_pending_flows_once_and_pins_engine_trust_as_the_owner() -> None:
    script = PAGE.replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri())).replace(
        "__PRIVACY__", json.dumps((ASSETS / "js" / "privacy.js").as_uri())
    )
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
    assert seen["asked"], seen
    assert seen["filtered"], "Privacy shows what PPMA holds back (#1149)"
    assert seen["answered"], seen
    assert seen["saved"], seen
    writes = [(c["method"], c["path"], c["body"]) for c in seen["calls"] if c["method"] != "GET"]
    assert writes == [
        ("PUT", "/v0/spaces/me/flow/clearances/health/calendar", '{"level":"full"}'),
        ("PUT", "/v0/spaces/me/flow/clearances/financial/calendar", '{"level":"full"}'),
        (
            "PUT",
            "/_local/engines/main/trust",
            '{"trust":"local","cleared":["financial","health","personal"]}',
        ),
    ]
    assert {c["bearer"] for c in seen["calls"]} == {"Bearer owner-token"}


def _run_page(fetch_body: str) -> str:
    """Render the page with ``fetch_body`` as the stub fetch; return the rendered text."""
    prelude = PAGE.split("const calls = [];")[0]
    script = (
        prelude
        + "globalThis.fetch = async (path) => {\n"
        + fetch_body
        + "\n};\n"
        + """const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderPrivacy } = await import(__PRIVACY__);
const root = new TestNode("root");
renderPrivacy(root);
await settle(); await settle();
console.log(JSON.stringify(root.textContent));
"""
    )
    script = script.replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
    script = script.replace("__PRIVACY__", json.dumps((ASSETS / "js" / "privacy.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    text = json.loads(result.stdout)
    assert isinstance(text, str)
    return text


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_page_shows_a_label_it_does_not_know_as_its_value() -> None:
    text = _run_page(
        """
  let body = [];
  if (path === "/v0/spaces/me/flow") body = { space: "me", pending: [], labels: [],
    clearances: [{ label: "biometric", target: "calendar", level: "full",
      set_at: "2026-10-17T10:00:00Z" }] };
  return new Response(JSON.stringify(body), { status: 200 });"""
    )
    assert "Biometric" in text


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_page_shows_why_it_could_not_read_the_policy() -> None:
    text = _run_page(
        """
  if (path === "/v0/spaces/me/flow")
    return new Response(JSON.stringify({ detail: "store down" }),
      { status: 500 });
  return new Response("[]", { status: 200 });"""
    )
    assert "Reading your privacy settings" not in text
    assert "store down" in text, text


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_warning_names_only_the_undeclared_events_of_a_partly_labelled_app() -> None:
    """Review F4: an app is named whole only when none of its event types is labelled."""
    text = _run_page(
        """
  let body = [];
  if (path === "/v0/spaces/me/flow") body = { space: "me", pending: [], labels: [],
    clearances: [] };
  else if (path === "/_local/flow/event-types") body = [
    { app: "calendar", app_name: "Calendar", type: "calendar.event_added",
      description: "A block.", declared: null },
    { app: "workout", app_name: "Workout", type: "workout.session_recorded",
      description: "A run.", declared: "health" },
    { app: "workout", app_name: "Workout", type: "workout.plan_set",
      description: "A plan.", declared: null }];
  return new Response(JSON.stringify(body), { status: 200 });"""
    )
    assert "Calendar and some events of Workout don't say how sensitive they are" in text


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_kept_pin_is_shown_and_keep_pins_it_as_it_is() -> None:
    """#789: after a provider switch the page says the choice was kept; Keep confirms it."""
    script = (
        PAGE.replace(
            'trust: "cloud", cleared: [], trust_source: "default" };',
            'trust: "local", cleared: ["health"], trust_source: "owner",\n'
            '  trust_kept_from: "codex" };',
        )
        .split("const asked =")[0]
        .replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
        .replace("__PRIVACY__", json.dumps((ASSETS / "js" / "privacy.js").as_uri()))
        + """const shown = text().includes("You switched from codex")
  && text().includes("local, may see health");
await button("Keep").events.click();
await settle();
console.log(JSON.stringify({ shown, calls }));
"""
    )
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
    assert seen["shown"], seen
    writes = [(c["path"], c["body"]) for c in seen["calls"] if c["method"] == "PUT"]
    assert writes == [("/_local/engines/main/trust", '{"trust":"local","cleared":["health"]}')]
