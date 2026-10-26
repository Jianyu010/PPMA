"""Connectors' notices in the desktop app (#614, #621, ADR-0038): ``desktop/notices.js``,
``desktop/askpage.js``, and the App SDK's ``DesktopAsker`` talking to them. Run with node."""

from __future__ import annotations

import asyncio
import json
import shutil
import stat
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge.sdk.dialogs import LATER, Choice, DesktopAsker, NullAsker, Why

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _node(script: str) -> Any:
    """Run ``script`` with ``n`` (notices.js) and ``p`` (askpage.js); return what it printed."""
    prelude = (
        f"const n = require({json.dumps(str(DESKTOP / 'notices.js'))});\n"
        f"const p = require({json.dumps(str(DESKTOP / 'askpage.js'))});\n"
    )
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=prelude + script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


ASK: dict[str, Any] = {
    "kind": "decision",
    "heading": "PPMA wants to: Delete the pending review this connector created on a pull request",
    "prompt": "repo: Jianyu010/PPMA\nnumber: 617",
    "choices": [
        {"label": "Allow", "effect": "PPMA does it now: Delete the pending review."},
        {"label": "Don't allow", "effect": "Nothing changes."},
        {"label": "Edit first", "effect": "Opens it to edit."},
    ],
    "later": {"label": "Ask me later", "effect": "Asked again in 10 minutes."},
    "why": {"space": "me", "decision_id": "01JABCDEFGHJKMNPQRSTVWXYZ0", "rationale": "live check"},
    "app": "code",
    "timeout_s": 120,
}


def test_a_question_is_titled_by_its_kind_and_keeps_every_choice() -> None:
    q = _node(f"console.log(JSON.stringify(n.parseAsk({json.dumps(ASK)})));")
    assert q["title"] == "PPMA needs your decision"
    assert q["heading"] == ASK["heading"]
    assert [c["label"] for c in q["choices"]] == ["Allow", "Don't allow", "Edit first"]
    assert q["why"]["decision_id"] == ASK["why"]["decision_id"]
    assert q["timeoutS"] == 120
    assert q["freeText"] is False


def test_bad_questions_and_notifications_are_refused_or_clamped() -> None:
    out = _node(
        """
        console.log(JSON.stringify([
          n.parseAsk({}), n.parseAsk({heading: "  "}), n.parseNotify({body: "no title"}),
          n.parseAsk({heading: "h", timeout_s: 99999, why: {decision_id: "../../x"}, kind: "evil"}),
          n.parseNotify({title: "t", kind: "nope"}),
        ]));
        """
    )
    assert out[:3] == [None, None, None]
    assert out[3]["timeoutS"] == 3600
    assert out[3]["why"] is None  # a malformed decision id is never put in a URL
    assert out[3]["freeText"] is True
    assert out[3]["kind"] == "question"
    assert out[4]["kind"] == "update"


def test_too_many_choices_are_refused_not_cut_short() -> None:
    # Review F2: a 422 sends the connector to its list dialog, which shows every choice.
    out = _node(
        """
        const many = (k) => Array.from({length: k}, (_, i) => ({label: `option ${i}`}));
        console.log(JSON.stringify([
          n.parseAsk({heading: "h", choices: many(51)}),
          n.parseAsk({heading: "h", choices: many(50)}).choices.length,
        ]));
        """
    )
    assert out == [None, 50]


def test_a_discovery_file_that_cannot_be_written_rejects_the_start(tmp_path: Path) -> None:
    # Review F1: main.js logs "Connector notices are off" instead of hanging on the await.
    blocker = tmp_path / "file"
    blocker.write_text("in the way")
    out = _node(
        f"""
        n.startNotices({{
          discovery: {json.dumps(str(blocker / "ppma-desktop" / "notices.json"))},
          notify: async () => true, ask: async () => null,
        }}).then(() => console.log(JSON.stringify("started")),
                 () => console.log(JSON.stringify("rejected")));
        """
    )
    assert out == "rejected"


