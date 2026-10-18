"""Behavioural tests for ``NotifyApp`` (#548): notifications, questions and briefs, offline."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

import pytest
from ppma_bridge.sdk.dialogs import LATER, NoAnswer

from ppma_contracts.standard import UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY

pytestmark = pytest.mark.anyio


async def test_notify_is_shown(harness: Any, command: Any) -> None:
    cmd = command(UI_NOTIFY, args={"title": "Hi", "body": "There", "severity": "warning"})
    await harness.runtime._handle_command(cmd)
    await harness.runtime.flush()

    assert harness.asker.notifications == [("Hi", "There", "attention")]
    payload = harness.backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["path"] == "auto"
    assert payload["result"] == {"shown": True}


async def test_ask_with_two_options_becomes_buttons(harness: Any, command: Any) -> None:
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]})
    await harness.runtime._handle_command(cmd)
    assert [q.command_id for q in harness.runtime.pending_questions()] == [cmd.id]

    harness.asker.queue = ["No"]
    await harness.app.step()
    await harness.runtime.flush()

    assert harness.asker.calls == [("choose", "Tea?", ["Yes", "No"], 300.0)]
    result = harness.backend.outcome_posts()[-1]["payload"]["result"]
    assert result == {"answer": "No", "option_index": 1}
    assert harness.runtime.pending_questions() == []


async def test_ask_with_five_options_becomes_a_list(harness: Any, command: Any) -> None:
    options = ["one", "two", "three", "four", "five"]
    cmd = command(UI_ASK, args={"question": "Pick?", "options": options})
    await harness.runtime._handle_command(cmd)

    harness.asker.queue = ["four"]
    await harness.app.step()
    await harness.runtime.flush()

    assert harness.asker.calls == [("pick", "Pick?", options, 300.0)]
    result = harness.backend.outcome_posts()[-1]["payload"]["result"]
    assert result == {"answer": "four", "option_index": 3}


async def test_ask_without_options_is_free_text(harness: Any, command: Any) -> None:
    cmd = command(UI_ASK, args={"question": "How many?", "options": None})
    await harness.runtime._handle_command(cmd)

    harness.asker.queue = ["seven"]
    await harness.app.step()
    await harness.runtime.flush()

    assert harness.asker.calls == [("text", "How many?", None, 300.0)]
    result = harness.backend.outcome_posts()[-1]["payload"]["result"]
    assert result == {"answer": "seven", "option_index": None}


async def test_closed_dialog_is_dismissed(harness: Any, command: Any) -> None:
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]})
    await harness.runtime._handle_command(cmd)

    harness.asker.queue = [None]
    await harness.app.step()
    await harness.runtime.flush()

    payload = harness.backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "dismissed"
    assert payload["path"] == "asked"


async def test_timed_out_dialog_expires(harness: Any, command: Any) -> None:
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]}, expires_in=1.0)
    await harness.runtime._handle_command(cmd)

    harness.asker.queue = [NoAnswer("timed out")]
    harness.asker.on_ask = lambda: harness.clock.advance(timedelta(seconds=2))
    await harness.app.step()
    await harness.runtime.flush()

    payload = harness.backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "expired"
    assert payload["path"] == "asked"


async def test_expired_question_is_not_shown(harness: Any, command: Any) -> None:
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]}, expires_in=1.0)
    await harness.runtime._handle_command(cmd)

    harness.clock.advance(timedelta(seconds=2))
    await harness.app.step()
    await harness.runtime.flush()

    assert harness.asker.calls == []
    assert harness.backend.outcome_posts()[-1]["payload"]["status"] == "expired"


async def test_a_dialog_that_timed_out_before_the_deadline_is_shown_again(
    harness: Any, command: Any
) -> None:
    # Dialogs wait at most an hour; a question due tomorrow must not be dismissed after one.
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]})
    await harness.runtime._handle_command(cmd)

    harness.asker.queue = [NoAnswer("timed out"), "Yes"]
    await harness.app.step()
    assert harness.runtime.pending_questions() != []
    await harness.app.step()
    await harness.runtime.flush()

    assert len(harness.asker.calls) == 2
    payload = harness.backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["result"] == {"answer": "Yes", "option_index": 0}


async def test_without_dialogs_a_question_stays_pending(harness: Any, command: Any) -> None:
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]})
    await harness.runtime._handle_command(cmd)

    harness.asker.queue = [NoAnswer("no dialogs here")]
    await harness.app.step()
    await harness.runtime.flush()

    assert harness.runtime.pending_questions() != []
    assert harness.backend.outcome_posts() == []


async def test_question_is_shown_once(harness: Any, command: Any) -> None:
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]}, expires_in=1.0)
    await harness.runtime._handle_command(cmd)

    harness.asker.queue = [None]
    harness.asker.on_ask = lambda: harness.clock.advance(timedelta(seconds=2))
    await harness.app.step()
    await harness.app.step()

    assert len(harness.asker.calls) == 1


async def test_brief_is_saved_and_notified(harness: Any, command: Any) -> None:
    body = "# Weekly brief\n\nAll good.\n"
    cmd = command(UI_DELIVER_BRIEF, args={"title": "Weekly brief", "body_markdown": body})
    await harness.runtime._handle_command(cmd)
    await harness.runtime.flush()

    name = f"20261018T120000Z-{cmd.id}.md"
    path = harness.data_dir / "briefs" / name
    assert path.read_text(encoding="utf-8") == body
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert harness.asker.notifications == [("Weekly brief", "# Weekly brief", "update")]
    assert harness.backend.outcome_posts()[-1]["payload"]["result"] == {"saved": name}


async def test_a_settled_question_is_forgotten(harness: Any, command: Any) -> None:
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]})
    await harness.runtime._handle_command(cmd)

    harness.asker.queue = ["Yes"]
    await harness.app.step()
    await harness.runtime.flush()
    await harness.app.step()

    assert harness.runtime.pending_questions() == []
    assert harness.app._shown == set()


async def test_ask_me_later_keeps_the_question_and_shows_it_again_later(
    harness: Any, command: Any
) -> None:
    # #621: a third way out besides the options: not now, and not a dismissal.
    cmd = command(UI_ASK, args={"question": "Tea?", "options": ["Yes", "No"]}, expires_in=3600)
    await harness.runtime._handle_command(cmd)
    harness.asker.queue = [LATER]
    await harness.app.step()
    assert [q.command_id for q in harness.runtime.pending_questions()] == [cmd.id]
    assert harness.asker.whys[0].decision_id == cmd.decision_id
    await harness.app.step()
    assert len(harness.asker.calls) == 1  # put off
    harness.clock.advance(timedelta(minutes=10))
    harness.asker.queue = ["Yes"]
    await harness.app.step()
    await harness.runtime.flush()
    assert len(harness.asker.calls) == 2
    assert harness.runtime.pending_questions() == []
