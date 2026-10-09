from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from ppma_contracts.base import ContractModel, MessageType, Probability, UtcDatetime


class _Sample(ContractModel):
    at: UtcDatetime
    p: Probability
    type: MessageType


def test_datetimes_are_normalized_to_utc() -> None:
    plus8 = timezone(timedelta(hours=8))
    sample = _Sample(at=datetime(2026, 10, 9, 8, tzinfo=plus8), p=0.5, type="notes.page_saved")
    assert sample.at == datetime(2026, 10, 9, 0, tzinfo=UTC)
    assert sample.at.tzinfo == UTC


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _Sample(at=datetime(2026, 10, 9), p=0.5, type="notes.page_saved")


@pytest.mark.parametrize("p", [-0.01, 1.01])
def test_probability_is_bounded(p: float) -> None:
    with pytest.raises(ValidationError):
        _Sample(at=datetime.now(UTC), p=p, type="notes.page_saved")


def test_probability_rejects_python_booleans() -> None:
    with pytest.raises(ValidationError):
        _Sample(at=datetime.now(UTC), p=True, type="notes.page_saved")
    with pytest.raises(ValidationError):
        _Sample(at=datetime.now(UTC), p=False, type="notes.page_saved")


def test_probability_rejects_json_booleans() -> None:
    with pytest.raises(ValidationError):
        _Sample.model_validate_json(
            '{"at": "2026-10-09T00:00:00Z", "p": true, "type": "ui.notify"}'
        )


def test_probability_accepts_int_and_float_json() -> None:
    as_int = _Sample.model_validate_json(
        '{"at": "2026-10-09T00:00:00Z", "p": 1, "type": "ui.notify"}'
    )
    as_float = _Sample.model_validate_json(
        '{"at": "2026-10-09T00:00:00Z", "p": 0.5, "type": "ui.notify"}'
    )
    assert as_int.p == 1.0
    assert as_float.p == 0.5


@pytest.mark.parametrize("bad", ["notes", "Notes.saved", "notes.", ".saved", "notes.page-saved"])
def test_message_types_are_dotted_and_namespaced(bad: str) -> None:
    with pytest.raises(ValidationError):
        _Sample(at=datetime.now(UTC), p=0.5, type=bad)


def test_unknown_fields_are_ignored_and_models_are_frozen() -> None:
    sample = _Sample.model_validate(
        {"at": "2026-10-09T00:00:00Z", "p": 1, "type": "ui.notify", "future_field": 1}
    )
    assert not hasattr(sample, "future_field")
    with pytest.raises(ValidationError):
        sample.p = 0.2  # type: ignore[misc]  # frozen: assignment must fail at runtime too
