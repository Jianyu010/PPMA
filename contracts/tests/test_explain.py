import pytest
from pydantic import ValidationError

from ppma_contracts.explain import (
    BASIS_DISPATCH,
    BASIS_EVENT,
    BASIS_MODEL,
    BASIS_POLICY,
    BASIS_RESOURCE,
    BASIS_STATEMENT,
    BasisItem,
    Explanation,
)


def test_basis_kind_constants() -> None:
    assert BASIS_EVENT == "event"
    assert BASIS_STATEMENT == "statement"
    assert BASIS_RESOURCE == "resource"
    assert BASIS_DISPATCH == "dispatch"
    assert BASIS_POLICY == "policy"
    assert BASIS_MODEL == "model"


DID = "01J9Q0GRYV4F8E6PXZB6H0X9M0"


def test_explanation_round_trips_through_json() -> None:
    explanation = Explanation(
        decision_id=DID,
        rationale="The user is free Friday afternoons.",
        basis=[
            BasisItem(kind=BASIS_EVENT, ref="calendar.event_added/123"),
            BasisItem(kind=BASIS_STATEMENT, ref="s1", note="self-reported"),
        ],
    )
    assert Explanation.model_validate_json(explanation.model_dump_json()) == explanation


def test_basis_kind_is_extensible() -> None:
    item = BasisItem(kind="memory_consolidation", ref="m1")
    assert item.kind == "memory_consolidation"


def test_empty_basis_is_rejected() -> None:
    with pytest.raises(ValidationError, match="basis"):
        Explanation(decision_id=DID, rationale="no basis yet")  # type: ignore[call-arg]  # basis is required; prove it


def test_non_ulid_decision_id_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Explanation(decision_id="d_01", rationale="why", basis=[BasisItem(kind="event", ref="m1")])


def test_missing_decision_id_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Explanation(rationale="why", basis=[BasisItem(kind="event", ref="m1")])  # type: ignore[call-arg]  # decision_id is required; prove it
