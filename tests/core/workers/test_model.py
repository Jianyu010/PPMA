"""Worker records, transcript messages and their state keys (ADR-0041 points 1-4)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from ppma.core.surface.entry import EventSource
from ppma.core.workers import (
    MessageKind,
    Owed,
    OwedReason,
    Partition,
    PendingInput,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
    entry_key,
    is_work_key,
    parse_worker,
    track_key,
    track_sequence,
    work_key,
    worker_delta,
    worker_of,
    worker_record_key,
)
from ppma_contracts.flow import Sensitivity

T0 = datetime(2026, 10, 20, 8, 0, tzinfo=UTC)
ISSUE = "code://github/Jianyu010/PPMA/issues/911"


def _record() -> WorkerRecord:
    base = TranscriptMessage(
        kind=MessageKind.BASE,
        text="[base]",
        labels=(Sensitivity.PERSONAL, Sensitivity.GENERAL, Sensitivity.PERSONAL),
        sources=(EventSource(app="code", type="code.issue_opened"),),
    )
    return WorkerRecord(
        key=work_key(ISSUE),
        partition=Partition(space="me", engine="claude-code", model="opus", tool_scope=("fs",)),
        transcript=(base,),
        base_tokens=2,
        watermark=41,
        created_at=T0,
        last_input_at=T0,
    )


def test_a_record_round_trips_through_its_state_value() -> None:
    record = _record().model_copy(
        update={
            "status": WorkerStatus.PENDING,
            "pending": (
                PendingInput(
                    events=("ev1", "ev2"), decision_id="dec1", request={"goal": "G"}, at=T0
                ),
            ),
            "owed": (Owed(reason=OwedReason.SIZE, at=T0),),
        }
    )
    delta = worker_delta(record)
    assert delta.key == "workers/live/code%3A%2F%2Fgithub%2FJianyu010%2FPPMA%2Fissues%2F911"
    assert delta.value is not None
    assert parse_worker(delta.value) == record
    assert worker_of(delta.key) == ISSUE


def test_labels_are_stored_sorted_and_once() -> None:
    message = _record().transcript[0]
    assert message.labels == (Sensitivity.GENERAL, Sensitivity.PERSONAL)
    assert _record().labels == (Sensitivity.GENERAL, Sensitivity.PERSONAL)


def test_appending_keeps_every_earlier_message() -> None:
    record = _record()
    later = T0 + timedelta(minutes=3)
    delta = TranscriptMessage(kind=MessageKind.DELTA, text="Committed change #42:", sequence=42)
    grown = record.appended(delta, TranscriptMessage(kind=MessageKind.INPUT, text="go"), at=later)
    assert grown.transcript[0] == record.transcript[0]
    assert [m.kind for m in grown.transcript] == [
        MessageKind.BASE,
        MessageKind.DELTA,
        MessageKind.INPUT,
    ]
    assert grown.last_input_at == later
    assert grown.size == record.size + 6 + 1


def test_only_a_delta_carries_a_sequence() -> None:
    with pytest.raises(ValidationError):
        TranscriptMessage(kind=MessageKind.DELTA, text="x")
    with pytest.raises(ValidationError):
        TranscriptMessage(kind=MessageKind.INPUT, text="x", sequence=3)


def test_owed_reasons_name_their_operation() -> None:
    assert OwedReason.RETIRED.operation == "retire"
    assert OwedReason.SIZE.operation == "compact"
    assert OwedReason.REVIVAL.operation == "compact"
    assert {r.operation for r in (OwedReason.MODEL, OwedReason.DRIFT)} == {"reset"}


def test_keys_are_exact_work_ids() -> None:
    assert entry_key("g1") == "entry:g1"
    assert is_work_key("entry:g1")
    assert is_work_key(ISSUE)
    bad_keys: tuple[str, ...] = ("entry:", "entry: ", "entry: g1 ", "issue 911")
    bad_keys += ("code://", " code://x/1", "code://a b", "code://a\u200bb", "entry:g\x001")
    for bad in bad_keys:
        assert not is_work_key(bad)
    with pytest.raises(ValueError, match="not a work URI"):
        work_key("#911")
    with pytest.raises(ValueError, match="not a Worker key"):
        worker_record_key("not a key")
    assert worker_of("dispatches/d1") is None


def test_track_keys_sort_in_track_order() -> None:
    keys = [track_key(n) for n in (10, 9, 100)]
    assert sorted(keys) == [track_key(9), track_key(10), track_key(100)]
    assert track_sequence(track_key(123)) == 123
    assert track_sequence("workers/track/12") is None
    assert track_sequence("workers/live/x") is None
    assert track_sequence("workers/track/" + "\u00b2" * 12) is None
    with pytest.raises(ValueError, match="out of range"):
        track_key(-1)


def test_workers_are_on_by_default_and_off_turns_them_off() -> None:
    from ppma.bootstrap.wiring import workers_enabled

    assert workers_enabled({})
    assert workers_enabled({"PPMA_WORKERS": "on"})
    assert not workers_enabled({"PPMA_WORKERS": " OFF "})
    for value in ("false", "0", "no", "disabled"):
        assert not workers_enabled({"PPMA_WORKERS": value}), value


def test_appending_rejects_a_naive_time_and_normalises_an_aware_one() -> None:
    record = _record()
    with pytest.raises(ValueError, match="timezone-aware"):
        record.appended(at=datetime(2026, 10, 20, 9, 0))
    shifted = datetime(2026, 10, 20, 17, 0, tzinfo=timezone(timedelta(hours=8)))
    assert record.appended(at=shifted).last_input_at == T0 + timedelta(hours=1)
    assert record.appended(at=shifted).last_input_at.tzinfo is UTC
