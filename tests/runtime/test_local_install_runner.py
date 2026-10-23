"""Stepping an install job with a runtime that answers what a test says (#773 §8.4, §8.5).

The runner is where the record meets the machine, so these tests hold it to the promises the phases
make: nothing is claimed that was not proved, every failure is a recorded reason, and a stop the
owner asked for is not an error. No socket is opened and nothing is downloaded: the runtime port is
the seam, and a stand-in answers for it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from ppma.hyper_agent.ports.local_install import (
    InstallError,
    InstallJob,
    InstallPhase,
    InstallRequest,
)
from ppma.hyper_agent.ports.local_runtime import (
    PROBE_PROMPT,
    LocalRuntimeError,
    ProbeAnswer,
    PulledModel,
    PullProgress,
)
from ppma.runtime.local_install import WALK, InstallJobs
from ppma.runtime.local_install_runner import InstallRunner

DIGEST = "sha256:" + "a" * 64


class FakeRuntime:
    """A runtime that answers from the test's script and records what it was asked."""

    def __init__(
        self,
        *,
        version: str = "0.12.3",
        held: tuple[PulledModel, ...] = (),
        pulled: PulledModel | None = None,
        pull_failure: LocalRuntimeError | None = None,
        events: tuple[PullProgress, ...] = (),
        answer: ProbeAnswer | None = None,
        probe_failure: LocalRuntimeError | None = None,
        store: bool = True,
        base_url: str = "http://127.0.0.1:11434",
    ) -> None:
        self._version = version
        self._held = list(held)
        self._pulled = pulled
        self._pull_failure = pull_failure
        self._events = events
        self._answer = (
            answer
            if answer is not None
            else ProbeAnswer(model="qwen3:4b", text="ready", seconds=0.75)
        )
        self._probe_failure = probe_failure
        self._store = store
        self._base_url = base_url
        self.pulls: list[str] = []
        self.probes: list[tuple[str, str]] = []
        self.removed: list[str] = []
        self.versions = 0

    provider = "ollama"

    @property
    def base_url(self) -> str:
        """Where this fake says its store lives, so a binding records the endpoint it checked."""
        return self._base_url

    def version(self) -> str:
        self.versions += 1
        return self._version

    def models(self) -> tuple[PulledModel, ...]:
        return tuple(self._held)

    def pull(
        self, model: str, *, on_progress: Callable[[PullProgress], None] | None = None
    ) -> PulledModel:
        self.pulls.append(model)
        report = on_progress if on_progress is not None else (lambda _: None)
        for event in self._events:
            report(event)
        if self._pull_failure is not None:
            raise self._pull_failure
        assert self._pulled is not None
        if self._store:
            self._held.append(self._pulled)
        return self._pulled

    def remove(self, model: str) -> None:
        self.removed.append(model)

    def probe(self, model: str, *, prompt: str = PROBE_PROMPT) -> ProbeAnswer:
        self.probes.append((model, prompt))
        if self._probe_failure is not None:
            raise self._probe_failure
        return self._answer


def _jobs(path: Path | None = None) -> InstallJobs:
    counter = {"next": 0}

    def new_id() -> str:
        counter["next"] += 1
        return f"job-{counter['next']}"

    return InstallJobs(path, new_id=new_id)


def _request(**changes: object) -> InstallRequest:
    fields: dict[str, object] = {
        "catalog_id": "qwen3-4b-q4",
        "model": "qwen3:4b",
        "digest": DIGEST,
        "snapshot_id": "snap-1",
        "catalog_revision": "rev-1",
        "install_volume": "/Users/owner",
        "idempotency_key": "click-1",
        "total_bytes": 1000,
    }
    fields.update(changes)
    return InstallRequest.model_validate(fields)


def _landed(digest: str = DIGEST) -> PulledModel:
    return PulledModel(model="qwen3:4b", digest=digest, size_bytes=1000)


