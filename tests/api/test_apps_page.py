"""#478: the app picker names apps in plain words; linking by address is for developers.

Runs ``apps.js`` in node (skipped without node).
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS


def test_address_link_explains_discovery_precondition() -> None:
    """A sample local URL alone cannot be linked without Bridge-mode registration."""
    source = (ASSETS / "js" / "apps.js").read_text(encoding="utf-8")
    assert "Only PPMA-compatible apps registered in Bridge mode can link here." in source
    assert "PPMA_LINK_MODE=bridge" in source
    assert 'placeholder: "http://127.0.0.1:8801"' in source


def test_the_app_list_takes_a_timeout_signal() -> None:
    """The home orbit bounds each poll, so the list read carries a signal (#1137 review F9).

    A request that never settles must not stop the page polling, so ``apps.list`` threads an
    abort signal to ``call`` the way the engines reads already do.
    """
    source = (ASSETS / "js" / "client.js").read_text(encoding="utf-8")
    assert 'call("GET", "/_local/apps", undefined, { signal })' in source


def test_windows_app_picker_explains_missing_github_connector() -> None:
    """#1256: a user must see the actual GitHub setup path, not a generic OAuth form."""
    source = (ASSETS / "js" / "apps.js").read_text(encoding="utf-8")
    assert 'data-apps": "github-setup-help"' in source
    assert "scripts/setup-github.ps1" in source
    assert "found.candidate_id.split(\":\").pop() === \"code\"" in source
    assert "linked.app_id === \"code\"" in source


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
const { afterRead, signingIn, stillWatched, LOST_AFTER_MS } = await import(__APPS__);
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
out.lost = [w.status.state, w.status.url, signingIn(w.status)];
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
out.connected = [c.status.state, c.missingSince, signingIn(c.status)];
out.connectedWatched = stillWatched([connected], new Set()).length;
out.connectedListed = stillWatched([connected], new Set(["gmail"])).length;

// A new sign-in after a lost one starts with no failed reads behind it.
const fresh = afterRead({ status: waiting, missingSince: null }, null, 50000, 51000);
out.fresh = [fresh.status.state, fresh.missingSince];

out.signingIn = ["none", "failed", "connected"].map((state) => signingIn({ state }));
out.waitingSigningIn = signingIn(waiting);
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
        "connected": ["connected", None, False],
        "connectedWatched": 1,
        "connectedListed": 0,
        "fresh": ["waiting", 50000],
        "signingIn": [False, False, False],
        "waitingSigningIn": True,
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


REMOVE_SCRIPT = """
globalThis.window = { location: { search: "" } };
const { removeConnector, setupSteps } = await import(__APPS__);
const fake = (cancelFails) => {
  const calls = [];
  return {
    calls,
    cancel: async (app) => {
      calls.push(`cancel ${app}`);
      if (cancelFails) throw new Error("bridge down");
      return { app, state: "none" };
    },
    remove: async (app) => {
      calls.push(`remove ${app}`);
      return null;
    },
  };
};
const out = {};
for (const state of ["waiting", "unreachable", "failed", "none"]) {
  const c = fake(false);
  await removeConnector(c, "gmail", { app: "gmail", state });
  out[state] = c.calls;
}
const down = fake(true);
await removeConnector(down, "gmail", { app: "gmail", state: "waiting" });
out.cancelFails = down.calls;
out.gmail = setupSteps("gmail");
out.gcal = setupSteps("gcal")[0];
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_remove_cancels_a_running_sign_in_and_the_steps_name_test_users() -> None:
    """#658: Google refuses an unlisted account and never calls back, so Remove cancels the
    sign-in instead of waiting it out, and the setup steps say to enable the API and add the
    account as a test user before creating the client."""
    script = REMOVE_SCRIPT.replace("__APPS__", json.dumps((ASSETS / "js" / "apps.js").as_uri()))
    result = subprocess.run(
        ["node", "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["waiting"] == ["cancel gmail", "remove gmail"]
    assert out["unreachable"] == ["cancel gmail", "remove gmail"]
    assert out["failed"] == ["remove gmail"]
    assert out["none"] == ["remove gmail"]
    assert out["cancelFails"] == ["cancel gmail", "remove gmail"]
    enable, audience, client = out["gmail"]
    assert "enable the Gmail API" in enable
    assert "Testing" in audience
    assert "Test users" in audience
    assert "Desktop app" in client
    assert "JSON" in client
    assert "Google Calendar API" in out["gcal"]


FOLLOW_SCRIPT = """
globalThis.window = { location: { search: "", hash: "" } };
let tick = null;
globalThis.setInterval = (fn) => { tick = fn; return 1; };
globalThis.clearInterval = () => { tick = null; };
const reads = { account: [], available: [] };
globalThis.fetch = async (url) => {
  if (url === "/_local/connectors/gmail/account") return Response.json(reads.account.shift());
  if (url === "/_local/apps/available") return Response.json(reads.available.shift() ?? []);
  if (url === "/_local/apps") return Response.json([]);
  throw new Error("unexpected " + url);
};
const { apps, setSetupToken } = await import(__CLIENT__);
setSetupToken("owner");
await apps.list(); // the bridge answers: the apps area is live
const { followSignIn } = await import(__APPS__);
const { activity, onActivity } = await import(__PENDING__);
const seen = [];
onActivity(() => {
  const a = activity("signin:gmail");
  seen.push(a && [a.state, a.text, a.action?.label ?? null]);
});
const waiting = { app: "gmail", state: "waiting", account: "personal" };
followSignIn("gmail", waiting);
followSignIn("gmail", waiting); // one follower per connector
reads.account.push(waiting, { app: "gmail", state: "connected", account: "personal" });
reads.available.push([], [{ candidate_id: "bridge:gmail", name: "Gmail" }]);
for (let i = 0; i < 4 && tick; i++) await tick();
const ended = tick === null;
// "Link it" opens Configure app on the picker and clears the strip.
activity("signin:gmail").action.run();
const left = activity("signin:gmail");
console.log(JSON.stringify({ seen, ended, hash: window.location.hash, left }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_sign_in_is_followed_outside_the_panel_until_the_app_can_be_linked() -> None:
    """#739: Gmail "connect" spins on the home screen until the connection comes through; closing
    the panel does not stop it, and it ends by offering to link the app."""
    script = (
        FOLLOW_SCRIPT.replace("__APPS__", json.dumps((ASSETS / "js" / "apps.js").as_uri()))
        .replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
        .replace("__PENDING__", json.dumps((ASSETS / "js" / "pending.js").as_uri()))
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
    out = json.loads(result.stdout)
    assert out["seen"][:3] == [
        ["working", "Signing in to Gmail…", "Open"],
        ["working", "Gmail signed in. Starting it…", None],
        ["done", "Gmail is ready to link.", "Link it"],
    ]
    assert out["ended"] is True
    assert out["hash"] == "apps"
    assert out["left"] is None
