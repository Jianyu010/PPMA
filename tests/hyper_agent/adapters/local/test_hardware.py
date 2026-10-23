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
