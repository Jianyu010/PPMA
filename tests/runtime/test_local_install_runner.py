"""Stepping an install job with a runtime that answers what a test says (#773 §8.4, §8.5).

The runner is where the record meets the machine, so these tests hold it to the promises the phases
make: nothing is claimed that was not proved, every failure is a recorded reason, and a stop the
owner asked for is not an error. No socket is opened and nothing is downloaded: the runtime port is
the seam, and a stand-in answers for it.

The §20 case this file carries by name: D07 (the candidate the owner chose is pinned by its manifest
digest, so drift cannot substitute — when a tag now resolves to other bytes, verification fails with
a recorded reason rather than accepting them as the model that was chosen, and a same-tag model
already in the store is not mistaken for the owner's own copy).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.hyper_agent.ports.local_benchmark import (
    BenchmarkProfile,
    BenchmarkVerdict,
    CheckOutcome,
    CheckResult,
    Measurement,
    MemoryPressure,
    SyntheticAsk,
    SyntheticCheck,
)
from ppma.hyper_agent.ports.local_install import (
    InstallError,
    InstallJob,
    InstallPhase,
    InstallRequest,
)
from ppma.hyper_agent.ports.local_process import ProcessHandle
from ppma.hyper_agent.ports.local_runtime import (
    PROBE_PROMPT,
    LocalRuntimeError,
    PulledModel,
    PullProgress,
)
from ppma.runtime.local_benchmark import WARM_TARGET_SECONDS, plan
from ppma.runtime.local_install import WALK, InstallJobs
from ppma.runtime.local_install_runner import InstallRunner


def _found(
    profile: BenchmarkProfile, which: SyntheticCheck, *, cold: bool | None = None
) -> CheckResult:
    """One check's result, asserted present: a test that names a check means it ran."""
    result = profile.check(which, cold=cold)
    assert result is not None
    return result


DIGEST = "sha256:" + "a" * 64


ANSWERS: dict[SyntheticCheck, Measurement] = {
    SyntheticCheck.TEXT: Measurement(text="ready", seconds=0.4, output_tokens=2),
    SyntheticCheck.JSON: Measurement(
        text='{"status": "ok", "count": 2}', seconds=0.3, output_tokens=13
    ),
    SyntheticCheck.TRUNCATION: Measurement(
        text="1\n2\n3\n", seconds=0.2, output_tokens=16, stopped_at_token_cap=True
    ),
    SyntheticCheck.WINDOW: Measurement(text="70", seconds=1.5, prompt_tokens=1141, output_tokens=2),
}
"""What a healthy runtime answers each check with; the tests override one entry at a time."""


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
        answers: dict[SyntheticCheck, Measurement] | None = None,
        failure: LocalRuntimeError | None = None,
        failed_check: SyntheticCheck | None = None,
        clock_seconds: float | None = None,
        store: bool = True,
        base_url: str = "http://127.0.0.1:11434",
        media: tuple[str, ...] | None = None,
        media_failure: LocalRuntimeError | None = None,
        on_media: Callable[[], None] | None = None,
        window: int | None = None,
        window_failure: LocalRuntimeError | None = None,
        on_window: Callable[[], None] | None = None,
        room: int | None = None,
        room_failure: LocalRuntimeError | None = None,
        on_room: Callable[[], None] | None = None,
    ) -> None:
        self._version = version
        self._held = list(held)
        self._pulled = pulled
        self._pull_failure = pull_failure
        self._events = events
        self._answers = dict(ANSWERS if answers is None else answers)
        self._failure = failure
        self._failed_check = failed_check
        self._clock_seconds = clock_seconds
        self._store = store
        self._base_url = base_url
        self._media = media
        self._media_failure = media_failure
        self._on_media = on_media
        self._window = window
        self._window_failure = window_failure
        self._on_window = on_window
        self._room = room
        self._room_failure = room_failure
        self._on_room = on_room
        self.pulls: list[str] = []
        self.asks: list[tuple[str, SyntheticAsk]] = []
        self.media_asks: list[str] = []
        self.window_asks: list[str] = []
        self.room_asks: list[tuple[str, int]] = []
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

    def read_media(self, model: str) -> tuple[str, ...] | None:
        self.media_asks.append(model)
        if self._on_media is not None:
            self._on_media()
        if self._media_failure is not None:
            raise self._media_failure
        return self._media

    def running_window(self, model: str) -> int | None:
        """The window this fake is serving; ``None`` stands for "the daemon did not say"."""
        self.window_asks.append(model)
        if self._on_window is not None:
            self._on_window()
        if self._window_failure is not None:
            raise self._window_failure
        return self._window

    def context_room(self, model: str, window: int) -> int | None:
        """The room this fake accepts at ``window``; ``None`` stands for "not established"."""
        self.room_asks.append((model, window))
        if self._on_room is not None:
            self._on_room()
        if self._room_failure is not None:
            raise self._room_failure
        return self._room

    def measure(self, model: str, ask: SyntheticAsk) -> Measurement:
        self.asks.append((model, ask))
        if self._failure is not None and (
            self._failed_check is None or self._failed_check is ask.check
        ):
            raise self._failure
        answer = self._answers[ask.check]
        if self._clock_seconds is None:
            return answer
        return answer.model_copy(update={"seconds": self._clock_seconds})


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


