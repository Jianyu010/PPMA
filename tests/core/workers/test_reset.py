"""Resets: model, trust, clearance, partition and drift (ADR-0041 point 7)."""

import asyncio

from ppma.core.workers import OwedReason, Partition, TranscriptMessage
from ppma.core.workers.compact import reset, reset_reason
from ppma.core.workers.model import MessageKind
from ppma.core.workers.review import Review, Verdict
from ppma.hyper_agent.ports.harness import DispatchOutcome
from ppma_contracts.flow import Sensitivity
from tests.core.workers import helpers as h

GENERAL = Partition(space="me", labels=(Sensitivity.GENERAL,), engine="roster")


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


def test_reset_reasons_and_which_keep_the_note() -> None:
    assert reset_reason(GENERAL, GENERAL.model_copy(update={"model": "opus"})) is OwedReason.MODEL
    assert (
        reset_reason(GENERAL, GENERAL.model_copy(update={"trust_generation": 1}))
        is OwedReason.TRUST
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
