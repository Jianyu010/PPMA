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


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_active_plans_are_work_at_hand_and_finished_plans_are_work_done() -> None:
    """#781: the Commander's plans join the work sections; only active plans are at hand."""
    script = SCRIPT.replace(
        'else if (path === "/v0/spaces/me/dispatches") body = { dispatches };',
        'else if (path === "/v0/spaces/me/dispatches") body = { dispatches };\n'
        '  else if (path === "/v0/spaces/me/plans") body = { items: plans };',
    ).replace(
        "const dispatches = [",
        f"const plans = {json.dumps(PLANS)};\nconst dispatches = [",
    )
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
    _, _, at_hand, done = json.loads(result.stdout)
    for text in ("Race on Saturday", "Did the easy run land?", "Due", "Planned"):
        assert text in at_hand, text
    for text in ("Taper week", "Done"):
        assert text in done, text
    assert "Race on Saturday" not in done
    assert "Taper week" not in at_hand


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_work_at_hand_is_empty_only_without_plans_and_running_dispatches() -> None:
    """#781: an active plan keeps *Work at hand* from reading empty with no dispatch running."""
    script = SCRIPT.replace(
        'else if (path === "/v0/spaces/me/dispatches") body = { dispatches };',
        'else if (path === "/v0/spaces/me/dispatches") body = { dispatches: [] };\n'
        '  else if (path === "/v0/spaces/me/plans") body = { items: plans };',
    ).replace(
        "const dispatches = [",
        f"const plans = {json.dumps(PLANS)};\nconst dispatches = [",
    )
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
    _, _, at_hand, done = json.loads(result.stdout)
    assert "Race on Saturday" in at_hand
    assert "Nothing in progress." not in at_hand
    assert "Taper week" in done
