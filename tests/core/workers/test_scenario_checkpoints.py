"""Scenario entrypoints for the M6 ``workers-lifecycle`` weekly cases (#2051).

Same work routes to its reviewed Worker checkpoint: a second mission on one work key binds to
the Worker whose transcript holds the reviewed missions, while a different work identity routes
to a fresh Worker and leaves the reviewed checkpoint untouched. Assembled on the in-memory
adapters through the real routing and review (ADR-0041); no engine is consulted.
"""

import asyncio
from dataclasses import replace

from ppma.core.workers import WorkerStatus, worker_record_key
from tests.core.workers import helpers as h
from tests.scenarios.missions_observation import observe

OTHER_ISSUE = "code://github/Jianyu010/PPMA/issues/2051"


def test_same_work_routes_to_its_reviewed_worker_checkpoint() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.review(state, "d1")
        reviewed = await h.worker(state)
        assert reviewed.status is WorkerStatus.IDLE
        assert reviewed.running is None

        await h.dispatch(state, "d2")
        continued = await h.worker(state)

        assert continued.key == reviewed.key == h.ISSUE
        assert continued.transcript == reviewed.transcript, "the reviewed checkpoint is preserved"
        assert continued.missions == reviewed.missions + 1
        assert continued.dispatches == (*reviewed.dispatches, "d2")
        assert continued.running == "d2"
        assert continued.current is not None, "the new mission is bound to the same Worker"
        observe(
            checkpoint_reused=continued.key == reviewed.key,
            transcript_preserved=continued.transcript == reviewed.transcript,
            missions_count=continued.missions,
            second_dispatch_bound=continued.running == "d2",
        )

    asyncio.run(scenario())


def test_different_work_routes_to_a_fresh_worker_and_keeps_the_checkpoint() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.review(state, "d1")
        reviewed = await h.worker(state)

        await h.dispatch(state, "d2", replace(h.request(), work=OTHER_ISSUE))
        original = await h.worker(state)
        fresh = await state.get(h.SPACE, worker_record_key(OTHER_ISSUE))

        assert fresh is not None, "the other work identity gets its own Worker"
        assert original == reviewed, "the reviewed checkpoint is untouched"
        observe(
            fresh_worker_created=fresh is not None,
            original_checkpoint_intact=original == reviewed,
            original_missions=original.missions,
        )

    asyncio.run(scenario())
