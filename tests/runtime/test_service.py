"""Integration tests for ``ppma.runtime.service`` — the full Runtime object graph.

These wire the real Core over fake adapters and in-memory stores and drive the doorbell, delivery
and converse paths end to end, exercising the fake-profile rules (docs/plans/2026-10-09-phase2-
fake-backend.md decision 5) through the production Runtime → Core → commit path.
"""

import asyncio
from datetime import timedelta
from pathlib import Path

import anyio
import pytest

from ppma.core.expiry import ExpiryPolicy
from ppma.core.triggers import EventTrigger
from ppma.hyper_agent.adapters.models.fake import FakeDecider
from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult
from ppma.missions.sandbox import Sandbox
from ppma.runtime.demo.clock import DemoClock
from ppma.runtime.ingress.router import Router
from ppma.runtime.service import Runtime, _causes
from ppma_contracts.converse import ConverseDelta, ConverseDone, ConverseRequest
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import PPMA_DISPATCH_UPDATED, PPMA_MEMORY_UPDATED, UI_NOTIFY
from tests.runtime import helpers

_SPACE = "space1"


class _SlowHarness:
    """A harness whose ``run`` never finishes, to hold a dispatch in flight during ``stop``."""

    def __init__(self) -> None:
        self.started = asyncio.Event()

    @property
    def name(self) -> str:
        return "slow"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.started.set()
        await asyncio.sleep(3600)
        raise AssertionError("the slow harness must be cancelled by stop()")


def _manifest() -> AppManifest:
    return AppManifest(app="notes", version="1.0.0", display_name="Notes")


@pytest.mark.anyio
async def test_user_correction_commits_a_statement_and_delivers_memory_updated(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[
                    helpers.event(_SPACE, "user.correction", payload={"text": "prefers mornings"})
                ]
            ),
        )

        entries = await helpers.collect_until(
            stream, lambda entry: entry.message.type == PPMA_MEMORY_UPDATED
        )
        assert [entry.message.type for entry in entries] == [PPMA_MEMORY_UPDATED]
        view = await built.views.memory_view(_SPACE, "about_me")
        assert view is not None
        assert [statement.text for statement in view.statements] == ["prefers mornings"]
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_request_with_manifest_delivers_a_notify_command(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[helpers.event(_SPACE, "user.request", payload={"text": "remind me"})]
            ),
        )

        entries = await helpers.collect_until(stream, lambda entry: entry.message.type == UI_NOTIFY)
        command = entries[-1].message
        assert command.type == UI_NOTIFY
        assert command.target == "notes"
        assert command.confidence == 0.5
        assert command.rationale == "Acknowledge the user's request"
        assert command.decision_id is not None
        explanation = await built.views.explanation(_SPACE, command.decision_id)
        assert explanation is not None
        assert explanation.rationale == command.rationale
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_request_without_manifest_drops_the_command_but_stays_explainable(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[helpers.event(_SPACE, "user.request", payload={"text": "remind me"})]
            ),
        )

        decisions = await helpers.await_decisions(built.state, _SPACE)
        assert len(decisions) == 1
        decision_id = decisions[0].key.removeprefix("decisions/")
        explanation = await built.views.explanation(_SPACE, decision_id)
        assert explanation is not None
        assert "not issued: no manifest for app 'notes'" in explanation.rationale
        ledger_entries = list(await built.ledger.read(_SPACE, after=0, limit=100))
        assert not any(entry.message.type == UI_NOTIFY for entry in ledger_entries)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_explore_request_runs_the_dispatch_lifecycle_and_delivers_a_brief(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[
                    helpers.event(_SPACE, "user.request", payload={"text": "explore: quantum dots"})
                ]
            ),
        )

        entries = await helpers.collect_until(
            stream,
            lambda entry: (
                entry.message.type == PPMA_DISPATCH_UPDATED
                and entry.message.payload.get("status") == "completed"
            ),
        )
        statuses = [
            entry.message.payload["status"]
            for entry in entries
            if entry.message.type == PPMA_DISPATCH_UPDATED
        ]
        assert statuses == ["queued", "running", "reviewing", "completed"]
        briefs = [entry for entry in entries if entry.message.type == "ui.deliver_brief"]
        assert len(briefs) == 1
        assert briefs[0].message.target == "notes"
        assert briefs[0].message.confidence == 0.5
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_converse_streams_deltas_that_join_to_the_reply(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        request = ConverseRequest(app="notes", text="hello world")
        frames = []
        async for frame in built.runtime.converse(_SPACE, request):
            frames.append(frame)

        deltas = [frame for frame in frames if isinstance(frame, ConverseDelta)]
        assert "".join(delta.text for delta in deltas) == "fake: hello world"
        done = frames[-1]
        assert isinstance(done, ConverseDone)
        assert done.correlation_id is not None
        explanation = await built.views.explanation(_SPACE, done.decision_id)
        assert explanation is not None
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_converse_without_correlation_id_threads_one_through_the_turn(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        request = ConverseRequest(app="notes", text="thread me")
        frames: list[object] = []
        async for frame in built.runtime.converse(_SPACE, request):
            frames.append(frame)

        done = frames[-1]
        assert isinstance(done, ConverseDone)
        correlation_id = done.correlation_id
        assert correlation_id is not None

        entries = list(await built.ledger.read(_SPACE, after=0, limit=100))
        turns = [entry for entry in entries if entry.message.type == "converse.turn"]
        assert [turn.message.payload["role"] for turn in turns] == ["user", "assistant"]
        assert all(turn.message.correlation_id == correlation_id for turn in turns)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_stop_returns_promptly_while_a_dispatch_is_inflight(tmp_path: Path) -> None:
    slow = _SlowHarness()
    built = helpers.build_runtime(tmp_path, harness=slow)
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[helpers.event(_SPACE, "user.request", payload={"text": "explore: topic"})]
            ),
        )
        with anyio.fail_after(5.0):
            await slow.started.wait()
    finally:
        with anyio.fail_after(2.0):
            await built.runtime.stop()


