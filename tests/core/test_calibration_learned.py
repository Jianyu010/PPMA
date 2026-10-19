"""Tests for ``ppma.core.calibration``'s learned step (#821): priors moved by judged labels."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.core.calibration import (
    FAST,
    NORMAL,
    FixedCalibrator,
    Learned,
    LearnedCalibrator,
    Learning,
    band,
    issued_key,
    judged,
    judged_pairs,
    tallied_fit,
    tally_deltas,
    tally_key,
)
from ppma.core.decisions import PLAN_ORIGIN, CommandDraft, Delta
from ppma.runtime.observe.calibration import reliability
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange

SPACE = "s1"
NOW = datetime(2026, 10, 19, tzinfo=UTC)


def _clock() -> datetime:
    return NOW


def _draft(
    *,
    type_: str = "calendar.add_block",
    confidence: float = 0.6,
    calibrated: bool = False,
    origin: str = "model",
) -> CommandDraft:
    return CommandDraft(
        target="calendar",
        type=type_,
        args={},
        confidence=confidence,
        calibrated=calibrated,
        rationale="why",
        origin=origin,
    )


async def _commit(state: InMemoryStateStore, changes: Sequence[StateChange]) -> None:
    provenance = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)
    await state.commit(SPACE, changes, provenance)


async def _history(
    state: InMemoryStateStore,
    calibrator: LearnedCalibrator,
    draft: CommandDraft,
    outcomes: Sequence[tuple[str, str]],
    *,
    phase: str = NORMAL,
    start: int = 0,
) -> None:
    """Issue ``draft`` once per outcome and record each ``(status, path)`` as its label."""
    for index, (status, path) in enumerate(outcomes, start=start):
        command = f"c{index:04d}"
        learned = await calibrator.learn(state, SPACE, [draft], [0.5], [command], phase=phase)
        changes = [StateChange(r.key, dict(r.value or {})) for r in learned.records]
        changes.append(
            StateChange(
                f"calibration/labels/{command}",
                {"status": status, "path": path, "outcome_id": f"o{index}"},
            )
        )
        await _commit(state, changes)


def _learn(
    calibrator: LearnedCalibrator,
    state: InMemoryStateStore,
    draft: CommandDraft,
    prior: float = 0.5,
    *,
    phase: str = NORMAL,
) -> Learned:
    return asyncio.run(calibrator.learn(state, SPACE, [draft], [prior], ["next"], phase=phase))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(0.1, 0.3), (0.5, 0.5), (0.9, 0.7)],
)
def test_cold_start_shrinks_raw_confidence_toward_the_configured_prior(
    raw: float, expected: float
) -> None:
    state = InMemoryStateStore(clock=_clock)
    learned = _learn(LearnedCalibrator(FixedCalibrator()), state, _draft(confidence=raw), 0.5)
    assert learned.confidences == pytest.approx((expected,))
    (record,) = learned.records
    assert record.key == issued_key("next")
    assert record.value is not None
    assert record.value["raw"] == raw
    assert record.value["prior"] == 0.5
    assert record.value["cold_start_prior"] == pytest.approx(expected)
    assert record.value["confidence"] == pytest.approx(expected)


def test_cold_start_keeps_the_raw_band_auditable() -> None:
    state = InMemoryStateStore(clock=_clock)
    learned = _learn(LearnedCalibrator(FixedCalibrator()), state, _draft(confidence=0.9), 0.5)
    assert learned.records[0].value is not None
    assert learned.records[0].value["band"] == "normal|model|calendar|calendar.add_block|high"


def test_below_min_labels_keeps_the_raw_informed_cold_start() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=10))
    asyncio.run(_history(state, calibrator, _draft(), [("executed", "asked")] * 9))
    assert _learn(calibrator, state, _draft()).confidences == pytest.approx((0.55,))


def test_raw_weight_zero_restores_the_fixed_cold_start() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator(), Learning(raw_weight=0.0))
    assert _learn(calibrator, state, _draft(confidence=0.9)).confidences == (0.5,)


def test_judged_successes_raise_the_confidence_by_tool_then_band() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=10, strength=10.0))
    asyncio.run(_history(state, calibrator, _draft(), [("executed", "asked")] * 20))
    coarse = (10 * 0.5 + 20) / 30
    # Every label is in this band: one update, never counted twice (review F4).
    (value,) = _learn(calibrator, state, _draft()).confidences
    assert value == pytest.approx(coarse)
    # Another raw band of the same tool has only the tool's labels.
    (other,) = _learn(calibrator, state, _draft(confidence=0.95)).confidences
    assert other == pytest.approx(coarse)
    # Once that band has labels of its own, it is centred on the other band's labels.
    high = _draft(confidence=0.95)
    asyncio.run(_history(state, calibrator, high, [("rejected", "asked")] * 10, start=100))
    (split,) = _learn(calibrator, state, high).confidences
    assert split == pytest.approx((10 * coarse + 0) / 20)
    (mid,) = _learn(calibrator, state, _draft()).confidences
    rest = (10 * 0.5 + 0) / 20  # the high band's ten failures
    assert mid == pytest.approx((10 * rest + 20) / 30)


def test_judged_failures_lower_it() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator())
    outcomes = [("rejected", "asked"), ("modified", "asked"), ("dismissed", "asked")] * 5
    asyncio.run(_history(state, calibrator, _draft(), outcomes))
    (value,) = _learn(calibrator, state, _draft()).confidences
    assert value < 0.5


@pytest.mark.parametrize(
    ("status", "path"),
    [("executed", "auto"), ("expired", "asked"), ("no_outcome", "none"), ("failed", "auto")],
)
def test_auto_outcomes_and_silence_are_not_labels(status: str, path: str) -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator())
    asyncio.run(_history(state, calibrator, _draft(), [(status, path)] * 30))
    assert _learn(calibrator, state, _draft()).confidences == pytest.approx((0.55,))


def test_judged_statuses() -> None:
    assert judged({"status": "executed", "path": "asked"}) is True
    for status in ("rejected", "modified", "dismissed", "failed"):
        assert judged({"status": status, "path": "asked"}) is False
    assert judged({"status": "expired", "path": "asked"}) is None
    assert judged({"status": "executed", "path": "auto"}) is None


def test_fast_phase_keeps_its_prior_until_it_has_labels_of_its_own() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator())
    asyncio.run(_history(state, calibrator, _draft(), [("executed", "asked")] * 30))
    assert _learn(calibrator, state, _draft(), 0.25, phase=FAST).confidences == (0.25,)
    asyncio.run(
        _history(state, calibrator, _draft(), [("executed", "asked")] * 30, phase=FAST, start=100)
    )
    (value,) = _learn(calibrator, state, _draft(), 0.25, phase=FAST).confidences
    assert value > 0.25


def test_plan_steps_learn_from_plan_labels_without_a_band() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator())
    step = _draft(confidence=1.0, origin=PLAN_ORIGIN)
    asyncio.run(_history(state, calibrator, _draft(), [("rejected", "asked")] * 20))
    learned = _learn(calibrator, state, step)
    assert learned.confidences == (0.5,)  # model labels say nothing about a plan's steps
    assert learned.records[0].value is not None
    assert learned.records[0].value["band"] is None
    asyncio.run(_history(state, calibrator, step, [("executed", "asked")] * 20, start=100))
    (value,) = _learn(calibrator, state, step).confidences
    assert value == pytest.approx((10 * 0.5 + 20) / 30)


def test_a_calibrated_draft_passes_through_unrecorded() -> None:
    state = InMemoryStateStore(clock=_clock)
    learned = _learn(LearnedCalibrator(FixedCalibrator()), state, _draft(calibrated=True), 1.0)
    assert learned == Learned(confidences=(1.0,))


def test_learning_disabled_keeps_every_prior() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator(), Learning(enabled=False))
    asyncio.run(_history(state, calibrator, _draft(), [("executed", "asked")] * 30))
    assert _learn(calibrator, state, _draft()).confidences == (0.5,)


def test_fixed_calibrator_learns_nothing() -> None:
    state = InMemoryStateStore(clock=_clock)
    learned = asyncio.run(FixedCalibrator().learn(state, SPACE, [_draft()], [0.5], ["c"]))
    assert learned == Learned(confidences=(0.5,))


def test_learning_is_deterministic() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator())
    outcomes = [("executed", "asked"), ("rejected", "asked")] * 10
    asyncio.run(_history(state, calibrator, _draft(), outcomes))
    assert _learn(calibrator, state, _draft()) == _learn(calibrator, state, _draft())


def test_bands() -> None:
    assert band(0.0) == "low"
    assert band(0.49) == "low"
    assert band(0.5) == "mid"
    assert band(0.8) == "high"
    assert band(1.0) == "high"


@pytest.mark.parametrize(
    "learning",
    [
        {"min_labels": 0},
        {"strength": 0.0},
        {"strength": float("inf")},
        {"strength": float("nan")},
        {"raw_weight": -0.1},
        {"raw_weight": 0.51},
        {"raw_weight": 1.1},
        {"raw_weight": float("inf")},
        {"raw_weight": float("nan")},
    ],
)
def test_invalid_learning_is_rejected(learning: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="calibration"):
        Learning(**learning)


def test_reliability_summarises_judged_commands() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator())
    outcomes = [("executed", "asked")] * 3 + [("rejected", "asked"), ("expired", "asked")]
    asyncio.run(_history(state, calibrator, _draft(), outcomes))
    report = reliability(asyncio.run(judged_pairs(state, SPACE)))
    assert report["judged"] == 4
    assert report["correct"] == 3
    assert report["brier"] == pytest.approx(0.2275)
    (cell,) = [cell for cell in report["bins"] if cell["count"]]
    assert cell["lower"] == 0.5
    assert cell["correct_rate"] == 0.75
    (bucket,) = report["buckets"]
    assert bucket == {
        "bucket": "normal|model|calendar|calendar.add_block",
        "judged": 4,
        "correct_rate": 0.75,
        "mean_confidence": pytest.approx(0.55),
    }


def test_reliability_of_nothing_has_no_score() -> None:
    report = reliability([])
    assert report["judged"] == 0
    assert report["brier"] is None
    assert report["buckets"] == []


def test_a_fit_is_reused_at_the_same_state_version() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator())
    asyncio.run(_history(state, calibrator, _draft(), [("executed", "asked")] * 20))
    reads: list[str] = []
    original = state.list

    async def counting(space: str, *, prefix: str = "") -> Any:
        reads.append(prefix)
        return await original(space, prefix=prefix)

    state.list = counting  # type: ignore[method-assign]  # count the scans
    first = _learn(calibrator, state, _draft())
    assert _learn(calibrator, state, _draft()) == first
    assert len(reads) == 2  # one scan of labels and issued records, then the cache
    asyncio.run(_history(state, calibrator, _draft(), [("executed", "asked")], start=50))
    reads.clear()
    _learn(calibrator, state, _draft())
    assert len(reads) == 2  # a new version rescans


async def _materialized_commit(state: InMemoryStateStore, deltas: Sequence[Delta]) -> None:
    """Mimic the Core's atomic commit of labels and their materialized counts."""
    counts = await tally_deltas(state, SPACE, deltas)
    await _commit(
        state,
        [StateChange(d.key, d.value) for d in (*deltas, *counts)],
    )


