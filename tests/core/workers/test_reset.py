"""Resets: model, trust, clearance, partition and drift (ADR-0041 point 7)."""

import asyncio
from typing import Any

from ppma.core.workers import OwedReason, Partition, TranscriptMessage
from ppma.core.workers.compact import repartition, reset, reset_reason
from ppma.core.workers.model import MessageKind
from ppma.core.workers.review import Review, Verdict
from ppma.core.workers.stats import STATS_KEY
from ppma.hyper_agent.ports.harness import DispatchOutcome
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.flow import Sensitivity
from tests.core.workers import helpers as h

GENERAL = Partition(space="me", labels=(Sensitivity.GENERAL,), engine="roster")


async def _resets(state: InMemoryStateStore) -> Any:
    record = await state.get(h.SPACE, STATS_KEY)
    return None if record is None else record.value.get("resets")


async def _fill(
    state: InMemoryStateStore, dispatch_id: str, engine: str, model: str | None, gen: int
) -> None:
    await h.dispatch(state, dispatch_id)
    await h.review(
        state,
        dispatch_id,
        h.result(dispatch_id, engine=engine, model=model, trust_generation=gen),
    )


def test_the_first_write_back_fills_the_partition_without_a_reset() -> None:
    async def scenario() -> None:
        state = h.store()
        await _fill(state, "d1", "claude-code:sonnet", "sonnet", 3)
        worker = await h.worker(state)
        assert (
            worker.partition.engine,
            worker.partition.model,
            worker.partition.trust_generation,
        ) == ("claude-code:sonnet", "sonnet", 3)
        assert await _resets(state) is None, "filling in is not a reset"

    asyncio.run(scenario())


def test_a_model_change_at_review_resets_the_worker_and_the_next_dispatch_prefers_it() -> None:
    async def scenario() -> None:
        state = h.store()
        await _fill(state, "d1", "claude-code:sonnet", "sonnet", 3)
        routed = await h.dispatch(state, "d2")
        assert routed.request is not None
        assert routed.request.preferred_engine == "claude-code:sonnet"
        assert routed.request.preferred_trust_generation == 3
        settled = await h.review(
            state,
            "d2",
            h.result("d2", engine="claude-code:opus", model="opus", trust_generation=3),
        )
        assert settled is not None
        assert settled.applied == ("reset (model)",)
        assert (await h.worker(state)).partition.engine == "claude-code:opus"
        assert await _resets(state) == {"model": 1}

    asyncio.run(scenario())


def test_an_unchanged_engine_at_review_does_not_reset_the_worker() -> None:
    async def scenario() -> None:
        state = h.store()
        await _fill(state, "d1", "claude-code:sonnet", "sonnet", 3)
        await h.dispatch(state, "d2")
        settled = await h.review(
            state,
            "d2",
            h.result("d2", engine="claude-code:sonnet", model="sonnet", trust_generation=3),
        )
        assert settled is not None
        assert settled.applied == ()
        assert await _resets(state) is None

    asyncio.run(scenario())


def test_a_trust_generation_change_at_review_resets_with_reason_trust() -> None:
    async def scenario() -> None:
        state = h.store()
        await _fill(state, "d1", "claude-code:sonnet", "sonnet", 3)
        await h.dispatch(state, "d2")
        settled = await h.review(
            state,
            "d2",
            h.result("d2", engine="claude-code:sonnet", model="sonnet", trust_generation=9),
        )
        assert settled is not None
        assert settled.applied == ("reset (trust)",)
        assert (await h.worker(state)).partition.trust_generation == 9
        assert await _resets(state) == {"trust": 1}

    asyncio.run(scenario())


