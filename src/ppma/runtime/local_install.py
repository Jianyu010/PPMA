"""The managed-install job record and its state machine (#773 §8.4, §8.5).

An install is a background job, not a request: it prepares a runtime, downloads several gigabytes,
verifies a digest, starts a service and benchmarks it. That work has to survive a restart, a cancel
and a double click, so it is a small persisted record with a strict walk instead of a long-lived
future.

The walk is one step at a time — ``preparing_runtime``, ``downloading``, ``verifying``,
``starting``, ``benchmarking``, ``ready_unprofiled`` — because a phase is a claim: "verifying" says
the bytes are on disk, "ready_unprofiled" says the service answered a synthetic request. Skipping a
step would let the record claim work that never happened, and "100% downloaded" is not the same
claim as "can answer" (§8.4). ``paused``, ``cancelled`` and ``failed`` branch off the walk; only
``ready_unprofiled``, ``cancelled`` and ``failed`` end it.

A record found mid-walk when PPMA starts comes back ``paused`` with ``interrupted``: the old phase
is a memory of where the work stopped, never evidence that it is still running. Disk and process
reality win over the record, so the next step re-checks what is actually there instead of trusting
a flag (§8.4, §8.5).

One job at a time, one idempotency key per job: a second click with the same key answers the
existing job, so it cannot start a second download or a second service. This module decides the
bookkeeping only; downloading, launching and benchmarking are injected implementations, and
nothing here writes business memory.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ppma.hyper_agent.ports.local_benchmark import BenchmarkProfile
from ppma.hyper_agent.ports.local_install import (
    InstallError,
    InstallJob,
    InstallPhase,
    InstallRequest,
)
from ppma.hyper_agent.ports.local_process import ProcessHandle

WALK: tuple[InstallPhase, ...] = (
    InstallPhase.PREPARING_RUNTIME,
    InstallPhase.DOWNLOADING,
    InstallPhase.VERIFYING,
    InstallPhase.STARTING,
    InstallPhase.BENCHMARKING,
    InstallPhase.READY_UNPROFILED,
)
"""The phases a job steps through, in order; a job starts at the first one and may not skip."""

FINISHED = frozenset(
    {
        InstallPhase.READY_UNPROFILED,
        InstallPhase.REMOVED,
        InstallPhase.CANCELLED,
        InstallPhase.FAILED,
    }
)
"""Phases that end a job: nothing may change one afterwards, and a new job may start."""

_WALKING = frozenset(WALK[:-1])
"""Phases in which work is in flight: the job can still branch to paused, cancelled or failed."""

_INTERRUPTED = (
    "PPMA stopped while this step was running. Nothing is running now; the next step re-checks "
    "what is on disk."
)


class InstallJobs:
    """The install records of one PPMA: start, step, pause, resume, cancel, fail, and reload."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        new_id: Callable[[], str] = lambda: uuid4().hex,
    ) -> None:
        self._path = path
        self._clock = clock
        self._new_id = new_id
        self._lock = threading.Lock()
        self._jobs: dict[str, InstallJob] = {}
        self._load()

    # ------------------------------------------------------------------ reading

    def get(self, job_id: str) -> InstallJob | None:
        """One job, or ``None`` when this PPMA never had it."""
        with self._lock:
            return self._jobs.get(job_id)

    def jobs(self) -> tuple[InstallJob, ...]:
        """Every job this PPMA remembers, newest first, so the GUI can show the last attempt."""
        with self._lock:
            return tuple(sorted(self._jobs.values(), key=lambda job: job.created_at, reverse=True))

    def active(self) -> InstallJob | None:
        """The job currently in flight, if any; at most one."""
        with self._lock:
            return self._active()

    # ------------------------------------------------------------------ starting

    def start(self, request: InstallRequest) -> InstallJob:
        """Open a job for a chosen, pinned candidate — or answer the one this key already opened.

        Repeating a key never downloads twice. A different key while another job is in flight is
        refused rather than queued: two downloads would spend the owner's disk and bandwidth at
        once. A retry after a finished job is a new attempt and therefore needs a new key; the GUI
        owns that key, so the owner's click and the retry are the same single job.
        """
        if not request.digest.strip():
            raise ValueError("this candidate has no pinned digest, so it cannot be installed")
        with self._lock:
            existing = self._by_key(request.idempotency_key)
            if existing is not None:
                return existing
            running = self._active()
            if running is not None:
                raise ValueError("an install is already running; finish or cancel it first")
            now = self._clock()
            job = InstallJob(
                job_id=self._new_id(),
                idempotency_key=request.idempotency_key,
                catalog_id=request.catalog_id,
                model=request.model,
                digest=request.digest,
                snapshot_id=request.snapshot_id,
                catalog_revision=request.catalog_revision,
                install_volume=request.install_volume,
                phase=WALK[0],
                total_bytes=request.total_bytes,
                advertised_context_tokens=request.advertised_context_tokens,
                context_tokens=request.context_tokens,
                media=request.media,
                created_at=now,
                updated_at=now,
            )
            self._jobs[job.job_id] = job
            self._save()
            return job

    # ------------------------------------------------------------------ walking

    def advance(self, job_id: str) -> InstallJob:
        """Step to the next phase; the only way forward, so no phase is ever skipped."""
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            # The last phase of the walk is ``ready_unprofiled``, which ``_require_walking`` has
            # already refused, so this index is always inside the walk.
            return self._store(job.model_copy(update={"phase": WALK[WALK.index(job.phase) + 1]}))

    def progress(self, job_id: str, completed_bytes: int) -> InstallJob:
        """Record how many bytes are actually on disk now.

        A resume may report fewer bytes than the record held: the file on disk is the fact and the
        record follows it (§8.4), so this accepts a smaller number instead of defending a stale one.
        """
        if completed_bytes < 0:
            raise ValueError("downloaded bytes cannot be negative")
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            total = job.total_bytes
            if total is not None and completed_bytes > total:
                raise ValueError("downloaded bytes cannot exceed the size this job was opened for")
            return self._store(job.model_copy(update={"completed_bytes": completed_bytes}))

    def record_origin(self, job_id: str, already_present: bool | None) -> InstallJob:
        """Keep what the runtime held before this install pulled, so deletion has an owner.

        Written once, before the transfer, because afterwards the store looks the same either way.
        ``None`` records "could not tell" rather than "no": a later delete refuses an unknown
        origin, so a runtime that refused to list its models never turns into a deletion (§8.2).
        """
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            return self._store(job.model_copy(update={"already_present": already_present}))

    def record_runtime_version(self, job_id: str, version: str) -> InstallJob:
        """Keep which build of the runtime this install was verified against (§20 E04).

        ``version`` is the daemon's own answer, recorded while the install is still walking because
        that is the only moment this build asks for it. It is not a claim about today: an owner who
        upgrades the runtime in place keeps this record, so the profile names the build the install
        was proved against rather than whichever build happens to run later.
        """
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            return self._store(job.model_copy(update={"runtime_version": version}))

    def record_media_measured(self, job_id: str, media: tuple[str, ...]) -> InstallJob:
        """Keep what the runtime said this model reads, beside the catalog's claim (§20 R13).

        Written while the install walks, because the daemon only has the model to describe after
        the pull landed. A record with no measurement keeps the catalogued ``media`` and is read as
        "not known" rather than as a model that reads nothing, so an older daemon narrows nothing.
        """
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            return self._store(job.model_copy(update={"media_measured": media}))

    def record_window_measured(self, job_id: str, window: int) -> InstallJob:
        """Keep the window the runtime was actually serving, beside what PPMA asked for (§20 R13).

        ``context_tokens`` is a request: the number PPMA handed a launcher, or hoped an owner's
        daemon was started with. This is what the daemon reported it had loaded, read after the
        install's own synthetic calls had loaded the model, and the two differ whenever the request
        was not honoured. Kept as an observation rather than a claim, so an install the runtime
        would not describe keeps the requested window instead of losing it.
        """
        if window <= 0:
            raise ValueError("a measured window must be a positive token count")
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            return self._store(job.model_copy(update={"window_measured": window}))

    def record_context_room_measured(self, job_id: str, room: int) -> InstallJob:
        """Keep how many prompt tokens the runtime really took, beside its window (§20 R13).

        A window is what the daemon loaded; the room is what it charged for a prompt, and the second
        is smaller by a reserve nobody publishes — half, measured on this build's runtime. Recorded
        apart from ``window_measured`` so a record says both what the engine claimed and what it
        did, and so an install whose probe could not be read keeps the window it had rather than
        being written with a room nobody established.
        """
        if room <= 0:
            raise ValueError("a measured room must be a positive token count")
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            return self._store(job.model_copy(update={"context_room_measured": room}))

    def record_benchmark(self, job_id: str, profile: BenchmarkProfile) -> InstallJob:
        """Keep what the install test measured, and the one number the attach flow reports from it.

        Written as one record update so the profile and ``probe_seconds`` cannot disagree: the
        single latency the routing card quotes is the cold text check's own timing, and a job that
        cancelled mid-run records the checks that did run rather than a finished-looking profile.
        """
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            return self._store(
                job.model_copy(update={"profile": profile, "probe_seconds": profile.cold_seconds})
            )

    def record_managed(self, job_id: str, handle: ProcessHandle) -> InstallJob:
        """Keep the runtime process this job started, so a later stop knows what it may stop.

        Written before the service is asked whether it came up, because the process exists from the
        moment it is launched: a start that never answers still leaves a process behind, and the
        record has to name it or nobody can ever end it (D11, D12).

        This is the one write a finished job still accepts. A stop the owner asked for can land
        between the launch and this line, and the process is running either way; refusing the
        record would leave a runtime PPMA started with no way for anyone to name it again.
        """
        with self._lock:
            job = self._require(job_id)
            return self._store(job.model_copy(update={"managed": handle}))

    def forget_managed(self, job_id: str) -> InstallJob:
        """Drop the process record once that process is gone, so a reused pid is never stopped.

        A pid outlives its process and the system hands it out again; keeping the handle after a
        stop would leave a later ``ollama`` at that pid looking like the one PPMA launched (D11).
        It is the second write a finished job accepts, for the same reason as ``record_managed``.
        """
        with self._lock:
            job = self._require(job_id)
            return self._store(job.model_copy(update={"managed": None}))

    def managed_jobs(self) -> tuple[InstallJob, ...]:
        """Jobs that started a runtime PPMA may stop, newest first, at most one per endpoint."""
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda job: job.created_at, reverse=True)
            seen: set[str] = set()
            found: list[InstallJob] = []
            for job in jobs:
                handle = job.managed
                if handle is None or handle.endpoint in seen:
                    continue
                seen.add(handle.endpoint)
                found.append(job)
            return tuple(found)

    def pause(self, job_id: str) -> InstallJob:
        """Stop reading without claiming anything was deleted: the phase is kept to resume to."""
        with self._lock:
            job = self._require(job_id)
            self._require_walking(job)
            return self._store(
                job.model_copy(update={"phase": InstallPhase.PAUSED, "resume_phase": job.phase})
            )

    def resume(self, job_id: str) -> InstallJob:
        """Go back to the phase the job was paused in; the step itself re-checks the disk."""
        with self._lock:
            job = self._require(job_id)
            if job.phase is not InstallPhase.PAUSED or job.resume_phase is None:
                raise ValueError("only a paused install can be resumed")
            return self._store(
                job.model_copy(
                    update={
                        "phase": job.resume_phase,
                        "resume_phase": None,
                        "error": None,
                        "error_detail": None,
                    }
                )
            )

    def cancel(self, job_id: str) -> InstallJob:
        """End a job the owner stopped; what is already on disk is left for the next attempt."""
        with self._lock:
            job = self._require(job_id)
            if job.phase in FINISHED:
                raise ValueError("this install has already finished")
            return self._store(
                job.model_copy(
                    update={
                        "phase": InstallPhase.CANCELLED,
                        "resume_phase": None,
                        "error": InstallError.CANCELLED,
                        "error_detail": None,
                    }
                )
            )

    def mark_removed(self, job_id: str) -> InstallJob:
        """Record that this install's model was deleted, so the record stops offering it.

        Only a job that finished ready may be removed: there is nothing verified to delete before
        that, and a cancelled or failed job may hold bytes nobody proved are this model's. Keeping
        the record rather than dropping it is what lets the GUI explain where the space went, and
        what keeps ``already_present`` available if the owner installs the same tag again (§8.2).
        """
        with self._lock:
            job = self._require(job_id)
            if job.phase is not InstallPhase.READY_UNPROFILED:
                raise ValueError("only an install that finished ready can have its model removed")
            return self._store(
                job.model_copy(update={"phase": InstallPhase.REMOVED, "resume_phase": None})
            )

    def fail(self, job_id: str, error: InstallError, detail: str | None = None) -> InstallJob:
        """End a job on one bounded reason, with at most one sentence for the owner."""
        with self._lock:
            job = self._require(job_id)
            if job.phase in FINISHED:
                raise ValueError("this install has already finished")
            return self._store(
                job.model_copy(
                    update={
                        "phase": InstallPhase.FAILED,
                        "resume_phase": None,
                        "error": error,
                        "error_detail": detail,
                    }
                )
            )

    # ------------------------------------------------------------------ internals

    def _require(self, job_id: str) -> InstallJob:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"no install job {job_id}")
        return job

    def _require_walking(self, job: InstallJob) -> None:
        if job.phase in FINISHED:
            raise ValueError("this install has already finished")
        if job.phase is InstallPhase.PAUSED:
            raise ValueError("this install is paused; resume it first")

    def _active(self) -> InstallJob | None:
        for job in self._jobs.values():
            if job.phase not in FINISHED:
                return job
        return None

    def _by_key(self, key: str) -> InstallJob | None:
        for job in self._jobs.values():
            if job.idempotency_key == key:
                return job
        return None

    def _store(self, job: InstallJob) -> InstallJob:
        stored = job.model_copy(update={"updated_at": self._clock()})
        self._jobs[stored.job_id] = stored
        self._save()
        return stored

    def _load(self) -> None:
        """Read the record back, and distrust it: work in flight comes back paused, not running."""
        if self._path is None or not self._path.exists():
            return
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # An unreadable record is dropped rather than fatal: an install must never keep PPMA
            # from starting. The file is left alone until the next write replaces it.
            return
        entries = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            return
        for entry in entries:
            try:
                job = InstallJob.model_validate(entry)
            except ValueError:
                continue
            self._jobs[job.job_id] = self._interrupted(job)

    def _interrupted(self, job: InstallJob) -> InstallJob:
        if job.phase not in _WALKING:
            return job
        return job.model_copy(
            update={
                "phase": InstallPhase.PAUSED,
                "resume_phase": job.phase,
                "error": InstallError.INTERRUPTED,
                "error_detail": _INTERRUPTED,
                "updated_at": self._clock(),
            }
        )

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = {
            "version": 1,
            "jobs": [job.model_dump(mode="json") for job in self._jobs.values()],
        }
        fd, temporary = tempfile.mkstemp(prefix=".local-install-", dir=self._path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(payload, out, sort_keys=True, indent=2)
                out.write("\n")
                out.flush()
                os.fsync(out.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self._path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
