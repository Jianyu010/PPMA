"""Tests for the record/replay cassette (``ask`` records) in ``adapters.replay.cassette``."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ppma.hyper_agent.adapters.replay.cassette import (
    CASSETTE_VERSION,
    AskPayload,
    AskRecord,
    CassetteError,
    CassetteFile,
    CassetteStore,
    ProvenancePayload,
    ReplayConflict,
    ReplayError,
    ReplayMiss,
    UsagePayload,
    canonical_json,
    provenance_from_payload,
    provenance_payload,
    request_key,
)
from ppma.hyper_agent.ports import ModelProvenance

FIXED_TIME = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def _provenance(adapter: str = "fake") -> ProvenancePayload:
    return ProvenancePayload(adapter=adapter, model="m", at=FIXED_TIME)


def _answer(value: str = "a") -> AskPayload:
    return AskPayload(
        text=value,
        calibrated=False,
        usage=UsagePayload(),
        provenance=_provenance(),
    )


def _ask_record(key: str, value: str = "a", task: str = "t") -> AskRecord:
    return AskRecord(key=key, task=task, response=_answer(value))


def test_canonical_json_is_sorted() -> None:
    assert canonical_json({"b": 2, "a": 1}) == canonical_json({"a": 1, "b": 2})


def test_request_key_is_deterministic_and_sensitive() -> None:
    assert request_key({"a": 1, "b": 2}) == request_key({"b": 2, "a": 1})
    assert request_key({"a": 1, "b": 2}) != request_key({"a": 1, "b": 3})


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    writer = CassetteStore.open(path, mode="record")
    record = _ask_record("k1")
    asyncio.run(writer.put(record))

    reader = CassetteStore.open(path, mode="replay")
    loaded = reader.get("ask", "k1")
    assert loaded == record


@pytest.mark.parametrize("field", ["cache_read_tokens", "cache_write_tokens"])
@pytest.mark.parametrize("value", [-1, True, 1.5, "2"])
def test_cache_usage_rejects_invalid_counts(field: str, value: object) -> None:
    """Reported cache counts must be actual non-negative integers, not coerced data."""
    with pytest.raises(ValidationError):
        UsagePayload.model_validate({field: value})


def test_old_cassette_without_cache_counts_stays_compatible(tmp_path: Path) -> None:
    path = tmp_path / "old.json"
    asyncio.run(CassetteStore.open(path, mode="record").put(_ask_record("legacy")))
    raw = json.loads(path.read_text(encoding="utf-8"))
    usage = raw["records"][0]["response"]["usage"]
    usage.pop("cache_read_tokens", None)
    usage.pop("cache_write_tokens", None)
    usage["cost_usd"] = 0.25  # Old pre-#367 cassette field is still tolerated.
    path.write_text(json.dumps(raw), encoding="utf-8")

    loaded = CassetteStore.open(path, mode="replay").get("ask", "legacy")
    assert isinstance(loaded, AskRecord)
    assert loaded.response.usage.cache_read_tokens is None
    assert loaded.response.usage.cache_write_tokens is None
    assert "cost_usd" not in loaded.response.usage.model_dump()
    assert json.loads(path.read_text(encoding="utf-8")) == raw  # No replay rewrite.


def test_usage_payload_still_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        UsagePayload.model_validate({"input_tokens": 1, "unexpected_cache_field": 8})


def test_missing_file_in_replay_is_an_empty_cassette(tmp_path: Path) -> None:
    reader = CassetteStore.open(tmp_path / "missing.json", mode="replay")
    assert reader.get("ask", "nope") is None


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
        '{"version": 1, "records": [{"port": "ask", "key": "k", "task": "t"}]}',
        encoding="utf-8",
    )
    with pytest.raises(CassetteError):
        CassetteStore.open(path, mode="replay")


def test_duplicate_identical_record_dedupes(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    store = CassetteStore.open(path, mode="record")
    record = _ask_record("k1")
    asyncio.run(store.put(record))
    asyncio.run(store.put(_ask_record("k1")))
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1


def test_conflicting_record_put_returns_the_existing_record(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    store = CassetteStore.open(path, mode="record")
    first = _ask_record("k1", value="a")
    second = _ask_record("k1", value="b")
    assert asyncio.run(store.put(first)) == first
    assert asyncio.run(store.put(second)) == first
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1
    record = document.records[0]
    assert isinstance(record, AskRecord)
    assert record.response.text == "a"


def test_conflicting_record_raises_at_load(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    first = _ask_record("k1", value="a")
    second = _ask_record("k1", value="b")
    document = CassetteFile(version=CASSETTE_VERSION, records=[first, second])
    path.write_text(document.model_dump_json(), encoding="utf-8")
    with pytest.raises(ReplayConflict):
        CassetteStore.open(path, mode="replay")


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    store = CassetteStore.open(path, mode="record")
    asyncio.run(store.put(_ask_record("k1")))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["decide.json"]


def test_ask_payload_rejects_bad_options_and_calls() -> None:
    with pytest.raises(ValidationError):
        AskPayload(
            options={"a": 1.5}, calibrated=False, usage=UsagePayload(), provenance=_provenance()
        )
    with pytest.raises(ValidationError):
        AskPayload(options={}, calibrated=False, usage=UsagePayload(), provenance=_provenance())
    with pytest.raises(ValidationError):
        AskPayload(
            text="x", calibrated=False, usage=UsagePayload(), provenance=_provenance(), calls=0
        )


def test_provenance_rejects_naive_datetime() -> None:
    with pytest.raises(ValidationError):
        ProvenancePayload(adapter="fake", model=None, at=datetime(2026, 10, 13, 6, 0, 0))


def test_replay_errors_share_a_base() -> None:
    assert issubclass(ReplayMiss, ReplayError)
    assert issubclass(ReplayConflict, ReplayError)
    assert issubclass(CassetteError, ReplayError)


def test_get_returns_none_for_port_mismatch(tmp_path: Path) -> None:
    store = CassetteStore.open(tmp_path / "c.json", mode="record")
    asyncio.run(store.put(_ask_record("k1")))
    assert store.get("harness", "k1") is None
    assert store.get("ask", "k1") is not None


def test_an_old_six_port_record_is_rejected(tmp_path: Path) -> None:
    # Cassettes of the legacy model ports (#278 S3) do not load: a loud error, never a miss.
    path = tmp_path / "old.json"
    path.write_text(
        json.dumps(
            {
                "version": CASSETTE_VERSION,
                "records": [
                    {
                        "port": "decide",
                        "key": "k",
                        "task": "t",
                        "response": {
                            "value": "a",
                            "probabilities": {"a": 1.0},
                            "calibrated": True,
                            "provenance": {
                                "adapter": "x",
                                "model": None,
                                "at": FIXED_TIME.isoformat(),
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CassetteError):
        CassetteStore.open(path, mode="replay")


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
        await store.put(_ask_record("retry"))
    assert store.get("ask", "retry") is None
    monkeypatch.setattr(module, "_atomic_write", original)
    await store.put(_ask_record("retry"))
    assert (
        CassetteStore.open(tmp_path / "record.json", mode="replay").get("ask", "retry") is not None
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
    first = asyncio.create_task(store.put(_ask_record("first")))
    await asyncio.to_thread(entered.wait)
    first.cancel()
    await asyncio.sleep(0)
    assert not first.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    await store.put(_ask_record("second"))
    recovered = CassetteStore.open(tmp_path / "record.json", mode="replay")
    assert recovered.get("ask", "first") is not None
    assert recovered.get("ask", "second") is not None


def test_the_cassette_keeps_which_attachments_the_agent_opened() -> None:
    """#370: a recorded night says whether the model opened the picture."""
    at = datetime(2026, 10, 17, tzinfo=UTC)
    for opened in (("lunch.jpg",), (), None):
        provenance = ModelProvenance("claude_code", "m", at, "s", opened=opened)
        back = provenance_from_payload(provenance_payload(provenance))
        assert back.opened == opened
    legacy = ProvenancePayload.model_validate({"adapter": "a", "at": at.isoformat()})
    assert provenance_from_payload(legacy).opened is None


