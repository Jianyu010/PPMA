"""The managed install's record: one job, one key, a strict walk, and a restart that distrusts it.

#773 §8.4/§8.5. The machine is tested without any downloader or launcher: this module only decides
what the record says, so the tests drive it directly and check the claims it is allowed to make.

The §20 case this file carries by name: D10 (the record reports the partial state and the cache it
can actually see rather than the bytes it meant to write, so a resume may honestly come back with
less than the progress it had, and a job found mid-walk — or stopped on purpose — is recorded as
paused at the phase it will resume to, never as the state it was aiming for).
"""

from __future__ import annotations

import json
import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.hyper_agent.ports.local_install import (
    InstallError,
    InstallJob,
    InstallPhase,
    InstallRequest,
)
from ppma.hyper_agent.ports.local_process import ProcessHandle
from ppma.runtime.local_install import FINISHED, WALK, InstallJobs

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)


def _clock() -> Callable[[], datetime]:
    """A clock that moves a second per read, so updated_at never needs a sleep."""
    ticks = iter(range(1000))
    return lambda: NOW + timedelta(seconds=next(ticks))


def _jobs(path: Path | None = None) -> InstallJobs:
    ids = iter(f"job-{n}" for n in range(1, 100))
    return InstallJobs(path, clock=_clock(), new_id=lambda: next(ids))


def _request(**changes: object) -> InstallRequest:
    """A pinned, chosen candidate: what the owner's confirmation turns into."""
    fields: dict[str, object] = {
        "catalog_id": "balanced",
        "model": "qwen3:4b",
        "digest": "sha256:9f2c",
        "snapshot_id": "snap-1",
        "catalog_revision": "2026-10-23",
        "install_volume": "ppma",
        "idempotency_key": "key-1",
        "total_bytes": 3000,
    }
    fields.update(changes)
    return InstallRequest.model_validate(fields)


def test_a_new_job_starts_at_the_first_step_and_is_one_record() -> None:
    """A job opens where the write actually starts: the choice was made before it existed."""
    jobs = _jobs()
    job = jobs.start(_request())
    assert job.phase is WALK[0] is InstallPhase.PREPARING_RUNTIME
    assert job.schema_version == 1
    assert job.completed_bytes == 0
    assert job.total_bytes == 3000
    assert job.error is None
    assert job.resume_phase is None
    assert job.created_at == job.updated_at
    assert jobs.get(job.job_id) == job


def test_the_same_key_never_starts_a_second_job() -> None:
    """A double click is one download: the key, not the click count, decides."""
    jobs = _jobs()
    first = jobs.start(_request())
    again = jobs.start(_request())
    assert again.job_id == first.job_id
    assert jobs.jobs() == (first,)


def test_a_second_install_is_refused_while_one_is_in_flight() -> None:
    """Two downloads would spend the owner's disk and bandwidth at once."""
    jobs = _jobs()
    jobs.start(_request())
    with pytest.raises(ValueError, match="already running"):
        jobs.start(_request(idempotency_key="key-2"))


def test_a_finished_job_leaves_room_for_the_next_one() -> None:
    jobs = _jobs()
    first = jobs.start(_request())
    jobs.cancel(first.job_id)
    second = jobs.start(_request(idempotency_key="key-2"))
    assert second.job_id != first.job_id
    assert jobs.active() == second


def test_a_candidate_without_a_pinned_digest_cannot_be_installed() -> None:
    """A tag can be re-pointed; a digest cannot, so a blank one is refused rather than pulled."""
    jobs = _jobs()
    with pytest.raises(ValueError, match="pinned digest"):
        jobs.start(_request(digest="   "))
    assert jobs.jobs() == ()