def test_incremental_tallies_backfill_and_match_historical_fit() -> None:
    async def exercise() -> None:
        state = InMemoryStateStore(clock=_clock)
        calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=1))
        draft = _draft()
        # Legacy data created before the materialization feature.
        await _history(state, calibrator, draft, [("executed", "asked")] * 3)
        original = await calibrator.learn(state, SPACE, [draft], [0.5], ["legacy-check"])
        assert original.confidences[0] > 0.5

        learned = await calibrator.learn(state, SPACE, [draft], [0.5], ["new"])
        await _materialized_commit(
            state,
            (
                *learned.records,
                Delta(
                    "calibration/labels/new",
                    {"status": "rejected", "path": "asked", "outcome_id": "new"},
                ),
            ),
        )
        expected = await judged_pairs(state, SPACE)
        from ppma.core.calibration import fit

        full = fit(expected)
        incremental = await tallied_fit(state, SPACE)
        assert incremental.tools == full.tools
        assert incremental.bands == full.bands

        # The materialized path must never list the per-command historical records.
        class NoHistory:
            async def get(self, space: str, key: str) -> Any:
                return await state.get(space, key)

            async def list(self, space: str, *, prefix: str = "") -> Any:
                assert not prefix.startswith(("calibration/labels/", "calibration/issued/"))
                return await state.list(space, prefix=prefix)

        assert await tallied_fit(NoHistory(), SPACE) == full  # type: ignore[arg-type]
        # Replay is idempotent and correcting a label undoes its original judgement.
        same_label = Delta(
            "calibration/labels/new",
            {"status": "rejected", "path": "asked", "outcome_id": "new"},
        )
        await _materialized_commit(state, (same_label,))
        assert await tallied_fit(state, SPACE) == full
        await _materialized_commit(
            state,
            (
                Delta(
                    "calibration/labels/new",
                    {
                        "status": "executed",
                        "path": "asked",
                        "outcome_id": "correction",
                    },
                ),
            ),
        )
        assert await tallied_fit(state, SPACE) == fit(await judged_pairs(state, SPACE))
        tool = "normal|model|calendar|calendar.add_block"
        tally = await state.get(SPACE, tally_key("tool", tool))
        assert tally is not None
        assert tally.value["total"] == 4
        assert tally.value["correct"] == 4
        # A fresh Calibrator reuses persisted buckets after a process restart.
        restarted = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=1))
        assert (await restarted.learn(state, SPACE, [draft], [0.5], ["after-restart"])).confidences[
            0
        ] > 0.5

    asyncio.run(exercise())


def test_ignored_outcomes_do_not_change_incremental_tallies() -> None:
    async def exercise() -> None:
        state = InMemoryStateStore(clock=_clock)
        issued = Delta(
            issued_key("new"),
            {
                "tool": "normal|model|calendar|calendar.add_block",
                "band": "normal|model|calendar|calendar.add_block|mid",
            },
        )
        await _materialized_commit(
            state,
            (
                issued,
                Delta(
                    "calibration/labels/new",
                    {
                        "status": "executed",
                        "path": "auto",
                        "outcome_id": "a",
                    },
                ),
            ),
        )
        result = await tallied_fit(state, SPACE)
        assert result.tools == {}
        assert result.bands == {}
        await _materialized_commit(
            state,
            (
                Delta(
                    "calibration/labels/new",
                    {
                        "status": "executed",
                        "path": "asked",
                        "outcome_id": "b",
                    },
                ),
            ),
        )
        assert (await tallied_fit(state, SPACE)).tools[
            "normal|model|calendar|calendar.add_block"
        ].total == 1

    asyncio.run(exercise())
