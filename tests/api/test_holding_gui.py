"""Link your apps shows how PPMA appears in each app and pins take_open as the owner (#735)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ASSETS = Path(__file__).resolve().parents[2] / "src/ppma/api/gui_assets/js"

SCRIPT = r"""
globalThis.Node = class {};
globalThis.document = {};
globalThis.window = { location: { search: "" } };
const sent = [];
let serving = true;
globalThis.fetch = async (url, options) => {
  sent.push([options.method, url, options.headers.Authorization ?? null, options.body ?? null]);
  if (!serving) return new Response("{}", { status: 404 });
  if (options.method === "PUT") {
    const { take_open } = JSON.parse(options.body);
    return new Response(JSON.stringify({ app: "code", take_open, pinned: true,
      set_at: "2026-10-19T08:00:00Z", acts_as: "own_account" }), { status: 200 });
  }
  return new Response(JSON.stringify({ space: "me", default_take_open: true,
    apps: [{ app: "code", take_open: true, pinned: false, set_at: null,
             acts_as: "own_account" }] }),
    { status: 200 });
};
const client = await import(__CLIENT__);
client.setSetupToken("owner-test");
const policy = await client.holding.get();
const pinned = await client.holding.setTakeOpen("code", false);
const liveMode = client.sources.holding.mode;

// A PPMA without the routes: the read falls back to preview, and a pin sends nothing.
serving = false;
await client.holding.get();
let refused = null;
try { await client.holding.setTakeOpen("code", true); } catch (error) { refused = error.status; }
console.log(JSON.stringify({ policy, pinned, liveMode, sent, refused,
  previewMode: client.sources.holding.mode }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_the_policy_is_read_and_pinned_as_the_owner_and_preview_saves_nothing() -> None:
    script = SCRIPT.replace("__CLIENT__", json.dumps((ASSETS / "client.js").as_uri()))
    run = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    result = json.loads(run.stdout)
    assert result["liveMode"] == "live"
    assert result["policy"]["apps"][0]["acts_as"] == "own_account"
    assert result["pinned"]["pinned"] is True
    assert result["pinned"]["take_open"] is False
    assert result["sent"][:2] == [
        ["GET", "/v0/spaces/me/holding", "Bearer owner-test", None],
        ["PUT", "/v0/spaces/me/holding/code", "Bearer owner-test", '{"take_open":false}'],
    ]
    assert result["previewMode"] == "preview"
    assert result["refused"] == 503
    # The refused pin only re-probes the read; it never sends a PUT to a preview.
    assert all(method == "GET" for method, *_ in result["sent"][2:])


def test_the_detail_names_both_identities_and_both_policies() -> None:
    source = (ASSETS / "apps.js").read_text()
    for text in (
        "PPMA acts as you",
        "PPMA acts as its own account",
        "Take open work",
        "Only what I hand over",
    ):
        assert text in source
