"""The backup timer (#461): runs the job on its interval, records results, never cuts a run off."""

import asyncio
from datetime import UTC, datetime

import pytest

from ppma.runtime.timers.backup import BackupTimer
from ppma.storage.ports.backup import BackupReport

T0 = datetime(2026, 10, 17, 9, 0, tzinfo=UTC)


class Job:
    def __init__(self) -> None:
        self.runs = 0
        self.fail = False
        self.gate: asyncio.Event | None = None
        self.finished = 0

    async def current(self) -> BackupReport | None:
        return BackupReport(at=T0, outcome="ok", copy="copy-old", ppma_version="1")

    async def run_if_due(self) -> BackupReport | None:
        self.runs += 1
        if self.gate is not None:
            await self.gate.wait()
        self.finished += 1
        if self.fail:
            raise RuntimeError("disk full")
        return BackupReport(at=T0, outcome="ok", copy=f"copy-{self.runs}", ppma_version="1")


@pytest.mark.anyio
async def test_the_timer_runs_the_job_and_reports_it() -> None:
    job = Job()
    timer = BackupTimer(job, interval=0.01)
    timer.start()
    for _ in range(200):
        if job.runs >= 2:
            break
        await asyncio.sleep(0.01)
    await timer.stop()
    snapshot = timer.snapshot()
    assert job.runs >= 2
    assert snapshot["last"]["outcome"] == "ok"
    assert snapshot["last_ok_at"] == T0.isoformat()


@pytest.mark.anyio
async def test_a_failure_is_recorded_and_the_last_good_copy_kept() -> None:
    job = Job()
    timer = BackupTimer(job, interval=60)
    await timer.tick()
    job.fail = True
    report = await timer.tick()
    assert report is not None
    assert report.outcome == "failed"
    snapshot = timer.snapshot()
    assert snapshot["last"]["error"] == "RuntimeError: disk full"
    assert snapshot["last_ok_at"] == T0.isoformat()


@pytest.mark.anyio
async def test_stop_lets_a_running_backup_finish() -> None:
    job = Job()
    job.gate = asyncio.Event()
    timer = BackupTimer(job, interval=0.001)
    timer.start()
    while job.runs == 0:
        await asyncio.sleep(0.001)
    stopping = asyncio.create_task(timer.stop())
    await asyncio.sleep(0.01)
    assert not stopping.done()  # waits for the run in progress
    job.gate.set()
    await stopping
    assert job.finished == 1
    assert timer.snapshot()["last"]["copy"] == "copy-1"  # the finished run is recorded


def test_the_interval_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        BackupTimer(Job(), interval=0)
