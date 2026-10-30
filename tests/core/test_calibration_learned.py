"""Tests for ``ppma.core.calibration``'s learned step (#821): priors moved by judged labels."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace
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
    Tally,
    band,
    fit,
    issued_key,
    judged,
    judged_pairs,
    raw_informed_prior,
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
    model_version: str | None = None,
) -> CommandDraft:
    return CommandDraft(
        target="calendar",
        type=type_,
        args={},
        confidence=confidence,
        calibrated=calibrated,
        rationale="why",
        origin=origin,
        model_version=model_version,
    )


def _versioned(version: str | None, *, confidence: float = 0.9) -> CommandDraft:
    return replace(_draft(confidence=confidence), model_version=version)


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


async def _recalibrate(
    state: InMemoryStateStore,
    calibrator: LearnedCalibrator,
    version: str,
    *,
    start: int = 900,
) -> None:
    """Give ``version`` its own judged labels on a command type no test measures.

    Since #156 the raw self-rating moves a prior only once the answering version has
    ``min_labels`` labels of its own; tests that need that gate passed without polluting the
    bucket they assert on seed it through an unrelated type.
    """
    seed = _draft(type_="_seed", model_version=version)
    await _history(
        state,
        calibrator,
        seed,
        [("executed", "asked")] * calibrator.learning.min_labels,
        start=start,
    )


def test_a_recalibrated_versions_raw_confidence_moves_the_prior_and_is_recorded() -> None:
    """#156: the raw self-rating counts only after the version has labels of its own, and even
    then it is a bounded signal: the record keeps all three numbers (#1802 review F2)."""
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator())
    asyncio.run(_recalibrate(state, calibrator, "test-engine"))
    learned = _learn(calibrator, state, _versioned("test-engine"), 0.5)
    assert learned.confidences == pytest.approx((0.7,))
    (record,) = learned.records
    assert record.key == issued_key("next")
    assert record.value is not None
    assert record.value["raw"] == 0.9
    assert record.value["prior"] == 0.5
    assert record.value["effective_prior"] == pytest.approx(0.7)
    assert record.value["confidence"] == pytest.approx(0.7)
    assert record.value["band"] == "normal|model|calendar|calendar.add_block|high"
    assert record.value["model_version"] == "test-engine"


def test_raw_confidence_is_shrunk_toward_the_configured_prior() -> None:
    learning = Learning(raw_weight=0.5)
    assert raw_informed_prior(0.6, 0.5, learning) == pytest.approx(0.55)
    assert raw_informed_prior(0.5, 0.0, learning) == pytest.approx(0.25)
    assert raw_informed_prior(0.5, 1.0, learning) == pytest.approx(0.75)
    assert raw_informed_prior(0.9, 1.0, learning) == pytest.approx(0.95)
    assert raw_informed_prior(0.1, 0.0, learning) == pytest.approx(0.05)


def test_below_min_labels_the_raw_rating_does_not_move_the_prior() -> None:
    """#156, #1802 review F2: one label short of its check, a version's raw self-rating is still
    ignored and the configured prior is emitted."""
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=10))
    draft = _versioned("test-engine")
    asyncio.run(_history(state, calibrator, draft, [("executed", "asked")] * 9))
    learned = _learn(calibrator, state, draft)
    assert learned.confidences == (0.5,)
    (record,) = learned.records
    assert record.value is not None
    assert record.value["effective_prior"] is None


