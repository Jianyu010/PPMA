"""#1137: the home orbit's moving dots follow real traffic, not the clock.

One dot travels out to an app when PPMA issues it a command, one travels back when an event
from it is recorded, and a link with nothing happening shows none. Runs ``orbit.js`` in node
(skipped without node), like ``test_apps_page.py``.
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS


def test_the_poll_key_carries_the_traffic_stamps() -> None:
    """A poll that cannot see new stamps cannot fire dots: they belong in the dedupe key."""
    source = (ASSETS / "js" / "orbit.js").read_text(encoding="utf-8")
    assert "l.last_event_at ?? null, l.last_command_at ?? null" in source


SCRIPT = """
globalThis.window = { location: { search: "" } };
const { traffic, travel } = await import(__ORBIT__);
console.log(JSON.stringify([
  traffic(undefined, { event: "e1", command: "c1" }),
  traffic({ event: "e1", command: "c1" }, { event: "e1", command: "c1" }),
  traffic({ event: null, command: null }, { event: "e1", command: null }),
  traffic({ event: null, command: null }, { event: "e1", command: "c1" }),
  traffic({ event: "e1", command: null }, { event: "e1", command: "c1" }),
  [travel(0.1, 0.9, 0, "out"), travel(0.1, 0.9, 1, "out")],
  [travel(0.1, 0.9, 0, "in"), travel(0.1, 0.9, 1, "in")],
]));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_dot_fires_once_per_new_stamp_and_travels_its_direction() -> None:
    script = SCRIPT.replace("__ORBIT__", json.dumps((ASSETS / "js" / "orbit.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    parsed = json.loads(result.stdout)
    assert parsed[:5] == [
        [],  # first sight is history: no dot, whenever it happened
        [],  # nothing new: the line stays still
        ["in"],  # an event arrived: the dot travels app -> PPMA
        ["in", "out"],  # both directions moved
        ["out"],  # only a command was issued: the dot travels PPMA -> app
    ]
    assert parsed[5] == pytest.approx([0.1, 0.9])  # "out": PPMA (startAt) -> the app (endAt)
    assert parsed[6] == pytest.approx([0.9, 0.1])  # "in": the app -> PPMA
