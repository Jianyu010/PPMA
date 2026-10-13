"""Hub attention: lazy decay, bands, clamped bumps and crossings (ADR-0018 §2, §5, §9)."""

from datetime import timedelta

import pytest

from ppma.core.memory import AttentionPolicy, Hub, HubItem, HubItemRole
from ppma.core.memory.hub import Band, HubStatus, TimerKind
from tests.core.memory.helpers import T0, at, prov

POLICY = AttentionPolicy(half_life=timedelta(hours=36))


def _hub(**overrides: object) -> Hub:
    base: dict[str, object] = dict(
        hub_id="h1", summary="watching", i0=1.0, t0=T0, provenance=prov()
    )
    base.update(overrides)
    return Hub(**base)


def test_importance_halves_every_half_life() -> None:
    hub = _hub()
    assert hub.importance_at(T0, POLICY) == 1.0
    assert hub.importance_at(at(36), POLICY) == pytest.approx(0.5)
    assert hub.importance_at(at(72), POLICY) == pytest.approx(0.25)


def test_band_thresholds() -> None:
    assert _hub(i0=0.8).band_at(T0, POLICY) is Band.HIGH
    assert _hub(i0=0.5).band_at(T0, POLICY) is Band.MEDIUM
    assert _hub(i0=0.2).band_at(T0, POLICY) is Band.LOW
    assert _hub(i0=0.1).band_at(T0, POLICY) is Band.RESOLVED


def test_bump_is_clamped_and_resets_the_decay_origin() -> None:
    hub = _hub()
    late = at(36)  # importance 0.5
    bumped = hub.with_bump(0.3, late, POLICY)
    assert bumped.i0 == pytest.approx(0.8)
    assert bumped.t0 == late
    assert bumped.importance_at(late, POLICY) == pytest.approx(0.8)
    over = hub.with_bump(5.0, T0, POLICY)
    assert over.i0 == 1.0


def test_item_attach_and_detach_are_idempotent() -> None:
    hub = _hub()
    attached = hub.with_item("x1", HubItemRole.SUBJECT).with_item("x1", HubItemRole.SUBJECT)
    assert attached.items == (HubItem(item_id="x1", role=HubItemRole.SUBJECT),)
    assert hub.without_item("x1").items == ()
    assert attached.without_item("x1").items == ()


def test_pending_work_blocks_resolution() -> None:
    assert not _hub().pending
    assert _hub(open_command_ids=("c1",)).pending
    assert _hub(dispatch_ids=("d1",)).pending
    assert _hub(status=HubStatus.WAITING_ON_USER).pending is False


def test_next_crossing_is_the_resolve_floor() -> None:
    hub = _hub(i0=0.2)  # low band -> the resolve floor is the next crossing
    crossing = hub.crossing_at(T0, POLICY)
    assert crossing is not None
    elapsed_hours = (crossing - T0).total_seconds() / 3600
    assert elapsed_hours == pytest.approx(36 * 0.4150, rel=1e-3)  # 36 * log2(0.2/0.15)
    assert hub.crossing_kind(T0, POLICY) is TimerKind.RESOLVE_FLOOR


def test_next_crossing_follows_the_current_band() -> None:
    hub = _hub(i0=0.5)  # medium -> cross its lower edge before the resolve floor
    assert hub.crossing_kind(T0, POLICY) is TimerKind.BAND_DOWN
    high = _hub(i0=0.9)
    assert high.crossing_kind(T0, POLICY) is TimerKind.BAND_DOWN


def test_already_below_floor_has_no_crossing() -> None:
    assert _hub(i0=0.1).crossing_at(T0, POLICY) is None


def test_high_crossing_wakes_at_first_band_edge() -> None:
    hub = _hub(i0=1.0)
    crossing = hub.crossing_at(T0, POLICY)
    assert crossing is not None
    assert hub.importance_at(crossing, POLICY) == pytest.approx(POLICY.band_high)
