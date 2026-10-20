"""Tests for the runtime's question path: ``ui.ask`` waits for the user (AGENTS.md §6).

A question is not a confirmation: on arrival it is claimed ``new → asking`` and listed by
``pending_questions``; the user's answer becomes the outcome ``result``. These tests are
deterministic and offline, like the rest of the runtime suite.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from ppma_bridge.sdk import AppRuntime, ManualClock
from pydantic import ValidationError

from ppma_contracts.envelope import Message

pytestmark = pytest.mark.anyio

CommandFactory = Callable[..., Message]


async def test_headless_question_rejects_with_question_specific_reason(
    runtime_factory: Callable[..., AppRuntime],
    tmp_path: Any,
    backend: Any,
    command: CommandFactory,
) -> None:
    app = runtime_factory(tmp_path / "headless-question.db", can_ask=False)
    app.question("ui.ask")
    cmd = command("ui.ask", args={"question": "How are you?"})
    await app._handle_command(cmd)
    await app.deliver_outbox()

    assert app.pending_questions() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "rejected"
    assert payload["path"] == "auto"
    assert "question requires the user" in payload["detail"]
    assert "confirmation" not in payload["detail"]


async def test_headless_recovery_rejects_pending_question(
    runtime_factory: Callable[..., AppRuntime],
    tmp_path: Any,
    backend: Any,
    command: CommandFactory,
) -> None:
    store = tmp_path / "headless-question-recovery.db"
    first = runtime_factory(store)
    first.question("ui.ask")
    cmd = command("ui.ask", args={"question": "How are you?"})
    await first._handle_command(cmd)
    assert len(first.pending_questions()) == 1

    second = runtime_factory(store, can_ask=False)
    second.question("ui.ask")
    await second._recover()
    await second.deliver_outbox()

    assert second.pending_questions() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "rejected"
    assert "question requires the user" in payload["detail"]


async def test_question_waits_then_answer_executes(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    runtime.question("ui.ask")

    cmd = command(
        "ui.ask",
        args={"question": "Feeling OK?", "options": ["I'm fine", "Log symptoms"]},
        confidence=1.0,
    )
    await runtime._handle_command(cmd)

    assert runtime.pending_confirmations() == []
    pending = runtime.pending_questions()
    assert [item.command_id for item in pending] == [cmd.id]
    assert pending[0].tool == "ui.ask"
    assert pending[0].args["question"] == "Feeling OK?"
    assert pending[0].decision_id == cmd.decision_id

    await runtime.answer(cmd.id, {"answer": "I'm fine", "option_index": 0})
    await runtime.deliver_outbox()

    assert runtime.pending_questions() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["path"] == "asked"
    assert payload["result"] == {"answer": "I'm fine", "option_index": 0}


async def test_question_dismiss_reports_dismissed(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    runtime.question("ui.ask")

    cmd = command("ui.ask", args={"question": "How was the run?"})
    await runtime._handle_command(cmd)
    assert runtime.pending_questions() != []

    await runtime.dismiss_question(cmd.id)
    await runtime.deliver_outbox()

    assert runtime.pending_questions() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "dismissed"
    assert payload["path"] == "asked"


async def test_question_expiry_sweeps_to_expired_asked(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    runtime.question("ui.ask")

    cmd = command("ui.ask", args={"question": "Still there?"}, expires_in=10)
    await runtime._handle_command(cmd)
    assert runtime.pending_questions() != []

    clock.advance(timedelta(seconds=11))
    await runtime._sweep_expired()
    await runtime.deliver_outbox()

    assert runtime.pending_questions() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "expired"
    assert payload["path"] == "asked"


async def test_answer_racing_expiry_reports_one_outcome(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    """An answer and the expiry sweep that race the same question yield exactly one outcome."""
    runtime.question("ui.ask")

    cmd = command("ui.ask", args={"question": "Pick one"}, expires_in=10)
    await runtime._handle_command(cmd)

    clock.advance(timedelta(seconds=11))
    await asyncio.gather(
        runtime.answer(cmd.id, {"answer": "late"}),
        runtime._sweep_expired(),
        return_exceptions=True,
    )
    await runtime.deliver_outbox()

    outcomes = [p for p in backend.outcome_posts() if p["causation_id"] == cmd.id]
    assert len(outcomes) == 1
    assert outcomes[0]["payload"]["status"] == "expired"
    assert outcomes[0]["payload"]["path"] == "asked"
    assert runtime.pending_questions() == []


async def test_double_answer_reports_one_outcome(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    runtime.question("ui.ask")

    cmd = command("ui.ask", args={"question": "Pick one"})
    await runtime._handle_command(cmd)

    results = await asyncio.gather(
        runtime.answer(cmd.id, {"answer": "a"}),
        runtime.answer(cmd.id, {"answer": "b"}),
        return_exceptions=True,
    )
    await runtime.deliver_outbox()

    assert sum(isinstance(item, KeyError) for item in results) == 1
    outcomes = [p for p in backend.outcome_posts() if p["causation_id"] == cmd.id]
    assert len(outcomes) == 1
    assert outcomes[0]["payload"]["result"]["answer"] in {"a", "b"}


async def test_replay_after_answer_resends_identical_outcome(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    runtime.question("ui.ask")

    cmd = command("ui.ask", args={"question": "Pick one"})
    await runtime._handle_command(cmd)
    await runtime.answer(cmd.id, {"answer": "a"})
    await runtime.deliver_outbox()
    assert len(backend.outcome_posts()) == 1

    await runtime._handle_command(cmd)  # stream replay of the same command
    await runtime.deliver_outbox()

    posted = backend.outcome_posts()
    assert len(posted) == 2
    assert posted[0] == posted[1]
    assert runtime.pending_questions() == []


async def test_invalid_answer_leaves_question_pending(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    runtime.question("ui.ask")

    cmd = command("ui.ask", args={"question": "Pick one"})
    await runtime._handle_command(cmd)

    with pytest.raises(ValidationError):
        await runtime.answer(cmd.id, {"nope": 1})

    assert [item.command_id for item in runtime.pending_questions()] == [cmd.id]
    assert backend.outcome_posts() == []


async def test_question_with_invalid_args_is_rejected_on_arrival(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    runtime.question("ui.ask")

    cmd = command("ui.ask", args={"options": ["a", "b"]})  # missing required question
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert runtime.pending_questions() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "rejected"
    assert payload["path"] == "auto"


async def test_standard_handler_receives_decision_id(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    seen: list[str | None] = []

    @runtime.standard("ui.notify")
    async def notify(call: Any) -> dict[str, Any]:
        seen.append(call.decision_id)
        return {}

    cmd = command("ui.notify", args={"title": "Hi", "body": "there"})
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert seen == [cmd.decision_id]
