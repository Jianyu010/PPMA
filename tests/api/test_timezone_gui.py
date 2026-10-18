"""The PPMA app reports the browser's zone on load and shows times in a pinned zone (#668)."""

import json
import os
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
globalThis.fetch = async (url, options) => {
  sent.push([options.method, url, options.body ?? null]);
  const body = { zone: "Europe/London", source: "pinned", detected: "Asia/Shanghai",
                 detected_at: null, pinned: "Europe/London", pinned_at: null };
  return new Response(JSON.stringify(body), { status: 200 });
};
const client = await import(__CLIENT__);
client.setSetupToken("owner-test");
const { reportZone } = await import(__ZONE__);
const dom = await import(__DOM__);
await reportZone();
const at = "2026-10-18T11:56:00Z";
const options = dom.inZone({ hour: "2-digit", minute: "2-digit" });
const shown = new Date(at).toLocaleString("en-GB", options);
console.log(JSON.stringify({ sent, shown, browser: dom.browserZone() }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_load_reports_the_browser_zone_and_a_pin_sets_the_display_zone() -> None:
    script = (
        SCRIPT.replace("__CLIENT__", json.dumps((ASSETS / "client.js").as_uri()))
        .replace("__ZONE__", json.dumps((ASSETS / "timezone.js").as_uri()))
        .replace("__DOM__", json.dumps((ASSETS / "dom.js").as_uri()))
    )
    run = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        env={**os.environ, "TZ": "Asia/Shanghai"},
        check=True,
        timeout=30,
    )
    result = json.loads(run.stdout)
    assert result["browser"] == "Asia/Shanghai"
    assert result["sent"] == [["POST", "/_local/timezone/detected", '{"zone":"Asia/Shanghai"}']]
    assert result["shown"] == "12:56"  # Europe/London in October is UTC+1