class _UpgradedMidWalk(FakeRuntime):
    """A daemon replaced underneath a running install.

    The owner upgrading Ollama in another window must not rewrite what this install was proved
    against: the record keeps the build the walk began on, and the newer build the health check
    sees later is what the next install will name.
    """

    def version(self) -> str:
        self.versions += 1
        return "0.32.4" if self.versions == 1 else "0.33.0"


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
    assert done.probe_seconds == pytest.approx(0.4)
    assert runtime.pulls == ["qwen3:4b"]
    # Every synthetic check was asked, in the order the plan sets, so the profile has all of them.
    assert [ask.check for _model, ask in runtime.asks] == [ask.check for ask in plan()]
    assert runtime.asks[0][1].prompt == PROBE_PROMPT
    assert done.profile is not None
    assert done.profile.verdict is BenchmarkVerdict.READY


@pytest.mark.anyio
async def test_the_runtime_probes_never_run_on_the_event_loop() -> None:
    """A runtime call is HTTP with a timeout, so a walk must not make one on the loop itself.

    ``version()`` and ``models()`` are the two calls the walk makes directly rather than inside a
    pull or a measure. A blocking one freezes every other reply, health poll and request for the
    runtime's whole timeout while an install verifies or starts (F2 of the #2009 review), so each
    records the thread it was called on and none may be the event loop's. The loop's thread is
    taken here rather than assumed to be the main one: what the walk must not block is the thread
    the loop runs on, and a runner that moved the loop off the main thread would make a
    main-thread oracle pass for the wrong reason.
    """
    loop_thread = threading.current_thread()
    on_loop: list[bool] = []

    class Recording(FakeRuntime):
        def version(self) -> str:
            on_loop.append(threading.current_thread() is loop_thread)
            return super().version()

        def models(self) -> tuple[PulledModel, ...]:
            on_loop.append(threading.current_thread() is loop_thread)
            return super().models()

    jobs = _jobs()
    job = jobs.start(_request())
    done = await InstallRunner(jobs, Recording(pulled=_landed())).run(job.job_id)
    assert done.phase is InstallPhase.READY_UNPROFILED, "the walk still finished"
    assert on_loop, "the walk asks the runtime for a version and a model list"
    assert True not in on_loop, "no runtime probe may block the event loop"


@pytest.mark.anyio
async def test_a_vision_model_the_catalog_called_text_only_is_recorded_as_reading_pictures() -> (
    None
):
    """§20 R13: the daemon describing the bytes beats a hand-written catalog line."""
    jobs = _jobs()
    job = jobs.start(_request(media=("text",)))
    runtime = FakeRuntime(pulled=_landed(), media=("text", "image"))
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.media_measured == ("text", "image"), "the measurement is what the record keeps"
    assert done.media == ("text",), "the catalogued claim is left as it was written"
    assert runtime.media_asks == ["qwen3:4b"], "one management call, for the model just pulled"
    assert runtime.asks, "and the probe did not replace the checks that prove the model answers"


@pytest.mark.anyio
async def test_a_runtime_that_says_text_only_overrides_a_catalog_claim_of_pictures() -> None:
    """The other direction of the same lie: a picture-reading label on a model that cannot."""
    jobs = _jobs()
    job = jobs.start(_request(media=("text", "image")))
    runtime = FakeRuntime(pulled=_landed(), media=("text",))
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.media_measured == ("text",), (
        "a file sent to this model would fail as a shape or a technical error, not as a choice"
    )
    assert done.media == ("text", "image")


