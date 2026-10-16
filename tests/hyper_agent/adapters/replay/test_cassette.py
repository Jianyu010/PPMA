"""Tests for the record/replay cassette core in ``ppma.hyper_agent.adapters.replay.cassette``."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ppma.hyper_agent.adapters.replay.cassette import (
    CASSETTE_VERSION,
    CassetteError,
    CassetteFile,
    CassetteStore,
    DecideRecord,
    DecisionPayload,
    ExtractionPayload,
    PerceiveRecord,
    PerceptionPayload,
    ProvenancePayload,
    ReplayConflict,
    ReplayError,
    ReplayMiss,
    canonical_json,
    request_key,
)

FIXED_TIME = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def _provenance(adapter: str = "fake") -> ProvenancePayload:
    return ProvenancePayload(adapter=adapter, model="m", at=FIXED_TIME)


def _decision(value: str = "a") -> DecisionPayload:
    return DecisionPayload(
        value=value,
        probabilities={value: 1.0},
        calibrated=True,
        provenance=_provenance(),
    )


def _decide_record(key: str, value: str = "a", task: str = "t") -> DecideRecord:
    return DecideRecord(key=key, task=task, response=_decision(value))


def test_canonical_json_is_sorted() -> None:
    assert canonical_json({"b": 2, "a": 1}) == canonical_json({"a": 1, "b": 2})


def test_request_key_is_deterministic_and_sensitive() -> None:
    assert request_key({"a": 1, "b": 2}) == request_key({"b": 2, "a": 1})
    assert request_key({"a": 1, "b": 2}) != request_key({"a": 1, "b": 3})


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    writer = CassetteStore.open(path, mode="record")
    record = _decide_record("k1")
    asyncio.run(writer.put(record))

    reader = CassetteStore.open(path, mode="replay")
    loaded = reader.get("decide", "k1")
    assert loaded == record


def test_missing_file_in_replay_is_an_empty_cassette(tmp_path: Path) -> None:
    reader = CassetteStore.open(tmp_path / "missing.json", mode="replay")
    assert reader.get("decide", "nope") is None


def test_version_mismatch_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"version": CASSETTE_VERSION + 1, "records": []}), encoding="utf-8")
    with pytest.raises(CassetteError, match="version"):
        CassetteStore.open(path, mode="replay")


def test_unknown_field_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"version": 1, "records": [], "surprise": true}', encoding="utf-8")
    with pytest.raises(CassetteError):
        CassetteStore.open(path, mode="replay")


def test_corrupt_json_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(CassetteError):
        CassetteStore.open(path, mode="replay")


def test_malformed_record_raises(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(
        '{"version": 1, "records": [{"port": "decide", "key": "k", "task": "t"}]}',
        encoding="utf-8",
    )
    with pytest.raises(CassetteError):
        CassetteStore.open(path, mode="replay")


def test_duplicate_identical_record_dedupes(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    store = CassetteStore.open(path, mode="record")
    record = _decide_record("k1")
    asyncio.run(store.put(record))
    asyncio.run(store.put(_decide_record("k1")))
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1


def test_conflicting_record_put_returns_the_existing_record(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    store = CassetteStore.open(path, mode="record")
    first = _decide_record("k1", value="a")
    second = _decide_record("k1", value="b")
    assert asyncio.run(store.put(first)) == first
    assert asyncio.run(store.put(second)) == first
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1
    record = document.records[0]
    assert isinstance(record, DecideRecord)
    assert record.response.value == "a"


def test_conflicting_record_raises_at_load(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    first = _decide_record("k1", value="a")
    second = _decide_record("k1", value="b")
    document = CassetteFile(version=CASSETTE_VERSION, records=[first, second])
    path.write_text(document.model_dump_json(), encoding="utf-8")
    with pytest.raises(ReplayConflict):
        CassetteStore.open(path, mode="replay")


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    store = CassetteStore.open(path, mode="record")
    asyncio.run(store.put(_decide_record("k1")))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["decide.json"]


def test_decision_payload_rejects_bad_sum() -> None:
    with pytest.raises(ValidationError):
        DecisionPayload(
            value="a",
            probabilities={"a": 0.5, "b": 0.2},
            calibrated=True,
            provenance=_provenance(),
        )


def test_decision_payload_rejects_non_finite() -> None:
    with pytest.raises(ValidationError):
        DecisionPayload(
            value="a",
            probabilities={"a": float("nan")},
            calibrated=True,
            provenance=_provenance(),
        )


def test_decision_payload_rejects_value_not_in_probabilities() -> None:
    with pytest.raises(ValidationError):
        DecisionPayload(
            value="missing",
            probabilities={"a": 1.0},
            calibrated=True,
            provenance=_provenance(),
        )


def test_extraction_payload_rejects_confidence_out_of_range() -> None:
    with pytest.raises(ValidationError):
        ExtractionPayload(
            value={"x": 1}, confidence=1.5, calibrated=False, provenance=_provenance()
        )


def test_perception_payload_rejects_negative_confidence() -> None:
    with pytest.raises(ValidationError):
        PerceptionPayload(text="hi", confidence=-0.1, calibrated=True, provenance=_provenance())


def test_provenance_rejects_naive_datetime() -> None:
    with pytest.raises(ValidationError):
        ProvenancePayload(adapter="fake", model=None, at=datetime(2026, 10, 13, 6, 0, 0))


def test_replay_errors_share_a_base() -> None:
    assert issubclass(ReplayMiss, ReplayError)
    assert issubclass(ReplayConflict, ReplayError)
    assert issubclass(CassetteError, ReplayError)


def test_get_returns_none_for_port_mismatch(tmp_path: Path) -> None:
    store = CassetteStore.open(tmp_path / "c.json", mode="record")
    asyncio.run(store.put(_decide_record("k1")))
    assert store.get("perceive", "k1") is None


def test_perceive_record_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "perceive.json"
    store = CassetteStore.open(path, mode="record")
    record = PerceiveRecord(
        key="p1",
        task="t",
        response=PerceptionPayload(
            text="hello", confidence=None, calibrated=False, provenance=_provenance("fixture")
        ),
    )
    asyncio.run(store.put(record))
    assert CassetteStore.open(path, mode="replay").get("perceive", "p1") == record


@pytest.mark.anyio
async def test_failed_write_does_not_poison_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ppma.hyper_agent.adapters.replay.cassette as module

    store = CassetteStore.open(tmp_path / "record.json", mode="record")
    original = module._atomic_write

    def fail(*args: object) -> None:
        raise OSError("disk unavailable")

    monkeypatch.setattr(module, "_atomic_write", fail)
    with pytest.raises(OSError, match="disk unavailable"):
        await store.put(_decide_record("retry"))
    assert store.get("decide", "retry") is None
    monkeypatch.setattr(module, "_atomic_write", original)
    await store.put(_decide_record("retry"))
    assert (
        CassetteStore.open(tmp_path / "record.json", mode="replay").get("decide", "retry")
        is not None
    )


@pytest.mark.anyio
async def test_cancelled_write_keeps_lock_until_disk_worker_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    import ppma.hyper_agent.adapters.replay.cassette as module

    entered, release = threading.Event(), threading.Event()
    original = module._atomic_write

    def blocked(path: Path, content: str) -> None:
        entered.set()
        assert release.wait(2)
        original(path, content)

    monkeypatch.setattr(module, "_atomic_write", blocked)
    store = CassetteStore.open(tmp_path / "record.json", mode="record")
    first = asyncio.create_task(store.put(_decide_record("first")))
    await asyncio.to_thread(entered.wait)
    first.cancel()
    await asyncio.sleep(0)
    assert not first.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    await store.put(_decide_record("second"))
    recovered = CassetteStore.open(tmp_path / "record.json", mode="replay")
    assert recovered.get("decide", "first") is not None
    assert recovered.get("decide", "second") is not None
