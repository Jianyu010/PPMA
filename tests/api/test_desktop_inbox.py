"""PPMA's inbox announced by the desktop app (#629, ADR-0038 point 4): ``desktop/inbox.js``.

Run with node; the feed is a function the test hands in, so nothing listens and nothing is shown.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _node(script: str, env: dict[str, str] | None = None) -> Any:
    """Run ``script`` with ``i`` (inbox.js); return what it printed as JSON."""
    prelude = f"const i = require({json.dumps(str(DESKTOP / 'inbox.js'))});\n"
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=prelude + script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        # PPMA_ASK_IDLE_MS only as a test sets it: the ambient value never leaks into inbox.js's
        # idle timeout (#1077 review F7)
        env={**{k: v for k, v in os.environ.items() if k != "PPMA_ASK_IDLE_MS"}, **(env or {})},
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def _item(n: int, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": f"01K{n:023d}",
        "kind": "notification",
        "title": f"Notice {n}",
        "body": f"body {n}",
        "status": "delivered",
        "severity": "info",
        "created_at": f"2026-10-18T10:00:{n:02d}+00:00",
    }
    return base | fields


def _watch(seen: Path, feeds: list[list[dict[str, Any]] | None]) -> Any:
    """Tick a watcher once per feed in ``feeds`` (``None``: the read failed); the shown notices."""
    return _node(
        f"""
        const feeds = {json.dumps(feeds)};
        const shown = [];
        (async () => {{
          let k = 0;
          const w = i.watchInbox({{
            read: async (space) => {{
              if (space !== "me") throw new Error(space);
              return feeds[k];
            }},
            announce: (notice) => shown.push(notice),
            seen: {json.dumps(str(seen))},
            timers: false,
          }});
          for (; k < feeds.length; k += 1) {{ shown.push(`tick ${{k}}`); await w.tick(); }}
          console.log(JSON.stringify(shown));
        }})();
        """
    )


def test_what_is_there_at_the_first_look_is_not_news(tmp_path: Path) -> None:
    seen = tmp_path / "ppma-desktop" / "inbox-seen.json"
    shown = _watch(seen, [[_item(1), _item(2)], [_item(1), _item(2), _item(3)]])
    assert shown[0] == "tick 0"
    assert shown[1] == "tick 1"
    assert [n["title"] for n in shown[2:]] == ["Notice 3"]
    assert shown[2]["itemId"] == _item(3)["id"]
    saved = json.loads(seen.read_text())
    assert saved == {"spaces": {"me": {"ids": [_item(n)["id"] for n in (1, 2, 3)]}}}
    assert stat.S_IMODE(seen.stat().st_mode) == 0o600
    assert stat.S_IMODE(seen.parent.stat().st_mode) == 0o700


def test_a_first_look_at_an_empty_feed_still_counts(tmp_path: Path) -> None:
    # OpenCode F1: a fresh install's first notice must be announced.
    seen = tmp_path / "inbox-seen.json"
    shown = _watch(seen, [None, [], [_item(1)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "tick 2",
        "Notice 1",
    ]
    # Remembered across a restart too.
    seen.unlink()
    _watch(seen, [[]])
    shown = _watch(seen, [[_item(2)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == ["tick 0", "Notice 2"]


def test_a_notice_listed_after_a_newer_item_is_still_news(tmp_path: Path) -> None:
    # OpenCode F4: a notice joins the feed once its app reports it delivered, which can be after
    # a newer item (a question is listed at once).
    seen = tmp_path / "inbox-seen.json"
    late = _item(2, title="Late notice")
    question = _item(3, kind="question", status="pending", title="Question")
    shown = _watch(seen, [[_item(1)], [_item(1), question], [_item(1), late, question]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "Question",
        "tick 2",
        "Late notice",
    ]


def test_a_publication_waiting_for_the_owner_is_announced(tmp_path: Path) -> None:
    # #2232: the target withheld it, so the card reads `pending`, not `delivered` — but the next
    # move is the owner's activation, which is exactly what a banner is for (ADR-0053).
    seen = tmp_path / "inbox-seen.json"
    waiting = _item(1, status="pending", promotion="pending", title="Publication waiting for you")
    shown = _watch(seen, [[], [waiting]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "Publication waiting for you",
    ]


def test_a_pending_item_that_asks_for_nothing_is_not_announced(tmp_path: Path) -> None:
    # A notification still being prepared is not a request: only a withheld publication is.
    seen = tmp_path / "inbox-seen.json"
    shown = _watch(seen, [[], [_item(1, status="pending")]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == ["tick 0", "tick 1"]


def test_an_item_that_leaves_and_comes_back_is_not_news_again(tmp_path: Path) -> None:
    # OpenCode F1 on #664: an empty read (PPMA starting) must not wipe what was seen.
    seen = tmp_path / "inbox-seen.json"
    shown = _watch(seen, [[_item(1)], [_item(1), _item(2)], [], [_item(1), _item(2)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "Notice 2",
        "tick 2",
        "tick 3",
    ]


def test_a_feed_longer_than_the_cap_is_announced_once() -> None:
    # Codex P2 / OpenCode F1 on #667: every listed id is kept, only departed ones are capped.
    out = _node(
        """
        const many = Array.from({length: i.MAX_SEEN + 5}, (_, k) => ({
          id: `q${String(k).padStart(5, "0")}`, kind: "question", status: "pending",
          created_at: "2026-10-18T10:00:00+00:00", title: `Q${k}`,
        }));
        const first = i.freshItems(many, []);
        const second = i.freshItems(many, first.seen);
        const gone = i.freshItems([], second.seen);
        const old = Array.from({length: i.MAX_SEEN + 5}, (_, k) => `old${k}`);
        const capped = i.freshItems([], old);
        console.log(JSON.stringify([
          first.fresh.length, second.fresh.length, second.seen.length,
          gone.seen.length, capped.seen.length, capped.seen[0],
        ]));
        """
    )
    assert out == [1005, 0, 1005, 1000, 1000, "old5"]


def test_a_restart_announces_nothing_twice(tmp_path: Path) -> None:
    seen = tmp_path / "inbox-seen.json"
    _watch(seen, [[_item(1)], [_item(1), _item(2)]])
    # A new process (the app restarted): item 2 is not news again, item 3 is.
    shown = _watch(seen, [[_item(1), _item(2)], [_item(1), _item(2), _item(3)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "Notice 3",
    ]


def test_a_failed_read_marks_nothing_seen(tmp_path: Path) -> None:
    seen = tmp_path / "inbox-seen.json"
    shown = _watch(seen, [[_item(1)], None, [_item(1), _item(2)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "tick 2",
        "Notice 2",
    ]


def test_only_open_questions_and_delivered_notices_are_announced(tmp_path: Path) -> None:
    seen = tmp_path / "inbox-seen.json"
    later = [
        _item(2, kind="question", status="pending", title="Move the run?"),
        _item(3, kind="question", status="answered"),
        _item(4, kind="question", status="expired"),
        _item(5, kind="brief", title="Weekly brief"),
        _item(6, severity="warning", title="Sleep is short"),
    ]
    shown = _watch(seen, [[_item(1)], [_item(1), *later]])
    notices = shown[2:]
    assert [n["title"] for n in notices] == ["Move the run?", "Weekly brief", "Sleep is short"]
    question, brief, warning = notices
    # A question's notification only points at the feed, which owns the one answer.
    assert question["kind"] == "question"
    assert question["subtitle"] == "Answer in PPMA"
    assert "choices" not in question
    assert "options" not in question
    assert brief["kind"] == "update"
    assert warning["kind"] == "attention"


def test_an_item_a_connector_already_showed_is_not_announced_again(tmp_path: Path) -> None:
    """#738: the feed lists a ``ui.notify`` to ``code`` too. ``code`` shows it through
    ``/v1/notify`` with its command id, so the watcher shows each id once, whichever came first."""
    seen = tmp_path / "inbox-seen.json"
    later = [_item(2, title="From code", app="code"), _item(3, title="From PPMA", app="inbox")]
    shown = _node(
        f"""
        const claimed = new Set([{json.dumps(later[0]["id"])}]);  // code's /v1/notify came first
        const shown = [];
        (async () => {{
          const feeds = {json.dumps([[_item(1)], [_item(1), *later]])};
          let k = 0;
          const w = i.watchInbox({{
            read: async () => feeds[k],
            announce: (notice) => shown.push(notice.title),
            claim: (id) => (claimed.has(id) ? false : (claimed.add(id), true)),
            seen: {json.dumps(str(seen))},
            timers: false,
          }});
          for (; k < feeds.length; k += 1) await w.tick();
          console.log(JSON.stringify({{ shown, claimed: [...claimed] }}));
        }})();
        """
    )
    assert shown["shown"] == ["From PPMA"]
    assert later[1]["id"] in shown["claimed"]


QUESTION = {"kind": "question", "status": "pending", "title": "Merge #740 now?", "body": ""}


def _asking(
    seen: Path,
    feeds: list[list[dict[str, Any]] | None],
    acts: list[Any],
    now: list[int],
    accepted: bool = True,
) -> Any:
    """Tick a watcher with a window per open question. ``acts[k]`` is what the person does in
    the window opened k-th (``None``: nothing yet; ``{"typing": True}``: types an answer,
    unsent); ``now[t]`` is the clock at tick t. A feed of ``None`` is a read that failed."""
    return _node(
        f"""
        const feeds = {json.dumps(feeds)}, acts = {json.dumps(acts)}, clock = {json.dumps(now)};
        const log = [];
        let opened = 0;
        (async () => {{
          let k = 0;
          const w = i.watchInbox({{
            read: async () => feeds[k],
            announce: (notice) => log.push(["notice", notice.title]),
            ask: (question, signal, deliver, activity) => new Promise((resolve) => {{
              const n = opened++;
              log.push(["open", question.heading, question.choices.map((c) => c.label),
                        question.freeText, question.why, question.expiresAt]);
              signal.addEventListener("abort", () => {{
                log.push(["closed", n]);
                resolve({{ status: "closed" }});
              }});
              // via_window: the window delivers the answer itself and shows the outcome (#739);
              // a refused answer keeps the window open until the person closes it.
              if (acts[n]?.via_window) setTimeout(async () => {{
                const {{ via_window, ...act }} = acts[n];
                const taken = await deliver(act);
                log.push(["window", taken ? "received" : "not taken"]);
                resolve(taken ? {{ ...act, delivered: true }} : {{ status: "closed" }});
              }}, 0);
              else if (acts[n]?.typing) setTimeout(() => {{
                activity(true);
                if (acts[n].cleared) activity(false);
              }}, 0);
              else if (acts[n]) setTimeout(() => resolve(acts[n]), 0);
            }}),
            answer: async (space, id, body) => {{
              log.push(["answer", space, id, body]);
              return {json.dumps(accepted)};
            }},
            dismiss: async (space, id) => {{
              log.push(["dismiss", space, id]);
              return {json.dumps(accepted)};
            }},
            now: () => clock[k],
            seen: {json.dumps(str(seen))},
            timers: false,
          }});
          for (; k < feeds.length; k += 1) {{
            await w.tick();
            await new Promise((r) => setTimeout(r, 5));
          }}
          console.log(JSON.stringify(log));
        }})();
        """
    )


def test_an_open_question_opens_the_window_and_its_answer_goes_to_the_feed(
    tmp_path: Path,
) -> None:
    """#738 (owner): a question pops up as well as being in the feed and Notification Center;
    the window's answer is the feed's answer (one answer per command)."""
    q = _item(
        2,
        **QUESTION,
        options=["Yes", "Not yet"],
        allow_free_text=False,
        decision_id="01JABCDEFGHJKMNPQRSTVWXYZ0",
    )
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], [_item(1), q | {"status": "answered"}]],
        [{"status": "answered", "answer": "Not yet"}],
        [0, 0, 0],
    )
    assert log[0] == ["notice", "Merge #740 now?"]
    assert log[1] == [
        "open",
        "Merge #740 now?",
        ["Yes", "Not yet"],
        False,
        {"space": "me", "decision_id": "01JABCDEFGHJKMNPQRSTVWXYZ0", "rationale": None},
        None,  # the feed item carried no expires_at
    ]
    assert log[2] == ["answer", "me", q["id"], {"answer": "Not yet", "option_index": 1}]
    assert len(log) == 3, "answered once, and nothing opens again"


def test_an_answer_in_the_feed_closes_the_window(tmp_path: Path) -> None:
    q = _item(2, **QUESTION, options=None, allow_free_text=True)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], [_item(1), q], [_item(1), q | {"status": "answered"}]],
        [None],
        [0, 0, 0, 0],
    )
    assert [entry[0] for entry in log] == ["notice", "open", "closed"]
    assert log[1][3] is True  # free text


def test_ask_me_later_keeps_the_item_open_and_shows_the_window_again(tmp_path: Path) -> None:
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False)
    later = 10 * 60 * 1000
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], [_item(1), q], [_item(1), q], [_item(1), q]],
        [{"status": "later"}, {"status": "closed"}],
        [0, 0, 1000, later + 1000, later + 2000],
    )
    # later: nothing answered, the window opens again after ten minutes; a close that is not the
    # person dismissing (an abort, say) ends that window silently
    assert [entry[0] for entry in log] == ["notice", "open", "open"]


def test_the_answer_names_the_feeds_own_option(tmp_path: Path) -> None:
    """#746 review: the window drops a blank option and clips a long one; the feed's answer is
    still the feed's option text at the feed's index, or the feed refuses it (422)."""
    long = "Merge it now " + "x" * 300
    q = _item(2, **QUESTION, options=["", long], allow_free_text=False)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], [_item(1), q | {"status": "answered"}]],
        [{"status": "answered", "answer": long.strip()[:200]}],
        [0, 0, 0],
    )
    assert log[1][2] == [long[:200]]  # the blank option is not a button
    assert log[2] == ["answer", "me", q["id"], {"answer": long, "option_index": 1}]


def test_an_answer_the_feed_did_not_take_opens_the_window_again(tmp_path: Path) -> None:
    """#746 review: PPMA restarting loses the POST; the question is still open in the feed, so
    the window comes back on the next look instead of the answer vanishing."""
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], [_item(1), q]],
        [{"status": "answered", "answer": "Yes"}, None],
        [0, 0, 0],
        accepted=False,
    )
    assert [entry[0] for entry in log] == ["notice", "open", "answer", "open"]


def test_a_window_that_delivers_its_answer_says_received_and_answers_once(tmp_path: Path) -> None:
    """#739: the window keeps spinning until PPMA took the answer, then says "Received"; the
    watcher does not post the same answer a second time."""
    q = _item(2, **QUESTION, options=["Yes", "No"], allow_free_text=False)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], [_item(1), q | {"status": "answered"}]],
        [{"status": "answered", "answer": "No", "via_window": True}],
        [0, 0, 0],
    )
    assert [entry[0] for entry in log] == ["notice", "open", "answer", "window"]
    assert log[2] == ["answer", "me", q["id"], {"answer": "No", "option_index": 1}]
    assert log[3] == ["window", "received"]


def test_a_window_whose_answer_was_not_taken_says_so_and_is_not_reopened_at_once(
    tmp_path: Path,
) -> None:
    """#739: a refused answer is shown in the window itself; a close that is not the person
    dismissing (the watcher's abort, the app quitting) posts nothing again and does not pop the
    window straight back up — the person closing it dismisses the question instead (#1043)."""
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], [_item(1), q]],
        [{"status": "answered", "answer": "Yes", "via_window": True}],
        [0, 0, 0],
        accepted=False,
    )
    assert [entry[0] for entry in log] == ["notice", "open", "answer", "window"]
    assert log[3] == ["window", "not taken"]