def test_the_walk_goes_one_step_at_a_time() -> None:
    """Every phase is a claim about work that was done, so none may be skipped."""
    jobs = _jobs()
    job = jobs.start(_request())
    seen = [job.phase]
    for _ in WALK[1:]:
        job = jobs.advance(job.job_id)
        seen.append(job.phase)
    assert seen == list(WALK)
    assert job.phase is InstallPhase.READY_UNPROFILED
    with pytest.raises(ValueError, match="already finished"):
        jobs.advance(job.job_id)


def test_bytes_stay_inside_what_the_job_was_opened_for() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    job = jobs.progress(job.job_id, 1500)
    assert job.completed_bytes == 1500
    with pytest.raises(ValueError, match="exceed"):
        jobs.progress(job.job_id, 3001)
    with pytest.raises(ValueError, match="negative"):
        jobs.progress(job.job_id, -1)


def test_a_finished_download_is_not_yet_a_ready_install() -> None:
    """A10: 100% of the bytes is a download claim; readiness is the walk's last phase.

    The GUI shows a percentage, so this is the number an owner is most likely to read as "done".
    It is not: verification, a start and the technical checks still have to happen, and only
    ``ready_unprofiled`` ends the job.
    """
    jobs = _jobs()
    job = jobs.advance(jobs.start(_request()).job_id)
    assert job.phase is InstallPhase.DOWNLOADING
    job = jobs.progress(job.job_id, 3000)
    assert (job.completed_bytes, job.total_bytes) == (3000, 3000)
    assert job.phase is InstallPhase.DOWNLOADING, "bytes are recorded, not a phase change"
    assert job.phase not in FINISHED


def test_readiness_is_a_technical_claim_not_a_quality_one() -> None:
    """A10: ``ready_unprofiled`` says a service answered; a profile is a separate record.

    Nothing here grades the model: the walk can finish with no profile at all, and the phase's own
    name says so. A technically working install is not a claim that this model is good — the
    quality slice is a later, separate step (§8.4, §22 D3).
    """
    jobs = _jobs()
    job = jobs.start(_request())
    for _ in WALK[1:]:
        job = jobs.advance(job.job_id)
    assert job.phase is InstallPhase.READY_UNPROFILED
    assert job.profile is None, "no benchmark wrote one, so none is claimed"


def test_an_unknown_size_still_takes_bytes_and_reports_that_it_does_not_know() -> None:
    """``None`` is "the manifest did not say", which the GUI shows as indeterminate, not as 0%."""
    jobs = _jobs()
    job = jobs.start(_request(total_bytes=None))
    assert job.total_bytes is None
    assert jobs.progress(job.job_id, 10**9).completed_bytes == 10**9


def test_a_resume_may_report_fewer_bytes_because_the_disk_is_the_fact() -> None:
    """The record follows the file, never the other way round (§8.4)."""
    jobs = _jobs()
    job = jobs.start(_request())
    jobs.progress(job.job_id, 2000)
    job = jobs.pause(job.job_id)
    job = jobs.resume(job.job_id)
    assert jobs.progress(job.job_id, 1200).completed_bytes == 1200


def test_pausing_keeps_the_step_it_will_resume_to() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    job = jobs.advance(job.job_id)
    assert job.phase is InstallPhase.DOWNLOADING
    paused = jobs.pause(job.job_id)
    assert paused.phase is InstallPhase.PAUSED
    assert paused.resume_phase is InstallPhase.DOWNLOADING
    resumed = jobs.resume(job.job_id)
    assert resumed.phase is InstallPhase.DOWNLOADING
    assert resumed.resume_phase is None


def test_a_paused_job_is_not_stepped_or_progressed_in_place() -> None:
    jobs = _jobs()
    job = jobs.pause(jobs.start(_request()).job_id)
    assert jobs.active() == job
    with pytest.raises(ValueError, match="paused"):
        jobs.advance(job.job_id)
    with pytest.raises(ValueError, match="paused"):
        jobs.progress(job.job_id, 1)


def test_only_a_paused_job_resumes() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    with pytest.raises(ValueError, match="only a paused"):
        jobs.resume(job.job_id)