def test_a_pending_input_starts_on_the_engine_just_written_back_without_a_reset() -> None:
    """The next mission after a review prefers what the review wrote back (point 7)."""

    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.dispatch(state, "d2", minutes=1)
        engine = "codex:cfg"
        settled = await h.review(
            state,
            "d1",
            h.result("d1", engine=engine, model="cfg", trust_generation=5),
            next_id="d3",
        )
        assert settled is not None
        assert settled.applied == ()
        assert settled.request is not None
        assert settled.request.preferred_engine == engine
        assert settled.request.preferred_trust_generation == 5
        assert await _resets(state) is None
        # A later model change, after the first fill, is a real reset.
        changed = h.result("d3", engine="codex:other", model="other", trust_generation=5)
        later = await h.review(state, "d3", changed)
        assert later is not None
        assert later.applied == ("reset (model)",)
        assert await _resets(state) == {"model": 1}

    asyncio.run(scenario())


def test_a_fallback_run_without_an_engine_leaves_the_partition() -> None:
    async def scenario() -> None:
        state = h.store()
        await _fill(state, "d1", "claude-code:sonnet", "sonnet", 3)
        await h.dispatch(state, "d2")
        settled = await h.review(state, "d2", h.result("d2"))
        assert settled is not None
        assert settled.applied == ()
        assert (await h.worker(state)).partition.engine == "claude-code:sonnet"

    asyncio.run(scenario())


def test_a_switch_from_the_fallback_to_a_roster_engine_resets_with_reason_model() -> None:
    """#1054: the fallback names its engine, so the switch away from it is a model reset."""

    async def scenario() -> None:
        state = h.store()
        await _fill(state, "d1", "fallback", None, 0)
        routed = await h.dispatch(state, "d2")
        assert routed.request is not None
        assert (routed.request.preferred_engine, routed.request.preferred_trust_generation) == (
            "fallback",
            0,
        )
        settled = await h.review(
            state,
            "d2",
            h.result("d2", engine="codex:cfg", model="cfg", trust_generation=5),
        )
        assert settled is not None
        assert settled.applied == ("reset (model)",)
        assert (await h.worker(state)).partition.engine == "codex:cfg"
        assert await _resets(state) == {"model": 1}

    asyncio.run(scenario())


def test_a_switch_from_a_roster_engine_to_the_fallback_resets_with_reason_model() -> None:
    """#1054: and the other way round, a fallback run after a roster engine resets it."""

    async def scenario() -> None:
        state = h.store()
        await _fill(state, "d1", "codex:cfg", "cfg", 5)
        await h.dispatch(state, "d2")
        settled = await h.review(
            state,
            "d2",
            h.result("d2", engine="fallback", model=None, trust_generation=0),
        )
        assert settled is not None
        assert settled.applied == ("reset (model)",)
        assert (await h.worker(state)).partition.engine == "fallback"
        assert await _resets(state) == {"model": 1}

    asyncio.run(scenario())


def test_two_fallback_runs_at_one_generation_do_not_reset_the_worker() -> None:
    """The fallback names one engine, so a repeated fallback run keeps the partition."""

    async def scenario() -> None:
        state = h.store()
        await _fill(state, "d1", "fallback", None, 0)
        await h.dispatch(state, "d2")
        settled = await h.review(
            state,
            "d2",
            h.result("d2", engine="fallback", model=None, trust_generation=0),
        )
        assert settled is not None
        assert settled.applied == ()
        assert await _resets(state) is None

    asyncio.run(scenario())


def test_handoff_not_applied_is_drift_and_drops_the_note() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.review(state, "d1")
        await h.dispatch(state, "d2")
        settled = await h.review(state, "d2", h.result("d2", applied=False))
        assert settled is not None
        assert settled.applied == ("reset (drift)",)
        after = await h.worker(state)
        assert after.handoff_note is None
        assert len(after.transcript) == 1

    asyncio.run(scenario())


def test_two_rejections_in_a_row_are_drift() -> None:
    async def scenario() -> None:
        state = h.store()
        failed = Review(Verdict.REJECTED, "the mission ended failed", own_failure=True)
        await h.dispatch(state, "d1")
        first = await h.review(
            state, "d1", h.result("d1", outcome=DispatchOutcome.FAILED), verdict=failed
        )
        assert first is not None
        assert first.applied == ()
        await h.dispatch(state, "d2")
        second = await h.review(
            state, "d2", h.result("d2", outcome=DispatchOutcome.FAILED), verdict=failed
        )
        assert second is not None
        assert second.applied == ("reset (drift)",)
        assert (await h.worker(state)).rejected_in_row == 0

    asyncio.run(scenario())


