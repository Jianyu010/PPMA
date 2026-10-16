"""Tests for the ``import.*`` session types and their payloads (docs/contract.md §4)."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from ppma_contracts.base import RESERVED_NAMESPACES
from ppma_contracts.catalog import SCHEMA_MODELS
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import (
    IMPORT_FINISHED,
    IMPORT_ITEM,
    IMPORT_STARTED,
    PPMA_IMPORT_FINISHED,
    PPMA_IMPORT_PROGRESS,
    STANDARD_TYPES,
    Direction,
    ImportFinishedPayload,
    ImportFinishedResultPayload,
    ImportItemPayload,
    ImportProgressPayload,
    ImportStartedPayload,
    check_inbound,
    parse_payload,
)

IMPORT_ID = "imp-2026-10-16"


def _event(
    type_: str,
    *,
    payload: dict[str, Any] | None = None,
    correlation_id: str | None = IMPORT_ID,
    resources: list[ResourceRef] | None = None,
) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space="space1",
        source=Source(app="diet", app_version="0.1.0"),
        occurred_at=datetime.now(UTC),
        correlation_id=correlation_id,
        payload=dict(payload or {}),
        resources=list(resources or []),
    )


# --- the namespace


def test_import_is_a_reserved_namespace() -> None:
    assert "import" in RESERVED_NAMESPACES


def test_an_app_may_not_be_called_import() -> None:
    with pytest.raises(ValidationError, match="reserved namespace"):
        AppManifest(app="import", version="1.0.0", display_name="Import")


def test_type_name_constants() -> None:
    assert IMPORT_STARTED == "import.started"
    assert IMPORT_ITEM == "import.item"
    assert IMPORT_FINISHED == "import.finished"
    assert PPMA_IMPORT_PROGRESS == "ppma.import_progress"
    assert PPMA_IMPORT_FINISHED == "ppma.import_finished"


# --- registration


@pytest.mark.parametrize(
    ("type_", "model"),
    [
        (IMPORT_STARTED, ImportStartedPayload),
        (IMPORT_ITEM, ImportItemPayload),
        (IMPORT_FINISHED, ImportFinishedPayload),
    ],
)
def test_import_events_are_registered_app_to_ppma(type_: str, model: type[object]) -> None:
    entry = STANDARD_TYPES[type_]
    assert entry.kind is Kind.EVENT
    assert entry.direction is Direction.APP_TO_PPMA
    assert entry.payload_model is model
    assert entry.result_model is None


@pytest.mark.parametrize(
    ("type_", "model"),
    [
        (PPMA_IMPORT_PROGRESS, ImportProgressPayload),
        (PPMA_IMPORT_FINISHED, ImportFinishedResultPayload),
    ],
)
def test_import_answers_are_registered_ppma_to_app(type_: str, model: type[object]) -> None:
    entry = STANDARD_TYPES[type_]
    assert entry.kind is Kind.EVENT
    assert entry.direction is Direction.PPMA_TO_APP
    assert entry.payload_model is model


def test_import_models_are_in_the_catalog() -> None:
    for model in (
        ImportStartedPayload,
        ImportItemPayload,
        ImportFinishedPayload,
        ImportProgressPayload,
        ImportFinishedResultPayload,
    ):
        assert model in SCHEMA_MODELS


# --- payload models


def test_import_started_payload_valid_and_defaults() -> None:
    payload = ImportStartedPayload(import_id=IMPORT_ID, source="diet history")
    assert payload.expected is None
    full = ImportStartedPayload(import_id=IMPORT_ID, source="diet history", expected=120)
    assert ImportStartedPayload.model_validate_json(full.model_dump_json()) == full


@pytest.mark.parametrize(
    "data",
    [
        {"source": "diet history"},
        {"import_id": "", "source": "diet history"},
        {"import_id": IMPORT_ID},
        {"import_id": IMPORT_ID, "source": ""},
        {"import_id": IMPORT_ID, "source": "diet history", "expected": -1},
    ],
)
def test_import_started_payload_invalid(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ImportStartedPayload.model_validate(data)


def test_import_item_payload_is_optional_text() -> None:
    assert ImportItemPayload().text is None
    assert ImportItemPayload.model_validate({}).text is None
    assert ImportItemPayload(text="a note").text == "a note"


def test_import_finished_payload_valid_and_invalid() -> None:
    assert ImportFinishedPayload(import_id=IMPORT_ID).count is None
    assert ImportFinishedPayload(import_id=IMPORT_ID, count=3).count == 3
    with pytest.raises(ValidationError):
        ImportFinishedPayload.model_validate({"count": 3})
    with pytest.raises(ValidationError):
        ImportFinishedPayload(import_id=IMPORT_ID, count=-1)


def test_import_progress_payload_valid_and_invalid() -> None:
    payload = ImportProgressPayload(import_id=IMPORT_ID, chunks_done=1, chunks_total=4)
    assert ImportProgressPayload.model_validate_json(payload.model_dump_json()) == payload
    with pytest.raises(ValidationError):
        ImportProgressPayload.model_validate({"import_id": IMPORT_ID, "chunks_done": 1})
    with pytest.raises(ValidationError):
        ImportProgressPayload(import_id=IMPORT_ID, chunks_done=-1, chunks_total=4)


def test_import_finished_result_payload_valid_and_invalid() -> None:
    payload = ImportFinishedResultPayload(import_id=IMPORT_ID, events=12, entries_created=5)
    assert payload.failures == []
    with_failures = ImportFinishedResultPayload(
        import_id=IMPORT_ID, events=12, entries_created=5, failures=["chunk 3: timeout"]
    )
    assert ImportFinishedResultPayload.model_validate_json(with_failures.model_dump_json()) == (
        with_failures
    )
    with pytest.raises(ValidationError):
        ImportFinishedResultPayload.model_validate({"import_id": IMPORT_ID, "events": 12})
    with pytest.raises(ValidationError):
        ImportFinishedResultPayload(import_id=IMPORT_ID, events=-1, entries_created=0)


def test_parse_payload_returns_typed_import_models() -> None:
    started = parse_payload(
        _event(IMPORT_STARTED, payload={"import_id": IMPORT_ID, "source": "diet history"})
    )
    assert isinstance(started, ImportStartedPayload)
    item = parse_payload(_event(IMPORT_ITEM))
    assert isinstance(item, ImportItemPayload)
    finished = parse_payload(_event(IMPORT_FINISHED, payload={"import_id": IMPORT_ID}))
    assert isinstance(finished, ImportFinishedPayload)


# --- ingress (check_inbound)


def test_check_inbound_accepts_a_valid_import_session() -> None:
    started = _event(IMPORT_STARTED, payload={"import_id": IMPORT_ID, "source": "diet history"})
    meal = _event("diet.meal_logged", payload={"kcal": 420})
    item = _event(
        IMPORT_ITEM,
        payload={"text": "an export"},
        resources=[ResourceRef(uri="diet://export/2026-09", mime_type="text/csv")],
    )
    finished = _event(IMPORT_FINISHED, payload={"import_id": IMPORT_ID, "count": 2})
    for message in (started, meal, item, finished):
        assert check_inbound(message) == []


def test_check_inbound_accepts_import_item_with_empty_payload() -> None:
    assert check_inbound(_event(IMPORT_ITEM)) == []


def test_check_inbound_rejects_import_started_without_import_id() -> None:
    problems = check_inbound(_event(IMPORT_STARTED, payload={"source": "diet history"}))
    assert any(f"invalid payload for '{IMPORT_STARTED}'" in problem for problem in problems)
    assert any("import_id" in problem for problem in problems)


def test_check_inbound_rejects_import_finished_without_import_id() -> None:
    problems = check_inbound(_event(IMPORT_FINISHED, payload={"count": 2}))
    assert any(f"invalid payload for '{IMPORT_FINISHED}'" in problem for problem in problems)


@pytest.mark.parametrize(
    ("type_", "payload"),
    [
        (PPMA_IMPORT_PROGRESS, {"import_id": IMPORT_ID, "chunks_done": 1, "chunks_total": 2}),
        (PPMA_IMPORT_FINISHED, {"import_id": IMPORT_ID, "events": 1, "entries_created": 1}),
    ],
)
def test_check_inbound_rejects_app_sent_import_answers(type_: str, payload: dict[str, Any]) -> None:
    problems = check_inbound(_event(type_, payload=payload))
    assert any("apps cannot send it" in problem for problem in problems)


def test_check_inbound_rejects_unknown_import_type() -> None:
    problems = check_inbound(_event("import.paused"))
    assert any("not a registered standard type" in problem for problem in problems)
