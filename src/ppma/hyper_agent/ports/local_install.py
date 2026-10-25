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

The same distinction carries into the job record: an install finishes on a measured
:class:`~ppma.hyper_agent.ports.local_benchmark.BenchmarkProfile`, not on the download's percentage
or on the publisher's numbers, and the profile says which question each synthetic check answered.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from ppma.hyper_agent.ports.local_benchmark import BenchmarkProfile
from ppma.hyper_agent.ports.local_peak import KvShape, PeakEstimate
from ppma.hyper_agent.ports.local_process import ProcessHandle

Tier = Literal["lightweight", "balanced", "stronger"]
"""The three sizes a chooser may offer; more than three options is not a choice (§8.2)."""

Evidence = Literal["unprofiled", "measured"]
"""Whether this build has latency/quality evidence for a candidate *on hardware like this*."""


class HardwareSnapshot(BaseModel):
    """One reading of the machine the app runs on, enough to filter a catalog.

    ``snapshot_id`` names the machine, not its current weather: it is derived from the identity
    fields (platform, machine, CPU count, memory, accelerator), so two readings of an unchanged
    machine agree and a real change gets a new id. Free disk and memory pressure are outside it —
    both move on their own while the chooser is open — and are read at the moment they are used
    instead: disk against the chosen download (§8.5, "重新核对磁盘/兼容性"), pressure against what
    may be offered right now (§8.5 line 210).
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
    """Free space on the volume a model would be written to; ``0`` when it could not be read.

    ``0`` is the unreadable sentinel, not a full disk: the probe answers it rather than raising when
    ``disk_usage`` refuses the volume (not mounted, denied by a sandbox), and no real volume reports
    exactly zero bytes free (§8.5's 安装卷剩余空间). A reader must therefore say the space could not
    be read, rather than that there is none, because the second is a claim about the machine that
    nothing measured."""
    accelerator: Literal["apple-silicon", "cuda", "cpu", "unknown"]
    """What the platform *reports*, never what it was measured to do. ``unknown`` is honest and
    still allowed: it only withholds accelerator-specific candidates."""
    memory_pressure: Literal["normal", "tight", "unknown"] = "unknown"
    """Whether memory is short *right now*, which is weather rather than identity (§8.5 line 206).

    ``tight`` is the machine's own judgement where the platform gives one (macOS's pressure level)
    or free memory below the reserve §8.5 line 208 names; ``unknown`` is what a platform this build
    cannot ask reports, and it withholds nothing. Defaulting to ``unknown`` keeps every reading
    written before this field existed — and every caller that only names a machine — behaving
    exactly as it did.
    """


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
    media: tuple[str, ...] | None = None
    """The media classes this reviewed model reads, or ``None`` when the catalog does not say.

    The same classes :func:`ppma.hyper_agent.adapters.agents._media.media_class` names for a
    request (``text``, ``image``, ``pdf``), so the two can be compared without a translation table.
    It is a claim about the model, not a measurement of this machine, and ``None`` is "not known"
    rather than "reads nothing": an attach, a model the owner already held and an older record all
    answer ``None``, and the router must never read that as a refusal (§20 R13).
    """
    tier: Tier
    evidence: Evidence = "unprofiled"
    reason: str = ""
    """Why this candidate was offered, in the owner's words; empty when the catalog set it."""
    kv: KvShape | None = None
    """The attention geometry one token of context is priced with, or ``None`` when not known.

    It comes from the model's own metadata, and ``KvShape.source`` says which. ``None`` keeps the
    publisher's ``memory_bytes`` in charge rather than guessing a shape (D05).
    """
    trial_peak: PeakEstimate | None = None
    """What a trial at :data:`~ppma.hyper_agent.ports.local_peak.TRIAL_CONTEXT_TOKENS` costs.

    Filled by the chooser, not by the catalog table: it depends on the window and the concurrency
    the trial would use, which are the chooser's to name. ``None`` when the geometry is unknown, so
    the GUI says nothing rather than showing a number built on nothing (D05).
    """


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


class InstallPhase(StrEnum):
    """Where a managed install is, from the choice to a technically working service (§8.4).

    ``inspecting`` and ``awaiting_selection`` belong to the read-only candidate flow that already
    answers ``GET /_local/routing/local/candidates``: by the time a job exists the owner has chosen,
    so a job walks ``preparing_runtime`` onward. ``paused``, ``cancelled`` and ``failed`` are
    branches off that walk; only ``ready_unprofiled``, ``cancelled`` and ``failed`` are terminal.

    ``removed`` is the one terminal phase a finished job can still reach: the owner asked for
    the model to be deleted, and the record says so rather than forgetting the install ever
    happened (§8.2).
    """

    NOT_INSTALLED = "not_installed"
    INSPECTING = "inspecting"
    AWAITING_SELECTION = "awaiting_selection"
    PREPARING_RUNTIME = "preparing_runtime"
    DOWNLOADING = "downloading"
    VERIFYING = "verifying"
    STARTING = "starting"
    BENCHMARKING = "benchmarking"
    READY_UNPROFILED = "ready_unprofiled"
    REMOVED = "removed"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    FAILED = "failed"


