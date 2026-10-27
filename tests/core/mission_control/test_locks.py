"""S05-S07: canonical lock keys, all-or-nothing planning, release and takeover (§13.3, ADR-0044).

The planner is a pure function over the locks a caller believes are held, so these tests pin the
decidable rules directly: a conflict denies every requested key, re-acquiring a held lock is
lawful, an unresolvable resource conflicts conservatively, a lock is released only once the task
cannot still be running, and a takeover needs a confirmed stop plus a strictly higher epoch.
"""

from __future__ import annotations

import pytest

from ppma.common.mission_protocol import ObservedResource, TaskLifecycle
from ppma.core.mission_control.keys import UNKNOWN_RESOURCE
from ppma.core.mission_control.locks import (
    LockConflict,
    LockDecision,
    LockHolder,
    canonical_lock_keys,
    may_take_over,
    plan_locks,
    release_allowed,
)

TASK_ONE = "01J0TASKONE00000000000000"
TASK_TWO = "01J0TASKTWO00000000000000"
TASK_THREE = "01J0TASKTHREE000000000000"
TASK_FOUR = "01J0TASKFOUR0000000000000"


def _holder(task_id: str, canonical_key: str, *, owner_epoch: int = 0) -> LockHolder:
    """A held lock for one task."""
    return LockHolder(task_id=task_id, owner_epoch=owner_epoch, canonical_key=canonical_key)


# ------------------------------------------------------------------ S06: canonical keys


def test_s06_observed_resource_uses_canonical_key() -> None:
    """An observed resource normalizes through its connector-supplied canonical identity."""
    resource = ObservedResource(resource_id="r1", canonical_key="doc:42")

    assert canonical_lock_keys([resource]) == ("doc:42",)


def test_s06_absent_canonical_key_is_unknown() -> None:
    """A resource the connector could not canonicalize takes the conservative unknown lock."""
    resource = ObservedResource(resource_id="r1")

    assert canonical_lock_keys([resource]) == (UNKNOWN_RESOURCE,)


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_s06_blank_key_normalizes_to_unknown(blank: str) -> None:
    """A blank plain string is unresolvable, never a lock on an empty name."""
    assert canonical_lock_keys([blank]) == (UNKNOWN_RESOURCE,)


def test_s06_keys_dedupe_preserving_first_seen_order() -> None:
    """Each resource yields one key, and the caller's ordering survives deduplication."""
    resources: list[ObservedResource | str] = [
        "doc:2",
        ObservedResource(resource_id="r1", canonical_key="doc:1"),
        "doc:2",
        ObservedResource(resource_id="r2", canonical_key="doc:1"),
        "doc:3",
    ]

    assert canonical_lock_keys(resources) == ("doc:2", "doc:1", "doc:3")


def test_s06_empty_request_yields_no_keys() -> None:
    """Normalizing nothing yields nothing; no implicit unknown lock is invented."""
    assert canonical_lock_keys([]) == ()


# ------------------------------------------------------------------ S05/S06: planning


def test_s05_second_task_conflicting_on_one_key_is_denied_every_key() -> None:
    """All-or-nothing: one conflicted key empties the grant, even for keys that are free."""
    held = [_holder(TASK_ONE, "doc:1")]

    decision = plan_locks(["doc:1", "doc:2"], held, task_id=TASK_TWO)

    assert decision.granted == ()
    assert decision.ok is False
    assert decision.conflicts == (
        LockConflict(
            key="doc:1",
            held_by_task_id=TASK_ONE,
            held_key="doc:1",
            unknown_resource=False,
            same_task=False,
        ),
    )


def test_s05_first_task_keeps_its_locks() -> None:
    """The winning task keeps holding: its own request still grants and reports no conflict."""
    held = [_holder(TASK_ONE, "doc:1"), _holder(TASK_ONE, "doc:2")]

    decision = plan_locks(["doc:2", "doc:1"], held, task_id=TASK_ONE)

    assert decision.granted == ("doc:2", "doc:1")
    assert decision.conflicts == ()
    assert decision.ok is True


def test_s06_same_task_reacquiring_its_own_lock_is_lawful() -> None:
    """Re-acquiring a lock this task already holds is not a conflict."""
    held = [_holder(TASK_ONE, "doc:1", owner_epoch=3)]

    decision = plan_locks(["doc:1"], held, task_id=TASK_ONE)

    assert decision.ok is True
    assert decision.granted == ("doc:1",)
    assert decision.conflicts == ()


def test_s06_unknown_resource_conflicts_with_another_unknown_resource() -> None:
    """Two unresolvable resources still collide: the unknown lock is space-wide."""
    held = [_holder(TASK_ONE, UNKNOWN_RESOURCE)]

    decision = plan_locks([" "], held, task_id=TASK_TWO)

    assert decision.granted == ()
    assert decision.conflicts == (
        LockConflict(
            key=UNKNOWN_RESOURCE,
            held_by_task_id=TASK_ONE,
            held_key=UNKNOWN_RESOURCE,
            unknown_resource=True,
            same_task=False,
        ),
    )


