"""#1137: the home orbit's moving dots follow real traffic, not the clock.

One dot travels out to an app when PPMA issues it a command, one travels back when an event
from it is recorded, and a link with nothing happening shows none — including during a degraded
ledger read, whose stamp-less card is "unknown", not "no traffic" (PR review F1). Runs
``orbit.js`` in node (skipped without node), like ``test_apps_page.py``.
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


def test_a_stale_refresh_cannot_draw() -> None:
    """Only the newest poll's answer may draw (#1137 review F2).

    ``refresh`` runs on a timer and on ``ppma:apps-changed`` with no lock, so two can be in
    flight at once; an older answer landing after a newer one would regress the stamps (a dot
    for a message already shown, then a second when the next poll re-advances them) and could
    briefly mark a just-linked app leaving. A sequence token makes the stale answer a no-op.
    """
    source = (ASSETS / "js" / "orbit.js").read_text(encoding="utf-8")
    assert "const mine = ++seq;" in source
    assert "if (mine !== seq) return;" in source


SCRIPT = """
globalThis.window = { location: { search: "" } };
const { traffic, travel, knownStamps } = await import(__ORBIT__);
console.log(JSON.stringify([
  traffic(undefined, { event: "e1", command: "c1" }),
  traffic({ event: "e1", command: "c1" }, { event: "e1", command: "c1" }),
  traffic({ event: "e1", command: "c1" }, { event: "e2", command: "c1" }),
  traffic({ event: "e1", command: "c1" }, { event: "e1", command: "c2" }),
  traffic({ event: "e1", command: "c1" }, { event: null, command: null }),
  traffic({ event: "e1", command: "c1" }, { event: "e2", command: "c2" }),
  knownStamps({ event: null, command: null }),
  knownStamps({ event: "e1", command: null }),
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
    assert parsed[:6] == [
        [],  # first sight is history: no dot, whenever it happened
        [],  # nothing new: the line stays still
        ["in"],  # a newer event from the app: the dot travels app -> PPMA
        ["out"],  # a newer command to it: the dot travels PPMA -> app
        [],  # a degraded poll lost the stamps: it stands for no traffic (F1)
        ["in", "out"],  # both directions moved
    ]
    # A stamp-less poll is "unknown", not "no traffic": the last known stamps stand, so the
    # recovered read is a quiet no-op instead of a burst of dots for history (F1).
    assert parsed[6] is None
    assert parsed[7] == {"event": "e1", "command": None}
    assert parsed[8] == pytest.approx([0.1, 0.9])  # "out": PPMA (startAt) -> the app (endAt)
    assert parsed[9] == pytest.approx([0.9, 0.1])  # "in": the app -> PPMA
