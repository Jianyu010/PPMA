"""Read what this machine is, without installing, starting or asking anything (#773 §8.5).

The probe is deliberately timid. It reads only what the operating system already exposes — the
platform, the machine, the CPU count, total memory, free disk — and it never runs a shell, never
writes, and never contacts a model. Every field degrades to a documented "unknown" rather than
failing the settings page: an owner may open the local card on a machine that will not report its
memory, and that must show as "cannot size a model here", not as a broken page.

The snapshot id is derived from the reading, so re-reading an unchanged machine is stable and a
changed machine (freed disk, a different volume) gets a new id. That is what lets an install
refuse a choice made against a snapshot that no longer holds (§8.5).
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
    """A stable id for one reading of the machine."""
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
        snapshot_id=_snapshot_id(
            (sys.platform, machine, str(cpu_count), str(memory), str(free), accelerator)
        ),
        platform=sys.platform,
        machine=machine,
        cpu_count=cpu_count,
        memory_bytes=memory,
        free_disk_bytes=free,
        accelerator=accelerator,
    )