class InstallError(StrEnum):
    """A bounded reason an install stopped, so a failure is one code rather than a stack trace.

    ``interrupted`` is what a job becomes when PPMA stopped while it was running: the record says
    what is known (nothing is running now) and never claims the old step is still alive.
    """

    DIGEST_UNRESOLVED = "digest-unresolved"
    SNAPSHOT_STALE = "snapshot-stale"
    DISK_SPACE = "disk-space"
    DOWNLOAD_FAILED = "download-failed"
    VERIFY_FAILED = "verify-failed"
    RUNTIME_MISSING = "runtime-missing"
    START_FAILED = "start-failed"
    BENCHMARK_FAILED = "benchmark-failed"
    UNSUPPORTED_PLATFORM = "unsupported-platform"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class InstallStart(BaseModel):
    """What the owner's confirmation sends: which reviewed candidate, chosen against which reading.

    It names no tag, digest, size or volume. Those come from this build's catalog and this PPMA's
    own data directory, so a request cannot open a download that was never reviewed, and the volume
    a model lands on is not something a browser can choose (§8.3).
    """

    catalog_id: str = Field(min_length=1)
    snapshot_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    """The GUI's key for this one confirmation, so a double click answers the same job."""


class InstallRequest(BaseModel):
    """What the owner's confirmation asks for: one reviewed candidate, pinned, on one volume.

    ``digest`` is required and never resolved here: an install refuses a candidate without a pinned
    manifest rather than pulling a tag that can be re-pointed (§8.4). ``idempotency_key`` comes from
    the caller, so a double click with the same key cannot start a second download.
    """

    catalog_id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    digest: str = Field(min_length=1)
    snapshot_id: str = Field(min_length=1)
    catalog_revision: str = Field(min_length=1)
    install_volume: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    total_bytes: int | None = Field(default=None, ge=0)
    """What the publisher's manifest says the download is; ``None`` when it is unknown, which the
    GUI must show as indeterminate progress rather than as 0%."""
    advertised_context_tokens: int | None = Field(default=None, ge=0)
    """The window the candidate advertises, kept on the record so the long-input check can be
    reported against it. Advertised is not usable: PPMA checks a bounded input of its own, and the
    profile says how many tokens that was (§8.3)."""
    context_tokens: int | None = Field(default=None, ge=1024, le=131072)
    """The window PPMA wants the runtime to run with, when it starts one.

    Advertised is what the model claims; this is what is asked for. A runtime left on its own
    default reads less than the catalog says, and a prompt past the real window is cut by the
    daemon without an error — the answer still looks like an answer (§20 R13). ``None`` says the
    caller does not own the window, which is the only honest position when PPMA starts nothing.
    """
    media: tuple[str, ...] | None = None
    """The media classes the chosen candidate reads, copied from the reviewed catalog.

    ``None`` when the catalog does not say, which the router reads as "not known" (§20 R13).
    """


