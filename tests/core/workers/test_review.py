"""A mission's review on its Worker, and the inputs that waited for it (ADR-0041 points 2, 8)."""

import asyncio
from datetime import timedelta

from ppma.core.workers import MessageKind, OwedReason, WorkerStatus, worker_record_key
from ppma.core.workers.compact import due
from ppma.core.workers.model import Owed
from ppma.core.workers.review import Verdict, judge
from ppma.core.workers.stats import STATS_KEY
from ppma.hyper_agent.ports.harness import DispatchOutcome
from tests.core.workers import helpers as h


def test_an_accepted_mission_appends_input_report_and_verdict_and_takes_its_note() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        before = await h.worker(state)
        settled = await h.review(state, "d1")
        assert settled is not None
        assert settled.request is None
        after = await h.worker(state)
        assert after.transcript[: len(before.transcript)] == before.transcript, "append only"
        added = after.transcript[len(before.transcript) :]
        assert [m.kind for m in added] == [
            MessageKind.INPUT,
            MessageKind.REPORT,
            MessageKind.VERDICT,
        ]
        assert added[0] == before.current
        assert added[1].text == "Found the failing branch; wrote a test."
        assert "accepted" in added[2].text
        assert after.handoff_note is not None
        assert after.handoff_note.kind is MessageKind.NOTE
        assert "Next: make the test pass." in after.handoff_note.text
        assert after.status is WorkerStatus.IDLE
        assert after.running is None
        assert after.current is None

    asyncio.run(scenario())


def test_the_appended_input_is_the_exact_body_the_harness_sent() -> None:
    """#1009: the INPUT a Worker keeps is the body the mission's request ended with (ADR-0041
    Amendment 1), so the next mission's request extends the previous one verbatim."""

    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        before = await h.worker(state)
        assert before.current is not None
        body = (
            '### GOAL\n"Fix the bug in issue 916"\n\n### QUESTION\nCarry out the goal and '
            "report.\n\nAnswer with JSON matching this schema, and nothing else:"
        )
        await h.review(state, "d1", h.result("d1", sent_input=body))
        after = await h.worker(state)
        added = after.transcript[len(before.transcript) :]
        assert added[0].kind is MessageKind.INPUT
        assert added[0].text == body
        assert added[0].labels == before.current.labels, "same labels as the kept input"
        assert added[0].sources == before.current.sources, "same sources as the kept input"

    asyncio.run(scenario())


def test_without_a_sent_input_the_rendered_mission_text_is_kept() -> None:
    """A result that does not know what was sent (an older harness, a recovery) appends the
    rendered ``Mission:`` text, as before (#1009)."""

    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        before = await h.worker(state)
        await h.review(state, "d1", h.result("d1", sent_input=None))
        after = await h.worker(state)
        added = after.transcript[len(before.transcript) :]
        assert added[0] == before.current

    asyncio.run(scenario())


def test_a_rejected_mission_keeps_the_previous_note() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.review(state, "d1")
        kept = (await h.worker(state)).handoff_note
        await h.dispatch(state, "d2")
        failed = h.result("d2", outcome=DispatchOutcome.FAILED, note="Something else entirely")
        await h.review(state, "d2", failed)
        after = await h.worker(state)
        assert after.handoff_note == kept
        verdict = after.transcript[-1]
        assert verdict.kind is MessageKind.VERDICT
        assert "rejected — the mission ended failed" in verdict.text
        assert "the previous one stays" in verdict.text
        assert after.rejected_in_row == 1

    asyncio.run(scenario())


def test_the_verdict_follows_how_the_report_was_taken() -> None:
    done = h.result("d1")
    assert judge(done, skipped=None, changed=("c1",)).verdict is Verdict.ACCEPTED
    assert judge(done, skipped=None, changed=()).verdict is Verdict.ACCEPTED
    proposing = h.result("d1", proposed={"c1": "done"})
    assert judge(proposing, skipped=None, changed=()).verdict is Verdict.MODIFIED
    unread = judge(done, skipped="model down", changed=())
    assert unread.verdict is Verdict.REJECTED
    assert not unread.own_failure, "the Core's own failure is not the mission's drift"
    timed_out = judge(h.result("d1", outcome=DispatchOutcome.TIMED_OUT), skipped=None, changed=())
    assert timed_out.verdict is Verdict.REJECTED
    assert timed_out.own_failure


