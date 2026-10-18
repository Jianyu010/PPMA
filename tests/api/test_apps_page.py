"""#478: the app picker names apps in plain words; linking by address is for developers.

Runs ``apps.js`` in node (skipped without node).
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS

SCRIPT = """
globalThis.window = { location: { search: "" } };
const { plainDescription } = await import(__APPS__);
console.log(JSON.stringify([
  plainDescription("calendar.event_added, calendar.reminder_fired"),
  plainDescription("Meals and calorie targets (health suite)."),
]));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_list_of_event_types_reads_as_plain_words() -> None:
    script = SCRIPT.replace("__APPS__", json.dumps((ASSETS / "js" / "apps.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        "Tells PPMA when: event added, reminder fired.",
        "Meals and calorie targets (health suite).",
    ]


WATCH_SCRIPT = """
globalThis.window = { location: { search: "" } };
const { afterRead, canRemove, stillWatched, LOST_AFTER_MS } = await import(__APPS__);
const url = "https://accounts.google.com/x";
const waiting = { app: "gcal", state: "waiting", account: "personal", url };
const connected = { app: "gmail", state: "connected", account: "personal" };
const out = {};

// A sign-in under way: failed reads keep it until LOST_AFTER_MS from the first failed read began.
let w = { status: waiting, missingSince: null };
w = afterRead(w, null, 0, 1500);
out.firstMiss = [w.status.state, w.missingSince];
w = afterRead(w, null, 3000, 11999);
out.justBefore = w.status.state;
w = afterRead(w, null, 11999, LOST_AFTER_MS);
out.lost = [w.status.state, w.status.url, canRemove(w.status)];
out.lostIsNotWatched = stillWatched([w.status], new Set()).length;

// A read that answers resets the count, so a later failure starts a new window.
let r = afterRead({ status: waiting, missingSince: 0 }, null, 1500, 9000);
r = afterRead(r, waiting, 10500, 10600);
out.reset = r.missingSince;
r = afterRead(r, null, 12000, 13000);
out.afterReset = [r.status.state, r.missingSince];

// A hung bridge: two reads of ten seconds each are enough, counted by time, not by number.
let hung = afterRead({ status: waiting, missingSince: null }, null, 0, 10000);
hung = afterRead(hung, null, 11500, 21500);
out.hung = hung.status.state;

// A connected account whose connector is starting is never shown as a failed sign-in.
let c = { status: connected, missingSince: null };
for (let t = 0; t < 120000; t += 1500) c = afterRead(c, null, t, t + 1000);
out.connected = [c.status.state, c.missingSince, canRemove(c.status)];
out.connectedWatched = stillWatched([connected], new Set()).length;
out.connectedListed = stillWatched([connected], new Set(["gmail"])).length;

// A new sign-in after a lost one starts with no failed reads behind it.
const fresh = afterRead({ status: waiting, missingSince: null }, null, 50000, 51000);
out.fresh = [fresh.status.state, fresh.missingSince];

out.removable = ["none", "failed", "connected"].map((state) => canRemove({ state }));
out.waitingRemovable = canRemove(waiting);
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_sign_in_the_bridge_stops_answering_for_is_shown_unreachable() -> None:
    """#543: a sign-in unread for LOST_AFTER_MS is unreachable and no longer read (#584)."""
    script = WATCH_SCRIPT.replace("__APPS__", json.dumps((ASSETS / "js" / "apps.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "firstMiss": ["waiting", 0],
        "justBefore": "waiting",
        "lost": ["unreachable", None, True],
        "lostIsNotWatched": 0,
        "reset": None,
        "afterReset": ["waiting", 12000],
        "hung": "unreachable",
        "connected": ["connected", None, True],
        "connectedWatched": 1,
        "connectedListed": 0,
        "fresh": ["waiting", 50000],
        "removable": [True, True, True],
        "waitingRemovable": False,
    }


FOLDER_SCRIPT = """
globalThis.window = { location: { search: "" } };
const { chooseFolder } = await import(__APPS__);
const picker = (answer) => ({ pickFolder: async () => answer });
console.log(JSON.stringify([
  await chooseFolder(picker("/Users/me/repo"), "ignored"),
  await chooseFolder(picker(null), "/typed"),
  await chooseFolder(undefined, "  /typed/repo  "),
  await chooseFolder({}, "   "),
]));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_folder_comes_from_the_desktop_picker_else_the_typed_path() -> None:
    """#663: the desktop app picks a folder; a browser types one; cancelling adds nothing."""
    script = FOLDER_SCRIPT.replace("__APPS__", json.dumps((ASSETS / "js" / "apps.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["/Users/me/repo", None, "/typed/repo", None]
