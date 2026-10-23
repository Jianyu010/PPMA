"""Read what this machine is, without installing, starting or asking anything (#773 §8.5).

The probe is deliberately timid. It reads only what the operating system already exposes — the
platform, the machine, the CPU count, total memory, free disk — and it never runs a shell, never
writes, and never contacts a model. Every field degrades to a documented "unknown" rather than
failing the settings page: an owner may open the local card on a machine that will not report its
memory, and that must show as "cannot size a model here", not as a broken page.

The snapshot id names the *machine*, not its current weather: it is derived from the fields that
say what this computer is (platform, machine, CPU count, physical memory, accelerator), so two
readings of the same machine agree. Free disk is deliberately outside it. Disk moves by itself on
a running machine — a browser cache, a log, another download — so an id built from it changes
between drawing the chooser and pressing the button, and every confirmation would be refused as
"the machine changed". Disk is instead re-checked against the chosen download's size at the moment
of the choice, which is the check §8.5 actually asks for ("重新核对磁盘/兼容性"); a machine that
really changed — different memory, another CPU, another platform — still gets a new id.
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


def _total_memory() -> int:
    """Physical memory in bytes, or ``0`` when this platform will not report it.

    ``sysconf`` answers on macOS and Linux, including Apple silicon; Windows is left at ``0`` on
    purpose rather than reaching for an API this build does not ship.
    """
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, OSError, ValueError):
        return _UNKNOWN_MEMORY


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

    Free disk is not one of them: it is a live quantity, re-read at every preflight, and folding it
    in here would make the id change between showing the chooser and confirming the choice.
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
    )
