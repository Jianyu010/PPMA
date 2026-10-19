"""The PPMA app's proactivity dial reads the setting and sends the stop the owner picks (#820)."""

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
const live = __LIVE__;
globalThis.fetch = async (url, options) => {
  sent.push([options.method, url, options.body ?? null]);
  if (!live) return new Response("", { status: 404 });
  const body = { value: 0.25, level: "quiet", pinned: true, set_at: null, levels: [],
                 window_days: 7,
                 counts: { asks: 1, notifications: 0, actions: 0, missions: 0, held: 2 } };
  return new Response(JSON.stringify(body), { status: 200 });
};
const client = await import(__CLIENT__);
client.setSetupToken("owner-test");
const read = await client.proactivity.get();
let error = null;
let set = null;
try {
  set = await client.proactivity.set(0.25);
} catch (exc) {
  error = exc.message;
}
console.log(JSON.stringify({ sent, read, set, error, mode: client.sources.proactivity.mode }));
"""


def _run(live: bool) -> dict[str, object]:
    script = SCRIPT.replace("__CLIENT__", json.dumps((ASSETS / "client.js").as_uri())).replace(
        "__LIVE__", "true" if live else "false"
    )
    run = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return dict(json.loads(run.stdout))


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_the_dial_reads_then_sends_the_chosen_stop() -> None:
    result = _run(live=True)
    assert result["mode"] == "live"
    assert result["sent"] == [
        ["GET", "/_local/proactivity", None],
        ["PUT", "/_local/proactivity", '{"value":0.25}'],
    ]
    assert result["set"]["level"] == "quiet"  # type: ignore[index]  # JSON from node


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_preview_shows_balanced_and_sends_nothing() -> None:
    result = _run(live=False)
    assert result["mode"] == "preview"
    assert result["read"]["level"] == "balanced"  # type: ignore[index]  # JSON from node
    assert "nothing was saved" in str(result["error"])
    assert [method for method, *_ in result["sent"]] == ["GET", "GET"]  # type: ignore[attr-defined]  # JSON
