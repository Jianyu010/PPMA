"""Tests for ``ppma.runtime.ingress.doorbell`` — batch validation, recording and dedupe."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.runtime.ingress.doorbell import IngestRejected
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.errors import COMMANDS_NOT_ACCEPTED, FORBIDDEN, SPACE_MISMATCH, VALIDATION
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


@pytest.mark.anyio
async def test_doorbell_rejects_a_batch_from_another_app_and_records_nothing(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    own = helpers.event(_SPACE, "notes.page_saved", app="notes")
    forged = helpers.event(_SPACE, "mail.received", app="mail")

    with pytest.raises(IngestRejected) as exc:
        await built.runtime.doorbell.ingest(
            _SPACE, MessageBatch(messages=[own, forged]), source_app="notes"
        )

    assert (exc.value.status, exc.value.code, exc.value.ids) == (403, FORBIDDEN, [forged.id])
    assert list(await built.ledger.read(_SPACE, after=0, limit=100)) == []


@pytest.mark.anyio
async def test_doorbell_accepts_a_bound_apps_own_messages(tmp_path: Path) -> None:
    built = helpers.build_runtime(tmp_path)
    own = helpers.event(_SPACE, "notes.page_saved", app="notes")

    result = await built.runtime.doorbell.ingest(
        _SPACE, MessageBatch(messages=[own]), source_app="notes"
    )

    assert result.accepted == [own.id]
