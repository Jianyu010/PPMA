from dataclasses import replace

import pytest

from ppma.core import records
from ppma.core.decisions import BasisRef, DecisionKind, DispatchRequest
from ppma.hyper_agent.ports.harness import Budget
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.memory import StatementOrigin


@pytest.mark.parametrize(
    ("key", "view"),
    [
        ("memory/about_me/statements/s1", "about_me"),
        ("memory/project:thesis/meta", "project:thesis"),
        ("dispatches/j1", None),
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


def test_dispatch_delta_stores_wire_status() -> None:
    delta = records.dispatch_delta(
        "j1",
        title="Explore",
        status=DispatchStatus.QUEUED,
        decision_id="d1",
        requested_by="explorepal",
    )
    assert delta.key == "dispatches/j1"
    assert delta.value is not None
    assert delta.value["status"] == "queued"


def test_dispatch_delta_stores_created_at_when_given() -> None:
    delta = records.dispatch_delta(
        "j1",
        title="Explore",
        status=DispatchStatus.QUEUED,
        decision_id="d1",
        requested_by="explorepal",
        created_at="2026-10-09T12:00:00+00:00",
    )
    assert delta.value is not None
    assert delta.value["created_at"] == "2026-10-09T12:00:00+00:00"


def test_dispatch_delta_created_at_defaults_to_none() -> None:
    delta = records.dispatch_delta(
        "j1",
        title="Explore",
        status=DispatchStatus.QUEUED,
        decision_id="d1",
        requested_by="explorepal",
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


def _request(difficulty: str = "easy") -> DispatchRequest:
    return DispatchRequest(
        title="Explore",
        goal="Look around",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=60),
        difficulty=difficulty,
    )


def test_dispatch_request_round_trips_the_difficulty_for_a_restart() -> None:
    """#855: the envelope a dispatch record keeps carries the Core's difficulty judgement."""
    fields = records.dispatch_request_fields(_request("easy"))
    assert fields["difficulty"] == "easy"
    restored = records.dispatch_request(fields)
    assert restored is not None
    assert restored.difficulty == "easy"
    # A record that predates the field, or holds a value the Core never says, reads as medium.
    missing = {key: value for key, value in fields.items() if key != "difficulty"}
    restored = records.dispatch_request(missing)
    assert restored is not None
    assert restored.difficulty == "medium"
    unreadable = records.dispatch_request({**fields, "difficulty": "brutal"})
    assert unreadable is not None
    assert unreadable.difficulty == "medium"


def test_dispatch_request_round_trips_the_work_key_and_old_records_have_none() -> None:
    """#914: the exact Worker key survives a restart; a record without it, or an unreadable
    one, reads as no work."""
    work = "code://github/acme/app/issues/7"
    fields = records.dispatch_request_fields(replace(_request("easy"), work=work))
    assert fields["work"] == work
    restored = records.dispatch_request(fields)
    assert restored is not None
    assert restored.work == work
    old = {key: value for key, value in fields.items() if key != "work"}
    restored = records.dispatch_request(old)
    assert restored is not None
    assert restored.work is None
    for bad in (7, "", "not a key", "entry:"):
        unreadable = records.dispatch_request({**fields, "work": bad})
        assert unreadable is not None
        assert unreadable.work is None
    assert records.dispatch_request_fields(_request("easy"))["work"] is None


def test_dispatch_request_round_trips_the_answer_the_mission_follows() -> None:
    """#111: a restarted dispatch keeps the answer it serves, so its effects stay bound to it."""
    fields = records.dispatch_request_fields(replace(_request("easy"), answers_to=("ask1", "ask2")))
    assert fields["answers_to"] == ["ask1", "ask2"]
    restored = records.dispatch_request(fields)
    assert restored is not None
    assert restored.answers_to == ("ask1", "ask2")
    old = {key: value for key, value in fields.items() if key != "answers_to"}
    restored = records.dispatch_request(old)
    assert restored is not None
    assert restored.answers_to == ()


def test_dispatch_request_round_trips_the_preferred_engine_and_old_records_have_none() -> None:
    """#1006: the opaque engine preference survives a restart; a record without it has none."""
    engine = "claude-code:sonnet"
    fields = records.dispatch_request_fields(replace(_request("easy"), preferred_engine=engine))
    assert fields["preferred_engine"] == engine
    restored = records.dispatch_request(fields)
    assert restored is not None
    assert restored.preferred_engine == engine
    old = {key: value for key, value in fields.items() if key != "preferred_engine"}
    restored = records.dispatch_request(old)
    assert restored is not None
    assert restored.preferred_engine is None
    for bad in (7, "", "   "):
        unreadable = records.dispatch_request({**fields, "preferred_engine": bad})
        assert unreadable is not None
        assert unreadable.preferred_engine is None


def test_dispatch_request_round_trips_the_preferred_trust_generation() -> None:
    """#1054: the pin travels beside the engine identity; an older record has none."""
    preferred = replace(
        _request("easy"), preferred_engine="claude-code:sonnet", preferred_trust_generation=3
    )
    fields = records.dispatch_request_fields(preferred)
    assert fields["preferred_trust_generation"] == 3
    restored = records.dispatch_request(fields)
    assert restored is not None
    assert (restored.preferred_engine, restored.preferred_trust_generation) == (
        "claude-code:sonnet",
        3,
    )
    old = {key: value for key, value in fields.items() if key != "preferred_trust_generation"}
    restored = records.dispatch_request(old)
    assert restored is not None
    assert restored.preferred_trust_generation is None
    for bad in (True, "3", 3.0, None):
        unreadable = records.dispatch_request({**fields, "preferred_trust_generation": bad})
        assert unreadable is not None
        assert unreadable.preferred_trust_generation is None
