"""Committed delivery records: a stable id, a key-bound parser, consistent outcomes (#1826)."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ppma.core.delivery import (
    DELIVERY_PREFIX,
    DeliveryRecord,
    DeliveryState,
    PromotionState,
    delivery_id,
    delivery_key,
    parse_delivery_record,
)

_NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
_DISPATCH = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A3"


def _record(**overrides: object) -> DeliveryRecord:
    values: dict[str, object] = {
        "delivery_id": delivery_id(_DISPATCH, "github://owner/repo"),
        "space": "me",
        "dispatch_id": _DISPATCH,
        "target": "github://owner/repo",
        "repository": "owner/repo",
        "branch": "ppma/mission/01K8Z3Q4R5S6T7V8W9X0Y1Z2A3",
        "base": "a" * 40,
        "title": "Fix the lock",
        "state": DeliveryState.REQUESTED,
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    values.update(overrides)
    return DeliveryRecord.model_validate(values)


def test_a_delivery_id_is_stable_and_target_specific() -> None:
    first = delivery_id(_DISPATCH, "github://owner/repo")
    assert first == delivery_id(_DISPATCH, "github://owner/repo")
    assert first != delivery_id(_DISPATCH, "github://owner/elsewhere")
    assert first != delivery_id("01K8Z3Q4R5S6T7V8W9X0Y1Z2A4", "github://owner/repo")
    assert len(first) == 26, "a delivery id has the shape of a ULID"
    assert first.startswith(_DISPATCH[:10]), "the dispatch's timestamp prefix orders records"


def test_a_non_ulid_dispatch_still_gets_a_unique_id() -> None:
    first = delivery_id("not-a-ulid", "github://owner/repo")
    second = delivery_id("another-one", "github://owner/repo")
    assert first != second
    assert first.startswith("0000000000")


def test_the_key_is_the_prefixed_delivery_id() -> None:
    delivery = delivery_id(_DISPATCH, "github://owner/repo")
    assert delivery_key(delivery) == f"{DELIVERY_PREFIX}{delivery}"


def test_a_succeeded_delivery_names_its_evidence() -> None:
    record = _record(
        state=DeliveryState.SUCCEEDED,
        url="https://github.com/owner/repo/pull/7",
        commit="b" * 40,
    )
    assert parse_delivery_record(delivery_key(record.delivery_id), record.model_dump()).state is (
        DeliveryState.SUCCEEDED
    )
    with pytest.raises(ValidationError, match="needs its target URL"):
        _record(state=DeliveryState.SUCCEEDED)


def test_a_failed_delivery_names_its_reason() -> None:
    with pytest.raises(ValidationError, match="needs its reason"):
        _record(state=DeliveryState.FAILED)
    failed = _record(state=DeliveryState.FAILED, error="the target refused")
    assert failed.error == "the target refused"


def test_only_a_succeeded_delivery_carries_a_url_or_commit() -> None:
    for state in (DeliveryState.REQUESTED, DeliveryState.FAILED):
        with pytest.raises(ValidationError, match="only a succeeded delivery"):
            _record(
                state=state,
                error="refused",
                url="https://github.com/owner/repo/pull/7",
            )


def test_the_parser_refuses_a_record_under_another_key() -> None:
    record = _record()
    with pytest.raises(ValueError, match="not a delivery record key"):
        parse_delivery_record(f"dispatches/{record.delivery_id}", record.model_dump())
    with pytest.raises(ValueError, match="does not match its key"):
        parse_delivery_record(delivery_key("0" * 26), record.model_dump())


def test_a_delivery_without_a_repository_is_valid() -> None:
    """A target that is not repo-bound still has a record, so the port stays target-neutral."""
    assert _record(repository=None).repository is None


_SUCCEEDED = {
    "state": DeliveryState.SUCCEEDED,
    "url": "https://github.com/owner/repo/pull/7",
    "commit": "b" * 40,
}


def test_a_record_written_before_promotion_still_parses() -> None:
    """Promotion is additive: records committed by an older build keep parsing (#2211)."""
    stored = _record(**_SUCCEEDED).model_dump(mode="json")
    for field in ("promotion", "promotion_kind", "promotion_head", "promotion_url"):
        stored.pop(field)
    stored.pop("promotion_error")
    stored.pop("promotion_at")
    record = parse_delivery_record(delivery_key(stored["delivery_id"]), stored)
    assert record.promotion is PromotionState.NONE


def test_only_a_succeeded_delivery_carries_a_promotion() -> None:
    with pytest.raises(ValidationError, match="only a succeeded delivery can carry a promotion"):
        _record(promotion=PromotionState.PENDING)


def test_nothing_withheld_names_no_kind_head_or_url() -> None:
    """`none` and a binding cannot both be on one record (#2211 F10)."""
    with pytest.raises(ValidationError, match="only a withheld publication carries"):
        _record(**_SUCCEEDED, promotion_head="b" * 40)
    with pytest.raises(ValidationError, match="only a withheld publication carries"):
        _record(**_SUCCEEDED, promotion_kind="draft")


def test_a_promotion_state_names_its_evidence() -> None:
    with pytest.raises(ValidationError, match="needs the time it was promoted"):
        _record(**_SUCCEEDED, promotion=PromotionState.PROMOTED)
    with pytest.raises(ValidationError, match="needs its reason"):
        _record(**_SUCCEEDED, promotion=PromotionState.FAILED)
    with pytest.raises(ValidationError, match="only a failed promotion carries an error"):
        _record(**_SUCCEEDED, promotion=PromotionState.PENDING, promotion_error="gone")

    promoted = _record(
        **_SUCCEEDED,
        promotion=PromotionState.PROMOTED,
        promotion_kind="draft",
        promotion_head="b" * 40,
        promotion_at=_NOW,
    )
    assert promoted.promotion is PromotionState.PROMOTED