def test_the_header_says_synthetic_only_while_every_record_is(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    record = _ask_record("k1")
    store = CassetteStore.open(path, mode="record", synthetic=True)
    asyncio.run(store.put(record))
    assert json.loads(path.read_text(encoding="utf-8"))["synthetic"] is True
    assert CassetteStore.open(path, mode="replay").synthetic
    # A real run reusing it makes it real, and a synthetic run reusing a real one keeps it real.
    real = CassetteStore.open(path, mode="record")
    asyncio.run(real.put(_ask_record("k2")))
    assert not CassetteStore.open(path, mode="replay").synthetic
    assert not CassetteStore.open(path, mode="record", synthetic=True).synthetic


def test_a_cassette_without_the_header_is_real(tmp_path: Path) -> None:
    path = tmp_path / "old.json"
    path.write_text('{"version": 1, "records": []}', encoding="utf-8")
    assert not CassetteStore.open(path, mode="replay").synthetic


def test_provenance_keeps_model_version_and_latency(tmp_path: Path) -> None:
    """#155: a replay reports the same measured latency and model version the live call did."""
    at = datetime(2026, 10, 20, tzinfo=UTC)
    provenance = ModelProvenance(
        "openai", "alias", at, "req", None, model_version="gpt-4o-2024-08-06", latency_ms=321.5
    )
    assert provenance_from_payload(provenance_payload(provenance)) == replace(
        provenance, adapter="replay:openai"
    )
    legacy = ProvenancePayload.model_validate({"adapter": "a", "at": at.isoformat()})
    assert provenance_from_payload(legacy).model_version is None
    assert provenance_from_payload(legacy).latency_ms is None
