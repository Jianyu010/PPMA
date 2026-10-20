"""#530: the home card for what PPMA set aside (``blocks.js``), in node with a stubbed ``fetch``.

While an engine is still not cleared for a label it refused, the card says so; once it is
cleared, the card offers to read the refused import again (skipped without node). Pressing
*Read again* takes the row away at once and leaves a one-line status (#611); a failed request
brings it back.
"""

import json
import shutil
import subprocess

import pytest

from ppma.api.gui import ASSETS
from tests.api.test_privacy import PAGE

SCRIPT = (
    PAGE.split("const calls = [];")[0]
    + """
const calls = [];
const cleared = __CLEARED__;
const mode = __MODE__;
const recent = [{ at: "2026-10-17T16:23:33Z", task: "ingest.gate", engine: "claude_code",
  level: "cloud", missing: ["personal"] }];
const job = { import_id: "01M54MKM4TANVHAQE6QXAE257B", file_name: "diet-history.json",
  status: "done", detail: "PPMA learned nothing from these files yet.",
  reasons: ["chunk 1: raw"], can_read_again: true, created_at: "2026-10-17T09:55:36Z" };
const fresh = { ...job, import_id: "01M55AZ0JDHWARFKEW5X680F76", status: "queued",
  can_read_again: false, reasons: [] };
let listed = [job];
globalThis.fetch = async (path, init) => {
  calls.push({ path, method: init.method });
  let body = [];
  if (path === "/_local/status?space=me") body = { flow: { refused: { total: 1, recent } } };
  else if (path === "/_local/engines") body = [
    { slot: "main", kind: "claude-code", trust: "cloud", cleared, trust_source: "owner" },
    { slot: "system1", kind: null }];
  else if (path === "/_local/imports" && init.method === "GET") body = listed;
  else if (path.endsWith("/again")) {
    if (mode === "fails") return new Response(JSON.stringify({ detail: "disk full" }),
      { status: 500 });
    // "superseded": the server hands the offer to the new import; "stale": it still lists it;
    // "ended": the new import ended with no files, so the server offers the old one again.
    listed = mode === "stale" ? [job, fresh]
      : mode === "ended" ? [job, { ...fresh, status: "failed" }]
      : [{ ...job, can_read_again: false }, fresh];
    body = fresh;
  }
  return new Response(JSON.stringify(body), { status: path.endsWith("/again") ? 202 : 200 });
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderBlocks } = await import(__BLOCKS__);
const root = new TestNode("root");
let opened = 0;
const stop = renderBlocks(root, { openPrivacy: () => { opened += 1; } });
for (let i = 0; i < 6; i++) await settle();
const before = root.textContent;
const button = (label) => root.flatten().find((n) => n.tag === "button"
  && n.textContent === label);
button("Choose what it may see")?.events.click();
button("Read again")?.events.click();
for (let i = 0; i < 8; i++) await settle();
stop();
console.log(JSON.stringify({ before, after: root.textContent, opened,
  again: calls.filter((c) => c.path.endsWith("/again")).map((c) => c.method + " " + c.path) }));
"""
)


