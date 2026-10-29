"""Doing the work each install phase claims (#773 §8.4, §8.5).

``InstallJobs`` keeps the record and refuses to skip a step; this module is what steps it, using the
injected ``LocalRuntime``. The split is deliberate: the record is plain bookkeeping that a restart
can reload, while everything that touches the owner's machine — a version, a multi-gigabyte
download, a synthetic answer — is behind a port the composition root supplies.

Three rules shape the walk:

* A phase is entered only when the previous one is *proved*. The download is followed by a check
  that the store holds the pinned digest, the start is followed by a check that the service answers,
  and the benchmark asks the model its synthetic questions — short answers twice, a JSON object, a
  capped runaway and a long input — before the record says the model works here. "The daemon said
  success" is never the proof.
* Every failure is a recorded reason, not an exception: the owner waits on this job and needs a
  sentence, so a broken download ends ``failed``/``download-failed`` rather than a stack trace.
* A stop is not a failure. A pause or a cancel is the owner's decision, so the transfer aborts
  through the progress callback and the record keeps whatever phase it was moved to; the bytes
  already on disk stay for the next attempt.
* A runtime PPMA started for a job that ends without a model is ended by that same job. Detach and
  delete are the only other stop paths, and both need a binding or a ready model: an install that
  failed or was cancelled has neither, so the process would otherwise keep running with nobody able
  to name it (D11, D12).

Blocking calls run in a worker thread so the loop that accepted the job is not held for the length
of a download. ``starting`` prefers what is already there: a runtime answering on the configured
endpoint is reused and nothing is launched. Only when nothing answers, and only when the composition
root supplied a launcher, does PPMA start a runtime of its own — and it records the process it
started, because that record is the whole difference between a process PPMA may stop and one that
belongs to the owner (§8.4, D11, D12).
"""

from __future__ import annotations

import asyncio
import logging
import re

from ppma.hyper_agent.ports.local_benchmark import BenchmarkVerdict
from ppma.hyper_agent.ports.local_install import InstallError, InstallJob, InstallPhase
from ppma.hyper_agent.ports.local_process import LocalProcessHost
from ppma.hyper_agent.ports.local_runtime import (
    LocalRuntime,
    LocalRuntimeError,
    PulledModel,
    PullProgress,
)
from ppma.runtime.local_benchmark import BenchmarkRun
from ppma.runtime.local_install import FINISHED, InstallJobs

FAILURE_SENTENCE_CHARS = 200
"""One line for the owner; a runtime's message is bounded rather than forwarded whole."""

READY_SECONDS = 60.0
"""How long a runtime PPMA just started is given to answer, in seconds.

Loading a model's runtime is fast but not instant — a first launch unpacks nothing and binds a
socket, yet a busy machine may take a while — so this is generous on purpose. It bounds a *start*,
not a reply: the interactive 30-second budget belongs to answering the owner (§15).
"""

_POLL_SECONDS = 0.5
"""How often the wait above asks again; a launched daemon binds its port in well under a second."""

_ABANDONED = frozenset({InstallPhase.CANCELLED, InstallPhase.FAILED})
"""Phases in which an install ended without a model, so the runtime it started ends with it."""


class _Stopped(Exception):
    """Raised through the progress callback to abort a transfer the owner has stopped."""


logger = logging.getLogger(__name__)
"""A runtime that will not describe a model is worth one line, not a failed install."""


