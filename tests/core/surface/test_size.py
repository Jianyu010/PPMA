"""Surface size: the estimate, the moving trim trigger and the resistance levels (spec §10)."""

from datetime import UTC, datetime

from ppma.core.surface.render import estimate_tokens
from ppma.core.surface.size import (
    DEFAULT_TRIM_THRESHOLD,
    TRIM_AIM_SHARE,
    TRIM_HEADROOM,
    TRIM_RETRY,
    aim_of,
    complete_record,
    failed_record,
    measure,
    next_trigger,
    resistance_level,
    retry_at,
    trigger_of,
)


def test_measure_sums_both_surfaces_in_estimated_tokens() -> None:
    external, internal = "e" * 401, "i" * 7
    assert measure(external, internal) == estimate_tokens(external) + estimate_tokens(internal)
    assert measure(external, internal) == 101 + 2
    assert measure("", "") == 0


def test_the_default_threshold_is_the_owners_64k_tokens() -> None:
    assert DEFAULT_TRIM_THRESHOLD == 64_000
    assert measure("x" * 4 * 64_000, "") == DEFAULT_TRIM_THRESHOLD
    assert measure("x" * 4 * 64_000 + "x", "") > DEFAULT_TRIM_THRESHOLD


def test_the_next_trigger_is_twice_what_the_last_trim_left_but_never_below_the_base() -> None:
    """#1279: a trim aims for half the trigger. A pass that got there leaves a trigger twice what
    it left; one that missed it cannot raise the trigger past the one it ran at."""
    assert next_trigger(0, 64_000) == 64_000
    assert next_trigger(40_000, 64_000) == 80_000
    assert next_trigger(100_000, 64_000) == round(100_000 * (1 + TRIM_HEADROOM))
    assert TRIM_HEADROOM == 1.0
    assert next_trigger(100_000, 64_000) == 200_000
    assert next_trigger(1_000_000, 64_000) == 2_000_000
    assert TRIM_AIM_SHARE == 0.5
    assert aim_of(100_000) == 50_000
    assert aim_of(1) == 1
    # A recorded aim caps what a near miss can do: 60k over an aim of 50k passed a 100k
    # trigger, so the next one is 100k again, never 120k.
    assert next_trigger(60_000, 64_000, aim=50_000) == 100_000
    assert next_trigger(50_000, 64_000, aim=50_000) == 100_000
    # A pass that got well below its aim lets the trigger fall, down to the base at least.
    assert next_trigger(30_000, 64_000, aim=50_000) == 64_000


def test_resistance_steps_up_at_the_sticks_and_holds_above_the_last() -> None:
    """#953: no level is a wall; above the last stick the level stays the same however large."""
    base = 64_000
    assert resistance_level(0, base) == 0
    assert resistance_level(31_999, base) == 0
    assert resistance_level(32_000, base) == 1
    assert resistance_level(63_999, base) == 1
    assert resistance_level(64_000, base) == 2
    assert resistance_level(10_000_000, base) == 2


def test_only_a_complete_trims_result_sets_the_trigger_and_a_failure_waits_to_retry() -> None:
    """#1148: a trim with a failed ask keeps the last complete trim's result, so the trigger
    stays where it was, and records when the next trim may run."""
    base = 64_000
    assert trigger_of(None, base) == base
    assert trigger_of({"after": "big"}, base) == base
    complete = complete_record(100_000, datetime(2026, 10, 22, 6, tzinfo=UTC))
    assert complete["complete"] is True
    assert trigger_of(complete, base) == next_trigger(100_000, base)
    # A record from before #1148 may come from a failed trim: its size is not trusted.
    assert trigger_of({"after": 322_599, "at": "2026-10-22T06:09:06+00:00"}, base) == base
    assert retry_at(complete) is None

    now = datetime(2026, 10, 22, 7, tzinfo=UTC)
    failed = failed_record(complete, now)
    assert trigger_of(failed, base) == trigger_of(complete, base)
    assert retry_at(failed) == now + TRIM_RETRY
    # A second failure keeps the same result again; a first one leaves the base.
    assert trigger_of(failed_record(failed, now), base) == trigger_of(complete, base)
    assert trigger_of(failed_record(None, now), base) == base
    assert retry_at({"retry_at": "not a time"}) is None
    assert retry_at({"retry_at": "2026-10-22T07:00:00"}) is None


def test_a_complete_trim_that_missed_its_aim_waits_before_the_next_one() -> None:
    """#1279: a pass that could not reach half its trigger backs off like a failure, so a
    surface neither the rules nor the model could shrink is not trimmed on every commit."""
    now = datetime(2026, 10, 29, 6, tzinfo=UTC)
    reached = complete_record(40_000, now, aim=50_000)
    assert reached == {"after": 40_000, "at": now.isoformat(), "complete": True, "aim": 50_000}
    assert retry_at(reached) is None
    assert trigger_of(reached, 64_000) == 80_000

    missed = complete_record(60_000, now, aim=50_000)
    assert retry_at(missed) == now + TRIM_RETRY
    assert missed["complete"] is True
    assert missed["after"] == 60_000
    # The pass missed its aim, so the trigger it ran over stays where it was: no ratchet (#1279).
    assert trigger_of(missed, 64_000) == 100_000
    # A record with no aim, or one written before #1279, records no retry time.
    assert complete_record(60_000, now) == {
        "after": 60_000,
        "at": now.isoformat(),
        "complete": True,
    }