APP_EVENTS_SCRIPT = (
    PAGE.split("const calls = [];")[0]
    + """
const calls = [];
const pendingAtStart = __PENDING__;
let queued = pendingAtStart;
globalThis.fetch = async (path, init) => {
  calls.push({ path, method: init.method });
  let body = {};
  if (path === "/_local/status?space=me") body = { flow: { refused: { total: 0, recent: [] } } };
  else if (path === "/_local/engines") body = [
    { slot: "main", kind: "claude-code", trust: "cloud",
      cleared: ["health", "financial", "personal"], trust_source: "owner" },
    { slot: "system1", kind: null }];
  else if (path === "/_local/imports" && init.method === "GET") body = [];
  else if (path === "/_local/events/refusals") body = queued
    ? { available: 0, pending: 3 } : { available: 3, pending: 0 };
  else if (path === "/_local/events/read-again") { queued = true; body = { queued: 3 }; }
  return new Response(JSON.stringify(body), { status: 200 });
};
const settle = () => new Promise((r) => setTimeout(r, 0));
const client = await import(__CLIENT__);
client.setSetupToken("owner-token");
const { renderBlocks } = await import(__BLOCKS__);
const root = new TestNode("root");
const stop = renderBlocks(root, { openPrivacy: () => {} });
for (let i = 0; i < 6; i++) await settle();
const before = root.textContent;
const button = (label) => root.flatten().find((n) => n.tag === "button" && n.textContent === label);
button("Read again")?.events.click();
for (let i = 0; i < 8; i++) await settle();
stop();
console.log(JSON.stringify({ before, after: root.textContent,
  again: calls.filter((c) => c.path === "/_local/events/read-again").length }));
"""
)


def _run_app_events(pending_at_start: bool) -> dict[str, object]:
    script = (
        APP_EVENTS_SCRIPT.replace("__PENDING__", json.dumps(pending_at_start))
        .replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
        .replace("__BLOCKS__", json.dumps((ASSETS / "js" / "blocks.js").as_uri()))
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
    seen: dict[str, object] = json.loads(result.stdout)
    return seen


def _run(cleared: list[str], mode: str = "superseded") -> dict[str, object]:
    script = (
        SCRIPT.replace("__CLEARED__", json.dumps(cleared))
        .replace("__MODE__", json.dumps(mode))
        .replace("__CLIENT__", json.dumps((ASSETS / "js" / "client.js").as_uri()))
        .replace("__BLOCKS__", json.dumps((ASSETS / "js" / "blocks.js").as_uri()))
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
    seen: dict[str, object] = json.loads(result.stdout)
    return seen


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_an_engine_still_not_cleared_shows_what_was_set_aside() -> None:
    seen = _run([])
    before = str(seen["before"])
    assert "PPMA set some things aside" in before
    assert "Your main agent may not see personal details" in before
    assert "Read again" not in before
    assert seen["opened"] == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_once_cleared_the_card_offers_to_read_the_import_again() -> None:
    seen = _run(["financial", "health", "personal"])
    assert "set some things aside" not in str(seen["before"])
    assert "Read this import again?" in str(seen["before"])
    assert seen["again"] == ["POST /_local/imports/01M54MKM4TANVHAQE6QXAE257B/again"]
    assert "skipped part of what you imported" in str(seen["before"])
    after = str(seen["after"])
    assert "Read this import again?" not in after
    assert after == "Reading diet-history.json again."


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_read_again_row_stays_away_while_the_server_still_lists_it() -> None:
    assert str(_run(["financial", "health", "personal"], "stale")["after"]) == (
        "Reading diet-history.json again."
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_read_again_that_ended_brings_back_what_the_server_still_offers() -> None:
    after = str(_run(["financial", "health", "personal"], "ended")["after"])
    assert "Read this import again?" in after


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_failed_read_again_request_brings_the_row_back() -> None:
    after = str(_run(["financial", "health", "personal"], "fails")["after"])
    assert "Read this import again?" in after
    assert "Couldn't read diet-history.json again: disk full" in after


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_reading_missed_app_events_again_replaces_the_card_with_its_receipt() -> None:
    seen = _run_app_events(pending_at_start=False)
    before = str(seen["before"])
    assert "Read missed app events again?" in before
    assert "3 app event(s) from the last 7 days" in before
    assert seen["again"] == 1
    after = str(seen["after"])
    assert "Read missed app events again?" not in after
    assert after == "Queued 3 app event(s) for re-reading."


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_pending_re_read_hides_the_missed_events_card() -> None:
    seen = _run_app_events(pending_at_start=True)
    before = str(seen["before"])
    assert "Read missed app events again?" not in before
    assert "app event(s) from the last 7 days" not in before
    assert seen["again"] == 0