def test_the_page_shows_the_whole_matter_effects_and_why_and_escapes_everything() -> None:
    hostile = dict(ASK, prompt='<img src=x onerror="alert(1)">')
    html = _node(f"console.log(JSON.stringify(p.askPage(n.parseAsk({json.dumps(hostile)}))));")
    assert "<title>PPMA needs your decision</title>" in html
    assert "Delete the pending review this connector created on a pull request" in html
    assert "<img" not in html
    assert "&lt;img" in html
    for choice in ASK["choices"]:
        assert f'data-effect="{choice["effect"]}"' in html
    assert "Ask me later" in html
    assert "Why is PPMA asking?" in html
    assert "From Code" in html


# Runs the question window's own script against a few fake elements: a click spins at once, a
# delivered answer says "Received", a refused one says why and unlocks the buttons (#739).
CLICK_SCRIPT = r"""
const html = p.askPage(n.parseAsk(__ASK__));
const code = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"));
const el = (props = {}) => ({
  dataset: {}, disabled: false, innerHTML: "", textContent: "", className: "", attrs: {}, on: {},
  addEventListener(k, fn) { this.on[k] = fn; },
  setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; },
  ...props,
});
const effect = el();
const allow = el({ dataset: { choice: "0", effect: "Does it" }, innerHTML: "Allow" });
const deny = el({ dataset: { choice: "1", effect: "Nothing" }, innerHTML: "Don't allow" });
const later = el({ dataset: { later: "1", effect: "Later" }, innerHTML: "Ask me later" });
const buttons = [later, allow, deny];
const document = {
  getElementById: (id) => (id === "effect" ? effect : null),
  querySelector: (q) => (q === "[data-later]" ? later : null),
  querySelectorAll: (q) => (q === "[data-choice]" ? [allow, deny] : buttons),
};
let answer;
const window = { ppmaAsk: { choose: () => new Promise((resolve) => { answer = resolve; }) } };
new Function("document", "window", code)(document, window);
const tick = () => new Promise((r) => setImmediate(r));
const snap = () => ({ effect: effect.textContent, tone: effect.className, allow: allow.innerHTML,
  busy: allow.attrs["aria-busy"] ?? null, locked: buttons.map((b) => b.disabled) });
(async () => {
  const out = [];
  allow.on.click(); out.push(snap());
  deny.on.click(); // a second click while sending is ignored
  answer({ ok: false, error: "PPMA is restarting." }); await tick(); out.push(snap());
  allow.on.click(); answer({ ok: true }); await tick(); out.push(snap());
  console.log(JSON.stringify(out));
})();
"""


def test_a_click_in_the_question_window_spins_then_says_received_or_why_not() -> None:
    out = _node(CLICK_SCRIPT.replace("__ASK__", json.dumps(ASK)))
    sending, refused, received = out
    assert "Sending…" in sending["allow"]
    assert "spinner" in sending["allow"]
    assert sending["busy"] == "true"
    assert sending["locked"] == [True, True, True]
    assert sending["effect"] == "Sending your answer to PPMA…"
    assert refused == {
        "effect": "PPMA is restarting.",
        "tone": "error",
        "allow": "Allow",
        "busy": None,
        "locked": [False, False, False],
    }
    assert received["tone"] == "ok"
    assert received["effect"].startswith("Received.")
    assert received["locked"] == [True, True, True]  # the window closes in a moment


def test_a_question_without_a_snooze_wording_shows_no_snooze_button() -> None:
    html = _node(
        "console.log(JSON.stringify(p.askPage(n.parseAsk("
        + json.dumps(dict(ASK, later=None))
        + "))));"
    )
    assert 'data-later="1"' not in html


