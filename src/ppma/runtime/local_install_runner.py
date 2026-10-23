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

Blocking calls run in a worker thread so the loop that accepted the job is not held for the length
of a download. Nothing here launches a process: this build attaches to a runtime the owner already
runs, so ``starting`` is a health check until a launcher exists, and this module never claims to
have started something it did not (§8.5).
"""

from __future__ import annotations

import asyncio
import re

from ppma.hyper_agent.ports.local_benchmark import BenchmarkVerdict
from ppma.hyper_agent.ports.local_install import InstallError, InstallJob, InstallPhase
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


class _Stopped(Exception):
    """Raised through the progress callback to abort a transfer the owner has stopped."""


class InstallRunner:
    """Drives one install job to ``ready_unprofiled`` or to a recorded failure."""

    def __init__(
        self,
        jobs: InstallJobs,
        runtime: LocalRuntime,
        *,
        minimum_version: str = "",
    ) -> None:
        self._jobs = jobs
        self._runtime = runtime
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
                return job
            job = await self._step(job)
        return job

    # ------------------------------------------------------------------ the walk

    async def _step(self, job: InstallJob) -> InstallJob:
        try:
            if job.phase is InstallPhase.PREPARING_RUNTIME:
                return self._prepare(job)
            if job.phase is InstallPhase.DOWNLOADING:
                return await self._download(job)
            if job.phase is InstallPhase.VERIFYING:
                return self._verify(job)
            if job.phase is InstallPhase.STARTING:
                return self._start(job)
            if job.phase is InstallPhase.BENCHMARKING:
                return await self._benchmark(job)
        except LocalRuntimeError as exc:
            return self._fail(job, _error_for(job.phase), _sentence(exc))
        return job

    def _prepare(self, job: InstallJob) -> InstallJob:
        version = self._runtime.version()
        if not _is_new_enough(version, self._minimum_version):
            return self._fail(
                job,
                InstallError.RUNTIME_MISSING,
                f"The local runtime is {version}, but this model needs {self._minimum_version}.",
            )
        return self._advance(job)

    async def _download(self, job: InstallJob) -> InstallJob:
        total = job.total_bytes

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

    def _verify(self, job: InstallJob) -> InstallJob:
        landed = self._landed(job)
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

    def _start(self, job: InstallJob) -> InstallJob:
        """Check the service answers and holds the model; a launcher is where a start would happen.

        This build attaches to a runtime the owner already runs, so there is no process to launch
        and none is claimed: PPMA does not start what it did not install (§8.5).
        """
        self._runtime.version()
        if self._landed(job) is None:
            return self._fail(
                job,
                InstallError.START_FAILED,
                "The runtime answers, but does not hold the model.",
            )
        return self._advance(job)

    async def _benchmark(self, job: InstallJob) -> InstallJob:
        """Run the install's synthetic checks and record what each one showed (§8.4, D13).

        One check at a time, each in a worker thread, so a stop the owner asked for takes effect
        between checks rather than after the whole run: a single synthetic call is bounded by the
        adapter's timeout, and pretending it was interrupted mid-call would be a claim this build
        cannot keep. The profile is written before a failure is recorded, so a job that failed at
        the long input still says the short answers worked.
        """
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
        profile = run.profile()
        self._jobs.record_benchmark(job.job_id, profile)
        if profile.verdict is BenchmarkVerdict.UNSUITABLE:
            return self._fail(job, InstallError.BENCHMARK_FAILED, run.sentence())
        return self._advance(job)

    # ------------------------------------------------------------------ internals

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


def _sentence(exc: LocalRuntimeError) -> str:
    """The runtime's own words as one line, bounded, so the owner reads why rather than a trace."""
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
