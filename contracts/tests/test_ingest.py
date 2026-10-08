"""Tests for batch ingestion models (docs/contract.md §8)."""

from typing import Any

import pytest
from pydantic import ValidationError

from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import IngestResult, MessageBatch


def _message() -> Any:
    return {
        "id": new_ulid(),
        "kind": "event",
        "type": "notes.page_saved",
        "space": "user-1",
        "source": {"app": "notes", "app_version": "1.0.0"},
        "occurred_at": "2026-10-09T00:00:00Z",
    }


def test_batch_accepts_single_message() -> None:
    batch = MessageBatch(messages=[_message()])
    assert len(batch.messages) == 1


def test_batch_accepts_one_hundred_messages() -> None:
    batch = MessageBatch(messages=[_message() for _ in range(100)])
    assert len(batch.messages) == 100


def test_batch_rejects_zero_messages() -> None:
    with pytest.raises(ValidationError):
        MessageBatch(messages=[])


def test_batch_rejects_one_hundred_and_one_messages() -> None:
    with pytest.raises(ValidationError):
        MessageBatch(messages=[_message() for _ in range(101)])


def test_batch_round_trips_through_json() -> None:
    batch = MessageBatch(messages=[_message(), _message()])
    assert MessageBatch.model_validate_json(batch.model_dump_json()) == batch


def test_ingest_result_defaults_to_empty_lists() -> None:
    result = IngestResult()
    assert result.accepted == []
    assert result.duplicates == []


def test_ingest_result_round_trips_through_json() -> None:
    result = IngestResult(accepted=["01J9Q0GRYV4F8E6PXZB6H0X9M0"], duplicates=[])
    assert IngestResult.model_validate_json(result.model_dump_json()) == result
