import pytest

from ppma.epistemic import records
from ppma.epistemic.decisions import BasisRef, DecisionKind
from ppma_contracts.jobs import JobStatus
from ppma_contracts.memory import StatementOrigin


@pytest.mark.parametrize(
    ("key", "view"),
    [
        ("memory/about_me/statements/s1", "about_me"),
        ("memory/project:thesis/meta", "project:thesis"),
        ("jobs/j1", None),
        ("memory/", None),
    ],
)
def test_view_of(key: str, view: str | None) -> None:
    assert records.view_of(key) == view


def test_statement_delta_shape() -> None:
    delta = records.statement_delta(
        "about_me", "s1", text="prefers mornings", origin=StatementOrigin.USER, confidence=1.0
    )
    assert delta.key == "memory/about_me/statements/s1"
    assert delta.value == {
        "text": "prefers mornings",
        "origin": "user",
        "confidence": 1.0,
        "editable": True,
    }


def test_job_delta_stores_wire_status() -> None:
    delta = records.job_delta(
        "j1", title="Explore", status=JobStatus.QUEUED, decision_id="d1", requested_by="explorepal"
    )
    assert delta.key == "jobs/j1"
    assert delta.value is not None
    assert delta.value["status"] == "queued"


def test_job_delta_stores_created_at_when_given() -> None:
    delta = records.job_delta(
        "j1",
        title="Explore",
        status=JobStatus.QUEUED,
        decision_id="d1",
        requested_by="explorepal",
        created_at="2026-10-09T12:00:00+00:00",
    )
    assert delta.value is not None
    assert delta.value["created_at"] == "2026-10-09T12:00:00+00:00"


def test_job_delta_created_at_defaults_to_none() -> None:
    delta = records.job_delta(
        "j1", title="Explore", status=JobStatus.QUEUED, decision_id="d1", requested_by="explorepal"
    )
    assert delta.value is not None
    assert delta.value["created_at"] is None


def test_decision_record_round_trips_to_basis_items() -> None:
    delta = records.decision_delta(
        "d1",
        kind=DecisionKind.ISSUE_COMMAND,
        rationale="Midterm Thu",
        basis=(BasisRef(kind="event", ref="01J0000000000000000000000A", note="calendar"),),
        trigger="01J0000000000000000000000A",
    )
    assert delta.value is not None
    items = records.basis_items(delta.value)
    assert [(i.kind, i.ref, i.note) for i in items] == [
        ("event", "01J0000000000000000000000A", "calendar")
    ]
