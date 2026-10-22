"""The Privacy card "What PPMA may change": calendars by account, off by default, owner-set."""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS
from tests.api.test_privacy import PAGE

HEAD = PAGE.split("const calls = [];")[0]
SCRIPT = (
    HEAD
    + r"""
const calls = [];
const targets = [
  { id: "c1", title: "Xiaohuolong008", group: "Gmail", allowed: false, pinned: false },
  { id: "c2", title: "LZ_Meetings", group: "Gmail", allowed: false, pinned: false },
  { id: "c3", title: "Home", group: "iCloud", allowed: false, pinned: false },
];
globalThis.fetch = async (path, init) => {
  calls.push({ path, method: init.method, body: init.body ?? null });
  let body = null;
  if (path === "/v0/spaces/me/flow")
    body = { space: "me", clearances: [], labels: [], pending: [] };
  else if (path === "/_local/flow/event-types")
    body = [{ app: "eventkit", app_name: "Calendar (Mac)", type: "eventkit.event_added",
      description: "An event.", declared: "personal" }];
  else if (path === "/_local/engines") body = [];
  else if (path === "/v0/spaces/me/write-scope")
    body = { space: "me", apps: [{ app: "eventkit", targets }] };
  else if (path.startsWith("/v0/spaces/me/write-scope/eventkit/targets/")) {
    const id = decodeURIComponent(path.split("/").pop());
    const target = targets.find((t) => t.id === id);
    target.allowed = JSON.parse(init.body).allowed;
    target.pinned = true;
    body = target;
  }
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
const boxes = () => root.flatten().filter((n) => n.tag === "input" && n.attrs.type === "checkbox"
  && (n.attrs["aria-label"] ?? "").startsWith("Let PPMA change"));
const before = { text: text(), checked: boxes().map((n) => n.attrs.checked !== undefined) };
await boxes()[1].events.change({ target: { checked: true } });
await settle(); await settle();
console.log(JSON.stringify({
  before, calls,
  after: { text: text(), checked: boxes().map((n) => n.attrs.checked !== undefined) },
}));
"""
)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_calendars_are_listed_by_account_off_and_the_owner_switches_one_on() -> None:
    client, privacy = ((ASSETS / "js" / name).as_uri() for name in ("client.js", "privacy.js"))
    script = SCRIPT.replace("__CLIENT__", json.dumps(client)).replace(
        "__PRIVACY__", json.dumps(privacy)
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
    text = seen["before"]["text"]
    assert "What PPMA may change" in text
    assert all(name in text for name in ("Gmail", "iCloud", "Xiaohuolong008", "LZ_Meetings"))
    assert seen["before"]["checked"] == [False, False, False]  # off by default
    puts = [c for c in seen["calls"] if c["method"] == "PUT"]
    assert [(c["path"], json.loads(c["body"])) for c in puts] == [
        ("/v0/spaces/me/write-scope/eventkit/targets/c2", {"allowed": True})
    ]
    assert seen["after"]["checked"] == [False, True, False]
    assert "PPMA may now change events in LZ_Meetings." in seen["after"]["text"]
