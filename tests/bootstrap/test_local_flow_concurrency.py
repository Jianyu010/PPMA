"""#773 I05: a foreground reply is answered while an install download is in flight.

The two streams meet in the composition, not in either one: the router answers the owner, and the
install runner downloads in a worker thread. Each has its own bounds tested; what this file adds is
the overlap — the owner's question is answered while the download is still running, so the download
is not on the reply's path, and the runner keeps exactly one download.

The comparison this file used to run beside the reply is gone in both states (§8.3.4): the router is
built with no comparison store, so what the second question must *not* cause is a second local send
beside itself. The count of local asks is therefore the assertion, not a store's record count.

Deterministic by construction: the download is a stand-in runtime whose ``pull`` sleeps in a thread,
and every "still in flight" claim is read from the install record at the moment it is made — not
from a clock, so no threshold can make this pass for the wrong reason.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace

import pytest

from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.hyper_agent.ports.local_install import InstallPhase
from ppma.runtime.local_install import InstallJobs
from ppma.runtime.local_install_runner import InstallRunner
from tests.hyper_agent.adapters.agents.test_local_router import Leg, _ask, _router, _view
from tests.hyper_agent.test_engine_routing_settings import _FakeRuntime
from tests.runtime.test_local_install_runner import DIGEST, _request


class Watched(Leg):
    """An API leg that names each call and records which install phase it arrived in."""

    def __init__(self, label: str, *, phase: Callable[[], InstallPhase]) -> None:
        super().__init__(label)
        self._phase = phase
        # (the name this call answered under, the install's phase when it arrived)
        self.arrived: list[tuple[str, InstallPhase]] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        name = f"call-{len(self.arrived) + 1}"
        self.arrived.append((name, self._phase()))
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


def test_a_reply_is_answered_while_a_download_is_running() -> None:
    # I05: the download is off the reply's path, and the runner is bounded to one — a second install
    # is refused, not queued. The reply is answered by one engine and nothing is asked beside it.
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

        api = Watched("api", phase=phase)
        # The local engine is attached and ready, and refuses this ask: the switch sends the reply
        # there first, and the API answers the explicit failure.
        local = Leg("local", error=TransientInferenceError("the model is not loaded"))
        router = _router(api, local, _view())

        first = await router.ask(_ask())
        second = await router.ask(replace(_ask(), question="a second question"))
        # Both replies are back while the download is still running: neither waited for it, and the
        # question reached the API in the phase the runner was in.
        assert phase() is InstallPhase.DOWNLOADING
        assert (first.provenance.adapter, second.provenance.adapter) == ("api", "api")
        assert api.arrived == [
            ("call-1", InstallPhase.DOWNLOADING),
            ("call-2", InstallPhase.DOWNLOADING),
        ], "the question arrived while the download ran, and so did the second"
        # Two local attempts per reply: the transient refusal is retried once inside the slice
        # (#2125), and nothing outside the reply's own local leg reaches the engine.
        assert len(local.seen) == 4, "one local attempt per reply, retried once, and nothing beside"
        # The runner is the bound: a second install is refused rather than queued beside the
        # one that is downloading.
        with pytest.raises(ValueError, match="already running"):
            jobs.start(_request(idempotency_key="click-2"))

        final = await walking
        assert final.phase is InstallPhase.READY_UNPROFILED
        assert runtime.pulls == ["qwen3:4b"], "one download, for the model the job pinned"

    asyncio.run(scenario())