def test_a_question_seen_before_opens_no_window(tmp_path: Path) -> None:
    q = _item(2, **QUESTION)
    log = _asking(tmp_path / "seen.json", [[_item(1), q], [_item(1), q]], [], [0, 0])
    assert log == []


IDLE = 3 * 60 * 1000


def test_the_unattended_timeout_is_three_minutes_and_env_overridable() -> None:
    assert _node("console.log(i.IDLE_MS)") == IDLE
    assert _node("console.log(i.IDLE_MS)", env={"PPMA_ASK_IDLE_MS": "12000"}) == 12000


def test_an_ignored_window_closes_itself_and_never_opens_again(tmp_path: Path) -> None:
    """#1043: a question window left unanswered closes after the idle timeout. That is neither a
    dismissal nor *Ask me later*: nothing is posted, the question stays pending in the feed, and
    no window opens for that id again — not while the feed cannot be read, not after."""
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], None, [_item(1), q], [_item(1), q]],
        [None],
        [0, 0, IDLE + 1, IDLE + 5000, IDLE + 10000],
    )
    assert [entry[0] for entry in log] == ["notice", "open", "closed"]
    # The question still pending in the feed opens no second window (tick 4 said so too).


def test_a_window_closes_at_its_expires_at_while_the_feed_cannot_be_read(tmp_path: Path) -> None:
    """#1043: the item carries the question's expires_at, and the window closes when it passes
    even though every read fails (PPMA down, restarting, or the owner check failing)."""
    when = "2026-10-18T11:00:00+00:00"
    at = int(datetime(2026, 10, 18, 11, 0, tzinfo=UTC).timestamp() * 1000)
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False, expires_at=when)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], None, None],
        [None],
        [at - 60000, at - 60000, at, at + 5000],
    )
    assert [entry[0] for entry in log] == ["notice", "open", "closed"]
    assert log[1][5] == at  # the question carried its expiry, parsed