class InstallJob(BaseModel):
    """One managed install's persisted record (§8.5): enough to resume it or explain it.

    Bytes are what was actually written, so "100% downloaded" is never the same claim as "ready":
    ``ready_unprofiled`` is only reached after verification, a start and a technical benchmark. A
    job is control-plane state and is never written into business memory.
    """

    schema_version: int = 1
    job_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    catalog_id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    digest: str = Field(min_length=1)
    snapshot_id: str = Field(min_length=1)
    catalog_revision: str = Field(min_length=1)
    install_volume: str = Field(min_length=1)
    phase: InstallPhase
    resume_phase: InstallPhase | None = None
    """Where a paused job goes back to; ``None`` unless ``phase`` is ``paused``."""
    completed_bytes: int = Field(default=0, ge=0)
    total_bytes: int | None = Field(default=None, ge=0)
    advertised_context_tokens: int | None = Field(default=None, ge=0)
    """What the publisher claims the model can read; copied from the choice, never measured here."""
    context_tokens: int | None = Field(default=None, ge=1024, le=131072)
    """The window this install asked the runtime to run with, so a restart asks for the same one.

    Copied from the request rather than re-derived: a restart that quietly re-read the catalog
    could hand the same model a different window than the one the install was verified against
    (§8.4, §20 R13).
    """
    media: tuple[str, ...] | None = None
    """The media classes this install's model reads, copied from the choice; ``None``: not known.

    Kept on the record for the same reason as the window: the routing rule reads the model's own
    claim rather than whatever the catalog says today, and a record that names no classes is
    silent rather than restrictive (§20 R13).
    """
    media_measured: tuple[str, ...] | None = None
    """What the runtime said this model reads, asked once while the install walked (§20 R13).

    The catalogued ``media`` above is a claim PPMA wrote by hand; this is the daemon describing the
    bytes it actually holds, in PPMA's own media vocabulary. It wins when present, because a
    measurement beats a label — a vision model the catalog lists as text-only was being refused a
    picture it could have read, and a text-only model listed as vision was being sent one. ``None``
    is "the runtime did not say" (an older daemon, or one that would not describe the model), and
    the catalogued claim then stands: unknown never narrows what a model may be sent.
    """
    window_measured: int | None = Field(default=None, ge=1)
    """The window the runtime reported it was serving this model with (§20 R13).

    Measured once, after the install's own synthetic calls had loaded the model, because a window
    belongs to a load rather than to the weights: ``context_tokens`` above is what PPMA *asked* the
    daemon to run with, and a daemon that ignored the request — or one the owner had already
    started — serves something else. The router holds an ask against this number when it is known,
    so a 6K request is not handed to an engine reading 2K and answered in half (§12).

    ``None`` is "not measured": no answer from the daemon, an older record, or a runtime that only
    describes what it is serving and no longer had this model loaded. It is never "zero", and a
    caller keeps the requested ``context_tokens`` when it is absent.
    """
    context_room_measured: int | None = Field(default=None, ge=1)
    """How many tokens of prompt the runtime really accepts once the window is set aside (R13).

    Kept apart from ``window_measured`` because the two are different facts and only one of them is
    published anywhere: the window is what the daemon says it loaded, and the room is what it turned
    out to charge for a prompt — measured on this build's runtime at 2050 prompt tokens behind a
    4096 window and 4098 behind an 8192 one, with everything above it cut in the middle and answered
    as if nothing had been lost. The router holds an ask against this number when it is known, since
    it is the number the engine actually enforces.

    ``None`` is "not established", never "zero": no synthetic probe could be read, the model was
    loaded with a *larger* window than the install was verified against (so nothing was cut), or the
    record predates this field. A caller then falls back to the window, which is what it had before.
    """
    runtime_version: str | None = None
    """The serving runtime's own version at the moment this install probed it; ``None``: not known.

    Recorded from the runtime's answer rather than from the catalog, because it is the daemon that
    runs the weights, not the model: two installs of the same pinned bytes under different runtime
    builds are two serving environments, and §20 E04 wants the old profile no longer inherited when
    that changes. ``None`` is "not established" — a record written before this was added, or a
    runtime that would not say — and it is never filled in from the version this PPMA happens to
    run today (§18.3 line 513: a version nobody knows is not published as a known one).
    """
    probe_seconds: float | None = Field(default=None, ge=0.0)
    """How long the first synthetic answer took, once one has been asked; ``None`` before that.

    It is a latency observation, not a grade: a profile may later weigh it, and nothing reads it as
    "fast therefore good" (§8.4). It is the cold text check's own number, written by the same call
    that writes ``profile``, so the two can never disagree.
    """
    profile: BenchmarkProfile | None = None
    """The whole install test once it has run: every check, both timings and the memory reading.

    ``None`` until ``benchmarking`` has asked anything, which is also what a job cancelled earlier
    reports: no profile is better than a profile that describes checks nobody ran (§8.4, D13).
    """
    already_present: bool | None = None
    """Whether the pinned bytes were in the runtime *before* this install asked for them.

    A pull cannot tell "downloaded" from "already had it", and the two differ for deletion: a
    model the owner already held is theirs, so removing it would delete their copy rather than
    something PPMA installed (§8.2, D12). The question is asked once, before the pull.

    ``None`` is "not established": a record written before this was recorded, or a runtime that
    would not answer. It is never read as "no", because only a positive "PPMA put these bytes
    here" may lead to a deletion, and a guess is not evidence (§8.4, D15).
    """

    managed: ProcessHandle | None = None
    """The runtime process this install started, when it had to start one.

    ``None`` is the common case and says PPMA started nothing: a runtime the owner already runs is
    reused and an attached service is only ever read. When it is set, this is the only process PPMA
    may stop, and the record carries what is needed to recognise it later rather than trusting a
    pid the operating system may have reused (§8.4, D11, D12).
    """
    error: InstallError | None = None
    error_detail: str | None = None
    """One bounded sentence for the owner; never a stack trace and never a prompt or an answer."""
    created_at: datetime
    updated_at: datetime
