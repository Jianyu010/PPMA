"""#530: the home card for what PPMA set aside (``blocks.js``), in node with a stubbed ``fetch``.

While an engine is still not cleared for a label it refused, the card says so; once it is
cleared, the card offers to read the refused import again (skipped without node).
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
const calls = [];
const cleared = __CLEARED__;
const recent = [{ at: "2026-10-17T16:23:33Z", task: "ingest.gate", engine: "claude_code",
  level: "cloud", missing: ["personal"] }];
const job = { import_id: "01M54MKM4TANVHAQE6QXAE257B", file_name: "diet-history.json",
  status: "done", detail: "0 things PPMA now holds from it; 1 part(s) could not be read",
  can_read_again: true, created_at: "2026-10-17T09:55:36Z" };
globalThis.fetch = async (path, init) => {
  calls.push({ path, method: init.method });
  let body = [];
  if (path === "/_local/status?space=me") body = { flow: { refused: { total: 1, recent } } };
  else if (path === "/_local/engines") body = [
    { slot: "main", kind: "claude-code", trust: "cloud", cleared, trust_source: "owner" },
    { slot: "system1", kind: null }];
  else if (path === "/_local/imports" && init.method === "GET") body = [job];
  else if (path.endsWith("/again")) body = { ...job, import_id: "01M55AZ0JDHWARFKEW5X680F76" };
  return new Response(JSON.stringify(body), { status: path.endsWith("/again") ? 202 : 200 });
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderBlocks } = await import(__BLOCKS__);
const root = new TestNode("root");
let opened = 0;
const stop = renderBlocks(root, { openPrivacy: () => { opened += 1; } });
for (let i = 0; i < 6; i++) await settle();
const before = root.textContent;
const button = (label) => root.flatten().find((n) => n.tag === "button"
  && n.textContent === label);
button("Choose what it may see")?.events.click();
button("Read again")?.events.click();
for (let i = 0; i < 8; i++) await settle();
stop();
console.log(JSON.stringify({ before, after: root.textContent, opened,
  again: calls.filter((c) => c.path.endsWith("/again")).map((c) => c.method + " " + c.path) }));
"""
)


def _run(cleared: list[str]) -> dict[str, object]:
    script = (
        SCRIPT.replace("__CLEARED__", json.dumps(cleared))
        .replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
        .replace("__BLOCKS__", json.dumps((ASSETS / "js" / "blocks.js").as_uri()))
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
    seen: dict[str, object] = json.loads(result.stdout)
    return seen


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_an_engine_still_not_cleared_shows_what_was_set_aside() -> None:
    seen = _run([])
    before = str(seen["before"])
    assert "PPMA set some things aside" in before
    assert "Your main agent may not see personal details" in before
    assert "Read again" not in before
    assert seen["opened"] == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_once_cleared_the_card_offers_to_read_the_import_again() -> None:
    seen = _run(["financial", "health", "personal"])
    assert "set some things aside" not in str(seen["before"])
    assert "Read this import again?" in str(seen["before"])
    assert seen["again"] == ["POST /_local/imports/01M54MKM4TANVHAQE6QXAE257B/again"]
    assert "Reading diet-history.json again" in str(seen["after"])
