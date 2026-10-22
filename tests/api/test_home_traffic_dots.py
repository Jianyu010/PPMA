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


def test_a_refresh_in_flight_is_not_started_again() -> None:
    """A poll slower than the interval must not starve the orbit (#1137 review F7).

    The 2.5s timer starts a refresh whether or not one is already running; since an answer is
    discarded whenever a newer refresh started, a ``/_local/apps`` slower than the interval
    would always answer stale and the orbit would never draw at all. The guard remembers the
    request instead and replays it when the running one finishes; the sequence guard stays
    for genuinely superseded answers.
    """
    source = (ASSETS / "js" / "orbit.js").read_text(encoding="utf-8")
    assert "if (inflight) { again = true; return; }" in source
    assert "inflight = false;" in source


def test_a_refresh_asked_for_while_one_runs_is_replayed() -> None:
    """A ``ppma:apps-changed`` during a poll is coalesced, not lost (#1137 review F8).

    The event exists to redraw the orbit at once after a link or unlink; dropping it because
    a poll happens to be in flight would leave the home stale until the next tick. The
    request is remembered and replayed when the running refresh finishes.
    """
    source = (ASSETS / "js" / "orbit.js").read_text(encoding="utf-8")
    assert "if (inflight) { again = true; return; }" in source
    assert "if (again) { again = false; refresh(); }" in source


def test_a_request_that_never_answers_cannot_stop_polling() -> None:
    """A hung ``/_local/apps`` must not latch the guard for the session (#1137 review F9).

    The in-flight guard is released only when the request settles, so one that never settles
    would stop every later poll. Each poll is bounded by an abort timeout, and the next tick
    reads again — with the signal threaded through the client, as the engines reads do.
    """
    source = (ASSETS / "js" / "orbit.js").read_text(encoding="utf-8")
    assert "AbortSignal.timeout?.(" in source


def test_a_card_without_known_traffic_fires_no_dots() -> None:
    """Dots fire only from a card whose stamps the ledger vouches for (#1137 review F5).

    The firing rule and the baseline rule must agree about "unknown": a card the projection
    never touched may carry stamp-shaped data (a bridge that starts sending them, a cached
    overlay), and animating it would show traffic no one vouched for.
    """
    source = (ASSETS / "js" / "orbit.js").read_text(encoding="utf-8")
    assert "if (link.traffic_known && !still)" in source


def test_a_stale_refresh_cannot_draw() -> None:
    """Only the newest poll's answer may draw (#1137 review F2, F4).

    ``refresh`` runs on a timer and on ``ppma:apps-changed`` with no lock, so two can be in
    flight at once; an older answer landing after a newer one would regress the stamps (a dot
    for a message already shown, then a second when the next poll re-advances them) and could
    briefly mark a just-linked app leaving. A sequence token makes the stale answer a no-op —
    on the success path and on the failure path alike, where a stale rejection would otherwise
    flip a still-loading home to its empty state.
    """
    source = (ASSETS / "js" / "orbit.js").read_text(encoding="utf-8")
    assert "const mine = ++seq;" in source
    assert source.count("if (mine !== seq) return;") == 2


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
  traffic({ event: null, command: null }, { event: "e1", command: null }),
  knownStamps(
    { traffic_known: false, last_event_at: null, last_command_at: null },
    { event: "e1", command: "c1" },
  ),
  knownStamps({ traffic_known: true, last_event_at: null, last_command_at: null }, undefined),
  knownStamps({ traffic_known: true, last_event_at: "e1", last_command_at: null }, undefined),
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
    assert parsed[:7] == [
        [],  # first sight is history: no dot, whenever it happened
        [],  # nothing new: the line stays still
        ["in"],  # a newer event from the app: the dot travels app -> PPMA
        ["out"],  # a newer command to it: the dot travels PPMA -> app
        [],  # a degraded poll lost the stamps: it stands for no traffic (F1)
        ["in", "out"],  # both directions moved
        ["in"],  # a quiet app's first message is a delta, not first sight (F3)
    ]
    # A card the projection never touched is "unknown", not "no traffic": the last known
    # stamps stand. A known card's stamps are the truth even when null, which seeds the
    # baseline so a quiet app's first message still fires its dot (F1, F3).
    assert parsed[7] == {"event": "e1", "command": "c1"}
    assert parsed[8] == {"event": None, "command": None}
    assert parsed[9] == {"event": "e1", "command": None}
    assert parsed[10] == pytest.approx([0.1, 0.9])  # "out": PPMA (startAt) -> the app (endAt)
    assert parsed[11] == pytest.approx([0.9, 0.1])  # "in": the app -> PPMA