@pytest.mark.anyio
async def test_a_runtime_that_will_not_describe_the_model_leaves_the_catalogued_claim() -> None:
    """``None`` is "did not say": an older daemon must not narrow what a model may be sent."""
    jobs = _jobs()
    job = jobs.start(_request(media=("text", "image")))
    runtime = FakeRuntime(pulled=_landed(), media=None)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.media_measured is None
    assert done.media == ("text", "image"), "the claim stands, and unknown never blocks"
    assert runtime.media_asks == ["qwen3:4b"]


@pytest.mark.anyio
async def test_a_refused_probe_is_not_a_failed_install() -> None:
    """The probe is not a check: a daemon that will not answer leaves a working install alone."""
    jobs = _jobs()
    job = jobs.start(_request(media=("text",)))
    runtime = FakeRuntime(
        pulled=_landed(), media_failure=LocalRuntimeError("no capability list", transient=True)
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED, "a management call cannot sink an install"
    assert done.media_measured is None
    assert done.media == ("text",)
    assert done.error is None
    assert done.profile is not None
    assert done.profile.verdict is BenchmarkVerdict.READY


@pytest.mark.anyio
async def test_a_cancel_while_the_runtime_describes_the_model_keeps_no_measurement() -> None:
    """A stop landing during the question belongs to the walk, not to the probe's record write."""
    jobs = _jobs()
    job = jobs.start(_request(media=("text",)))

    def cancel() -> None:
        jobs.cancel(job.job_id)

    runtime = FakeRuntime(pulled=_landed(), media=("text", "image"), on_media=cancel)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.CANCELLED
    assert done.media_measured is None, "a cancelled record is not rewritten by a late answer"
    assert done.media == ("text",)
    # The synthetic run never started: the stop was seen before the first check, so nothing was
    # asked of a model the owner had already stopped.
    assert runtime.asks == []


@pytest.mark.anyio
async def test_the_window_the_runtime_is_serving_is_recorded_beside_the_one_asked_for() -> None:
    """§20 R13: what the daemon loaded can be smaller than what PPMA asked a launcher for.

    §8 line 224 puts the difference to work: the router holds an ask against the window that is
    really there and hands an over-window request to the API instead of letting the local engine
    answer half of it. The requested number is left on the record as its own field, because it is
    still what a restart will ask for.
    """
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))
    loaded: list[int] = []
    runtime = FakeRuntime(
        pulled=_landed(),
        window=4096,
        on_window=lambda: loaded.append(len(runtime.asks)),
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.window_measured == 4096, "the engine that was proved is the one that answers"
    assert done.context_tokens == 8192, "which is not the window a restart will be handed"
    assert runtime.window_asks == ["qwen3:4b"]
    assert loaded == [len(plan())], "asked once the synthetic calls had loaded the model"


@pytest.mark.anyio
async def test_a_runtime_that_will_not_say_its_window_leaves_the_install_alone() -> None:
    """``None`` is "did not say": the requested window stands, and no check was failed."""
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))
    runtime = FakeRuntime(pulled=_landed(), window=None)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.window_measured is None
    assert done.context_tokens == 8192, "an unanswered question does not erase what was asked"
    assert runtime.window_asks == ["qwen3:4b"], "it was asked, and it declined to answer"


@pytest.mark.anyio
async def test_a_refused_window_question_is_not_a_failed_install() -> None:
    """A management call is not a check: a daemon that will not answer still answers questions."""
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))
    runtime = FakeRuntime(
        pulled=_landed(), window_failure=LocalRuntimeError("no /api/ps", transient=True)
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.window_measured is None
    assert done.error is None
    assert done.profile is not None
    assert done.profile.verdict is BenchmarkVerdict.READY


@pytest.mark.anyio
async def test_a_cancel_while_the_runtime_says_its_window_keeps_no_measurement() -> None:
    """A stop landing during the question belongs to the walk, not to the probe's record write."""
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))

    def cancel() -> None:
        jobs.cancel(job.job_id)

    runtime = FakeRuntime(pulled=_landed(), window=4096, on_window=cancel)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.CANCELLED
    assert done.window_measured is None, "a cancelled record is not rewritten by a late answer"
    assert runtime.asks, "the checks had already run; the stop arrived at the last question"


@pytest.mark.anyio
async def test_the_room_the_engine_really_takes_is_measured_beside_its_window() -> None:
    """§20 R13: the window is what the daemon loaded; the room is what it will actually take.

    Measured on this build's runtime at about half the window, with everything above it cut in the
    middle and answered anyway — which the window alone cannot show, and which the router holds an
    ask against or the local engine answers a truncated question as if it were whole.
    """
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))
    runtime = FakeRuntime(pulled=_landed(), window=4096, room=2050)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.window_measured == 4096
    assert done.context_room_measured == 2050
    assert done.context_tokens == 8192, "neither measurement rewrites what a restart is handed"
    assert runtime.room_asks == [("qwen3:4b", 4096)], "sized from the window that is really there"


