"""Entry models: frozen, JSON round-trip, aware UTC times, bounded confidence."""

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from ppma.core.surface.entry import (
    Claim,
    Entry,
    Evidence,
    Lifecycle,
    Link,
    LinkKind,
    Origin,
    Tier,
    Times,
)
from tests.core.surface.helpers import T0, at


def _entry() -> Entry:
    return Entry(
        entry_id="e1",
        category="episode",
        claim=Claim(text="Over-target lunch", data={"kcal": 1200, "items": ["pasta"]}),
        origin=Origin.EXTRACTED,
        confidence=0.7,
        tier=Tier.SITUATION,
        tier_reason=None,
        until=at(24),
        links=(Link(kind=LinkKind.ABOUT, to="g1"),),
        lifecycle=Lifecycle(state="retired", replaced_by="e2", reason="superseded"),
        times=Times(first_seen=T0, last_seen=at(1), last_changed=at(2)),
        evidence=(Evidence(event_id="ev1", at=T0, summary="lunch logged"),),
    )


def test_round_trips_through_json() -> None:
    entry = _entry()
    dumped = entry.model_dump(mode="json")
    assert dumped["until"] == "2026-10-14T06:00:00Z"
    assert dumped["lifecycle"] == {"state": "retired", "replaced_by": "e2", "reason": "superseded"}
    assert Entry.model_validate(dumped) == entry


def test_models_are_frozen() -> None:
    entry = _entry()
    with pytest.raises(ValidationError):
        entry.confidence = 0.2  # type: ignore[misc]  # the frozen check is the test


def test_naive_times_are_rejected_and_aware_ones_normalised_to_utc() -> None:
    with pytest.raises(ValidationError):
        Times(first_seen=datetime(2026, 10, 13), last_seen=T0, last_changed=T0)
    plus_two = T0.astimezone(timezone(timedelta(hours=2)))
    times = Times(first_seen=plus_two, last_seen=T0, last_changed=T0)
    assert times.first_seen == T0
    assert times.first_seen.utcoffset() == timedelta(0)


@pytest.mark.parametrize("confidence", [-0.1, 1.5])
def test_confidence_is_bounded(confidence: float) -> None:
    with pytest.raises(ValidationError):
        Entry.model_validate(_entry().model_dump() | {"confidence": confidence})


def test_active_follows_the_lifecycle() -> None:
    entry = _entry()
    assert not entry.active
    assert entry.model_copy(update={"lifecycle": Lifecycle()}).active
    assert entry.has_link(LinkKind.ABOUT, "g1")
    assert not entry.has_link(LinkKind.PART_OF, "g1")