def test_typed_but_unsent_text_keeps_an_unattended_window_open(tmp_path: Path) -> None:
    """#1043: the window reports typing through the ask channel, and an idle sweep then leaves
    it alone — the person is mid-answer. A read that fails meanwhile changes nothing."""
    q = _item(2, **QUESTION, options=None, allow_free_text=True)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], None],
        [{"typing": True}],
        [0, 0, IDLE + 1],
    )
    assert [entry[0] for entry in log] == ["notice", "open"]
    # The feed answering it still closes the window (and only the feed can, now).
    log = _asking(
        tmp_path / "seen-again.json",
        [[_item(1)], [_item(1), q], None, [_item(1), q | {"status": "answered"}]],
        [{"typing": True}],
        [0, 0, IDLE + 1, IDLE + 5000],
    )
    assert [entry[0] for entry in log] == ["notice", "open", "closed"]


def test_cleared_text_lets_the_unattended_close_run_again(tmp_path: Path) -> None:
    """#1077 review F1: typing that is then cleared holds nothing; the idle clock runs from the
    last keystroke."""
    q = _item(2, **QUESTION, options=None, allow_free_text=True)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], None],
        [{"typing": True, "cleared": True}],
        [0, 0, IDLE + 1],
    )
    assert [entry[0] for entry in log] == ["notice", "open", "closed"]


