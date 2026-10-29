"""Read what this machine is, without installing, starting or asking anything (#773 §8.5).

The probe is deliberately timid. It reads only what the operating system already exposes — the
platform, the machine, the CPU count, total memory, free disk, and whether memory is currently
tight — and it never runs a shell, never writes, and never contacts a model. Every field degrades
to a documented "unknown" rather than failing the settings page: an owner may open the local card
on a machine that will not report its memory, and that must show as "cannot size a model here",
not as a broken page.

The snapshot id names the *machine*, not its current weather: it is derived from the fields that
say what this computer is (platform, machine, CPU count, physical memory, accelerator), so two
readings of the same machine agree. Free disk and memory pressure are deliberately outside it.
Both move by themselves on a running machine — a browser cache, a log, another download, another
app taking the memory — so an id built from them changes between drawing the chooser and pressing
the button, and every confirmation would be refused as "the machine changed". Disk is instead
re-checked against the chosen download's size at the moment of the choice, which is the check §8.5
actually asks for ("重新核对磁盘/兼容性"); pressure is read at every preflight and decides what may
be offered right now (§8.5 line 210). A machine that really changed — different memory, another
CPU, another platform — still gets a new id.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import sys
from pathlib import Path

from ppma.hyper_agent.ports.local_install import HardwareSnapshot

_UNKNOWN_MEMORY = 0
"""What the probe reports when the platform will not say. Filters every memory-hungry offer."""

_PRESSURE_NORMAL = "normal"
_PRESSURE_TIGHT = "tight"
_UNKNOWN_PRESSURE = "unknown"
"""The three answers to "is memory short right now"; ``unknown`` is a state, not a refusal."""

_RESERVE_FLOOR = 4 * 1024**3
"""The floor of the reserve §8.5 line 208 names: ``max(4 GiB, 25% of RAM)``."""


def _total_memory() -> int:
    """Physical memory in bytes, or ``0`` when this platform will not report it.

    ``sysconf`` answers on macOS and Linux, including Apple silicon; Windows is left at ``0`` on
    purpose rather than reaching for an API this build does not ship.
    """
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, OSError, ValueError):
        return _UNKNOWN_MEMORY


def _darwin_pressure() -> str:
    """The pressure level macOS keeps for itself: ``normal``, ``tight`` or ``unknown`` (line 206).

    One ``sysctl`` read through ``libc``, because this probe never runs a shell. The kernel reports
    the level it acts on — ``1`` normal, ``2`` warning, ``4`` critical — so "tight" is the machine's
    own judgement rather than a threshold invented here. A macOS too old to carry the key, an
    unexpected width, or a sandbox that denies the call answers ``unknown`` instead of the level
    this build would have guessed.
    """
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        name = b"kern.memorystatus_vm_pressure_level"
        size = ctypes.c_size_t(0)
        if libc.sysctlbyname(name, None, ctypes.byref(size), None, 0) != 0 or size.value != 4:
            return _UNKNOWN_PRESSURE
        value = ctypes.create_string_buffer(size.value)
        if libc.sysctlbyname(name, value, ctypes.byref(size), None, 0) != 0:
            return _UNKNOWN_PRESSURE
        level = int.from_bytes(value.raw[: size.value], "little")
    except (AttributeError, OSError, ValueError):
        return _UNKNOWN_PRESSURE
    if level == 1:
        return _PRESSURE_NORMAL
    if level in {2, 4}:
        return _PRESSURE_TIGHT
    return _UNKNOWN_PRESSURE


def _linux_pressure(memory: int) -> str:
    """Free memory against the reserve the handoff names: ``max(4 GiB, 25% of RAM)`` (line 208).

    ``MemAvailable`` is the kernel's own estimate of what a new workload could take without
    swapping, so comparing it with the reserve asks the question the reserve exists for: is the
    memory this machine keeps for everything else still there? A kernel too old to report the key,
    or a machine that did not say how much memory it has, answers ``unknown`` rather than guessing.
    """
    try:
        lines = Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
        available = next(line for line in lines if line.startswith("MemAvailable:"))
        free = int(available.split()[1]) * 1024
    except (OSError, ValueError, IndexError, StopIteration):
        return _UNKNOWN_PRESSURE
    if memory <= 0:
        return _UNKNOWN_PRESSURE
    return _PRESSURE_TIGHT if free < max(_RESERVE_FLOOR, memory // 4) else _PRESSURE_NORMAL


def _memory_pressure(memory: int) -> str:
    """Whether this machine is short of memory *right now* (§8.5 line 206, §20 B12).

    Pressure is weather, like free disk: it moves while the chooser is open, so it is read at every
    preflight and kept out of the snapshot id. ``unknown`` withholds nothing — a platform this build
    cannot ask keeps every answer its memory and disk allow, which is what it did before this field
    existed, so an unreadable pressure never reads as a reason to refuse a model.
    """
    if sys.platform == "darwin":
        return _darwin_pressure()
    if sys.platform.startswith("linux"):
        return _linux_pressure(memory)
    return _UNKNOWN_PRESSURE


def _free_disk(volume: Path | None) -> int:
    """Free bytes on the volume a model would be written to, or ``0`` if it cannot be read."""
    try:
        return int(shutil.disk_usage(volume or Path.home()).free)
    except OSError:
        return 0


def _accelerator(machine: str) -> str:
    """What the platform reports about acceleration — never what was measured to work."""
    if sys.platform == "darwin" and machine in {"arm64", "aarch64"}:
        return "apple-silicon"
    if sys.platform.startswith("linux") and Path("/dev/nvidia0").exists():
        return "cuda"
    return "cpu"


def _snapshot_id(fields: tuple[str, ...]) -> str:
    """A stable id for one machine, from the fields that identify it and not the ones that drift.

    Free disk and memory pressure are not among them: both are live quantities, re-read at every
    preflight, and folding either in here would make the id change between showing the chooser and
    confirming the choice.
    """
    digest = hashlib.sha256("\x1f".join(fields).encode("utf-8")).hexdigest()
    return digest[:16]


def probe(volume: Path | None = None) -> HardwareSnapshot:
    """One read-only reading of this machine.

    ``volume`` is the disk a model would be downloaded to (the app's data volume); ``None`` reads
    the user's home, which is where an install would land by default.
    """
    machine = platform.machine() or "unknown"
    accelerator = _accelerator(machine)
    memory = _total_memory()
    free = _free_disk(volume)
    cpu_count = max(1, os.cpu_count() or 1)
    return HardwareSnapshot(
        snapshot_id=_snapshot_id((sys.platform, machine, str(cpu_count), str(memory), accelerator)),
        platform=sys.platform,
        machine=machine,
        cpu_count=cpu_count,
        memory_bytes=memory,
        free_disk_bytes=free,
        accelerator=accelerator,
        memory_pressure=_memory_pressure(memory),
    )
