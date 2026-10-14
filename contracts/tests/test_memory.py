from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ppma_contracts.memory import (
    ABOUT_ME,
    MemoryView,
    MemoryViewList,
    MemoryViewSummary,
    Statement,
    StatementOrigin,
    project_view,
)

AT = datetime(2026, 10, 9, 8, tzinfo=UTC)


def _statement(id: str = "s1") -> Statement:
    return Statement(
        id=id,
        text="I prefer morning study sessions.",
        confidence=0.9,
        origin=StatementOrigin.USER,
        editable=True,
        updated_at=AT,
    )


def test_statement_round_trips_through_json() -> None:
    statement = _statement()
    assert Statement.model_validate_json(statement.model_dump_json()) == statement


def test_memory_view_round_trips_through_json() -> None:
    view = MemoryView(view=ABOUT_ME, version=3, statements=[_statement()], updated_at=AT)
    assert MemoryView.model_validate_json(view.model_dump_json()) == view


def test_duplicate_statement_ids_are_rejected() -> None:
    with pytest.raises(ValidationError, match="unique"):
        MemoryView(view=ABOUT_ME, version=0, statements=[_statement(), _statement("s1")])


def test_negative_version_is_rejected() -> None:
    with pytest.raises(ValidationError):
        MemoryView(view=ABOUT_ME, version=-1)


def test_zero_version_is_accepted() -> None:
    assert MemoryView(view=ABOUT_ME, version=0).version == 0


def test_invalid_statement_origin_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Statement(
            id="s1",
            text="x",
            confidence=0.5,
            origin="hallucinated",
            editable=False,
            updated_at=AT,
        )


def test_internal_app_origin_is_not_a_public_wire_enum() -> None:
    """Old v0.2.0 clients must not be given a new response enum value."""
    with pytest.raises(ValidationError):
        Statement(
            id="s1",
            text="App-recorded goal",
            confidence=1.0,
            origin="app",
            editable=True,
            updated_at=AT,
        )


def test_about_me_constant() -> None:
    assert ABOUT_ME == "about_me"


def test_project_view_builds_namespaced_name() -> None:
    assert project_view("thesis") == "project:thesis"


@pytest.mark.parametrize("bad", ["has space", "a/b", ""])
def test_project_view_rejects_invalid_ids(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid project_id"):
        project_view(bad)


def test_summary_and_list_round_trip_through_json() -> None:
    summary = MemoryViewSummary(view=ABOUT_ME, version=1, title="About me")
    listing = MemoryViewList(views=[summary])
    assert MemoryViewList.model_validate_json(listing.model_dump_json()) == listing