def test_a_pending_dispatch_in_another_partition_resets_and_keeps_a_covered_note() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.review(state, "d1")
        await h.dispatch(state, "d2")
        await h.dispatch(state, "d3", h.wider(), minutes=1)
        settled = await h.review(state, "d2", next_id="d4")
        assert settled is not None
        assert settled.applied == ("reset (partition)",)
        after = await h.worker(state)
        assert after.running == "d4"
        assert after.handoff_note is not None
        assert "Next: make the test pass." in after.handoff_note.text
        assert after.handoff_note.text in after.transcript[0].text, "folded into the new base"
        assert '"id": "w1"' in after.transcript[0].text, "the base is rendered for health too"

    asyncio.run(scenario())


def test_an_idle_worker_with_narrower_clearance_resets_and_drops_an_uncovered_note() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1", h.wider())
        await h.review(state, "d1")
        wide = await h.worker(state)
        assert wide.handoff_note is not None
        assert Sensitivity.HEALTH in wide.handoff_note.labels
        await h.dispatch(state, "d2")
        after = await h.worker(state)
        assert after.handoff_note is None
        assert after.partition.labels == (Sensitivity.GENERAL,)
        assert after.running == "d2"

    asyncio.run(scenario())


def test_a_legacy_trust_suffix_is_not_a_model_reset() -> None:
    legacy = GENERAL.model_copy(
        update={
            "engine": "claude-code:sonnet trust=3",
            "model": "sonnet",
            "trust_generation": 3,
        }
    )
    filled, reason = repartition(
        legacy, engine="claude-code:sonnet", model="sonnet", trust_generation=3
    )
    assert reason is None
    assert filled.engine == "claude-code:sonnet"
    assert filled.trust_generation == 3
    # The suffix is an older spelling of the same engine: only the generation moving is trust.
    renamed = legacy.model_copy(update={"engine": "claude-code:sonnet"})
    assert reset_reason(legacy, renamed) is OwedReason.PARTITION
    assert (
        reset_reason(legacy, renamed.model_copy(update={"trust_generation": 4})) is OwedReason.TRUST
    )


def test_reset_reasons_and_which_keep_the_note() -> None:
    assert reset_reason(GENERAL, GENERAL.model_copy(update={"model": "opus"})) is OwedReason.MODEL
    assert (
        reset_reason(GENERAL, GENERAL.model_copy(update={"trust_generation": 1}))
        is OwedReason.TRUST
    )
    # A different engine is a model reset even when its generation differs too (#1054).
    assert (
        reset_reason(
            GENERAL.model_copy(update={"engine": "fallback", "trust_generation": 0}),
            GENERAL.model_copy(update={"engine": "codex", "model": "cfg", "trust_generation": 5}),
        )
        is OwedReason.MODEL
    )
    assert reset_reason(GENERAL, GENERAL.model_copy(update={"labels": ()})) is OwedReason.CLEARANCE
    assert (
        reset_reason(GENERAL, GENERAL.model_copy(update={"tool_scope": ("fs",)}))
        is OwedReason.PARTITION
    )

    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.review(state, "d1")
        worker = await h.worker(state)
        base = TranscriptMessage(kind=MessageKind.BASE, text="new base")
        kept = reset(worker, GENERAL, base, (OwedReason.MODEL,), version=99)
        assert kept.handoff_note == worker.handoff_note
        assert kept.watermark == 99
        for reason in (OwedReason.TRUST, OwedReason.DRIFT):
            assert reset(worker, GENERAL, base, (reason,), version=99).handoff_note is None
        mixed = reset(worker, GENERAL, base, (OwedReason.MODEL, OwedReason.TRUST), version=99)
        assert mixed.handoff_note is None

    asyncio.run(scenario())