def test_judged_successes_raise_the_confidence_by_tool_then_band() -> None:
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=10, strength=10.0))
    draft = _draft(model_version="test-engine")
    asyncio.run(_recalibrate(state, calibrator, "test-engine"))
    asyncio.run(_history(state, calibrator, draft, [("executed", "asked")] * 20))
    mid_prior = raw_informed_prior(0.5, 0.6, calibrator.learning)
    mid_coarse = (10 * mid_prior + 20) / 30
    # Every label is in this band: one update, never counted twice (review F4).
    (value,) = _learn(calibrator, state, draft).confidences
    assert value == pytest.approx(mid_coarse)
    # Another raw band of the same tool uses its own effective prior around the same tool labels.
    high = replace(draft, confidence=0.95)
    high_prior = raw_informed_prior(0.5, 0.95, calibrator.learning)
    high_coarse = (10 * high_prior + 20) / 30
    (other,) = _learn(calibrator, state, high).confidences
    assert other == pytest.approx(high_coarse)
    # Once that band has labels of its own, it is centred on the other band's labels.
    asyncio.run(_history(state, calibrator, high, [("rejected", "asked")] * 10, start=100))
    (split,) = _learn(calibrator, state, high).confidences
    assert split == pytest.approx((10 * high_coarse + 0) / 20)
    (mid,) = _learn(calibrator, state, draft).confidences
    rest = (10 * mid_prior + 0) / 20  # the high band's ten failures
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
    draft = _versioned("test-engine")
    asyncio.run(_history(state, calibrator, draft, [(status, path)] * 30))
    # Not a judgement, so it must not even qualify the version for its raw self-rating (#156).
    assert _learn(calibrator, state, draft).confidences == (0.5,)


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
        {"raw_weight": 0.6},
        {"raw_weight": 1.1},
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
    # At most four judged labels exist when each command is learned, still below ``min_labels``,
    # and the version behind the raw self-rating has none: every command is emitted at the
    # configured prior (#156).
    assert report["brier"] == pytest.approx(0.25)
    (cell,) = [cell for cell in report["bins"] if cell["count"]]
    assert cell["lower"] == 0.5
    assert cell["correct_rate"] == 0.75
    (bucket,) = report["buckets"]
    assert bucket == {
        "bucket": "normal|model|calendar|calendar.add_block",
        "judged": 4,
        "correct_rate": 0.75,
        "mean_confidence": 0.5,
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


def test_a_new_engine_version_earns_its_self_rating_with_its_own_labels() -> None:
    """#156, ADR-0006: swapping the S1 model is a config change, not a calibration carry-over.

    A version's raw self-rating moves an emitted confidence only once that version has judged
    labels of its own, so a new model starts from the configured prior and cannot inherit what
    the old version's labels said about a different model's self-rating.
    """

    async def exercise() -> None:
        state = InMemoryStateStore(clock=_clock)
        calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=2))

        async def learn(draft: CommandDraft) -> Learned:
            return await calibrator.learn(state, SPACE, [draft], [0.5], ["next"])

        old = _versioned("claude-sonnet-5-5")
        await _history(state, calibrator, old, [("executed", "asked")] * 2)
        # The configured prior 0.5 moved halfway toward the raw 0.9: the version is recalibrated.
        learned = await learn(old)
        settled = learned.records[0].value
        assert settled is not None
        assert settled["effective_prior"] == pytest.approx(0.7)
        assert settled["model_version"] == "claude-sonnet-5-5"

        new = _versioned("claude-opus-5-5")
        waiting = await learn(new)
        unfitted = waiting.records[0].value
        assert unfitted is not None
        assert unfitted["effective_prior"] is None, "the prior alone, no raw"
        assert unfitted["model_version"] == "claude-opus-5-5"
        # The tool's labels still move it — the fit is about apps, not models — but the new
        # version starts below what the old one's recalibrated self-rating emits.
        assert waiting.confidences[0] < learned.confidences[0]

        await _history(state, calibrator, new, [("executed", "asked")] * 2, start=2)
        earned = (await learn(new)).records[0].value
        assert earned is not None
        assert earned["effective_prior"] == pytest.approx(0.7), (
            "the new version's own labels recalibrate it"
        )

        # An engine that reports no version fails closed: with no name there is no evidence its
        # raw self-rating belongs to a version that passed the check, so the configured prior is
        # the only anchor and the tool's labels alone move it (#1802 review F2).
        anonymous = await learn(_versioned(None))
        unnamed = anonymous.records[0].value
        assert unnamed is not None
        assert unnamed["effective_prior"] is None
        assert anonymous.confidences == pytest.approx(((10 * 0.5 + 4) / 14,))

    asyncio.run(exercise())


def test_fast_phase_labels_do_not_qualify_a_versions_raw_rating() -> None:
    """#1802 review F3: the fast phase never applies the raw adjustment, so its labels must not
    count toward the version check that opens that adjustment for the normal phase."""

    async def exercise() -> None:
        state = InMemoryStateStore(clock=_clock)
        calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=2))
        draft = _versioned("claude-sonnet-5-5")
        await _history(state, calibrator, draft, [("executed", "asked")] * 5, phase=FAST)
        # The pair-scanned fit leaves the version out…
        assert (await tallied_fit(state, SPACE)).versions == {}
        unrecalibrated = await calibrator.learn(state, SPACE, [draft], [0.5], ["next"])
        (record,) = unrecalibrated.records
        assert record.value is not None
        assert record.value["effective_prior"] is None
        # …and so does the materialized tally, even when a fast-phase label is corrected.
        await _materialized_commit(
            state,
            (
                Delta(
                    "calibration/labels/c0000",
                    {"status": "rejected", "path": "asked", "outcome_id": "correction"},
                ),
            ),
        )
        materialized = await tallied_fit(state, SPACE)
        assert materialized.versions == {}
        assert materialized.tools["fast|model|calendar|calendar.add_block"] == Tally(4, 5)

    asyncio.run(exercise())


