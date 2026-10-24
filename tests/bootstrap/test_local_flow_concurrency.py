"""#773 I05: one foreground reply while a shadow run and an install download are both in flight.

The three streams meet in the composition, not in any one of them: the router answers the owner,
the shadow store compares in the background, and the install runner downloads in a worker thread.
Each already has its own bounds tested; what this file adds is the overlap. The owner's question is
answered while the comparison and the download are still running, the store keeps exactly one
comparison and the runner exactly one download, and neither of the two is charged to the reply.

Deterministic by construction: the download is a stand-in runtime whose ``pull`` sleeps in a
thread, the comparison is a local leg the test releases, and every "still in flight" claim is read
from the records at the moment it is made — not from a clock, so no threshold can make this pass
for the wrong reason.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace

import pytest

from ppma.hyper_agent.adapters.agents.shadow_pairs import ShadowPairs
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.local_install import InstallPhase
from ppma.runtime.local_install import InstallJobs
from ppma.runtime.local_install_runner import InstallRunner
from tests.hyper_agent.adapters.agents.test_local_router import Clock, Leg, _ask, _router
from tests.hyper_agent.adapters.agents.test_shadow_promotion import Held, _view
from tests.hyper_agent.test_engine_routing_settings import _FakeRuntime
from tests.runtime.test_local_install_runner import DIGEST, _request


class Watched(Leg):
    """An API leg that names each call and records what was in flight when one arrived.

    The pair a shadow store keeps is named by the answer's own ``request_id``, so naming each call
    is also what lets the second question be shadowed rather than deduplicated against the first.
    """

    def __init__(self, label: str, *, in_flight: Callable[[], tuple[InstallPhase, bool]]) -> None:
        super().__init__(label)
        self._in_flight = in_flight
        # (the name this call answered under, the install's phase, whether a comparison was busy)
        self.arrived: list[tuple[str, InstallPhase, bool]] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        name = f"call-{len(self.arrived) + 1}"
        phase, busy = self._in_flight()
        self.arrived.append((name, phase, busy))
        answer = await super().ask(request)
        return replace(answer, provenance=replace(answer.provenance, request_id=name))


async def _eventually(predicate: Callable[[], bool], what: str) -> None:
    """Wait for a fact the loop is still producing; the bounds are the records, not a clock."""
    for _ in range(500):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(what)


async def _walking_to(jobs: InstallJobs, job_id: str, wanted: InstallPhase) -> None:
    """Wait for the install walk to reach ``wanted``; it runs in this same loop."""

    def reached() -> bool:
        job = jobs.get(job_id)
        return job is not None and job.phase is wanted

    await _eventually(reached, f"the install never reached {wanted}")


def test_a_reply_is_answered_while_a_comparison_and_a_download_are_both_running() -> None:
    # I05: the download and the comparison are off the reply's path, and each of the three streams
    # is bounded to one: one download (a second install is refused, not queued), one comparison (a
    # second offer is skipped as busy, not sent), and one reply that waits for neither.
    async def scenario() -> None:
        runtime = _FakeRuntime(digest=DIGEST, pull_seconds=2.0)
        jobs = InstallJobs()
        job = jobs.start(_request())
        walking = asyncio.create_task(InstallRunner(jobs, runtime).run(job.job_id))
        await _walking_to(jobs, job.job_id, InstallPhase.DOWNLOADING)

        def phase() -> InstallPhase:
            current = jobs.get(job.job_id)
            assert current is not None, "the install job is still recorded"
            return current.phase

        store = ShadowPairs(clock=Clock())
        api = Watched("api", in_flight=lambda: (phase(), store.busy))
        local = Held("local")
        router = _router(api, local, _view(), shadow=store)

        first = await router.ask(_ask())
        # The reply came back before the comparison even reached the engine (offer returns the
        # task, H02); wait for the send to be genuinely in flight, so the second question arrives
        # while a real local run is blocked rather than while one is only queued.
        await _eventually(lambda: local.started == 1, "the comparison never reached the engine")
        assert store.busy, "the comparison is running now"

        second = await router.ask(replace(_ask(), question="a second question"))
        # Both are still in flight when the second reply is already back: the reply did not wait
        # for either of them, and it was answered under its own bound with no local send.
        assert phase() is InstallPhase.DOWNLOADING
        assert store.busy, "the comparison is still running"
        assert first.provenance.adapter == "api"
        assert second.provenance.adapter == "api"
        assert api.arrived == [
            ("call-1", InstallPhase.DOWNLOADING, False),
            ("call-2", InstallPhase.DOWNLOADING, True),
        ], "the question arrived while the download ran, the second while both ran"
        assert local.started == 1, "one comparison, so one physical local send"
        assert store.counts().busy_skips == 1, "the second offer was skipped, not sent"
        # The store and the runner are the bounds: a second install is refused rather than queued
        # beside the one that is downloading.
        with pytest.raises(ValueError, match="already running"):
            jobs.start(_request(idempotency_key="click-2"))

        local.release.set()
        await store.idle()
        counts = store.counts()
        final = await walking
        assert counts.settled == 1, "the comparison settled"
        assert counts.pending == 0, "nothing is left waiting for it"
        assert final.phase is InstallPhase.READY_UNPROFILED
        assert runtime.pulls == ["qwen3:4b"], "one download, for the model the job pinned"

    asyncio.run(scenario())
