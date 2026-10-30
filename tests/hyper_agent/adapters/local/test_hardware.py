"""#773 D1: reading the machine without installing, starting or asking anything.

The probe is patched at the operating-system boundary, so these assertions describe a named machine
instead of whatever box runs the suite.
"""

from __future__ import annotations

import os
import pathlib
import platform
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from ppma.hyper_agent.adapters.local import hardware

GIB = 1024**3


def _sysconf(memory: int, *, broken: bool = False) -> Callable[[str], int]:
    def read(name: str) -> int:
        if broken:
            raise OSError("not available")
        return 4096 if name == "SC_PAGE_SIZE" else memory // 4096

    return read


def test_the_probe_reads_the_machine_it_runs_on() -> None:
    snapshot = hardware.probe()
    assert snapshot.platform == sys.platform
    assert snapshot.machine
    assert snapshot.cpu_count >= 1
    assert snapshot.memory_bytes >= 0
    assert snapshot.free_disk_bytes >= 0
    assert snapshot.snapshot_id


def test_an_unchanged_machine_reads_the_same_snapshot_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "sysconf", _sysconf(16 * GIB))
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setattr(shutil, "disk_usage", _free(100 * GIB))
    first, second = hardware.probe(), hardware.probe()
    assert first.snapshot_id == second.snapshot_id
    assert first == second


def test_free_disk_moving_alone_does_not_read_as_a_changed_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disk moves by itself while a chooser is open; that must not invalidate the choice.

    Measured on this machine: two reads seconds apart differed by megabytes because a browser was
    writing. An id that folds disk in makes every confirmation fail with "the machine changed".
    """
    monkeypatch.setattr(os, "sysconf", _sysconf(16 * GIB))
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setattr(shutil, "disk_usage", _free(100 * GIB))
    before = hardware.probe()
    monkeypatch.setattr(shutil, "disk_usage", _free(99 * GIB))
    after = hardware.probe()
    assert after.free_disk_bytes != before.free_disk_bytes
    assert after.snapshot_id == before.snapshot_id


def test_a_changed_machine_reads_a_new_snapshot_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "sysconf", _sysconf(16 * GIB))
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    before = hardware.probe()
    monkeypatch.setattr(os, "sysconf", _sysconf(8 * GIB))
    assert hardware.probe().snapshot_id != before.snapshot_id


def test_memory_is_zero_rather_than_a_guess_when_the_platform_will_not_say(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "sysconf", _sysconf(0, broken=True))
    assert hardware.probe().memory_bytes == 0


def test_windows_asks_the_kernel_for_physical_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2113: ``os.sysconf`` does not exist on Windows, so the count used to read as unknown.

    That was not incidental: the per-request window fell back to the smallest answer for a machine
    that may have 32 GB, and every Windows install ran its local model at 4K and refused background
    work the box could have done. The count is now read from the kernel, and a Windows that will
    not answer says "not known" rather than "no memory".
    """
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(hardware, "_windows_memory", lambda: 32 * GIB)
    assert hardware.total_memory() == 32 * GIB

    monkeypatch.setattr(hardware, "_windows_memory", lambda: None)
    assert hardware.total_memory() is None


def test_free_disk_is_zero_rather_than_an_exception_when_the_volume_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_path: object) -> object:
        raise OSError("no such volume")

    monkeypatch.setattr(shutil, "disk_usage", refuse)
    assert hardware.probe().free_disk_bytes == 0


