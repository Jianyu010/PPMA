"""#739: work a click starts outlives the panel it started in (``pending.js``). Runs in node."""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS

SCRIPT = """
globalThis.window = { location: { search: "" } };
const { activity, track } = await import(__PENDING__);
const later = () => new Promise((r) => setTimeout(r, 0));
const out = {};

// The panel still shows the outcome: the strip only spun while it ran.
let seenWorking = null;
const shown = track("a", { text: "Saving…", done: "Saved.", failed: "No", visible: () => true },
  async () => { seenWorking = activity("a"); await later(); return 1; });
out.shownResult = await shown;
out.seenWorking = [seenWorking.state, seenWorking.text];
out.shownLeft = activity("a");

// The panel closed: the strip says how it went, with a way back.
const back = { label: "Open", run() {} };
await track("b", { text: "Testing…", failed: "No", action: back,
  done: (r) => ({ state: "failed", text: "Test failed", detail: r.detail }) },
  async () => ({ detail: "timeout" }));
const b = activity("b");
out.closedFailedOutcome = [b.state, b.text, b.detail, b.action.label];
await track("c", { text: "Saving…", done: (r) => `Saved ${r}.`, failed: "No" }, async () => 2);
out.closedDone = [activity("c").state, activity("c").text];
try {
  await track("d", { text: "Adding…", done: "Added.", failed: "Couldn't add" },
    async () => { throw new Error("offline"); });
} catch (error) {
  out.rethrown = error.message;
}
out.closedError = [activity("d").state, activity("d").text, activity("d").detail];
// Closed from the strip while it ran: the outcome does not bring it back (#965 review F2).
const { clearActivity } = await import(__PENDING__);
const dismissed = track("e", { text: "Testing…", done: "Works.", failed: "No" }, async () => {
  clearActivity("e");
  await later();
  return 3;
});
out.dismissedResult = await dismissed;
out.dismissedLeft = activity("e");
console.log(JSON.stringify(out));
process.exit(0); // the done activities' clear timers would keep node waiting
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_tracked_work_reports_on_the_home_screen_only_when_the_panel_is_gone() -> None:
    script = SCRIPT.replace("__PENDING__", json.dumps((ASSETS / "js" / "pending.js").as_uri()))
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
    assert out["shownResult"] == 1
    assert out["seenWorking"] == ["working", "Saving…"]
    assert out["shownLeft"] is None
    assert out["closedFailedOutcome"] == ["failed", "Test failed", "timeout", "Open"]
    assert out["closedDone"] == ["done", "Saved 2."]
    assert out["rethrown"] == "offline"
    assert out["closedError"] == ["failed", "Couldn't add", "offline"]
    assert out["dismissedResult"] == 3
    assert out["dismissedLeft"] is None