def test_s06_unknown_held_key_conflicts_with_a_known_key() -> None:
    """An unresolvable holder blocks a concrete request; the flag names the conservative side."""
    held = [_holder(TASK_ONE, UNKNOWN_RESOURCE)]

    decision = plan_locks(["doc:1"], held, task_id=TASK_TWO)

    assert decision.granted == ()
    assert [conflict.unknown_resource for conflict in decision.conflicts] == [True]


def test_s06_free_and_empty_requests_grant_nothing_and_conflict_with_nothing() -> None:
    """An empty request is a no-op, and a free request grants exactly its normalized keys."""
    empty = plan_locks([], [_holder(TASK_ONE, "doc:1")], task_id=TASK_TWO)
    free = plan_locks(["doc:9", "doc:9"], [_holder(TASK_ONE, "doc:1")], task_id=TASK_TWO)

    assert empty.granted == ()
    assert empty.conflicts == ()
    assert empty.ok is True
    assert free.granted == ("doc:9",)
    assert free.ok is True


def test_conflicts_are_ordered_deterministically() -> None:
    """Conflicts sort by requested key, then holder task id, then held key."""
    held = [
        _holder(TASK_TWO, "b-key"),
        _holder(TASK_THREE, "a-key"),
        _holder(TASK_ONE, "b-key"),
    ]

    decision = plan_locks(["b-key", "a-key"], held, task_id=TASK_FOUR)

    assert [(c.key, c.held_by_task_id, c.held_key) for c in decision.conflicts] == [
        ("a-key", TASK_THREE, "a-key"),
        ("b-key", TASK_ONE, "b-key"),
        ("b-key", TASK_TWO, "b-key"),
    ]
    assert decision.granted == ()


@pytest.mark.parametrize(
    ("wanted", "held"),
    [
        ([], []),
        (["doc:1"], []),
        (["doc:1"], ["doc:1"]),
        (["doc:1", "doc:2"], ["doc:1"]),
        ([""], [UNKNOWN_RESOURCE]),
        (["doc:1"], [UNKNOWN_RESOURCE, "doc:2"]),
    ],
)
def test_ok_matches_conflicts_equals_empty(wanted: list[str], held: list[str]) -> None:
    """``ok`` is exactly "no conflicts": nothing else may influence the flag."""
    holders = [_holder(TASK_ONE, key, owner_epoch=index) for index, key in enumerate(held)]

    decision: LockDecision = plan_locks(wanted, holders, task_id=TASK_TWO)

    assert decision.ok == (decision.conflicts == ())
    if decision.ok:
        assert decision.granted == canonical_lock_keys(wanted)
    else:
        assert decision.granted == ()


# ------------------------------------------------------------------ S07: release and takeover


@pytest.mark.parametrize(
    ("lifecycle", "confirmed", "expected"),
    [
        (TaskLifecycle.PAUSING, False, False),
        (TaskLifecycle.PAUSED, False, False),
        (TaskLifecycle.RUNNING, False, False),
        (TaskLifecycle.WAITING, False, False),
        (TaskLifecycle.READY, False, False),
        (TaskLifecycle.PAUSING, True, True),
        (TaskLifecycle.PAUSED, True, True),
        (TaskLifecycle.RUNNING, True, True),
        (TaskLifecycle.REVOKED, False, True),
        (TaskLifecycle.COMPLETED, False, True),
        (TaskLifecycle.FAILED, False, True),
    ],
)
def test_s07_release_needs_a_confirmed_stop_or_a_terminal_lifecycle(
    lifecycle: TaskLifecycle, confirmed: bool, expected: bool
) -> None:
    """A paused task whose stop is unconfirmed may still hold the resource, so it never releases."""
    assert release_allowed(lifecycle, execution_confirmed_stopped=confirmed) is expected


@pytest.mark.parametrize(
    ("confirmed", "new_epoch", "previous_epoch", "expected"),
    [
        (True, 5, 4, True),
        (True, 4, 4, False),
        (True, 3, 4, False),
        (False, 5, 4, False),
    ],
)
def test_s07_takeover_needs_confirmed_termination_and_a_strictly_higher_epoch(
    confirmed: bool, new_epoch: int, previous_epoch: int, expected: bool
) -> None:
    """Both conditions are required; an equal or lower epoch never takes over a live owner."""
    assert (
        may_take_over(
            previous_termination_confirmed=confirmed,
            new_owner_epoch=new_epoch,
            previous_owner_epoch=previous_epoch,
        )
        is expected
    )