def test_the_probe_never_fails_on_a_machine_it_cannot_describe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Opening the local card on an undescribable machine shows a state, not a broken page."""
    monkeypatch.setattr(os, "sysconf", _sysconf(0, broken=True))
    monkeypatch.setattr(shutil, "disk_usage", _refuse)
    snapshot = hardware.probe()
    assert snapshot.memory_bytes == 0
    assert snapshot.free_disk_bytes == 0
    assert snapshot.snapshot_id


def _free(free: int) -> Callable[[object], SimpleNamespace]:
    """A disk reading with fixed free space, so a test states the machine instead of reading it."""

    def read(_path: object) -> SimpleNamespace:
        return SimpleNamespace(total=500 * GIB, used=500 * GIB - free, free=free)

    return read


def _refuse(_path: object) -> object:
    raise OSError("no such volume")


def test_apple_silicon_is_read_from_the_platform_and_the_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert hardware._accelerator("arm64") == "apple-silicon"
    assert hardware._accelerator("x86_64") == "cpu"


def test_a_cuda_device_is_read_from_the_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(pathlib.Path, "exists", lambda self: True)
    assert hardware._accelerator("x86_64") == "cuda"


def test_an_unknown_platform_reports_the_central_processor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "sunos5")
    assert hardware._accelerator("sparc") == "cpu"


def test_the_probe_accepts_the_volume_a_model_would_land_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Path | None] = []

    def record(path: Path | None) -> object:
        seen.append(path)
        return type("Usage", (), {"free": 1234})()

    monkeypatch.setattr(shutil, "disk_usage", record)
    assert hardware.probe(volume=Path("/models")).free_disk_bytes == 1234
    assert seen == [Path("/models")]


def test_the_pressure_reading_is_one_of_the_three_words() -> None:
    """The probe answers "normal", "tight" or "unknown", never a fourth state or an exception."""
    assert hardware.probe().memory_pressure in {"normal", "tight", "unknown"}


def test_pressure_moving_alone_does_not_read_as_a_changed_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pressure is weather, like free disk: another app taking memory is not another machine.

    Folding it into the id would refuse a confirmation as "the machine changed" because the owner
    started a build in another window while the chooser was open.
    """
    monkeypatch.setattr(os, "sysconf", _sysconf(16 * GIB))
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setattr(shutil, "disk_usage", _free(100 * GIB))
    monkeypatch.setattr(hardware, "_memory_pressure", lambda _memory: "normal")
    before = hardware.probe()
    monkeypatch.setattr(hardware, "_memory_pressure", lambda _memory: "tight")
    after = hardware.probe()
    assert (before.memory_pressure, after.memory_pressure) == ("normal", "tight")
    assert after.snapshot_id == before.snapshot_id


def test_an_unknown_platform_reports_an_unknown_pressure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows and anything else this build does not read say so instead of guessing a level."""
    monkeypatch.setattr(sys, "platform", "win32")
    assert hardware._memory_pressure(16 * GIB) == "unknown"


def _meminfo(monkeypatch: pytest.MonkeyPatch, available: int | None) -> None:
    lines = ["MemTotal:       16777216 kB", "MemFree:         1048576 kB"]
    if available is not None:
        lines.append(f"MemAvailable:   {available // 1024} kB")

    def read(self: Path, *_args: object, **_kwargs: object) -> str:
        return "\n".join(lines)

    monkeypatch.setattr(Path, "read_text", read)


def test_linux_pressure_is_free_memory_below_the_documented_reserve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§8.5 line 208's reserve, ``max(4 GiB, 25% of RAM)``, is the line between the two answers.

    A 16 GiB machine reserves 4 GiB, so 3 GiB free is tight and 5 GiB free is normal; the floor is
    what keeps a small machine from calling 1 GiB free "normal" because a quarter of 2 GiB is 512
    MiB.
    """
    _meminfo(monkeypatch, available=3 * GIB)
    assert hardware._linux_pressure(16 * GIB) == "tight"
    _meminfo(monkeypatch, available=5 * GIB)
    assert hardware._linux_pressure(16 * GIB) == "normal"
    _meminfo(monkeypatch, available=3 * GIB)
    assert hardware._linux_pressure(2 * GIB) == "tight"


def test_linux_without_an_available_figure_is_unknown_rather_than_assumed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A kernel too old for ``MemAvailable`` is a platform it cannot ask, not a tight one."""
    _meminfo(monkeypatch, available=None)
    assert hardware._linux_pressure(16 * GIB) == "unknown"
    _meminfo(monkeypatch, available=8 * GIB)
    assert hardware._linux_pressure(0) == "unknown"
