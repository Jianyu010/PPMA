"""Boundary types: timezone-aware UTC enforcement and provenance vocabulary."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ppma.core.memory import Provenance, SourceRef
from ppma.core.memory.types import Lifecycle, LinkRelation, Origin, Tier


def test_enums_have_the_adr_values() -> None:
    assert [t.value for t in Tier] == ["stm", "ltm"]
    assert [v.value for v in Lifecycle] == ["active", "superseded", "resolved", "deactivated"]
    assert [o.value for o in Origin] == ["user", "app", "app_fact", "inferred", "guide"]
    assert [r.value for r in LinkRelation] == ["contradicts", "supports", "derived_from", "related"]


def test_provenance_normalizes_aware_offsets_to_utc() -> None:
    p = Provenance(at=datetime(2026, 10, 13, 8, 0, tzinfo=UTC).astimezone())
    assert p.at.tzinfo is UTC


def test_provenance_rejects_naive_datetime() -> None:
    with pytest.raises(ValidationError):
        Provenance(at=datetime(2026, 10, 13, 8, 0))


def test_source_ref_defaults_to_event() -> None:
    assert SourceRef(app="health", event_id="e1").kind == "event"
    assert SourceRef(app="health", event_id="e1", kind="user").kind == "user"


def test_source_ref_rejects_unknown_kind() -> None:
    with pytest.raises(ValidationError):
        SourceRef(app="health", event_id="e1", kind="nope")