# Runs the question window's own script against a fake page: the close mark (and the Escape
# key) dismiss the question at once through ppmaAsk.dismiss, and a second try while one is
# under way is ignored (#1043).
DISMISS_SCRIPT = r"""
const html = p.askPage(n.parseAsk(__ASK__));
const code = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"));
const page = () => {
  const el = (props = {}) => ({
    dataset: {}, disabled: false, innerHTML: "", textContent: "", className: "", attrs: {}, on: {},
    addEventListener(k, fn) { this.on[k] = fn; },
    setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; },
    ...props,
  });
  const effect = el();
  const mark = el({ dataset: { effect: "Dismisses it." }, innerHTML: "\\u00d7" });
  let keydown;
  const document = {
    getElementById: (id) => (id === "effect" ? effect : id === "dismiss" ? mark : null),
    querySelector: () => null,
    querySelectorAll: (q) => (q === "button, textarea" || q === "[data-effect]" ? [mark] : []),
    addEventListener: (k, fn) => { if (k === "keydown") keydown = fn; },
  };
  let calls = 0;
  const dismissed = () => { calls += 1; return Promise.resolve({ ok: true }); };
  const window = { ppmaAsk: { dismiss: dismissed } };
  new Function("document", "window", code)(document, window);
  return { mark, keydown, calls: () => calls };
};
(async () => {
  const clicked = page();
  clicked.mark.on.click();                 // the close mark dismisses…
  const closing = clicked.mark.innerHTML.includes("Closing…"); // shown at once
  clicked.keydown({ key: "Escape" });      // …and a second try while it closes is ignored
  const escaped = page();
  escaped.keydown({ key: "Escape" });      // so does the Escape key
  const other = page();
  other.keydown({ key: "Enter" });         // no other key does
  await new Promise((r) => setImmediate(r));
  console.log(JSON.stringify([
    clicked.calls(), closing,
    escaped.calls(), other.calls(),
  ]));
})();
"""


def test_the_close_mark_is_labelled_and_dismisses_the_question() -> None:
    """#1043: every question window has a visible close mark (top right), labelled "Dismiss this
    question", whose tooltip says PPMA will not ask it again; clicking it and pressing Escape
    both dismiss at once, and neither does anything more once one is under way."""
    html = _node(f"console.log(JSON.stringify(p.askPage(n.parseAsk({json.dumps(ASK)}))));")
    assert 'id="dismiss"' in html
    assert 'aria-label="Dismiss this question"' in html
    assert "Dismiss this question. PPMA will not ask it again." in html  # tooltip and hover text
    assert "&times;" in html
    out = _node(DISMISS_SCRIPT.replace("__ASK__", json.dumps(ASK)))
    assert out == [1, True, 1, 0]


def test_typed_text_reports_activity_so_an_idle_window_stays_open() -> None:
    """#1043: typing into the free-text field tells the shell (``ppmaAsk.activity``), so the
    desktop watcher does not close an unattended window an answer is being written in; blank
    text is no draft, so the idle clock runs again (#1077 review F1)."""
    out = _node(
        r"""
        const html = p.askPage(n.parseAsk(__ASK__));
        const code = html.slice(html.lastIndexOf("<script>") + 8, html.lastIndexOf("</script>"));
        let input;
        const answer = { value: "", addEventListener(k, fn) { if (k === "input") input = fn; } };
        const document = {
          getElementById: (id) => (id === "answer" ? answer : null),
          querySelectorAll: () => [],
          querySelector: () => null,
        };
        const called = [];
        const window = { ppmaAsk: { activity: (draft) => { called.push(draft); } } };
        new Function("document", "window", code)(document, window);
        answer.value = "  "; input();
        answer.value = "Not before lunch"; input(); input();
        console.log(JSON.stringify(called));
        """.replace("__ASK__", json.dumps(dict(ASK, free_text=True)))
    )
    assert out == [False, True, True]


def test_why_reads_the_explanation_then_the_rationale() -> None:
    out = _node(
        """
        console.log(JSON.stringify([
          p.explainText(
            {summary: "Woken by a PR.", steps: [{summary: "event: review asked"}]}, "r"),
          p.explainText(null, "live check"),
          p.explainText(null, null),
        ]));
        """
    )
    assert out == [
        "Woken by a PR.\n• event: review asked",
        "live check",
        "PPMA has no explanation for this one.",
    ]


SERVER = """
const n = require(%(notices)s);
const shown = [];
const claimed = new Set(["01KALREADYSHOWNBYTHEFEED0"]);
n.startNotices({
  discovery: %(discovery)s,
  claim: (id) => (claimed.has(id) ? false : (claimed.add(id), true)),
  notify: async (x) => { shown.push(x); return true; },
  ask: (q, signal) => new Promise((resolve) => {
    if (q.heading === "later") return resolve({ status: "later" });
    if (q.heading === "wait") {
      signal.addEventListener("abort", () => { console.log("aborted"); });
      return;
    }
    resolve({ status: "answered", answer: q.choices.at(-1)?.label ?? "typed" });
  }),
}).then((s) => {
  console.log("ready");
  process.on("SIGTERM", async () => {
    await s.close();
    console.log(JSON.stringify(shown));
    process.exit(0);
  });
});
"""