def test_pending_inputs_start_one_next_mission_in_ledger_order() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.dispatch(state, "d3", h.request("Third"), minutes=3)
        await h.dispatch(state, "d2", h.request("Second"), minutes=2)
        waiting = await h.worker(state)
        assert waiting.status is WorkerStatus.PENDING
        settled = await h.review(state, "d1", next_id="d4")
        assert settled is not None
        assert settled.request is not None
        assert settled.request.goal == "Third", "the newest dispatch is the mission's input"
        assert settled.request.work == h.ISSUE
        assert settled.decisions == ("dec-d2", "dec-d3")
        after = await h.worker(state)
        assert after.running == "d4"
        assert after.status is WorkerStatus.RUNNING
        assert after.pending == ()
        assert after.missions == 2
        assert after.transcript[-1].kind is MessageKind.INPUT
        assert after.transcript[-1].text.startswith("Mission: Second")
        assert after.current is not None
        assert after.current.text.startswith("Mission: Third")

    asyncio.run(scenario())


def test_nothing_changes_a_running_transcript_and_owed_operations_accumulate() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        running = await h.worker(state)
        await h.dispatch(state, "d2", h.wider(), minutes=1)
        await h.dispatch(state, "d3", h.wider(), minutes=2)
        waiting = await h.worker(state)
        assert waiting.transcript == running.transcript
        assert waiting.current == running.current
        assert [o.reason for o in waiting.owed] == [OwedReason.PARTITION, OwedReason.PARTITION]
        settled = await h.review(state, "d1")
        assert settled is not None
        assert settled.applied == ("reset (partition)",)
        stats = await state.get(h.SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value["resets"] == {"partition": 3}, "every owed reason is counted"
        after = await h.worker(state)
        assert after.owed == ()
        assert after.partition.labels != running.partition.labels

    asyncio.run(scenario())


def test_a_retirement_wins_then_a_reset_then_a_compaction() -> None:
    owed = (
        Owed(reason=OwedReason.SIZE, at=h.NOW),
        Owed(reason=OwedReason.DRIFT, at=h.NOW),
        Owed(reason=OwedReason.RETIRED, at=h.NOW),
    )
    order = due(owed)
    assert order.retire
    assert order.resets == (OwedReason.DRIFT,)
    assert order.compactions == (OwedReason.SIZE,)

    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.dispatch(state, "d2", minutes=1)
        current = await h.worker(state)
        await h.commit(
            state,
            {
                worker_record_key(h.ISSUE): current.model_copy(update={"owed": owed}).model_dump(
                    mode="json"
                )
            },
        )
        settled = await h.review(state, "d1")
        assert settled is not None
        assert settled.request is None, "a retiring Worker starts no next mission"
        assert settled.applied == ("retired",)
        # The retirement the mission ran with is applied at its review (#917): the live record
        # is gone, the node carries the review's verdict, and the day is counted.
        assert await state.get(h.SPACE, worker_record_key(h.ISSUE)) is None
        node = await state.get(h.SPACE, f"skeleton/nodes/worker:{h.ISSUE}")
        assert node is not None
        assert node.value["refs"]["status"] == "retired"
        assert "accepted" in node.value["refs"]["verdicts"]
        stats = await state.get(h.SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value["retired"] == {(h.NOW + timedelta(minutes=30)).date().isoformat(): 1}

    asyncio.run(scenario())


def test_a_review_of_another_dispatch_changes_nothing() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        before = await h.worker(state)
        assert await h.review(state, "other") is None
        assert await h.worker(state) == before

    asyncio.run(scenario())


def test_a_reset_with_a_compaction_also_owed_counts_both() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.dispatch(state, "d2", h.wider(), minutes=1)
        long = " ".join(["finding"] * 600)
        settled = await h.review(state, "d1", h.result("d1", report=long), compact_floor=0)
        assert settled is not None
        assert settled.applied == ("reset (partition)", "compaction folded in (size)")
        stats = await state.get(h.SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value["resets"] == {"partition": 2}
        assert stats.value["compactions"] == {"size": 1}

    asyncio.run(scenario())
