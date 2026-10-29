"""#773 D3/D4: the machine the probe reads is the machine the chooser sizes.

The probe and the catalog are each tested on their own: ``test_hardware.py`` describes a machine,
``test_catalog.py`` hands a snapshot in. Nothing joined them, so a chooser that sized a machine by
some other figure than the one the probe reported — a separate VRAM pool on a CUDA box, a disk
total, a guess where the platform said nothing — would have passed both files.

The machines named here are read through the real probe with the operating-system boundary
patched, then handed to the real catalog, so these assertions are about one machine from one end to
the other (D3 asks for different operating systems, CPUs and accelerators; D4 asks that Apple's
unified memory be treated as the one pool it is).
"""

from __future__ import annotations

import os
import pathlib
import platform
import shutil
import sys
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from ppma.hyper_agent.adapters.local import catalog, hardware
from ppma.hyper_agent.ports.local_install import HardwareSnapshot

GIB = 1024**3

# The catalog's two figures that decide an offer, restated so a test says which byte it compares.
LIGHTEST_DOWNLOAD = 2_019_393_189
BALANCED_DOWNLOAD = 2_497_293_931


def _sysconf(memory: int, *, broken: bool = False) -> Callable[[str], int]:
    def read(name: str) -> int:
        if broken:
            raise OSError("not available")
        return 4096 if name == "SC_PAGE_SIZE" else memory // 4096

    return read


def _free(free: int) -> Callable[[object], SimpleNamespace]:
    def read(_path: object) -> SimpleNamespace:
        return SimpleNamespace(total=500 * GIB, used=500 * GIB - free, free=free)

    return read


def _machine(
    monkeypatch: pytest.MonkeyPatch,
    *,
    system: str,
    machine: str,
    memory: int,
    free: int,
    cuda: bool = False,
    broken_memory: bool = False,
    pressure: str = "normal",
) -> HardwareSnapshot:
    """One reading of a named machine: the probe, with only the operating system replaced.

    Pressure is pinned rather than read. These tests ask what a machine's memory and disk are worth;
    what the host happened to be doing while they ran is not part of the machine named here, and a
    busy laptop would narrow the offer and fail an assertion about sizing. The reading itself is
    exercised in ``test_hardware.py`` and its effect on the offer in ``test_catalog.py``.
    """
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    monkeypatch.setattr(os, "sysconf", _sysconf(memory, broken=broken_memory))
    monkeypatch.setattr(shutil, "disk_usage", _free(free))
    # This is a simulated healthy machine; real host pressure is tested separately.
    monkeypatch.setattr(hardware, "_memory_pressure", lambda _memory: "normal")
    monkeypatch.setattr(pathlib.Path, "exists", lambda self: cuda)
    monkeypatch.setattr(hardware, "_memory_pressure", lambda _memory: pressure)
    return hardware.probe()


def _offered(snapshot: HardwareSnapshot) -> list[str]:
    return [candidate.catalog_id for candidate in catalog.recommend(snapshot).candidates]


def test_an_apple_silicon_laptop_is_sized_by_the_pool_the_system_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D4: 16 GiB of unified memory is 16 GiB for a model, shared with everything else.

    It is not 16 GiB plus a graphics card's own memory, and it is not the disk. The assertion is
    that the figure the chooser sizes is the figure the system reported, and that the offers are
    exactly what 80% of that pool holds — which is the whole of the unified-memory decision.
    """
    snapshot = _machine(
        monkeypatch, system="darwin", machine="arm64", memory=16 * GIB, free=100 * GIB
    )
    assert snapshot.accelerator == "apple-silicon"
    assert snapshot.memory_bytes == 16 * GIB

    chosen = catalog.recommend(snapshot)
    assert [candidate.catalog_id for candidate in chosen.candidates] == [
        "llama32-3b",
        "qwen3-4b",
        "qwen3-8b",
    ]
    assert not chosen.api_only
    # Every offer fits the shared pool with headroom; the strongest is the one near the edge.
    assert all(
        candidate.memory_bytes <= snapshot.memory_bytes * catalog.MEMORY_HEADROOM
        for candidate in chosen.candidates
    )
    assert chosen.candidates[-1].memory_bytes == 9 * GIB


def test_a_cuda_box_is_offered_what_the_same_memory_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D3: another operating system, another CPU and an accelerator change nothing but the label.

    The catalog has no VRAM figure, and this is the assertion that says so: two machines reporting
    the same memory are offered the same models, so an accelerator cannot quietly enlarge — or
    shrink — what this build is willing to run. Eight gigabytes, not sixteen: at sixteen both
    machines are already offered the whole catalog, so an enlargement would have nowhere to show.
    """
    apple = _machine(monkeypatch, system="darwin", machine="arm64", memory=8 * GIB, free=100 * GIB)
    nvidia = _machine(
        monkeypatch,
        system="linux",
        machine="x86_64",
        memory=8 * GIB,
        free=100 * GIB,
        cuda=True,
    )
    assert nvidia.accelerator == "cuda"
    assert nvidia.machine == "x86_64"
    assert nvidia.memory_bytes == 8 * GIB
    assert _offered(nvidia) == _offered(apple) == ["llama32-3b", "qwen3-4b"]
    # Different machines, so a choice made against one is not confirmed against the other.
    assert nvidia.snapshot_id != apple.snapshot_id


def test_a_smaller_machine_is_offered_only_what_it_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D3's other half: the same code on 8 GiB drops the 9 GiB candidate rather than trimming it."""
    modest = _machine(monkeypatch, system="linux", machine="x86_64", memory=8 * GIB, free=100 * GIB)
    assert modest.accelerator == "cpu"
    assert modest.memory_bytes == 8 * GIB
    assert _offered(modest) == ["llama32-3b", "qwen3-4b"]


def test_a_machine_that_will_not_report_its_memory_offers_nothing_however_roomy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The probe's zero reaches the chooser as "cannot size", not as "plenty of disk, then"."""
    opaque = _machine(
        monkeypatch,
        system="win32",
        machine="AMD64",
        memory=32 * GIB,
        free=500 * GIB,
        broken_memory=True,
    )
    assert opaque.memory_bytes == 0
    assert opaque.free_disk_bytes == 500 * GIB
    chosen = catalog.recommend(opaque)
    assert chosen.candidates == ()
    assert chosen.api_only
    assert chosen.note is not None
    assert "does not report its memory" in chosen.note


def test_the_probes_free_disk_is_what_removes_a_candidate_too_large_to_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The disk half, as the probe reads it: room for the lightest model and not the next one."""
    roomy = _machine(
        monkeypatch,
        system="darwin",
        machine="arm64",
        memory=16 * GIB,
        free=BALANCED_DOWNLOAD - 1,
    )
    assert _offered(roomy) == ["llama32-3b"]

    monkeypatch.setattr(shutil, "disk_usage", _free(LIGHTEST_DOWNLOAD - 1))
    tight = hardware.probe()
    chosen = catalog.recommend(tight)
    assert chosen.candidates == ()
    assert chosen.api_only
    assert chosen.note is not None
    assert "free space and memory" in chosen.note
