"""What the optional local deployment may be installed *as* (#773 §8.5): hardware, catalog, choice.

This is the read half of the install flow, and only the read half: it inspects the machine and
offers reviewed candidates. Nothing here downloads, starts a process, sends private context to a
model, or changes what an engine may see. Installing is a separate, skippable step; an owner who
never installs anything keeps an API-only install that answers exactly as before.

The numbers a candidate carries are *catalog estimates*, not measurements of this machine: a
download size from the publisher's manifest, a memory figure from the publisher's guidance, an
advertised context window. Advertised context is not the usable window, and a model file that
fits in free disk says nothing about whether it fits in memory. Until a candidate has been tried
on hardware like this one its evidence is ``unprofiled``, so the GUI offers a trial run instead of
a quality claim (§8.2, §13).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Tier = Literal["lightweight", "balanced", "stronger"]
"""The three sizes a chooser may offer; more than three options is not a choice (§8.2)."""

Evidence = Literal["unprofiled", "measured"]
"""Whether this build has latency/quality evidence for a candidate *on hardware like this*."""


class HardwareSnapshot(BaseModel):
    """One reading of the machine the app runs on, enough to filter a catalog.

    ``snapshot_id`` is derived from the fields, so two readings of an unchanged machine agree and
    a changed one gets a new id: a candidate chosen against one snapshot cannot silently be
    installed against another (§8.5, "重新核对磁盘/兼容性").
    """

    snapshot_id: str = Field(min_length=1)
    platform: str = Field(min_length=1)
    """``sys.platform``: ``darwin``, ``linux``, ``win32``."""
    machine: str = Field(min_length=1)
    """``platform.machine()``: ``arm64``, ``x86_64``, ``aarch64``, ..."""
    cpu_count: int = Field(ge=1)
    memory_bytes: int = Field(ge=0)
    """Total physical memory; ``0`` when the platform will not say, which filters out everything
    that needs a memory promise rather than guessing one."""
    free_disk_bytes: int = Field(ge=0)
    """Free space on the volume a model would be written to."""
    accelerator: Literal["apple-silicon", "cuda", "cpu", "unknown"]
    """What the platform *reports*, never what it was measured to do. ``unknown`` is honest and
    still allowed: it only withholds accelerator-specific candidates."""


class Candidate(BaseModel):
    """One reviewed model a chooser may offer, with what it would cost to try it."""

    catalog_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    """What the chooser calls it ("lightweight", "balanced", "stronger")."""
    model: str = Field(min_length=1)
    """The tag the runtime would pull, e.g. ``qwen3:4b``."""
    digest: str | None = None
    """The pinned manifest digest.

    ``None`` means this build has not resolved one yet, and an install must refuse the candidate
    rather than download an unpinned tag (#773 §8.4): a tag can be re-pointed, a digest cannot.
    """
    download_bytes: int = Field(ge=0)
    memory_bytes: int = Field(ge=0)
    """The publisher's memory guidance, not a measurement of this machine."""
    context_tokens: int = Field(ge=0)
    """The advertised window. Not the usable one: prompts, history and the answer share it."""
    tier: Tier
    evidence: Evidence = "unprofiled"
    reason: str = ""
    """Why this candidate was offered, in the owner's words; empty when the catalog set it."""


class CandidateList(BaseModel):
    """The chooser's whole answer: what the machine is, and what it may install.

    ``api_only`` says the install can stay on the API alone. It is not an error and not a
    temporary state: a machine that fits nothing gets a working API-only app and no nagging, and
    every ``note`` is explanatory rather than a demand to install something.
    """

    snapshot: HardwareSnapshot
    catalog_revision: str = Field(min_length=1)
    candidates: tuple[Candidate, ...] = ()
    api_only: bool = True
    note: str | None = None
    """One bounded sentence when nothing is offered, naming the reason without a stack trace."""