@pytest.mark.anyio
async def test_a_working_runtime_walks_the_whole_job_to_ready() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(
        pulled=_landed(),
        events=(PullProgress(status="pulling", completed_bytes=400, total_bytes=1000),),
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.error is None
    assert done.completed_bytes == 400
    assert done.probe_seconds == pytest.approx(0.75)
    assert runtime.pulls == ["qwen3:4b"]
    assert runtime.probes == [("qwen3:4b", PROBE_PROMPT)]


class _Recording(InstallJobs):
    """An install record that remembers which phase it was stepped out of, in order."""

    def __init__(self) -> None:
        self.seen: list[InstallPhase] = []
        super().__init__()

    def advance(self, job_id: str) -> InstallJob:
        job = self.get(job_id)
        assert job is not None
        self.seen.append(job.phase)
        return super().advance(job_id)


@pytest.mark.anyio
async def test_the_walk_steps_through_every_phase_and_none_is_skipped() -> None:
    """Each step is taken from the phase the last one reached, so no claim is made out of order."""
    jobs = _Recording()
    job = jobs.start(_request())
    done = await InstallRunner(jobs, FakeRuntime(pulled=_landed())).run(job.job_id)
    assert jobs.seen == list(WALK[:-1])
    assert done.phase is InstallPhase.READY_UNPROFILED


@pytest.mark.anyio
async def test_a_finished_job_is_not_walked_again() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    await InstallRunner(jobs, FakeRuntime(pulled=_landed())).run(job.job_id)
    runtime = FakeRuntime(pulled=_landed())
    again = await InstallRunner(jobs, runtime).run(job.job_id)
    assert again.phase is InstallPhase.READY_UNPROFILED
    assert runtime.pulls == []
    assert runtime.probes == []


@pytest.mark.anyio
async def test_a_download_that_landed_another_digest_is_a_verification_failure() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    done = await InstallRunner(jobs, FakeRuntime(pulled=_landed("sha256:" + "b" * 64))).run(
        job.job_id
    )
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.VERIFY_FAILED
    assert "pinned" in (done.error_detail or "")


@pytest.mark.anyio
async def test_a_pull_whose_model_never_appears_is_not_an_install() -> None:
    """`success` on the stream is the daemon's claim; the store is what a caller can check."""
    runtime = FakeRuntime(pulled=_landed(), store=False)
    jobs = _jobs()
    job = jobs.start(_request())
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.VERIFY_FAILED
    assert "does not hold" in (done.error_detail or "")


@pytest.mark.anyio
async def test_a_download_that_stopped_is_a_recorded_failure_the_owner_can_resume() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(
        pulled=_landed(),
        pull_failure=LocalRuntimeError("the local runtime is not reachable", transient=True),
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.DOWNLOAD_FAILED
    assert "not reachable" in (done.error_detail or "")
    assert done.probe_seconds is None


@pytest.mark.anyio
async def test_a_runtime_that_is_too_old_stops_before_the_download() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(version="0.9.0", pulled=_landed())
    done = await InstallRunner(jobs, runtime, minimum_version="0.12.0").run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.RUNTIME_MISSING
    assert "0.9.0" in (done.error_detail or "")
    assert runtime.pulls == []


@pytest.mark.anyio
async def test_a_runtime_that_disappears_at_the_benchmark_is_a_benchmark_failure() -> None:
    """Which bounded reason is recorded depends on the phase, not on the error's wording."""
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(pulled=_landed(), probe_failure=LocalRuntimeError("gone", transient=True))
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.error is InstallError.BENCHMARK_FAILED


@pytest.mark.anyio
async def test_a_model_that_answers_nothing_does_not_become_ready() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(
        pulled=_landed(), answer=ProbeAnswer(model="qwen3:4b", text="  ", seconds=0.5)
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.BENCHMARK_FAILED


@pytest.mark.anyio
async def test_a_cancel_during_the_download_stops_the_transfer_and_is_not_a_failure() -> None:
    jobs = _jobs()
    job = jobs.start(_request())

    class _Cancelling(FakeRuntime):
        def pull(
            self, model: str, *, on_progress: Callable[[PullProgress], None] | None = None
        ) -> PulledModel:
            self.pulls.append(model)
            jobs.cancel(job.job_id)
            report = on_progress if on_progress is not None else (lambda _: None)
            report(PullProgress(status="pulling", completed_bytes=600, total_bytes=1000))
            return _landed()

    runtime = _Cancelling(pulled=_landed())
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.CANCELLED
    assert done.error is InstallError.CANCELLED
    assert done.probe_seconds is None


@pytest.mark.anyio
async def test_a_pause_during_the_download_keeps_the_phase_to_resume_to() -> None:
    jobs = _jobs()
    job = jobs.start(_request())

    class _Pausing(FakeRuntime):
        def pull(
            self, model: str, *, on_progress: Callable[[PullProgress], None] | None = None
        ) -> PulledModel:
            self.pulls.append(model)
            jobs.pause(job.job_id)
            report = on_progress if on_progress is not None else (lambda _: None)
            report(PullProgress(status="pulling", completed_bytes=600, total_bytes=1000))
            return _landed()

    done = await InstallRunner(jobs, _Pausing(pulled=_landed())).run(job.job_id)
    assert done.phase is InstallPhase.PAUSED
    assert done.resume_phase is InstallPhase.DOWNLOADING
    assert done.error is None


@pytest.mark.anyio
async def test_a_resumed_job_continues_from_the_phase_it_stopped_in() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    jobs.advance(job.job_id)
    jobs.pause(job.job_id)
    jobs.resume(job.job_id)
    runtime = FakeRuntime(pulled=_landed())
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert runtime.pulls == ["qwen3:4b"]


@pytest.mark.anyio
async def test_a_progress_line_without_a_byte_count_moves_nothing() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(
        pulled=_landed(),
        events=(PullProgress(status="pulling manifest"),),
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.completed_bytes == 0
    assert done.phase is InstallPhase.READY_UNPROFILED


@pytest.mark.anyio
async def test_a_progress_count_past_the_known_total_is_clamped() -> None:
    """A daemon may count a blob twice; the record cannot claim more than was opened for."""
    jobs = _jobs()
    job = jobs.start(_request(total_bytes=1000))
    runtime = FakeRuntime(
        pulled=_landed(),
        events=(PullProgress(status="pulling", completed_bytes=1400, total_bytes=1000),),
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.completed_bytes == 1000


@pytest.mark.anyio
async def test_an_unknown_job_is_a_programming_error_not_an_install_outcome() -> None:
    jobs = _jobs()
    with pytest.raises(KeyError, match="no install job"):
        await InstallRunner(jobs, FakeRuntime()).run("missing")


@pytest.mark.anyio
async def test_a_failure_is_one_bounded_sentence() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(pulled=_landed(), pull_failure=LocalRuntimeError("x" * 5000))
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.error_detail is not None
    assert len(done.error_detail) <= 200


@pytest.mark.anyio
async def test_the_record_survives_a_restart_as_a_paused_job_the_runner_can_finish(
    tmp_path: Path,
) -> None:
    """The old phase is where work stopped, never evidence that it is still running (§8.4)."""
    path = tmp_path / "installs.json"
    first = _jobs(path)
    job = first.start(_request())
    first.advance(job.job_id)

    reloaded = _jobs(path)
    restarted = reloaded.get(job.job_id)
    assert restarted is not None
    assert restarted.phase is InstallPhase.PAUSED
    assert restarted.error is InstallError.INTERRUPTED

    reloaded.resume(job.job_id)
    runtime = FakeRuntime(pulled=_landed())
    done = await InstallRunner(reloaded, runtime).run(job.job_id)
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert runtime.pulls == ["qwen3:4b"]


@pytest.mark.anyio
async def test_a_bare_tag_with_an_unprefixed_digest_still_verifies() -> None:
    """`:latest` and `sha256:` are spellings, not different models; the bytes are what count."""
    jobs = _jobs()
    job = jobs.start(_request(model="qwen3", digest="a" * 64))
    runtime = FakeRuntime(pulled=PulledModel(model="qwen3:latest", digest=DIGEST, size_bytes=1))
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.error is None


@pytest.mark.anyio
async def test_a_job_that_never_benchmarked_reports_no_latency() -> None:
    """An unmeasured install says nothing about speed rather than a zero it never saw."""
    jobs = _jobs()
    job = jobs.start(_request())
    assert job.probe_seconds is None
    assert job.completed_bytes == 0