def test_a_dismissed_window_dismisses_the_feed_question_once_and_never_reopens(
    tmp_path: Path,
) -> None:
    """#1043: the window's close mark (Escape and the OS close button land the same result)
    dismisses the
    question at once: the feed's dismiss route is called once, and that id's window never opens
    again — even while the feed cannot be read, and even when the route could not be reached
    (the question stays pending in the feed, dismissable there)."""
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False)
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [_item(1), q], [_item(1), q | {"status": "dismissed"}]],
        [{"status": "dismissed"}],
        [0, 0, 0],
    )
    assert [entry[0] for entry in log] == ["notice", "open", "dismiss"]
    assert log[2] == ["dismiss", "me", q["id"]]
    # the feed could not be told (PPMA restarting) and still lists the question: no second window
    log = _asking(
        tmp_path / "seen-again.json",
        [[_item(1)], [_item(1), q], None, [_item(1), q], [_item(1), q]],
        [{"status": "dismissed"}],
        [0, 0, 0, 0, 0],
        accepted=False,
    )
    assert [entry[0] for entry in log] == ["notice", "open", "dismiss"]
    assert log[2] == ["dismiss", "me", q["id"]]


def test_no_other_close_dismisses_the_question(tmp_path: Path) -> None:
    """#1043: only the person dismissing in the window calls the dismiss route. The watcher's own
    closes — the unattended timeout, the question's expiry, a question answered or dismissed in
    the feed, the app quitting — are aborts ("closed"), and *Ask me later* and an answer are
    their own results; none of them is a dismissal."""
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False)
    idle = _asking(
        tmp_path / "idle.json",
        [[_item(1)], [_item(1), q], None],
        [None],
        [0, 0, IDLE + 1],
    )
    later = _asking(
        tmp_path / "later.json",
        [[_item(1)], [_item(1), q], [_item(1), q]],
        [{"status": "later"}],
        [0, 0, 0],
    )
    answered = _asking(
        tmp_path / "answered.json",
        [[_item(1)], [_item(1), q], [_item(1), q | {"status": "answered"}]],
        [{"status": "answered", "answer": "Yes"}],
        [0, 0, 0],
    )
    assert [entry[0] for entry in idle] == ["notice", "open", "closed"]
    assert [entry[0] for entry in later] == ["notice", "open"]
    assert [entry[0] for entry in answered] == ["notice", "open", "answer"]
    for log in (idle, later, answered):
        assert "dismiss" not in [entry[0] for entry in log]


