"""Tests for ``ppma.runtime.ingress.doorbell`` — batch validation, recording and dedupe."""

from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from ppma.core.triggers import EventTrigger
from ppma.hyper_agent.adapters.models.fake import FakeDecider
from ppma.runtime.ingress.doorbell import Doorbell, IngestRejected
from ppma.runtime.ingress.router import Router
from ppma.runtime.lanes import LaneItem, Lanes
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.errors import COMMANDS_NOT_ACCEPTED, SPACE_MISMATCH, VALIDATION
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers

_SPACE = "space1"
_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)


def _command(space: str) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type="ui.notify",
        space=space,
        source=Source(app="ppma", app_version="0.0.0"),
        target="notes",
        occurred_at=_NOW,
        expires_at=datetime(2026, 10, 10, 12, 0, 0, tzinfo=UTC),
        confidence=0.5,
        rationale="why",
        decision_id=new_ulid(),
        payload={"title": "hi", "body": "there"},
    )


@pytest.mark.anyio
async def test_doorbell_rejects_command_batch_and_records_nothing(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    command = _command(_SPACE)
    batch = MessageBatch(messages=[command])

    with pytest.raises(IngestRejected) as exc:
        await built.runtime.doorbell.ingest(_SPACE, batch)

    assert exc.value.code == COMMANDS_NOT_ACCEPTED
    assert exc.value.ids == [command.id]
    assert list(await built.ledger.read(_SPACE, after=0, limit=100)) == []
    assert list(await built.state.list(_SPACE, prefix="")) == []


@pytest.mark.anyio
async def test_doorbell_rejects_space_mismatch_and_records_nothing(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    message = helpers.event("other-space", "notes.page_saved")
    batch = MessageBatch(messages=[message])

    with pytest.raises(IngestRejected) as exc:
        await built.runtime.doorbell.ingest(_SPACE, batch)

    assert exc.value.code == SPACE_MISMATCH
    assert exc.value.ids == [message.id]
    assert list(await built.ledger.read(_SPACE, after=0, limit=100)) == []
    assert list(await built.state.list(_SPACE, prefix="")) == []


@pytest.mark.anyio
async def test_doorbell_reports_duplicates_on_repost(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    message = helpers.event(_SPACE, "notes.page_saved")
    batch = MessageBatch(messages=[message])

    first = await built.runtime.doorbell.ingest(_SPACE, batch)
    second = await built.runtime.doorbell.ingest(_SPACE, batch)

    assert first.accepted == [message.id]
    assert first.duplicates == []
    assert second.accepted == []
    assert second.duplicates == [message.id]
    entries = list(await built.ledger.read(_SPACE, after=0, limit=100))
    assert [entry.message.id for entry in entries] == [message.id]


@pytest.mark.anyio
async def test_doorbell_rejects_ppma_sourced_message(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    message = helpers.event(_SPACE, "notes.page_saved", app="ppma")
    batch = MessageBatch(messages=[message])

    with pytest.raises(IngestRejected) as exc:
        await built.runtime.doorbell.ingest(_SPACE, batch)

    assert exc.value.code == VALIDATION
    assert exc.value.ids == [message.id]
    assert list(await built.ledger.read(_SPACE, after=0, limit=100)) == []


@pytest.mark.anyio
async def test_doorbell_rejects_outcome_without_causation_id(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    message = helpers.event(
        _SPACE, "command.outcome", payload={"status": "executed", "path": "auto"}
    )
    batch = MessageBatch(messages=[message])

    with pytest.raises(IngestRejected) as exc:
        await built.runtime.doorbell.ingest(_SPACE, batch)

    assert exc.value.code == VALIDATION
    assert exc.value.ids == [message.id]
    assert "causation_id" in exc.value.detail
    assert list(await built.ledger.read(_SPACE, after=0, limit=100)) == []


@pytest.mark.anyio
async def test_doorbell_rejects_app_sent_reserved_type(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    message = helpers.event(
        _SPACE, "ppma.memory_updated", payload={"view": "about_me", "version": 1}
    )
    batch = MessageBatch(messages=[message])

    with pytest.raises(IngestRejected) as exc:
        await built.runtime.doorbell.ingest(_SPACE, batch)

    assert exc.value.code == VALIDATION
    assert exc.value.ids == [message.id]
    assert list(await built.ledger.read(_SPACE, after=0, limit=100)) == []


@pytest.mark.anyio
async def test_doorbell_rejects_invalid_standard_payload(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    message = helpers.event(_SPACE, "user.correction", payload={})
    batch = MessageBatch(messages=[message])

    with pytest.raises(IngestRejected) as exc:
        await built.runtime.doorbell.ingest(_SPACE, batch)

    assert exc.value.code == VALIDATION
    assert exc.value.ids == [message.id]
    assert list(await built.ledger.read(_SPACE, after=0, limit=100)) == []


@pytest.mark.anyio
async def test_doorbell_rejects_whole_batch_when_one_message_is_invalid(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    valid = helpers.event(_SPACE, "notes.page_saved")
    invalid = helpers.event(_SPACE, "notes.page_saved", app="ppma")
    batch = MessageBatch(messages=[valid, invalid])

    with pytest.raises(IngestRejected) as exc:
        await built.runtime.doorbell.ingest(_SPACE, batch)

    assert exc.value.code == VALIDATION
    assert exc.value.ids == [invalid.id]
    assert list(await built.ledger.read(_SPACE, after=0, limit=100)) == []


class _Capture:
    """A lane stand-in that records what ``record_batch`` submits."""

    def __init__(self) -> None:
        self.items: list[LaneItem] = []

    def submit_detached(self, item: LaneItem) -> None:
        self.items.append(item)


def _batching_doorbell(built: helpers.Built, lane: _Capture) -> Doorbell:
    return Doorbell(
        built.core,
        Router(FakeDecider(rules={"runtime.triage": "attend"})),
        cast(Lanes, {"background": lane}),
    )


@pytest.mark.anyio
async def test_record_batch_tags_every_background_event_with_the_same_batch(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    lane = _Capture()
    doorbell = _batching_doorbell(built, lane)
    messages = [
        helpers.event(_SPACE, "notes.page_saved"),
        helpers.event(_SPACE, "calendar.event_created"),
        helpers.event(_SPACE, "diet.meal_logged"),
    ]

    await doorbell.record_batch(_SPACE, messages)

    triggers = [item.trigger for item in lane.items]
    assert all(isinstance(trigger, EventTrigger) for trigger in triggers)
    events = cast(list[EventTrigger], triggers)
    assert [event.message.id for event in events] == [message.id for message in messages]
    assert [event.batch for event in events] == [tuple(messages)] * 3


@pytest.mark.anyio
async def test_record_batch_of_one_is_not_tagged_as_a_batch(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    lane = _Capture()
    doorbell = _batching_doorbell(built, lane)
    message = helpers.event(_SPACE, "notes.page_saved")

    await doorbell.record_batch(_SPACE, [message])

    trigger = lane.items[0].trigger
    assert isinstance(trigger, EventTrigger)
    assert trigger.message.id == message.id
    assert trigger.batch == ()


class _LedgerWatchingCapture(_Capture):
    """A lane stand-in that notes how much of the batch is in the ledger at each submit."""

    def __init__(self, built: helpers.Built) -> None:
        super().__init__()
        self._built = built
        self.recorded_at_submit: list[int] = []

    def submit_detached(self, item: LaneItem) -> None:
        super().submit_detached(item)
        self.recorded_at_submit.append(len(self._built.ledger._entries.get(_SPACE, [])))


@pytest.mark.anyio
async def test_record_batch_records_the_whole_batch_before_any_member_is_submitted(
    tmp_path: Path,
) -> None:
    # A replay answers at once, so a member submitted early could commit its decision between
    # later ingests and change the ledger order between record and replay (PPMA#168).
    built = helpers.build_runtime(tmp_path)
    lane = _LedgerWatchingCapture(built)
    doorbell = _batching_doorbell(built, lane)
    messages = [
        helpers.event(_SPACE, "notes.page_saved"),
        helpers.event(_SPACE, "calendar.event_created"),
        helpers.event(_SPACE, "diet.meal_logged"),
    ]

    await doorbell.record_batch(_SPACE, messages)

    assert lane.recorded_at_submit == [3, 3, 3]