@pytest.mark.anyio
async def test_dispatch_budget_expires_when_virtual_time_advances(tmp_path: Path) -> None:
    clock = DemoClock()
    slow = _SlowHarness()
    built = helpers.build_runtime(tmp_path, harness=slow)
    runtime = Runtime(
        built.core,
        Router(FakeDecider()),
        built.ledger,
        slow,
        Sandbox(tmp_path),
        clock=clock.now,
        sleep=clock.sleep,
    )
    await built.core.register_manifest(_manifest())
    await runtime.start()
    try:
        stream = runtime.delivery.stream(_SPACE, "notes")
        await runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[
                    helpers.event(
                        _SPACE,
                        "user.request",
                        payload={"text": "explore: topic"},
                    )
                ]
            ),
        )
        await slow.started.wait()
        # Let the timeout coroutine register its virtual waiter without advancing wall time.
        await asyncio.sleep(0)
        await clock.advance_seconds(301)
        with anyio.fail_after(1):
            entries = await helpers.collect_until(
                stream,
                lambda entry: (
                    entry.message.type == PPMA_DISPATCH_UPDATED
                    and entry.message.payload.get("status") == "failed"
                ),
            )
        assert entries[-1].message.payload["status"] == "failed"
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_issued_command_schedules_an_expiry_timer_that_fires(tmp_path: Path) -> None:
    built = helpers.build_runtime(
        tmp_path,
        expiry=ExpiryPolicy(per_type={}, default=timedelta(milliseconds=50)),
        expiry_grace=timedelta(milliseconds=10),
    )
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[helpers.event(_SPACE, "user.request", payload={"text": "remind me"})]
            ),
        )
        entries = await helpers.collect_until(stream, lambda entry: entry.message.type == UI_NOTIFY)
        command_id = entries[-1].message.id

        async def expiry_fired() -> bool:
            for record in await built.state.list(_SPACE, prefix="decisions/"):
                if record.value.get("trigger") == f"timer:expiry:{command_id}":
                    return True
            return False

        with anyio.fail_after(5.0):
            while not await expiry_fired():
                await anyio.sleep(0.01)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_unknown_event_type_is_recorded_but_triaged_to_none(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        message = helpers.event(_SPACE, "notes.unknown_event")
        await built.runtime.doorbell.ingest(_SPACE, MessageBatch(messages=[message]))

        assert (await built.ledger.get(_SPACE, message.id)) is not None
        await anyio.sleep(0.05)
        assert list(await built.state.list(_SPACE, prefix="decisions/")) == []
    finally:
        await built.runtime.stop()


def test_a_batched_event_trigger_causes_the_whole_batch() -> None:
    messages = tuple(helpers.event(_SPACE, "notes.page_saved") for _ in range(3))
    single = EventTrigger(_SPACE, 1, messages[0])
    batched = EventTrigger(_SPACE, 1, messages[0], batch=messages)
    assert _causes(single) == (messages[0].id,)
    assert _causes(batched) == tuple(message.id for message in messages)