def test_many_new_items_at_once_are_summed_up(tmp_path: Path) -> None:
    seen = tmp_path / "inbox-seen.json"
    many = [_item(n) for n in range(2, 12)]
    shown = _watch(seen, [[_item(1)], [_item(1), *many]])
    notices = shown[2:]
    assert len(notices) == 3
    assert notices[0]["title"] == "8 more in PPMA"
    assert notices[0]["itemId"] is None
    assert [n["title"] for n in notices[1:]] == ["Notice 10", "Notice 11"]


def test_same_second_items_follow_the_feeds_order_and_bad_files_are_ignored(
    tmp_path: Path,
) -> None:
    seen = tmp_path / "inbox-seen.json"
    seen.write_text("not json")
    at = "2026-10-18T10:00:00+00:00"
    a = _item(1, created_at=at, id="01KA", title="A")
    b = _item(2, created_at=at, id="01KB", title="B")
    c = _item(3, created_at=at, id="01KC", title="C")
    shown = _watch(seen, [[a], [c, b, a]])
    assert [n["title"] for n in shown[2:]] == ["B", "C"]


def test_main_wires_the_feed_reader_and_opens_the_item() -> None:
    main = (DESKTOP / "main.js").read_text()
    assert 'require("./inbox")' in main
    assert "/_local/feed" in main
    assert "ppma:open-item" in main
    assert "did-finish-load" in main
    preload = (DESKTOP / "preload.js").read_text()
    assert "onOpenItem" in preload
    # #738: one claim for both paths; the feed's questions open the window and answer the feed
    assert "claim: claimOnce" in main
    # #746 review: where notifications cannot show, the watcher claims nothing, so the
    # connector's own path still shows (and falls back)
    assert "claim: (id) => Notification.isSupported() && claimOnce(id)" in main
    # #1200 review F2: deferring a referenced notice only where a notification can be shown,
    # so unsupported platforms keep the claim/notify/503 fallback above
    assert "defer: (notice) => Boolean(notice.ref) && Notification.isSupported()" in main
    # #1200 review F6: an older PPMA without the budgeted poll route keeps the plain feed reader
    assert "response.status === 404 || response.status === 405" in main
    assert "/_local/feed`" in main
    assert "ask: showAsk" in main
    assert "answer: answerFeed" in main
    assert "/answer`" in main
    # #1043: typed text reaches the watcher through the ask channel, so a window an answer is
    # being written in is never closed for idle
    assert '"ppma-ask:activity"' in main
    assert "activity" in (DESKTOP / "askpreload.js").read_text()
    # #1043: a window the person closes is a dismissal (the close mark and Escape land the same
    # IPC), the
    # app quitting is not, and a dismissal reaches the feed's dismiss route once
    assert "dismiss: dismissFeed" in main
    assert "/dismiss`" in main
    assert 'settle({ status: quitting || taken ? "closed" : "dismissed" })' in main
    # #1077 review F6: a close during delivery waits for it; a refused answer goes back to the
    # watcher (which retries and reopens), never lost
    assert "closedWhileDelivering = true" in main
    assert "settle(taken ? { ...result, delivered: true } : result)" in main
    assert "answer.dismiss === true" in main
    assert "dismiss" in (DESKTOP / "askpreload.js").read_text()
    # #1077 review F2: an input method's Escape cancels its composition, never the question
    assert "!event.isComposing" in (DESKTOP / "askpage.js").read_text()