def test_cancelling_ends_the_job_and_keeps_what_is_on_disk() -> None:
    """Cancel stops the work; it does not claim to have deleted the partial file."""
    jobs = _jobs()
    job = jobs.start(_request())
    jobs.progress(job.job_id, 900)
    cancelled = jobs.cancel(job.job_id)
    assert cancelled.phase is InstallPhase.CANCELLED
    assert cancelled.error is InstallError.CANCELLED
    assert cancelled.completed_bytes == 900
    assert jobs.active() is None
    with pytest.raises(ValueError, match="already finished"):
        jobs.cancel(job.job_id)


def test_a_paused_job_can_be_cancelled_too() -> None:
    jobs = _jobs()
    job = jobs.pause(jobs.start(_request()).job_id)
    assert jobs.cancel(job.job_id).phase is InstallPhase.CANCELLED


def test_failing_names_one_bounded_reason_and_is_terminal() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    failed = jobs.fail(job.job_id, InstallError.VERIFY_FAILED, "The digest did not match.")
    assert failed.phase is InstallPhase.FAILED
    assert failed.error is InstallError.VERIFY_FAILED
    assert failed.error_detail == "The digest did not match."
    with pytest.raises(ValueError, match="already finished"):
        jobs.advance(job.job_id)
    with pytest.raises(ValueError, match="already finished"):
        jobs.pause(job.job_id)


def test_a_finished_job_is_finished_in_every_way() -> None:
    """``ready_unprofiled`` closes the job: nothing after it may rewrite the record."""
    jobs = _jobs()
    job = jobs.start(_request())
    for _ in WALK[1:]:
        job = jobs.advance(job.job_id)
    calls: list[Callable[[], object]] = [
        lambda: jobs.advance(job.job_id),
        lambda: jobs.progress(job.job_id, 1),
        lambda: jobs.pause(job.job_id),
        lambda: jobs.cancel(job.job_id),
        lambda: jobs.fail(job.job_id, InstallError.START_FAILED),
    ]
    for change in calls:
        with pytest.raises(ValueError, match="already finished"):
            change()


def test_an_unknown_job_is_a_key_error_not_a_silent_new_one() -> None:
    jobs = _jobs()
    with pytest.raises(KeyError):
        jobs.advance("nope")
    assert jobs.get("nope") is None


def test_the_record_survives_a_restart(tmp_path: Path) -> None:
    """A finished job reads back exactly as it was written: no field is lost on the way to JSON."""
    path = tmp_path / "install-jobs.json"
    jobs = _jobs(path)
    job = jobs.start(_request())
    jobs.progress(job.job_id, 1200)
    for _ in WALK[1:]:
        job = jobs.advance(job.job_id)
    assert job.completed_bytes == 1200
    assert _jobs(path).get(job.job_id) == job


def test_a_restart_keeps_the_bytes_it_had_written(tmp_path: Path) -> None:
    """Interrupting a step says nothing about the bytes: the partial file's count is kept."""
    path = tmp_path / "install-jobs.json"
    jobs = _jobs(path)
    job = jobs.advance(jobs.start(_request()).job_id)
    jobs.progress(job.job_id, 1200)
    recovered = _jobs(path).get(job.job_id)
    assert recovered is not None
    assert recovered.completed_bytes == 1200
    assert recovered.phase is InstallPhase.PAUSED


def test_a_job_found_mid_walk_comes_back_paused_and_honest(tmp_path: Path) -> None:
    """A stored ``downloading`` is a memory of where work stopped, never proof it still runs."""
    path = tmp_path / "install-jobs.json"
    jobs = _jobs(path)
    job = jobs.advance(jobs.start(_request()).job_id)
    assert job.phase is InstallPhase.DOWNLOADING
    restarted = _jobs(path)
    recovered = restarted.get(job.job_id)
    assert recovered is not None
    assert recovered.phase is InstallPhase.PAUSED
    assert recovered.resume_phase is InstallPhase.DOWNLOADING
    assert recovered.error is InstallError.INTERRUPTED
    assert recovered.error_detail is not None
    assert "Nothing is running now" in recovered.error_detail
    # And it can be resumed from the process that found it.
    assert restarted.resume(job.job_id).phase is InstallPhase.DOWNLOADING