class InstallRunner:
    """Drives one install job to ``ready_unprofiled`` or to a recorded failure."""

    def __init__(
        self,
        jobs: InstallJobs,
        runtime: LocalRuntime,
        *,
        minimum_version: str = "",
        launcher: LocalProcessHost | None = None,
        ready_seconds: float = READY_SECONDS,
    ) -> None:
        self._jobs = jobs
        self._runtime = runtime
        # Who can start a runtime on this machine, if anyone can; ``None`` keeps the flow to
        # reusing a service that is already running, which is how it behaved before a launcher.
        self._launcher = launcher
        self._ready_seconds = ready_seconds
        # No catalog entry pins a minimum runtime version yet, so the default checks nothing. The
        # check exists because a pull against a daemon too old to resolve a digest would otherwise
        # fail later and less clearly (§8.3).
        self._minimum_version = minimum_version

    async def run(self, job_id: str) -> InstallJob:
        """Walk the job to its end; an install failure is recorded, never raised.

        Pausing or cancelling from the GUI is likewise not an error: whatever phase the owner moved
        the record to is what comes back. A programming error — an id this PPMA never had — is a
        ``KeyError``, because that is a caller's mistake rather than an install outcome.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"no install job {job_id}")
        for _ in range(len(InstallPhase) + 1):
            if job.phase in FINISHED or job.phase is InstallPhase.PAUSED:
                break
            job = await self._step(job)
        return await self._settled(job)

    async def _settled(self, job: InstallJob) -> InstallJob:
        """End the runtime this job started when the job itself ended without a model.

        A failed or a cancelled install has no binding and no ready model, so detach and delete —
        the only other stop paths — can never reach the process this job launched. Left alone it
        would be a runtime PPMA started, holding the port and the model's memory, that the owner
        has no action to stop. A job that reused a service already answering carries no handle, so
        the owner's own daemon is never touched (D11, D12).
        """
        if job.managed is None or job.phase not in _ABANDONED:
            return job
        return await self._stop_launched(job)

    async def _stop_launched(self, job: InstallJob) -> InstallJob:
        """Stop the process on the record, and forget the handle once it is proved gone.

        Dropped only when the host answers that the process ended, for the same reason a finished
        stop drops it: a pid outlives its process and the system hands it out again, so a kept
        handle could make a later runtime look like the one PPMA launched (D11). A stop that
        cannot be made — it already exited, that pid now belongs to something else, the platform
        refused — keeps the handle on the record, where detach, delete or the next start finds it.
        """
        handle = job.managed
        assert handle is not None  # the caller checked
        assert self._launcher is not None  # a handle means a launcher started this process
        try:
            stopped = await asyncio.to_thread(self._launcher.stop, handle)
        except OSError:
            logger.warning(
                "install %s: could not stop pid %s, started for an install that ended",
                job.job_id,
                handle.pid,
                exc_info=True,
            )
            return job
        if not stopped:
            logger.info(
                "install %s: pid %s is no longer the runtime PPMA started", job.job_id, handle.pid
            )
            return job
        logger.info(
            "install %s: stopped pid %s, which this install started and does not use",
            job.job_id,
            handle.pid,
        )
        return self._jobs.forget_managed(job.job_id)

    # ------------------------------------------------------------------ the walk

    async def _step(self, job: InstallJob) -> InstallJob:
        try:
            if job.phase is InstallPhase.PREPARING_RUNTIME:
                return await self._prepare(job)
            if job.phase is InstallPhase.DOWNLOADING:
                return await self._download(job)
            if job.phase is InstallPhase.VERIFYING:
                return await self._verify(job)
            if job.phase is InstallPhase.STARTING:
                return await self._start(job)
            if job.phase is InstallPhase.BENCHMARKING:
                return await self._benchmark(job)
        except LocalRuntimeError as exc:
            return self._fail(job, _error_for(job.phase), _sentence(exc))
        return job

    async def _prepare(self, job: InstallJob) -> InstallJob:
        version = await asyncio.to_thread(self._runtime.version)
        if not _is_new_enough(version, self._minimum_version):
            return self._fail(
                job,
                InstallError.RUNTIME_MISSING,
                f"The local runtime is {version}, but this model needs {self._minimum_version}.",
            )
        # The only moment this build asks the daemon what it is; kept on the record so a profile
        # can name the build its install was proved against rather than whichever runs later (§20
        # E04). A runtime too old to accept the model records nothing, because it never installs.
        return self._advance(self._jobs.record_runtime_version(job.job_id, version))

    async def _download(self, job: InstallJob) -> InstallJob:
        total = job.total_bytes
        job = await self._note_origin(job)

        def on_progress(event: PullProgress) -> None:
            if self._moved(job):
                raise _Stopped
            written = event.completed_bytes
            if written is None:
                # A status line with no byte count is not an update; reporting it as zero would
                # make the GUI jump backwards.
                return
            self._jobs.progress(job.job_id, written if total is None else min(written, total))

        try:
            await asyncio.to_thread(self._runtime.pull, job.model, on_progress=on_progress)
        except _Stopped:
            moved = self._unless_moved(job)
            return moved if moved is not None else job
        return self._advance(job)

    async def _note_origin(self, job: InstallJob) -> InstallJob:
        """Ask the runtime what it already held, before the pull makes the question unanswerable.

        Only the digest decides this. A tag that is here with different bytes is about to be
        replaced by this install, so what ends up on disk afterwards is PPMA's; a tag that is here
        with the pinned digest is the owner's own copy, and PPMA installed nothing. A runtime that
        will not list its models leaves the origin unknown, which a delete reads as "not mine".
        """
        try:
            held = await asyncio.to_thread(self._runtime.models)
        except LocalRuntimeError:
            return self._jobs.record_origin(job.job_id, None)
        present = any(
            tag_key(entry.model) == tag_key(job.model)
            and digest_key(entry.digest) == digest_key(job.digest)
            for entry in held
        )
        return self._jobs.record_origin(job.job_id, present)

    async def _verify(self, job: InstallJob) -> InstallJob:
        landed = await asyncio.to_thread(self._landed, job)
        if landed is None:
            return self._fail(
                job,
                InstallError.VERIFY_FAILED,
                "The runtime does not hold the model after the download.",
            )
        if digest_key(landed.digest) != digest_key(job.digest):
            return self._fail(
                job,
                InstallError.VERIFY_FAILED,
                "The bytes on disk are not the ones this choice pinned.",
            )
        return self._advance(job)

    async def _start(self, job: InstallJob) -> InstallJob:
        """Make sure a runtime answers, starting one only if nothing does and PPMA can own it.

        Three outcomes, and the order matters: a service that already answers is reused (D11) and
        no process is created; nothing answering plus no launcher is a recorded failure rather than
        a silent wait; and a launch is recorded *before* the health wait, so a runtime that never
        comes up is still named on the record and can be stopped (D12).
        """
        try:
            await asyncio.to_thread(self._runtime.version)
        except LocalRuntimeError as exc:
            if not exc.unreachable:
                raise
            if self._launcher is None:
                return self._fail(
                    job,
                    InstallError.START_FAILED,
                    "Nothing is running there and this build cannot start a local runtime.",
                )
            return await self._launch(job)
        return await self._started(job)

    async def _started(self, job: InstallJob) -> InstallJob:
        """The service answers: check it actually holds the model this job pinned."""
        if await asyncio.to_thread(self._landed, job) is None:
            return self._fail(
                job,
                InstallError.START_FAILED,
                "The runtime answers, but does not hold the model.",
            )
        return self._advance(job)

    async def _launch(self, job: InstallJob) -> InstallJob:
        """Start a runtime PPMA owns, wait for it to answer, and keep the process on the record."""
        assert self._launcher is not None  # the caller checked
        try:
            handle = await asyncio.to_thread(
                self._launcher.start,
                self._runtime.base_url,
                context_tokens=job.context_tokens,
            )
        except (OSError, ValueError) as exc:
            return self._fail(job, InstallError.START_FAILED, _sentence(exc))
        recorded = self._jobs.record_managed(job.job_id, handle)
        if recorded.phase is not job.phase:
            # The owner cancelled while the process was starting: it exists from the moment it
            # starts, so the record names it first and ``_settled`` ends it on the way out.
            return recorded
        ready = await self._wait_for_service()
        if ready is None:
            return self._fail(
                job,
                InstallError.START_FAILED,
                f"The runtime PPMA started (pid {handle.pid}) did not answer within "
                f"{self._ready_seconds:.0f} s.",
            )
        return await self._started(job)

    async def _wait_for_service(self) -> str | None:
        """Poll the version endpoint until it answers, or the wait runs out; its answer or None."""
        deadline = self._ready_seconds
        waited = 0.0
        while waited < deadline:
            try:
                return await asyncio.to_thread(self._runtime.version)
            except LocalRuntimeError as exc:
                if not exc.unreachable:
                    raise
            await asyncio.sleep(min(_POLL_SECONDS, deadline - waited))
            waited += _POLL_SECONDS
        return None

    async def _benchmark(self, job: InstallJob) -> InstallJob:
        """Run the install's synthetic checks and record what each one showed (§8.4, D13).

        One check at a time, each in a worker thread, so a stop the owner asked for takes effect
        between checks rather than after the whole run: a single synthetic call is bounded by the
        adapter's timeout, and pretending it was interrupted mid-call would be a claim this build
        cannot keep. The profile is written before a failure is recorded, so a job that failed at
        the long input still says the short answers worked.
        """
        job = await self._probe_media(job)
        # Checked here rather than inside the probe, so a stop the owner asked for while the
        # daemon was describing the model returns their record instead of running one more
        # synthetic call against a cancelled install.
        moved = self._unless_moved(job)
        if moved is not None:
            return moved
        run = BenchmarkRun()
        for ask in run.asks():
            try:
                measured = await asyncio.to_thread(self._runtime.measure, job.model, ask)
            except LocalRuntimeError as exc:
                run.record_failure(ask, exc)
                moved = self._unless_moved(job)
                if moved is not None:
                    return moved
                self._jobs.record_benchmark(job.job_id, run.profile())
                return self._fail(job, InstallError.BENCHMARK_FAILED, run.sentence())
            moved = self._unless_moved(job)
            if moved is not None:
                return moved
            run.record(ask, measured)
        job = await self._probe_window(job)
        moved = self._unless_moved(job)
        if moved is not None:
            return moved
        job = await self._probe_room(job)
        moved = self._unless_moved(job)
        if moved is not None:
            return moved
        profile = run.profile()
        self._jobs.record_benchmark(job.job_id, profile)
        if profile.verdict is BenchmarkVerdict.UNSUITABLE:
            return self._fail(job, InstallError.BENCHMARK_FAILED, run.sentence())
        return self._advance(job)

    # ------------------------------------------------------------------ internals

    async def _probe_media(self, job: InstallJob) -> InstallJob:
        """Ask the runtime what the model it just pulled reads, and keep the answer (§20 R13).

        This is not a check and never fails an install: the catalogued media line is a claim PPMA
        wrote by hand, this is the daemon describing the bytes it holds, and a daemon that will not
        say leaves the claim standing rather than turning an otherwise finished install into a
        failure. That is why a refused or missing answer is swallowed and only logged.

        It runs at the start of ``benchmarking`` because that is the first moment the model is on
        the daemon's disk and describable — the pull is verified by then — and before the first
        synthetic call, so a record that later fails its benchmark still says what it measured.

        The job it returns is the one it was handed, never the record as it now stands: a stop that
        arrives during the question belongs to ``_benchmark``'s own check, and a cancelled record
        handed back here would be recorded onto twice.
        """
        try:
            media = await asyncio.to_thread(self._runtime.read_media, job.model)
        except LocalRuntimeError as exc:
            logger.info(
                "install %s: the runtime did not say what %s reads: %s", job.job_id, job.model, exc
            )
            return job
        if media is None:
            return job
        if self._moved(job):
            return job
        return self._jobs.record_media_measured(job.job_id, media)

    async def _probe_window(self, job: InstallJob) -> InstallJob:
        """Ask the runtime what window it is really serving, and keep the answer (§20 R13).

        Runs after the synthetic checks rather than before them, and that order is the whole point:
        runtimes describe what they are *serving*, and nothing has loaded this model until the first
        synthetic call, so asking first would measure nothing and the record would keep the window
        PPMA asked for as if it had been confirmed.

        Like ``_probe_media`` this is not a check and never fails an install. A daemon that will not
        say leaves ``window_measured`` empty, and an empty measurement is "not known", never "zero":
        the requested ``context_tokens`` then stands. Reporting a smaller number than the request
        is not a failure either — §8 line 224 says an ask too big for the window goes to the API
        rather than having the Core's surface trimmed, so the number is recorded and the router
        uses it.

        The job it returns is the one it was handed unless it wrote a record, so a stop that arrived
        during the question is left to ``_benchmark``'s own check.
        """
        try:
            window = await asyncio.to_thread(self._runtime.running_window, job.model)
        except LocalRuntimeError as exc:
            logger.info(
                "install %s: the runtime did not say what window %s runs with: %s",
                job.job_id,
                job.model,
                exc,
            )
            return job
        if window is None:
            return job
        if self._moved(job):
            return job
        return self._jobs.record_window_measured(job.job_id, window)

    async def _probe_room(self, job: InstallJob) -> InstallJob:
        """Ask the runtime how much prompt it really takes, and keep the answer (§20 R13).

        The window probe before this one asks what the daemon loaded; this asks what it charges, and
        the second number is the smaller one by a reserve nothing publishes — measured on this
        build's runtime, 2050 prompt tokens behind a 4096 window and 4098 behind an 8192 one, with
        the excess cut in the middle and answered as if nothing had been lost. That is the failure
        §20 R13 exists to prevent, and the window alone cannot see it: the daemon reports a load it
        is proud of and then truncates inside it.

        Sized from the window the install now believes it has — the measured one when the daemon
        gave one, the catalogued request otherwise — because the probe has to be a fixed multiple of
        *that* window to be cut by a room smaller than it. When neither is known there is nothing to
        size from, and the record keeps no room rather than inventing a window to ask about.

        Like the two probes before it this is not a check and never fails an install: a daemon that
        will not answer leaves ``context_room_measured`` empty, which the router reads as "not
        established" and then falls back to the window. It runs last in ``benchmarking`` because it
        is the most expensive synthetic call the walk makes — a prompt of eight times the window —
        and a job that failed its checks should not have paid for it.
        """
        window = job.window_measured if job.window_measured is not None else job.context_tokens
        if window is None:
            logger.info(
                "install %s: no window to size a prompt-room probe from for %s",
                job.job_id,
                job.model,
            )
            return job
        try:
            room = await asyncio.to_thread(self._runtime.context_room, job.model, window)
        except LocalRuntimeError as exc:
            logger.info(
                "install %s: the runtime did not say how much prompt %s takes at %s tokens: %s",
                job.job_id,
                job.model,
                window,
                exc,
            )
            return job
        if room is None:
            return job
        if self._moved(job):
            return job
        return self._jobs.record_context_room_measured(job.job_id, room)

    def _landed(self, job: InstallJob) -> PulledModel | None:
        """The model as the store holds it now, matched on the tag the job was opened for."""
        wanted = tag_key(job.model)
        for entry in self._runtime.models():
            if tag_key(entry.model) == wanted:
                return entry
        return None

    def _moved(self, job: InstallJob) -> bool:
        """Whether the owner moved the record on since this step began."""
        current = self._jobs.get(job.job_id)
        return current is None or current.phase is not job.phase

    def _unless_moved(self, job: InstallJob) -> InstallJob | None:
        """The record as it now stands, when the owner moved it; ``None`` while it still walks."""
        return self._jobs.get(job.job_id) if self._moved(job) else None

    def _advance(self, job: InstallJob) -> InstallJob:
        moved = self._unless_moved(job)
        return moved if moved is not None else self._jobs.advance(job.job_id)

    def _fail(self, job: InstallJob, error: InstallError, detail: str) -> InstallJob:
        moved = self._unless_moved(job)
        if moved is not None:
            return moved
        return self._jobs.fail(job.job_id, error, detail[:FAILURE_SENTENCE_CHARS])


def _sentence(exc: BaseException) -> str:
    """A failure's own words as one line, bounded, so the owner reads why rather than a trace."""
    return " ".join(str(exc).split())[:FAILURE_SENTENCE_CHARS]