def test_held_items_are_not_seen_until_the_core_releases_them(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"
    held = _item(1, interruption="held")
    ready = _item(1, interruption="ready")
    shown = _watch(seen, [[held], [held], [ready], [ready]])
    assert [n["itemId"] for n in shown if isinstance(n, dict)] == [ready["id"]]
    # Persistent local display receipts still prevent another banner after a desktop restart.
    assert [n for n in _watch(seen, [[ready]]) if isinstance(n, dict)] == []


def test_a_released_item_on_the_first_poll_is_news(tmp_path: Path) -> None:
    ready = _item(1, interruption="ready")
    shown = _watch(tmp_path / "seen.json", [[ready]])
    assert [n["itemId"] for n in shown if isinstance(n, dict)] == [ready["id"]]


def test_a_held_question_opens_only_after_release_and_closes_at_expiry(tmp_path: Path) -> None:
    question = _item(1, kind="question", status="pending", options=["Yes"], interruption="held")
    out = _node(
        """
      (async () => {
        let item = __QUESTION__, opened = 0, closed = 0;
        const w = i.watchInbox({
          read: async () => [item], announce: () => {}, timers:false, seen:__SEEN__,
          ask: (_question, signal) => { opened++; signal.addEventListener("abort", () => closed++);
            return new Promise(() => {}); },
        });
        await w.tick(); await new Promise(r=>setImmediate(r));
        const held = opened;
        item = {...item, interruption:"ready"};
        await w.tick(); await new Promise(r=>setImmediate(r));
        const released = opened;
        item = {...item, status:"expired", interruption:"held"};
        await w.tick();
        w.stop();
        console.log(JSON.stringify({held, released, closed}));
      })();
    """.replace("__QUESTION__", json.dumps(question)).replace(
            "__SEEN__", json.dumps(str(tmp_path / "seen.json"))
        )
    )
    assert out == {"held": 0, "released": 1, "closed": 1}


def test_a_window_open_across_quiet_hours_stays_open(tmp_path: Path) -> None:
    # OpenCode F7: a held question is still listed, so the watcher must not read it as answered
    # and abort the window (losing typed text) when quiet hours begin.
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False)
    held = q | {"interruption": "held"}
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [q], [held], [held], [q | {"status": "answered"}]],
        [None],
        [0, 0, 0, 0, 0],
    )
    # One window, closed only when the feed answers the question.
    assert [entry[0] for entry in log] == ["notice", "open", "closed"]