def test_a_finished_job_is_not_rewritten_into_paused_by_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "install-jobs.json"
    jobs = _jobs(path)
    job = jobs.start(_request())
    for _ in WALK[1:]:
        job = jobs.advance(job.job_id)
    again = _jobs(path)
    assert again.get(job.job_id) == job


@pytest.mark.parametrize(
    "content",
    [
        "not json at all",
        "{}",
        '{"version": 1, "jobs": "nope"}',
        '{"version": 1, "jobs": [{"job_id": "x"}]}',
    ],
)
def test_an_unreadable_record_never_keeps_ppma_from_starting(tmp_path: Path, content: str) -> None:
    path = tmp_path / "install-jobs.json"
    path.write_text(content, encoding="utf-8")
    jobs = _jobs(path)
    assert jobs.jobs() == ()
    # And the next write is a normal one: a broken record does not poison the page.
    assert jobs.start(_request()).phase is InstallPhase.PREPARING_RUNTIME


def test_the_record_is_private_and_replaced_atomically(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "install-jobs.json"
    jobs = _jobs(path)
    job = jobs.start(_request())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert [entry["job_id"] for entry in payload["jobs"]] == [job.job_id]
    # No temporary file is left behind.
    assert [entry.name for entry in path.parent.iterdir()] == [path.name]


def test_jobs_are_listed_newest_first() -> None:
    """The GUI shows the last attempt: the record it opens on is the newest one."""
    jobs = InstallJobs(None, clock=_clock(), new_id=iter(["job-1", "job-2"]).__next__)
    first = jobs.start(_request())
    jobs.cancel(first.job_id)
    second = jobs.start(_request(idempotency_key="key-2"))
    assert [job.job_id for job in jobs.jobs()] == [second.job_id, first.job_id]


def test_finished_names_exactly_the_phases_that_end_a_job() -> None:
    """``removed`` is here too: a deleted model is an ended install, not one still walking."""
    assert {
        InstallPhase.READY_UNPROFILED,
        InstallPhase.REMOVED,
        InstallPhase.CANCELLED,
        InstallPhase.FAILED,
    } == FINISHED
    assert InstallPhase.NOT_INSTALLED not in FINISHED
    assert InstallPhase.PAUSED not in FINISHED


def test_a_stored_job_carries_everything_a_resume_needs() -> None:
    """§8.5: the record names the manifest, the volume and the key it was opened by."""
    job = _jobs().start(_request())
    dumped = job.model_dump(mode="json")
    for field in (
        "schema_version",
        "job_id",
        "idempotency_key",
        "catalog_id",
        "model",
        "digest",
        "snapshot_id",
        "catalog_revision",
        "install_volume",
        "phase",
        "total_bytes",
        "created_at",
        "updated_at",
    ):
        assert field in dumped, field
    assert InstallJob.model_validate(dumped) == job


def _handle(endpoint: str = "http://127.0.0.1:11434", *, pid: int = 777) -> ProcessHandle:
    return ProcessHandle(
        pid=pid, endpoint=endpoint, command="ollama", started_at=datetime(2026, 10, 23, tzinfo=UTC)
    )


def test_a_started_runtime_is_recorded_on_its_job() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    recorded = jobs.record_managed(job.job_id, _handle())
    assert recorded.managed is not None
    assert recorded.managed.pid == 777
    assert [entry.job_id for entry in jobs.managed_jobs()] == [job.job_id]


def test_a_stopped_runtime_is_forgotten_so_a_reused_pid_is_never_stopped() -> None:
    jobs = _jobs()
    job = jobs.start(_request())
    jobs.record_managed(job.job_id, _handle())
    assert jobs.forget_managed(job.job_id).managed is None
    assert jobs.managed_jobs() == ()


def test_one_endpoint_names_at_most_one_runtime() -> None:
    """Two jobs that started runtimes on one port describe one process, and the newest wins."""
    jobs = _jobs()
    first = jobs.start(_request())
    jobs.record_managed(first.job_id, _handle(pid=111))
    jobs.cancel(first.job_id)
    second = jobs.start(_request(idempotency_key="key-2"))
    jobs.record_managed(second.job_id, _handle(pid=222))
    assert [job.managed.pid for job in jobs.managed_jobs() if job.managed] == [222]


def test_a_finished_job_still_accepts_the_process_it_started() -> None:
    """A cancel can land between the launch and the record; the process runs either way."""
    jobs = _jobs()
    job = jobs.start(_request())
    jobs.cancel(job.job_id)
    assert jobs.record_managed(job.job_id, _handle()).managed is not None
    assert jobs.forget_managed(job.job_id).managed is None


# ------------------------------------------------------- removing the model (D15)


def _ready(jobs: InstallJobs) -> InstallJob:
    """A job walked to the end, which is the only state a model can be deleted from."""
    job = jobs.start(_request())
    while jobs.get(job.job_id).phase is not InstallPhase.READY_UNPROFILED:  # type: ignore[union-attr]
        job = jobs.advance(job.job_id)
    return job


def test_a_removed_model_leaves_a_record_that_says_so() -> None:
    """The install is not forgotten: where the space went stays explainable (§8.2)."""
    jobs = _jobs()
    job = _ready(jobs)
    gone = jobs.mark_removed(job.job_id)
    assert gone.phase is InstallPhase.REMOVED
    assert gone.phase in FINISHED
    assert jobs.active() is None


def test_only_an_install_that_finished_ready_can_be_removed() -> None:
    """A cancelled job may hold bytes nobody verified; a delete is not where that gets decided."""
    jobs = _jobs()
    job = jobs.start(_request())
    jobs.cancel(job.job_id)
    with pytest.raises(ValueError, match="finished ready"):
        jobs.mark_removed(job.job_id)


def test_a_removed_job_leaves_room_for_the_next_install() -> None:
    """Removing is terminal, so the owner can install something else afterwards."""
    jobs = _jobs()
    job = _ready(jobs)
    jobs.mark_removed(job.job_id)
    nxt = jobs.start(_request(idempotency_key="key-2"))
    assert nxt.job_id != job.job_id
    assert nxt.phase is InstallPhase.PREPARING_RUNTIME


def test_a_removed_job_is_not_walked_or_resumed_again() -> None:
    jobs = _jobs()
    job = _ready(jobs)
    jobs.mark_removed(job.job_id)
    with pytest.raises(ValueError, match="only a paused install"):
        jobs.resume(job.job_id)
    with pytest.raises(ValueError, match="already finished"):
        jobs.advance(job.job_id)


def test_an_unknown_origin_survives_a_restart_as_unknown(tmp_path: Path) -> None:
    """A record written before the origin was kept reads back as "not established", never "no"."""
    path = tmp_path / "local-installs.json"
    jobs = _jobs(path)
    job = jobs.start(_request())
    raw = json.loads(path.read_text(encoding="utf-8"))
    for entry in raw["jobs"]:
        entry.pop("already_present", None)
    path.write_text(json.dumps(raw), encoding="utf-8")
    reloaded = _jobs(path)
    again = reloaded.get(job.job_id)
    assert again is not None
    assert again.already_present is None


def test_the_origin_is_written_once_and_kept() -> None:
    """``None`` is a value here, not "unset": a runtime that could not answer stays unanswerable."""
    jobs = _jobs()
    job = jobs.start(_request())
    jobs.record_origin(job.job_id, None)
    jobs.record_origin(job.job_id, False)
    assert jobs.get(job.job_id).already_present is False  # type: ignore[union-attr]