def _error_for(phase: InstallPhase) -> InstallError:
    """Which bounded reason a transport failure belongs to, given the phase it happened in."""
    return {
        InstallPhase.PREPARING_RUNTIME: InstallError.RUNTIME_MISSING,
        InstallPhase.DOWNLOADING: InstallError.DOWNLOAD_FAILED,
        InstallPhase.VERIFYING: InstallError.VERIFY_FAILED,
        InstallPhase.STARTING: InstallError.START_FAILED,
        InstallPhase.BENCHMARKING: InstallError.BENCHMARK_FAILED,
    }.get(phase, InstallError.START_FAILED)


def tag_key(name: str) -> str:
    """A tag spelled the way the runtime spells it: a bare name means ``:latest``."""
    return name if ":" in name else f"{name}:latest"


def digest_key(digest: str) -> str:
    """The hex part of a digest, so ``sha256:abc`` and ``abc`` compare as the same bytes."""
    return digest.strip().lower().removeprefix("sha256:")


def _is_new_enough(have: str, want: str) -> bool:
    """Whether ``have`` is at least ``want``, compared on the leading numbers of each version."""
    if not want.strip():
        return True
    return _version(have) >= _version(want)


def _version(text: str) -> tuple[int, ...]:
    """The leading numeric parts of a version, so ``0.12.3-rc1`` compares as ``(0, 12, 3)``."""
    parts: list[int] = []
    for piece in text.split("."):
        digits = re.match(r"\d+", piece.strip())
        if digits is None:
            break
        parts.append(int(digits.group()))
    return tuple(parts)