def test_ask_me_later_survives_a_held_read_and_opens_when_released(tmp_path: Path) -> None:
    # OpenCode F7: the question may be held again (a new local day); *Ask me later* stays queued
    # and opens the window at the next allowed moment instead of being silently dropped.
    q = _item(2, **QUESTION, options=["Yes"], allow_free_text=False)
    held = q | {"interruption": "held"}
    later = 10 * 60 * 1000
    log = _asking(
        tmp_path / "seen.json",
        [[_item(1)], [q], [held], [held], [q]],
        [{"status": "later"}],
        [0, 0, later + 1000, later + 2000, later + 3000],
    )
    assert [entry[0] for entry in log] == ["notice", "open", "open"]


def _replies(seen: Path, feeds: list[list[dict[str, Any]]], focus: list[bool], now: str) -> Any:
    """Tick once per feed with the window focused as ``focus`` says; the shown notices."""
    return _node(
        f"""
        const feeds = {json.dumps(feeds)};
        const focus = {json.dumps(focus)};
        const shown = [];
        (async () => {{
          let k = 0;
          const w = i.watchInbox({{
            read: async () => feeds[k],
            announce: (notice) => shown.push(notice),
            focused: () => focus[k],
            now: () => Date.parse({json.dumps(now)}),
            seen: {json.dumps(str(seen))},
            timers: false,
          }});
          for (; k < feeds.length; k += 1) await w.tick();
          console.log(JSON.stringify(shown));
        }})();
        """
    )


def _reply(n: int, **fields: Any) -> dict[str, Any]:
    return _item(n, kind="answer", title="PPMA", body=f"reply {n}", interruption="ready") | fields


def test_a_reply_to_the_owners_request_is_announced_while_the_window_is_not_focused(
    tmp_path: Path,
) -> None:
    """#919: the request box's answer is announced once, when PPMA's window is not focused."""
    seen = tmp_path / "seen.json"
    now = "2026-10-18T10:05:00+00:00"
    shown = _replies(seen, [[], [_reply(1)], [_reply(1)]], [False, False, False], now)
    assert [(n["title"], n["body"], n["itemId"]) for n in shown] == [
        ("PPMA replied to your request", "reply 1", _reply(1)["id"])
    ]
    # a restart announces it no second time
    assert _replies(seen, [[_reply(1)]], [False], now) == []


def test_a_reply_arriving_while_the_window_is_focused_is_never_announced(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"
    now = "2026-10-18T10:05:00+00:00"
    # seen while focused: the owner saw it in the window, so leaving the window later is no news
    assert _replies(seen, [[], [_reply(1)], [_reply(1)]], [False, True, False], now) == []


def test_an_old_reply_seen_for_the_first_time_is_no_arrival(tmp_path: Path) -> None:
    """A reply restored after a restart (or an upgrade that starts listing replies) is not news."""
    seen = tmp_path / "seen.json"
    much_later = "2026-10-18T11:00:00+00:00"
    assert _replies(seen, [[], [_reply(1)]], [False, False], much_later) == []


def test_main_announces_replies_only_while_its_window_is_unfocused() -> None:
    main = (DESKTOP / "main.js").read_text()
    assert "focused: () => Boolean(win && !win.isDestroyed() && win.isFocused())" in main