def test_the_v3_backfill_clears_a_fast_only_versions_stale_tally() -> None:
    """#1802 review F3: a space backfilled at v2 held a version row for labels ``fit`` no longer
    counts. The upgrade must clear it instead of leaving a mixed count that opens the gate."""

    async def exercise() -> None:
        state = InMemoryStateStore(clock=_clock)
        calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=2))
        draft = _versioned("claude-sonnet-5-5")
        await _history(state, calibrator, draft, [("executed", "asked")] * 2, phase=FAST)
        # What the v2 backfill left behind: fast-phase labels counted toward the version.
        await _commit(
            state,
            [
                StateChange(tally_key("version", "claude-sonnet-5-5"), {"correct": 2, "total": 2}),
                StateChange("calibration/tallies_ready", {"version": 2}),
            ],
        )
        issued = await calibrator.learn(state, SPACE, [draft], [0.5], ["c0007"])
        await _commit(state, [StateChange(r.key, dict(r.value or {})) for r in issued.records])
        # The upgrade runs on the next labelled commit, here one normal-phase label for the same
        # version: it must replace the stale row rather than add to it.
        await _materialized_commit(
            state,
            (
                Delta(
                    "calibration/labels/c0007",
                    {"status": "executed", "path": "asked", "outcome_id": "o7"},
                ),
            ),
        )
        marks = await state.get(SPACE, "calibration/tallies_ready")
        assert marks is not None
        assert marks.value["version"] == 3
        materialized = await tallied_fit(state, SPACE)
        assert materialized == fit(await judged_pairs(state, SPACE))
        assert materialized.versions == {"claude-sonnet-5-5": Tally(1, 1)}, (
            "only the normal-phase label qualifies the version, not the stale v2 count"
        )
        assert not materialized.recalibrated("claude-sonnet-5-5", Learning(min_labels=2))

    asyncio.run(exercise())


def test_a_space_backfilled_before_the_version_tallies_gains_them_once() -> None:
    """#156: the backfill marker names the kinds it covered, so an older space backfills again
    rather than reading a version fit that never existed."""

    async def exercise() -> None:
        state = InMemoryStateStore(clock=_clock)
        calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=1))
        draft = _versioned("claude-sonnet-5-5")
        learned = await calibrator.learn(state, SPACE, [draft], [0.5], ["c1"])
        await _commit(
            state,
            [
                *[StateChange(r.key, dict(r.value or {})) for r in learned.records],
                StateChange(
                    "calibration/labels/c1",
                    {"status": "executed", "path": "asked", "outcome_id": "o1"},
                ),
                # What a space backfilled by the earlier marker holds: no version tally, and a
                # marker that only knows tool and band.
                StateChange("calibration/tallies_ready", {"version": 1}),
            ],
        )
        assert await state.get(SPACE, tally_key("version", "claude-sonnet-5-5")) is None
        await _materialized_commit(
            state,
            (
                Delta(
                    "calibration/labels/c2",
                    {"status": "executed", "path": "asked", "outcome_id": "o2"},
                ),
            ),
        )
        marks = await state.get(SPACE, "calibration/tallies_ready")
        assert marks is not None
        assert marks.value["version"] == 3
        incremental = await tallied_fit(state, SPACE)
        assert incremental == fit(await judged_pairs(state, SPACE))
        assert incremental.versions["claude-sonnet-5-5"].total == 1

    asyncio.run(exercise())


def test_the_report_names_each_versions_own_evidence() -> None:
    """ADR-0006's tracked metric, per engine version: what a recalibration check reads (#156)."""
    state = InMemoryStateStore(clock=_clock)
    calibrator = LearnedCalibrator(FixedCalibrator(), Learning(min_labels=1))
    asyncio.run(
        _history(
            state,
            calibrator,
            _versioned("claude-sonnet-5-5"),
            [("executed", "asked"), ("rejected", "asked")],
        )
    )
    report = reliability(asyncio.run(judged_pairs(state, SPACE)))
    (graded,) = report["versions"]
    assert graded["version"] == "claude-sonnet-5-5"
    assert graded["judged"] == 2
    assert graded["correct_rate"] == 0.5
    assert graded["brier"] is not None
    assert reliability([])["versions"] == []
