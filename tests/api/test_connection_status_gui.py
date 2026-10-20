"""The overall connection light counts only the areas PPMA has checked (#531)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

CLIENT = Path(__file__).resolve().parents[2] / "src/ppma/api/gui_assets/js/client.js"

SCRIPT = r"""
globalThis.Node = class {};
globalThis.document = {};
globalThis.window = { location: { search: "" } };
const { connection, sources } = await import(__CLIENT__);
const set = (area, mode, reason) => { sources[area] = { mode, reason }; };
const out = {};
out.fresh = connection(sources).label;
set("timezone", "live", null);
out.oneProbed = connection(sources).label; // core areas not answered yet
for (const a of ["engines", "apps", "feed", "timezone", "memory", "work"]) set(a, "live", null);
out.allLive = connection(sources).label; // imports, flow, ... never opened: unchecked
set("feed", "preview", "PPMA is not reachable");
out.oneBroken = connection(sources).label;
for (const a of Object.keys(sources)) set(a, "preview", "PPMA is not reachable");
out.noneLive = connection(sources).label;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node for GUI interactions")
def test_connected_when_every_checked_area_is_live() -> None:
    script = SCRIPT.replace("__CLIENT__", json.dumps(CLIENT.as_uri()))
    run = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert json.loads(run.stdout) == {
        "fresh": "Preview",
        "oneProbed": "Preview",
        "allLive": "Connected",
        "oneBroken": "Partly connected",
        "noneLive": "Preview",
    }
