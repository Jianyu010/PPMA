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
    ExplainStep,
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


def test_explanation_without_summary_and_steps_has_empty_defaults() -> None:
    explanation = Explanation(
        decision_id=DID, rationale="why", basis=[BasisItem(kind=BASIS_EVENT, ref="m1")]
    )
    assert explanation.summary is None
    assert explanation.steps == []


def test_explanation_parses_json_from_a_producer_without_the_readable_fields() -> None:
    raw = {"decision_id": DID, "rationale": "why", "basis": [{"kind": "event", "ref": "m1"}]}
    explanation = Explanation.model_validate(raw)
    assert explanation.summary is None
    assert explanation.steps == []


def test_explanation_with_summary_and_steps_round_trips() -> None:
    explanation = Explanation(
        decision_id=DID,
        rationale="Friday run moved to Saturday.",
        basis=[BasisItem(kind=BASIS_EVENT, ref="calendar.event_added/123")],
        summary=(
            "A calendar change woke the decision; it moved the Friday run to Saturday, relying "
            "on the training plan, and issued one calendar command."
        ),
        steps=[
            ExplainStep(kind="event", ref="calendar.event_added/123", summary="Friday got busy."),
            ExplainStep(kind="entry", ref="e1", summary="Training plan: three runs a week."),
            ExplainStep(kind="command", ref="c1", summary="calendar.add_block on Saturday."),
        ],
    )
    assert Explanation.model_validate_json(explanation.model_dump_json()) == explanation
    assert [step.kind for step in explanation.steps] == ["event", "entry", "command"]


def test_explain_step_requires_kind_and_ref_but_allows_an_empty_summary() -> None:
    assert ExplainStep(kind="event", ref="m1", summary="").summary == ""
    with pytest.raises(ValidationError):
        ExplainStep(kind="", ref="m1", summary="s")
    with pytest.raises(ValidationError):
        ExplainStep(kind="event", ref="", summary="s")
    with pytest.raises(ValidationError):
        ExplainStep.model_validate({"kind": "event", "ref": "m1"})


def test_readable_fields_do_not_relax_the_basis_minimum() -> None:
    with pytest.raises(ValidationError, match="basis"):
        Explanation(
            decision_id=DID,
            rationale="why",
            basis=[],
            summary="a summary",
            steps=[ExplainStep(kind="event", ref="m1", summary="s")],
        )
