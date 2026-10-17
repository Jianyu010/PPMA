"""#480 point 4: *What PPMA knows* sorts about_me statements and dispatches into its sections.

Runs ``knows.js`` in node against a stubbed ``fetch`` (skipped without node).
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS
from tests.api.test_privacy import PAGE

SCRIPT = (
    PAGE.split("const calls = [];")[0]
    + """
const statements = [
  { id: "a", text: "Vegetarian.", confidence: 1, origin: "user", editable: false,
    updated_at: "2026-10-17T08:00:00Z" },
  { id: "b", text: "Race on Saturday.", confidence: 0.9, origin: "app", editable: false,
    updated_at: "2026-10-17T08:00:00Z" },
  { id: "c", text: "Sleeps badly after late meetings.", confidence: 0.7, origin: "inferred",
    editable: false, updated_at: "2026-10-17T08:00:00Z" },
];
const dispatches = [
  { dispatch_id: "d1", status: "running", title: "Find a slot", created_at: "2026-10-17T08:00:00Z",
    updated_at: "2026-10-17T08:00:00Z" },
  { dispatch_id: "d2", status: "completed", title: "Draft a taper",
    created_at: "2026-10-17T08:00:00Z", updated_at: "2026-10-17T09:00:00Z",
    summary: "Sent to Workout." },
];
globalThis.fetch = async (path) => {
  let body = null;
  if (path === "/v0/spaces/me/memory/views") body = { views: [{ view: "about_me", version: 3 }] };
  else if (path === "/v0/spaces/me/memory/views/about_me")
    body = { view: "about_me", version: 3, statements };
  else if (path === "/v0/spaces/me/dispatches") body = { dispatches };
  return new Response(JSON.stringify(body), { status: 200 });
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderKnows } = await import(__KNOWS__);
const root = new TestNode("root");
renderKnows(root);
for (let i = 0; i < 5; i++) await settle();
const sections = root.flatten().filter((n) => n.tag === "section")
  .map((s) => s.textContent);
console.log(JSON.stringify(sections));
"""
)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_statements_and_work_land_in_their_sections() -> None:
    script = SCRIPT.replace(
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
    told, learned, at_hand, done = json.loads(result.stdout)
    assert "Vegetarian." in told
    assert "Race on Saturday." not in told
    for text in ("Race on Saturday.", "From your apps", "Sleeps badly", "Noticed"):
        assert text in learned
    for text in ("Find a slot", "Working on it"):
        assert text in at_hand
    for text in ("Draft a taper", "Sent to Workout."):
        assert text in done


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_missing_dispatch_route_does_not_hide_live_statements() -> None:
    """Review F1: the two reads have their own live/preview areas."""
    script = SCRIPT.replace(
        'else if (path === "/v0/spaces/me/dispatches") body = { dispatches };',
        'else if (path === "/v0/spaces/me/dispatches")\n'
        '    return new Response("{}", { status: 404 });',
    )
    script = script.replace(
        "__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri())
    ).replace("__KNOWS__", json.dumps((ASSETS / "js" / "knows.js").as_uri()))
    script = script.replace(
        "console.log(JSON.stringify(sections));",
        "console.log(JSON.stringify([root.textContent, ...sections]));",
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
    page, told, *_ = json.loads(result.stdout)
    assert "Vegetarian." in told
    assert "sample content" not in page
    assert "Work isn't shown" in page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_failing_dispatch_read_keeps_the_statements() -> None:
    """Review F3: one read failing with a real error never discards the other's data."""
    script = SCRIPT.replace(
        'else if (path === "/v0/spaces/me/dispatches") body = { dispatches };',
        'else if (path === "/v0/spaces/me/dispatches")\n'
        '    return new Response(JSON.stringify({ detail: "store down" }), { status: 500 });',
    )
    script = script.replace(
        "__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri())
    ).replace("__KNOWS__", json.dumps((ASSETS / "js" / "knows.js").as_uri()))
    script = script.replace(
        "console.log(JSON.stringify(sections));",
        "console.log(JSON.stringify([root.textContent, ...sections]));",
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
    page, told, *_ = json.loads(result.stdout)
    assert "Vegetarian." in told
    assert "store down" in page
