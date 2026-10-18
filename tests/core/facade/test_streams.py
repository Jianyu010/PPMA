"""``core.facade.streams``: stream records filled from a ledger kept before they existed (#609)."""

from datetime import UTC, datetime

import pytest

from ppma.core.facade.streams import MIGRATION, backfill
from ppma.core.liveness import STREAM_STATUS
from ppma.core.records import SYSTEM_SPACE, space_key, stream_key
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

SPACE = "me"
T0 = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)
T1 = datetime(2026, 10, 18, 9, 5, tzinfo=UTC)


def _status(app: str, state: str, since: datetime, *, source: str = "ppma") -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=STREAM_STATUS,
        space=SPACE,
        source=Source(app=source, app_version="0.0.0"),
        occurred_at=since,
        payload={"app": app, "state": state, "reason": "r", "since": since.isoformat()},
    )


async def _ledger(*messages: Message) -> InMemoryEventLedger:
    ledger = InMemoryEventLedger()
    for message in messages:
        await ledger.append(SPACE, message)
    return ledger


@pytest.mark.anyio
async def test_each_apps_latest_status_is_filled_once() -> None:
    ledger = await _ledger(
        _status("calendar", "ok", T0),
        _status("mail", "ok", T0),
        _status("mail", "disconnected", T1),
    )
    state = InMemoryStateStore()

    deltas = await backfill(state, ledger, SPACE)

    assert {d.key: d.value for d in deltas} == {
        stream_key("calendar"): {"state": "ok", "since": T0.isoformat()},
        stream_key("mail"): {"state": "disconnected", "since": T1.isoformat()},
        MIGRATION: {"complete": True},
    }
    provenance = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=T1)
    await state.commit(SPACE, [StateChange(d.key, d.value) for d in deltas], provenance)
    assert await backfill(state, ledger, SPACE) == (), "a marked space is never scanned again"


@pytest.mark.anyio
async def test_a_held_record_is_kept_and_the_space_is_marked_once() -> None:
    ledger = await _ledger(_status("calendar", "ok", T0), _status("x", "ok", T0, source="x"))
    state = InMemoryStateStore()
    provenance = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=T1)
    held = {"state": "disconnected", "since": T1.isoformat()}
    await state.commit(SPACE, [StateChange(stream_key("calendar"), held)], provenance)

    assert [d.key for d in await backfill(state, ledger, SPACE)] == [MIGRATION]
    assert [d.key for d in await backfill(state, await _ledger(), SPACE)] == [MIGRATION]


@pytest.mark.anyio
async def test_a_space_registered_with_stream_records_is_never_scanned() -> None:
    ledger = await _ledger(_status("calendar", "ok", T0))
    state = InMemoryStateStore()
    provenance = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=T1)
    registration = {"space": SPACE, "history_version": 1, "streams_version": 1}
    await state.commit(SYSTEM_SPACE, [StateChange(space_key(SPACE), registration)], provenance)

    assert await backfill(state, ledger, SPACE) == ()