@pytest.mark.anyio
async def test_a_room_probe_is_sized_from_the_requested_window_when_the_daemon_kept_silent() -> (
    None
):
    """No measurement to size from is not "ask about nothing": the request is still a belief."""
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))
    runtime = FakeRuntime(pulled=_landed(), window=None, room=2050)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.context_room_measured == 2050
    assert runtime.room_asks == [("qwen3:4b", 8192)]


@pytest.mark.anyio
async def test_a_job_that_names_no_window_is_not_probed_for_a_room() -> None:
    """Nothing to size a probe from, so nothing is asked and no room is invented."""
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(pulled=_landed(), window=None, room=2050)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.context_room_measured is None
    assert runtime.room_asks == [], "an unsized probe would be a guess written into the record"


@pytest.mark.anyio
async def test_a_runtime_that_establishes_no_room_leaves_the_window_standing() -> None:
    """``None`` is "not established" — a larger load, a silent daemon — and it narrows nothing."""
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))
    runtime = FakeRuntime(pulled=_landed(), window=4096, room=None)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.window_measured == 4096
    assert done.context_room_measured is None
    assert done.error is None


@pytest.mark.anyio
async def test_a_refused_room_probe_is_not_a_failed_install() -> None:
    """A management call is not a check: the install is finished, and the window still stands."""
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))
    runtime = FakeRuntime(
        pulled=_landed(), window=4096, room_failure=LocalRuntimeError("no /api/generate")
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.context_room_measured is None
    assert done.error is None
    assert done.profile is not None
    assert done.profile.verdict is BenchmarkVerdict.READY


@pytest.mark.anyio
async def test_a_cancel_while_the_runtime_measures_the_room_keeps_no_measurement() -> None:
    """A stop landing during the last question belongs to the walk, not to the probe's write."""
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))

    def cancel() -> None:
        jobs.cancel(job.job_id)

    runtime = FakeRuntime(pulled=_landed(), window=4096, room=2050, on_room=cancel)
    done = await InstallRunner(jobs, runtime).run(job.job_id)

    assert done.phase is InstallPhase.CANCELLED
    assert done.context_room_measured is None, "a late answer does not rewrite a cancelled record"
    assert done.window_measured == 4096, "the window was measured before the stop arrived"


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
    assert runtime.asks == []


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
    runtime = FakeRuntime(
        pulled=_landed(),
        failure=LocalRuntimeError("gone", transient=True, unreachable=True),
        failed_check=SyntheticCheck.JSON,
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.error is InstallError.BENCHMARK_FAILED
    assert "JSON" in (done.error_detail or "")


@pytest.mark.anyio
async def test_a_model_that_answers_nothing_does_not_become_ready() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    blank = dict(ANSWERS)
    blank[SyntheticCheck.TEXT] = Measurement(text="  ", seconds=0.5)
    runtime = FakeRuntime(pulled=_landed(), answers=blank)
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.BENCHMARK_FAILED
    assert "short-answer" in (done.error_detail or "")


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


# ------------------------------------------------ the install test the job records (§8.4, D13)


@pytest.mark.anyio
async def test_a_ready_job_records_what_each_check_showed() -> None:
    """The record answers "how fast" and "did it hold up" separately, from one run (§8.4)."""
    jobs = _jobs()
    job = jobs.start(_request())
    done = await InstallRunner(jobs, FakeRuntime(pulled=_landed())).run(job.job_id)
    profile = done.profile
    assert profile is not None
    assert profile.cold_seconds == pytest.approx(0.4)
    assert profile.warm_seconds == pytest.approx(0.4)
    assert profile.memory is MemoryPressure.NONE_OBSERVED
    assert profile.advice is None
    assert {result.check for result in profile.checks} == set(SyntheticCheck)
    assert all(result.outcome is CheckOutcome.ANSWERED for result in profile.checks)
    # The long input is what proves a window at all, and it is reported as the bounded input it was.
    assert _found(profile, SyntheticCheck.WINDOW).prompt_tokens == 1141


@pytest.mark.anyio
async def test_a_slow_warm_answer_is_reported_rather_than_quietly_accepted() -> None:
    """D13: an install that works but is slow says so instead of looking plainly ready."""
    jobs = _jobs()
    job = jobs.start(_request())
    slow = dict(ANSWERS)
    slow[SyntheticCheck.TEXT] = Measurement(text="ready", seconds=WARM_TARGET_SECONDS + 4.0)
    runtime = FakeRuntime(pulled=_landed(), answers=slow)
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.profile is not None
    assert done.profile.verdict is BenchmarkVerdict.SLOW
    assert "lighter model" in (done.profile.advice or "")


@pytest.mark.anyio
async def test_an_answer_that_is_not_a_json_object_limits_the_install() -> None:
    """Text alone is not enough for typed questions, and the record says which half failed."""
    jobs = _jobs()
    job = jobs.start(_request())
    prose = dict(ANSWERS)
    prose[SyntheticCheck.JSON] = Measurement(text="I would rather not", seconds=0.3)
    done = await InstallRunner(jobs, FakeRuntime(pulled=_landed(), answers=prose)).run(job.job_id)
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.profile is not None
    assert done.profile.verdict is BenchmarkVerdict.LIMITED
    assert "JSON" in (done.profile.advice or "")


@pytest.mark.anyio
async def test_a_runtime_that_does_not_report_the_cut_is_unproven_not_passed() -> None:
    """A missing token report is missing evidence, never evidence the cap was obeyed."""
    jobs = _jobs()
    job = jobs.start(_request())
    silent = dict(ANSWERS)
    silent[SyntheticCheck.TRUNCATION] = Measurement(text="1\n2\n", seconds=0.2)
    done = await InstallRunner(jobs, FakeRuntime(pulled=_landed(), answers=silent)).run(job.job_id)
    assert done.profile is not None
    assert done.profile.verdict is BenchmarkVerdict.LIMITED
    assert _found(done.profile, SyntheticCheck.TRUNCATION).outcome is CheckOutcome.UNPROVEN


@pytest.mark.anyio
async def test_a_check_that_never_completes_keeps_the_ones_that_did() -> None:
    """A failure at the long input still tells the owner the short answers worked (§8.4)."""
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(
        pulled=_landed(),
        failure=LocalRuntimeError(
            "the local runtime is not reachable: ConnectionResetError",
            transient=True,
            unreachable=True,
        ),
        failed_check=SyntheticCheck.WINDOW,
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.BENCHMARK_FAILED
    assert done.profile is not None
    assert done.profile.verdict is BenchmarkVerdict.UNSUITABLE
    assert done.profile.memory is MemoryPressure.SERVICE_LOST
    assert _found(done.profile, SyntheticCheck.WINDOW).outcome is CheckOutcome.FAILED
    # The one number the routing card quotes is still the cold answer that did arrive.
    assert done.probe_seconds == pytest.approx(0.4)


@pytest.mark.anyio
async def test_a_runtime_that_names_memory_is_quoted_rather_than_guessed() -> None:
    """The only memory reading an install can have is the runtime's own words (§D13, D05)."""
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(
        pulled=_landed(),
        failure=LocalRuntimeError("the local runtime answered HTTP 500: out of memory"),
        failed_check=SyntheticCheck.WINDOW,
    )
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.profile is not None
    assert done.profile.memory is MemoryPressure.NAMED_BY_RUNTIME
    assert "out of memory" in (done.error_detail or "")


@pytest.mark.anyio
async def test_a_cancel_between_two_checks_stops_the_run_and_claims_no_profile() -> None:
    """Each check is its own call, so a stop lands between them rather than after the whole run."""
    jobs = _jobs()
    job = jobs.start(_request())

    class _Stopping(FakeRuntime):
        def measure(self, model: str, ask: SyntheticAsk) -> Measurement:
            answer = super().measure(model, ask)
            if ask.check is SyntheticCheck.JSON:
                jobs.cancel(job.job_id)
            return answer

    done = await InstallRunner(jobs, _Stopping(pulled=_landed())).run(job.job_id)
    assert done.phase is InstallPhase.CANCELLED
    assert done.profile is None
    assert done.probe_seconds is None


# --------------------------------------------------------------- starting what nothing answers

_WHEN = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)


class FakeLauncher:
    """A ``LocalProcessHost`` a test scripts: it may come up, never come up, or refuse outright."""

    def __init__(
        self,
        *,
        comes_up: bool = True,
        failure: BaseException | None = None,
        on_start: Callable[[], None] | None = None,
    ) -> None:
        self.starts: list[str] = []
        self.windows: list[int | None] = []
        self.stops: list[ProcessHandle] = []
        self.up = False
        self._comes_up = comes_up
        self._failure = failure
        self._on_start = on_start

    def available(self) -> str | None:
        return "/opt/bin/ollama"

    def start(self, endpoint: str, *, context_tokens: int | None = None) -> ProcessHandle:
        self.starts.append(endpoint)
        self.windows.append(context_tokens)
        if self._on_start is not None:
            self._on_start()
        if self._failure is not None:
            raise self._failure
        self.up = self._comes_up
        return ProcessHandle(pid=777, endpoint=endpoint, command="ollama", started_at=_WHEN)

    def running(self, handle: ProcessHandle) -> bool:
        return self.up

    def stop(self, handle: ProcessHandle) -> bool:
        self.stops.append(handle)
        self.up = False
        return True


class BootableRuntime(FakeRuntime):
    """A runtime the prepare step can ask, and which answers nothing until it is launched."""

    def __init__(self, launcher: FakeLauncher) -> None:
        super().__init__(pulled=_landed())
        self._launcher = launcher
        self._prepared = False

    def version(self) -> str:
        if not self._launcher.up:
            if self._prepared:
                raise LocalRuntimeError("nothing answers there", unreachable=True)
            self._prepared = True
        return super().version()


@pytest.mark.anyio
async def test_a_service_that_already_answers_is_reused_and_nothing_is_started() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    launcher = FakeLauncher()
    done = await InstallRunner(jobs, FakeRuntime(pulled=_landed()), launcher=launcher).run(
        job.job_id
    )
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert launcher.starts == []
    assert done.managed is None


@pytest.mark.anyio
async def test_nothing_answering_and_no_launcher_is_a_recorded_failure() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    launcher = FakeLauncher()
    done = await InstallRunner(jobs, BootableRuntime(launcher)).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.START_FAILED
    assert "cannot start a local runtime" in (done.error_detail or "")


@pytest.mark.anyio
async def test_a_launched_runtime_is_recorded_and_the_walk_goes_on() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    launcher = FakeLauncher()
    done = await InstallRunner(jobs, BootableRuntime(launcher), launcher=launcher).run(job.job_id)
    assert launcher.starts == ["http://127.0.0.1:11434"]
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.managed is not None
    assert done.managed.pid == 777
    assert done.managed.command == "ollama"


@pytest.mark.anyio
async def test_the_window_the_job_asked_for_is_the_window_the_launch_asks_for() -> None:
    """R13: a restart and a first start must not disagree about the window.

    The install is verified at the window it asked for; a launch that quietly left the daemon on its
    own default would verify one engine and then route against another.
    """
    jobs = _jobs()
    job = jobs.start(_request(context_tokens=8192))
    launcher = FakeLauncher()
    await InstallRunner(jobs, BootableRuntime(launcher), launcher=launcher).run(job.job_id)
    assert launcher.windows == [8192]


@pytest.mark.anyio
async def test_the_media_the_job_asked_for_is_what_the_record_keeps() -> None:
    """R13: the media declaration travels with the job, so routing reads this model's claim.

    The window has the same test next door for the same reason: a job that dropped the catalogue's
    declaration would let the router send a picture to a model the catalogue says reads text only.
    """
    jobs = _jobs()
    job = jobs.start(_request(media=("text", "pdf")))
    assert job.media == ("text", "pdf")
    stored = jobs.get(job.job_id)
    assert stored is not None
    assert stored.media == ("text", "pdf")


@pytest.mark.anyio
async def test_the_runtime_build_the_install_was_proved_against_is_kept() -> None:
    """E04: the daemon that ran the install is part of what the profile names.

    The walk asks the runtime what it is before the pull — the phase that decides whether this
    model may be installed at all — and that answer is the only build PPMA can attribute the
    install to. Keeping it on the record is what later lets a profile refuse to inherit a score
    across a runtime upgrade; the record holds the daemon's own words rather than a version this
    build was compiled against.
    """
    jobs = _jobs()
    job = jobs.start(_request())
    assert job.runtime_version is None, "nothing is guessed before the runtime is asked"
    runtime = _UpgradedMidWalk(pulled=_landed())
    await InstallRunner(jobs, runtime).run(job.job_id)
    stored = jobs.get(job.job_id)
    assert stored is not None
    assert stored.runtime_version == "0.32.4", "the build the install was proved against"
    assert runtime.version() == "0.33.0", "which is not what the daemon says now"


@pytest.mark.anyio
async def test_a_runtime_too_old_for_the_model_records_no_build_at_all() -> None:
    """A refused install keeps no version: nothing was verified, so nothing may be attributed."""
    jobs = _jobs()
    job = jobs.start(_request())
    await InstallRunner(jobs, FakeRuntime(version="0.1.0"), minimum_version="0.12.0").run(
        job.job_id
    )
    stored = jobs.get(job.job_id)
    assert stored is not None
    assert stored.phase == "failed"
    assert stored.runtime_version is None


@pytest.mark.anyio
async def test_a_job_that_names_no_media_keeps_not_known_rather_than_reading_nothing() -> None:
    """R13: ``None`` is "the catalogue did not say", which never filters anything."""
    jobs = _jobs()
    assert jobs.start(_request()).media is None


@pytest.mark.anyio
async def test_a_job_that_names_no_window_launches_the_runtime_without_one() -> None:
    """``None`` is "PPMA does not own the window", not "zero": nothing is invented."""
    jobs = _jobs()
    job = jobs.start(_request())
    launcher = FakeLauncher()
    await InstallRunner(jobs, BootableRuntime(launcher), launcher=launcher).run(job.job_id)
    assert launcher.windows == [None]


@pytest.mark.anyio
async def test_a_launch_that_never_answers_is_failed_and_the_process_is_stopped() -> None:
    """A runtime PPMA started for an install that ended without a model is nobody's but PPMA's.

    Detach and delete are the only other stop paths and both need a binding or a ready model,
    which a failed install has neither of: leaving the process running would hand the owner a
    runtime they cannot stop from the card, holding the port and the model's memory (D11, D12).
    """
    jobs = _jobs()
    job = jobs.start(_request())
    launcher = FakeLauncher(comes_up=False)
    runner = InstallRunner(jobs, BootableRuntime(launcher), launcher=launcher, ready_seconds=0.01)
    done = await runner.run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.START_FAILED
    assert "pid 777" in (done.error_detail or "")
    assert [handle.pid for handle in launcher.stops] == [777]
    assert launcher.up is False
    assert done.managed is None, "a pid that outlived its process may never be kept"


@pytest.mark.anyio
async def test_the_record_names_the_launched_process_while_ppma_waits_on_it() -> None:
    """D12: recorded before the health wait, so a stop arriving during the wait can find it."""
    jobs = _jobs()
    job = jobs.start(_request())
    launcher = FakeLauncher(comes_up=False)
    named: list[int | None] = []

    class _Watching(BootableRuntime):
        """The record as it stands at each ask: what a stop asked for now would find."""

        def version(self) -> str:
            stored = jobs.get(job.job_id)
            handle = None if stored is None else stored.managed
            named.append(None if handle is None else handle.pid)
            return super().version()

    runner = InstallRunner(jobs, _Watching(launcher), launcher=launcher, ready_seconds=0.01)
    await runner.run(job.job_id)
    assert None in named, "the probe before the launch finds nothing started yet"
    assert 777 in named, "and every ask after it names the process, before the service answers"


@pytest.mark.anyio
async def test_a_launch_that_cannot_start_is_one_sentence_not_a_trace() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    launcher = FakeLauncher(failure=OSError("no ollama executable on this machine"))
    done = await InstallRunner(jobs, BootableRuntime(launcher), launcher=launcher).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.START_FAILED
    assert "no ollama executable" in (done.error_detail or "")
    assert done.managed is None


@pytest.mark.anyio
async def test_a_runtime_that_may_not_bind_that_endpoint_is_refused_not_launched() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    launcher = FakeLauncher(failure=ValueError("a managed runtime serves loopback"))
    done = await InstallRunner(jobs, BootableRuntime(launcher), launcher=launcher).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.START_FAILED
    assert "loopback" in (done.error_detail or "")


@pytest.mark.anyio
async def test_a_cancel_during_the_launch_stops_the_process_it_already_started() -> None:
    """The decision to stop the install also ends the runtime PPMA started for it.

    The process is real from the moment it starts, so the record names it before anything else
    happens; what makes it safe to leave named for that instant is that the job ends it here.
    """
    jobs = _jobs()
    job = jobs.start(_request())

    def cancel() -> None:
        jobs.cancel(job.job_id)

    launcher = FakeLauncher(on_start=cancel)
    done = await InstallRunner(jobs, BootableRuntime(launcher), launcher=launcher).run(job.job_id)
    assert done.phase is InstallPhase.CANCELLED
    assert [handle.pid for handle in launcher.stops] == [777]
    assert done.managed is None


@pytest.mark.anyio
async def test_a_model_failing_its_checks_stops_the_runtime_the_install_launched() -> None:
    """An install can fail long after the launch; the process it started still has no owner."""
    jobs = _jobs()
    job = jobs.start(_request())

    class _Unfit(BootableRuntime):
        """The service comes up, then the first synthetic answer shows the model will not do."""

        def measure(self, model: str, ask: SyntheticAsk) -> Measurement:
            raise LocalRuntimeError("the model answered too slowly to be useful here")

    launcher = FakeLauncher()
    done = await InstallRunner(jobs, _Unfit(launcher), launcher=launcher).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.BENCHMARK_FAILED
    assert [handle.pid for handle in launcher.stops] == [777]
    assert done.managed is None


@pytest.mark.anyio
async def test_a_failure_on_a_runtime_the_owner_runs_stops_nothing() -> None:
    """D11: only a process PPMA started may be stopped; a reused service belongs to the owner."""
    jobs = _jobs()
    job = jobs.start(_request())

    class _Unfit(FakeRuntime):
        """A service that was already answering, and then refuses the synthetic checks."""

        def measure(self, model: str, ask: SyntheticAsk) -> Measurement:
            raise LocalRuntimeError("the model answered too slowly to be useful here")

    launcher = FakeLauncher()
    done = await InstallRunner(jobs, _Unfit(pulled=_landed()), launcher=launcher).run(job.job_id)
    assert done.phase is InstallPhase.FAILED
    assert done.error is InstallError.BENCHMARK_FAILED
    assert launcher.starts == [], "the service already answered, so nothing was started"
    assert launcher.stops == []


# ------------------------------------------------------------------ whose bytes are these (D15)


@pytest.mark.anyio
async def test_a_model_that_was_not_here_before_is_ppmas_to_delete() -> None:
    """The pull put these bytes here, so the record says so and a delete may remove them."""
    jobs = _jobs()
    job = jobs.start(_request())
    done = await InstallRunner(jobs, FakeRuntime(pulled=_landed())).run(job.job_id)
    assert done.already_present is False


@pytest.mark.anyio
async def test_a_model_the_owner_already_had_with_the_pinned_digest_is_theirs() -> None:
    """Same tag, same bytes: the owner's copy is what a delete would remove, so it is not ours."""
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(held=(_landed(),), pulled=_landed())
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.already_present is True


@pytest.mark.anyio
async def test_the_same_tag_with_other_bytes_becomes_ppmas_after_the_pull() -> None:
    """A different digest is replaced by this install, so what ends up on disk is PPMA's."""
    jobs = _jobs()
    job = jobs.start(_request())
    runtime = FakeRuntime(held=(_landed("sha256:" + "b" * 64),), pulled=_landed())
    done = await InstallRunner(jobs, runtime).run(job.job_id)
    assert done.already_present is False


@pytest.mark.anyio
async def test_a_runtime_that_will_not_list_its_models_leaves_the_origin_unknown() -> None:
    """Not "no": an unknown origin may never lead to a deletion, so it is kept as unknown."""
    jobs = _jobs()
    job = jobs.start(_request())

    class _BlindOnce(FakeRuntime):
        """The listing fails on the question the origin asks, then answers as it usually would."""

        blind = True

        def models(self) -> tuple[PulledModel, ...]:
            if self.blind:
                self.blind = False
                raise LocalRuntimeError("the runtime went away", unreachable=True)
            return super().models()

    done = await InstallRunner(jobs, _BlindOnce(pulled=_landed())).run(job.job_id)
    assert done.phase is InstallPhase.READY_UNPROFILED
    assert done.already_present is None


@pytest.mark.anyio
async def test_the_origin_is_asked_before_the_pull_and_only_once() -> None:
    """After the transfer the store looks the same either way, so the question cannot wait."""
    jobs = _jobs()
    job = jobs.start(_request())
    asked: list[str] = []

    class _Watching(FakeRuntime):
        def models(self) -> tuple[PulledModel, ...]:
            asked.append(f"models:{len(self.pulls)}")
            return super().models()

    await InstallRunner(jobs, _Watching(pulled=_landed())).run(job.job_id)
    # The first listing is the origin's, and it happens with nothing pulled yet; verification asks
    # again afterwards, which is how it checks what landed rather than what was requested.
    assert asked[0] == "models:0"
