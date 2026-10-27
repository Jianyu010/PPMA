"""Acceptance rows for the bounded mission-input replay decisions (handoff §14.1, §15, §18).

These tests pin the rows this module exists to satisfy: D03 (retry ladder), D07 (ACK, delivery
receipt and processing stay separate facts), D08 (the 5 s coalescing window), D09 (pending cap and
bounded backlog scans), D10 (joining live delivery), D12 (claim verdicts), D14 (liveness window),
D15 (unconfirmed stop progress) and D17 (phase advancement).

Every test is a plain function over explicit timestamps: this module never reads a clock, so the
whole suite is deterministic and runs without a peer.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

import pytest

from ppma.common.mission_protocol import (
    ExecutionBinding,
    ExecutionCondition,
    InputPhase,
    TaskLifecycle,
)
from ppma.core.mission_control.inputs import (
    COALESCE_WINDOW_SECONDS,
    INSPECT_INTERVAL_SECONDS,
    LIVENESS_COMPACT_SECONDS,
    MAX_INSPECTS,
    PENDING_CAP,
    RETRY_DELAYS,
    RETRY_INTERVAL,
    STOP_CONFIRM_SECONDS,
    SUSPECT_AFTER_SECONDS,
    Claim,
    ClaimVerdict,
    InputObservation,
    StopAction,
    advance_phase,
    claim_verdict,
    coalesced_event_ids,
    joins_live,
    liveness_window,
    may_coalesce,
    retry_delay,
    scan_room,
    scan_window,
    stop_progress,
)
from ppma_contracts.ids import new_ulid

AT = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
DISPATCH = new_ulid()
ATTEMPT = new_ulid()
OTHER_DISPATCH = new_ulid()
OTHER_ATTEMPT = new_ulid()


def _binding(*, status_sequence: int = 3) -> ExecutionBinding:
    return ExecutionBinding(
        dispatch_id=DISPATCH,
        attempt_id=ATTEMPT,
        status=ExecutionCondition.RUNNING,
        status_sequence=status_sequence,
        start_revision=7,
    )


def _observation(
    event_id: str,
    *,
    at: datetime,
    kind: str = "event",
    resource_id: str = "calendar:evt-1",
    version: str = "v1",
) -> InputObservation:
    return InputObservation(
        event_id=event_id,
        kind=kind,
        resource_id=resource_id,
        version=version,
        at=at,
    )


# ------------------------------------------------------------------ D03: the retry ladder


@pytest.mark.parametrize(
    ("attempts", "expected"),
    [
        (-5, 1.0),
        (0, 1.0),
        (1, 1.0),
        (2, 2.0),
        (3, 4.0),
        (4, 8.0),
        (5, 16.0),
        (6, 30.0),
        (7, 30.0),
        (12, 30.0),
        (100, 30.0),
    ],
)
def test_d03_retry_ladder_climbs_then_holds(attempts: int, expected: float) -> None:
    """D03: the ladder is 1/2/4/8/16/30 and then 30 s forever."""
    assert retry_delay(attempts) == expected


def test_d03_negative_attempt_count_is_clamped() -> None:
    """D03: a negative attempt count is clamped to the first rung, never an index error."""
    assert retry_delay(-1) == RETRY_DELAYS[0]
    assert retry_delay(-1000) == 1.0


def test_d03_constants_are_the_documented_ladder() -> None:
    """D03: the exported ladder and the steady interval are exactly the documented values."""
    assert RETRY_DELAYS == (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
    assert RETRY_INTERVAL == 30.0
    assert list(RETRY_DELAYS) == sorted(RETRY_DELAYS)
    assert retry_delay(len(RETRY_DELAYS)) == retry_delay(len(RETRY_DELAYS) + 50) == RETRY_INTERVAL


# ------------------------------------------------- D07: ACK, input and retry are separate facts


def test_d07_ack_is_not_a_parameter_of_phase_advancement() -> None:
    """D07: a bare delivery ACK cannot advance anything because it is not even an input."""
    parameters = inspect.signature(advance_phase).parameters
    assert "ack" not in parameters
    assert "acked" not in parameters
    assert set(parameters) == {"phase", "processing_evidence", "receipts_verified", "failed"}


def test_d07_delivery_receipt_alone_never_processes() -> None:
    """D07: a verified receipt is not processing evidence: the input stays RECEIVED."""
    step = advance_phase(InputPhase.RECEIVED, receipts_verified=True)
    assert step.phase is InputPhase.RECEIVED
    assert step.changed is False
    assert step.accepted is False
    assert step.reason == "no verifiable evidence"


@pytest.mark.parametrize("phase", [InputPhase.RECEIVED, InputPhase.UNKNOWN])
def test_d07_receipts_alone_never_yield_processing_or_processed(phase: InputPhase) -> None:
    """D07: receipts alone never *enter* PROCESSING or PROCESSED from a pre-processing phase."""
    step = advance_phase(phase, receipts_verified=True)
    assert step.phase is phase
    assert step.phase not in (InputPhase.PROCESSING, InputPhase.PROCESSED)


def test_d07_retry_is_a_separate_fact_from_input_state() -> None:
    """D07: the retry ladder is a delivery decision, computed without consulting any phase."""
    assert retry_delay(0) == 1.0
    assert advance_phase(InputPhase.RECEIVED, receipts_verified=True).phase is InputPhase.RECEIVED


# ------------------------------------------------------- D08: the 5 s coalescing window


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        (-1.0, False),
        (0.0, True),
        (4.999, True),
        (5.0, True),
        (5.001, False),
        (60.0, False),
    ],
)
def test_d08_only_same_resource_and_version_inside_the_window_collapses(
    offset: float, expected: bool
) -> None:
    """D08: 5.0 s collapses; 5.001 s and a negative offset never do."""
    kept = _observation("evt-1", at=AT)
    later = _observation("evt-2", at=AT + timedelta(seconds=offset))
    assert may_coalesce(kept, later) is expected
    assert COALESCE_WINDOW_SECONDS == 5.0


@pytest.mark.parametrize(
    "later",
    [
        _observation("evt-2", at=AT, version="v2"),
        _observation("evt-2", at=AT, resource_id="calendar:evt-2"),
        _observation("evt-2", at=AT, kind="message"),
    ],
)
def test_d08_a_different_version_resource_or_kind_never_collapses(
    later: InputObservation,
) -> None:
    """D08: a different version, resource or kind is a different fact, however close in time."""
    assert may_coalesce(_observation("evt-1", at=AT), later) is False


def test_d08_the_same_event_never_collapses_and_empty_resources_are_refused() -> None:
    """D08: an event is never its own duplicate, and an unidentifiable resource cannot collapse."""
    kept = _observation("evt-1", at=AT)
    assert may_coalesce(kept, _observation("evt-1", at=AT + timedelta(seconds=1))) is False
    assert may_coalesce(_observation("evt-1", at=AT, resource_id=""), kept) is False


def test_d08_coalesced_ids_keep_the_first_of_each_run_in_input_order() -> None:
    """D08: the first observation of a run is kept and the rest are reported, in input order."""
    first = _observation("evt-1", at=AT)
    second = _observation("evt-2", at=AT + timedelta(seconds=1))
    third = _observation("evt-3", at=AT + timedelta(seconds=2))
    assert coalesced_event_ids([first, second, third]) == ("evt-2", "evt-3")
    assert coalesced_event_ids([first, third, second]) == ("evt-3", "evt-2")
    assert coalesced_event_ids([first]) == ()


def test_d08_a_run_that_outlives_the_window_starts_a_new_kept_observation() -> None:
    """D08: a follow-up outside the window is a fresh observation, not a collapse of the first."""
    first = _observation("evt-1", at=AT)
    inside = _observation("evt-2", at=AT + timedelta(seconds=3))
    outside = _observation("evt-3", at=AT + timedelta(seconds=6))
    assert coalesced_event_ids([first, inside, outside]) == ("evt-2",)


def test_d08_interleaved_resources_collapse_only_against_their_own_kept_observation() -> None:
    """D08: two resources interleaved collapse independently: identity beats adjacency."""
    first_a = _observation("a-1", at=AT, resource_id="calendar:a")
    first_b = _observation("b-1", at=AT, resource_id="calendar:b")
    second_a = _observation("a-2", at=AT + timedelta(seconds=1), resource_id="calendar:a")
    assert coalesced_event_ids([first_a, first_b, second_a]) == ("a-2",)


# ------------------------------------------------------------ D09: the pending cap and scans


def test_d09_the_pending_cap_is_one_thousand_and_room_never_goes_negative() -> None:
    """D09: the cap is 1000 and a fuller-than-cap backlog still reports zero room, not less."""
    assert PENDING_CAP == 1000
    assert scan_room(0) == 1000
    assert scan_room(999) == 1
    assert scan_room(1000) == 0
    assert scan_room(1500) == 0
    assert scan_room(10, cap=4) == 0
    assert scan_room(2, cap=4) == 2


def test_d09_scan_window_batches_a_backlog_larger_than_the_cap() -> None:
    """D09: a backlog larger than the cap drains in bounded batches, never a negative limit."""
    boundary = PENDING_CAP * 2 + 500
    cursor = 0
    limits: list[int] = []
    while True:
        # One batch registers at most the room the cap leaves; once it is delivered and disposed,
        # the next batch starts with the cap free again, so the whole backlog stays reachable.
        window = scan_window(boundary, cursor, room=scan_room(0))
        assert window.limit >= 0
        if window.empty:
            break
        limits.append(window.limit)
        cursor += window.limit
    assert cursor == boundary
    assert limits == [PENDING_CAP, PENDING_CAP, 500]


def test_d09_a_full_cap_defers_the_scan_instead_of_deadlocking() -> None:
    """D09: a full cap scans nothing right now, and freeing one slot admits exactly one input."""
    full = scan_window(2500, 0, room=scan_room(PENDING_CAP))
    assert full.empty is True
    assert full.limit == 0
    assert full.after == 0
    assert scan_room(PENDING_CAP - 1) == 1
    assert scan_window(2500, 0, room=scan_room(PENDING_CAP - 1)).limit == 1


def test_d09_scan_window_respects_room_and_reports_empty_at_zero_limit() -> None:
    """D09: a limit of 0 means nothing may be scanned now, and room is what bounds the batch."""
    window = scan_window(500, 10, room=3)
    assert (window.after, window.limit) == (10, 3)
    assert window.empty is False
    assert scan_window(500, 10, room=0).empty is True
    assert scan_window(500, 10, room=0).limit == 0
    assert scan_window(500, 10, room=-4).limit == 0
    assert scan_window(500, 10, room=1000).limit == 490
    assert scan_window(500, 500, room=1000).limit == 0
    assert scan_window(500, 600, room=1000).limit == 0


# --------------------------------------------------------------------- D10: joining live


@pytest.mark.parametrize(
    ("lifecycle", "execution", "expected"),
    [
        (TaskLifecycle.RUNNING, ExecutionCondition.STARTING, True),
        (TaskLifecycle.RUNNING, ExecutionCondition.RUNNING, True),
        (TaskLifecycle.WAITING, ExecutionCondition.WAITING, True),
        (TaskLifecycle.WAITING, ExecutionCondition.RUNNING, True),
        (TaskLifecycle.PAUSING, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.PAUSED, ExecutionCondition.STOPPED, False),
        (TaskLifecycle.READY, ExecutionCondition.RUNNING, False),
        (TaskLifecycle.REVOKED, ExecutionCondition.UNKNOWN, False),
        (TaskLifecycle.COMPLETED, ExecutionCondition.STOPPED, False),
        (TaskLifecycle.FAILED, ExecutionCondition.FAILED, False),
        (TaskLifecycle.RUNNING, ExecutionCondition.STOPPED, False),
        (TaskLifecycle.RUNNING, ExecutionCondition.FAILED, False),
        (TaskLifecycle.RUNNING, ExecutionCondition.UNKNOWN, False),
        (TaskLifecycle.RUNNING, None, False),
    ],
)
def test_d10_joins_live_only_for_a_live_lifecycle_and_execution(
    lifecycle: TaskLifecycle, execution: ExecutionCondition | None, expected: bool
) -> None:
    """D10: pausing, paused and terminal never join live; only a live pair does."""
    assert joins_live(lifecycle, execution) is expected


# ------------------------------------------------------------------- D12: claim verdicts


def test_d12_no_binding_is_unverified() -> None:
    """D12: with nothing trustworthy to compare against, a claim is UNVERIFIED."""
    claim = Claim(owner_epoch=2, dispatch_id=DISPATCH, attempt_id=ATTEMPT, status_sequence=9)
    assert claim_verdict(claim, binding=None, task_epoch=2) is ClaimVerdict.UNVERIFIED


@pytest.mark.parametrize(
    "claim",
    [
        Claim(owner_epoch=2, dispatch_id=OTHER_DISPATCH, attempt_id=ATTEMPT, status_sequence=9),
        Claim(owner_epoch=2, dispatch_id=DISPATCH, attempt_id=OTHER_ATTEMPT, status_sequence=9),
        Claim(
            owner_epoch=1,
            dispatch_id=OTHER_DISPATCH,
            attempt_id=OTHER_ATTEMPT,
            status_sequence=9,
        ),
    ],
)
def test_d12_a_different_pair_is_superseded(claim: Claim) -> None:
    """D12: another dispatch/attempt pair is SUPERSEDED, however new its sequence."""
    assert claim_verdict(claim, binding=_binding(), task_epoch=2) is ClaimVerdict.SUPERSEDED


def test_d12_an_old_epoch_on_the_current_pair_is_superseded() -> None:
    """D12: the current pair under a fenced epoch is SUPERSEDED, not the current authority."""
    claim = Claim(owner_epoch=1, dispatch_id=DISPATCH, attempt_id=ATTEMPT, status_sequence=9)
    assert claim_verdict(claim, binding=_binding(), task_epoch=2) is ClaimVerdict.SUPERSEDED


@pytest.mark.parametrize("sequence", [0, 2, 3])
def test_d12_an_older_or_equal_sequence_is_stale(sequence: int) -> None:
    """D12: the same pair with an older (or equal) status sequence is STALE_SEQUENCE."""
    claim = Claim(owner_epoch=2, dispatch_id=DISPATCH, attempt_id=ATTEMPT, status_sequence=sequence)
    assert claim_verdict(claim, binding=_binding(), task_epoch=2) is ClaimVerdict.STALE_SEQUENCE


@pytest.mark.parametrize("sequence", [4, 5, 99])
def test_d12_only_a_strictly_newer_matching_claim_is_accepted(sequence: int) -> None:
    """D12: only a strictly newer sequence on the current pair in the current epoch is ACCEPTED."""
    claim = Claim(owner_epoch=2, dispatch_id=DISPATCH, attempt_id=ATTEMPT, status_sequence=sequence)
    assert claim_verdict(claim, binding=_binding(), task_epoch=2) is ClaimVerdict.ACCEPTED


# ------------------------------------------------------------------- D14: liveness window


def test_d14_liveness_window_is_thirty_and_ninety_seconds() -> None:
    """D14: compaction is due at 30 s and the owner is suspect at 90 s."""
    liveness = liveness_window(AT)
    assert LIVENESS_COMPACT_SECONDS == 30.0
    assert SUSPECT_AFTER_SECONDS == 90.0
    assert liveness.compact_due_at == AT + timedelta(seconds=30)
    assert liveness.suspect_at == AT + timedelta(seconds=90)
    assert liveness.compact_due_at < liveness.suspect_at


# ---------------------------------------------------------------- D15: unconfirmed stop


def test_d15_the_confirmation_window_is_thirty_seconds() -> None:
    """D15: inside the confirmation window the answer is WAIT, whatever the inspect count."""
    assert STOP_CONFIRM_SECONDS == 30.0
    for inspects in range(MAX_INSPECTS + 2):
        progress = stop_progress(AT, now=AT + timedelta(seconds=29.999), inspects=inspects)
        assert progress.action is StopAction.WAIT
        assert progress.inspects_used == inspects


def test_d15_inspections_are_due_ten_seconds_apart_after_the_deadline() -> None:
    """D15: after 30 s the owner inspects at most 3 times, one every 10 s, then gives up."""
    deadline = AT + timedelta(seconds=STOP_CONFIRM_SECONDS)
    assert INSPECT_INTERVAL_SECONDS == 10.0
    assert MAX_INSPECTS == 3

    assert stop_progress(AT, now=deadline, inspects=0).action is StopAction.INSPECT
    assert stop_progress(AT, now=deadline + timedelta(seconds=5), inspects=1).action is (
        StopAction.WAIT
    )
    assert stop_progress(AT, now=deadline + timedelta(seconds=10), inspects=1).action is (
        StopAction.INSPECT
    )
    assert stop_progress(AT, now=deadline + timedelta(seconds=19), inspects=2).action is (
        StopAction.WAIT
    )
    assert stop_progress(AT, now=deadline + timedelta(seconds=20), inspects=2).action is (
        StopAction.INSPECT
    )

    used = 0
    now = deadline
    actions: list[StopAction] = []
    while True:
        progress = stop_progress(AT, now=now, inspects=used)
        actions.append(progress.action)
        if progress.action is not StopAction.INSPECT:
            break
        used += 1
        now += timedelta(seconds=INSPECT_INTERVAL_SECONDS)
    assert actions == [
        StopAction.INSPECT,
        StopAction.INSPECT,
        StopAction.INSPECT,
        StopAction.GIVE_UP,
    ]
    assert used == MAX_INSPECTS


def test_d15_giving_up_is_never_a_confirmed_stop() -> None:
    """D15: GIVE_UP means the stop was never confirmed, so it is never reported as a stop."""
    exhausted = stop_progress(AT, now=AT + timedelta(seconds=600), inspects=MAX_INSPECTS)
    assert exhausted.action is StopAction.GIVE_UP
    assert exhausted.inspects_used == MAX_INSPECTS
    assert exhausted.action.value == "give_up"
    assert "stopped" not in {action.value for action in StopAction}


# ------------------------------------------------------------------- D17: phase advancement


def test_d17_processed_requires_processing_evidence_and_verified_receipts() -> None:
    """D17: PROCESSED is reached only with both processing evidence and verified receipts."""
    assert advance_phase(InputPhase.RECEIVED, processing_evidence=True).phase is (
        InputPhase.PROCESSING
    )
    both = advance_phase(InputPhase.RECEIVED, processing_evidence=True, receipts_verified=True)
    assert both.phase is InputPhase.PROCESSED
    assert both.accepted is True
    assert both.changed is True


def test_d17_processing_evidence_alone_is_processing_not_processed() -> None:
    """D17: processing evidence without verified receipts stops at PROCESSING."""
    step = advance_phase(InputPhase.RECEIVED, processing_evidence=True)
    assert step.phase is InputPhase.PROCESSING
    assert step.accepted is True
    assert step.changed is True
    assert advance_phase(InputPhase.RECEIVED, receipts_verified=True).changed is False


def test_d17_processed_is_terminal() -> None:
    """D17: once PROCESSED, no further evidence moves the phase or reports acceptance."""
    step = advance_phase(InputPhase.PROCESSED, processing_evidence=True, receipts_verified=True)
    assert step.phase is InputPhase.PROCESSED
    assert step.changed is False
    assert step.accepted is False
    assert step.reason == "processed is terminal"


def test_d17_proof_of_failure_cannot_unverify_a_processed_input() -> None:
    """D17: PROCESSED is verified evidence, so later failure evidence cannot undo it."""
    step = advance_phase(InputPhase.PROCESSED, failed=True)
    assert step.phase is InputPhase.PROCESSED
    assert step.changed is False
    assert advance_phase(InputPhase.FAILED, failed=False).phase is InputPhase.RECEIVED


def test_d17_proof_of_failure_is_terminal_until_a_retry_reopens_it() -> None:
    """D17: FAILED is terminal, and only a retry (failed=False) re-opens it to RECEIVED."""
    failed_step = advance_phase(InputPhase.PROCESSING, failed=True)
    assert failed_step.phase is InputPhase.FAILED
    assert failed_step.changed is True
    assert failed_step.accepted is True

    assert advance_phase(InputPhase.FAILED, failed=True).changed is False
    reopened = advance_phase(InputPhase.FAILED, failed=False)
    assert reopened.phase is InputPhase.RECEIVED
    assert reopened.changed is True
    assert reopened.accepted is True


def test_d17_no_evidence_leaves_the_phase_untouched() -> None:
    """D17: without evidence, the phase is unchanged, unaccepted and says why."""
    step = advance_phase(InputPhase.RECEIVED)
    assert step.phase is InputPhase.RECEIVED
    assert step.accepted is False
    assert step.changed is False
    assert step.reason == "no verifiable evidence"
    assert advance_phase(InputPhase.UNKNOWN).phase is InputPhase.UNKNOWN