@pytest.fixture
def service(tmp_path: Path) -> Iterator[tuple[subprocess.Popen[str], Path]]:
    discovery = tmp_path / "ppma-desktop" / "notices.json"
    script = SERVER % {
        "notices": json.dumps(str(DESKTOP / "notices.js")),
        "discovery": json.dumps(str(discovery)),
    }
    process = subprocess.Popen(
        ["node", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "ready"
    try:
        yield process, discovery
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def _stop(process: subprocess.Popen[str]) -> str:
    process.terminate()
    out, _ = process.communicate(timeout=10)
    return out


def test_the_sdk_asker_and_the_desktop_app_agree(
    service: tuple[subprocess.Popen[str], Path],
) -> None:
    process, discovery = service
    assert stat.S_IMODE(discovery.stat().st_mode) == 0o600
    assert stat.S_IMODE(discovery.parent.stat().st_mode) == 0o700
    asker = DesktopAsker(NullAsker(), discovery=discovery)
    choices = [Choice(c["label"], c["effect"]) for c in ASK["choices"]]
    why = Why("me", ASK["why"]["decision_id"], "live check")

    async def run() -> list[str | None]:
        await asker.notify("Request received", "PPMA noted it.", kind="update", app="notify")
        # #738: one notification per command id, whether the feed or the connector came first
        await asker.notify("Feed first", "", app="code", ref="01KALREADYSHOWNBYTHEFEED0")
        await asker.notify("Code first", "", app="code", ref="01KNEWCOMMANDFROMCODE0000")
        await asker.notify("Code again", "", app="code", ref="01KNEWCOMMANDFROMCODE0000")
        return [
            await asker.choose(ASK["heading"], ASK["prompt"], choices, 30, why=why, app="code"),
            await asker.choose("later", "", choices, 30),
            await asker.text("How many?", "", 30),
        ]

    assert asyncio.run(run()) == ["Edit first", LATER, "typed"]
    shown = json.loads(_stop(process).strip().splitlines()[-1])
    assert shown == [
        {"title": "Request received", "body": "PPMA noted it.", "kind": "update", "app": "notify"},
        {
            "title": "Code first",
            "body": "",
            "kind": "update",
            "app": "code",
            "ref": "01KNEWCOMMANDFROMCODE0000",
        },
    ]
    assert not discovery.exists()  # removed on quit, so connectors fall back


def test_a_wrong_token_is_refused(service: tuple[subprocess.Popen[str], Path]) -> None:
    import httpx

    _, discovery = service
    port = json.loads(discovery.read_text())["port"]
    with httpx.Client(trust_env=False) as client:
        response = client.post(
            f"http://127.0.0.1:{port}/v1/notify",
            json={"title": "x"},
            headers={"Authorization": "Bearer nope"},
        )
    assert response.status_code == 401


def test_a_connector_that_gives_up_closes_the_window(
    service: tuple[subprocess.Popen[str], Path],
) -> None:
    process, discovery = service
    asker = DesktopAsker(NullAsker(), discovery=discovery)

    async def run() -> None:
        task = asyncio.create_task(asker.choose("wait", "", [Choice("A")], 30))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.3)

    asyncio.run(run())
    assert "aborted" in _stop(process)


def test_referenced_notices_defer_without_claiming_or_bypassing_the_budget(tmp_path: Path) -> None:
    out = _node(
        """
      (async () => {
        let shown = 0, claimed = 0;
        const server = await n.startNotices({
          discovery: __DISCOVERY__, defer: notice => Boolean(notice.ref),
          notify: async () => { shown++; return true; },
          claim: () => { claimed++; return true; }, ask: async () => null,
        });
        try {
          const response = await fetch(`http://127.0.0.1:${server.port}/v1/notify`, {
            method: "POST", headers: {Authorization: `Bearer ${server.token}`},
            body: JSON.stringify({title: "News", ref: "command-1"}),
          });
          console.log(JSON.stringify({status: response.status, shown, claimed}));
        } finally { await server.close(); }
      })();
    """.replace("__DISCOVERY__", json.dumps(str(tmp_path / "notices.json")))
    )
    assert out == {"status": 202, "shown": 0, "claimed": 0}
