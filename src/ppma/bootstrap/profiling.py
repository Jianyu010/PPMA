"""The installation switch behind the internal profiler (#1530 §12): preference and generation.

:class:`ProfilingController` owns the saved preference (``profiling.json``), the writer and the
collection generation, and implements ``ProfilerControl`` for the thin local routes. It is built
per app instance by the composition root, so a fake app in a test never shares a preference or a
file with the real installation.

Three details are deliberate. The preference is its own file, so an engine-configuration update
(``engines.json``) never rewrites the profiler switch. Every disk operation runs in a worker
thread — :meth:`status` reads in-memory fields only — so a control call cannot block the event
loop and a GUI refresh can never start collection. And a toggle publishes a new generation before
anything is written for it, so usage that arrives late from an older generation is dropped rather
than added to a new trace.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

from ppma.bootstrap.profile_collector import ProfileCollector
from ppma.bootstrap.profile_writer import ProfileWriter
from ppma.common.profiling import (
    Profiler,
    ProfileStatus,
    ProfilingWiring,
    UsageObservation,
    UsageSource,
)
from ppma.hyper_agent.adapters.agents.llm_client import ProviderUsage, UsageObserver
from ppma_contracts.ids import new_ulid

__all__ = ["SETTINGS_SCHEMA_VERSION", "ProfilingController", "provider_observer"]

SETTINGS_SCHEMA_VERSION: Final = 1
"""The preference file: ``schema_version``, ``revision`` and ``enabled``, nothing else."""


class _WriterStuck(Exception):
    """A writer whose ``stop`` began and whose thread still has not left (F32).

    Only one writer may hold the log, so a start that finds the old one in this state must refuse
    rather than open a second one on the same path.
    """


class ProfilingController:
    """The installation switch: preference, writer, generation and the effective status."""

    def __init__(
        self,
        *,
        settings_path: Path,
        log_path: Path,
        collector: ProfileCollector | None = None,
        new_id: Callable[[], str] = new_ulid,
        scratch: TemporaryDirectory[str] | None = None,
    ) -> None:
        self._settings_path = settings_path
        self._log_path = log_path
        self._collector = collector or ProfileCollector(run_id=new_id(), new_id=new_id)
        self._toggle = threading.Lock()
        self._revision = 0
        self._requested = False
        self._writer: ProfileWriter | None = None
        self._error: str | None = None
        self._scratch = scratch
        """A throwaway directory this switch owns when the build had no data directory."""

    # ------------------------------------------------------------------ host lifecycle

    @property
    def profiler(self) -> Profiler:
        """The port object the composition root injects into components and adapters."""
        return self._collector

    @property
    def collector(self) -> ProfileCollector:
        return self._collector

    @property
    def log_path(self) -> Path:
        return self._log_path

    @property
    def settings_path(self) -> Path:
        """The preference file written beside ``engines.json``; never the engine settings itself."""
        return self._settings_path

    async def start(self) -> None:
        """Load the saved preference and, when it asks for collection, start the writer."""
        await asyncio.to_thread(self._start_sync)

    def _start_sync(self) -> None:
        # The writer section runs under the same lock as a toggle or a shutdown: ``start`` may
        # stop and replace a writer, and two of those at once would put two threads on one log or
        # leave a stopped one installed — the interleaving F32 exists to prevent (#1758 F2).
        # Unlike ``_set_enabled_sync`` and ``shutdown``, this holds the lock over no ``status()``
        # call, so it cannot deadlock on the non-reentrant lock.
        with self._toggle:
            revision, requested, error = _read_settings(self._settings_path)
            self._revision = revision
            self._requested = requested
            if error is not None:
                # A corrupt preference is not "off": say so instead of collecting nothing.
                self._error = error
                return
            if not requested:
                return
            # A second start() while collection is already on keeps the writer it has: opening a
            # second one would leak a thread and a descriptor on the same log, and would strand
            # the records the first one still holds (F17).
            try:
                writer = self._reusable_writer()
            except _WriterStuck:
                # The old writer still owns the log; refusing leaves the state visibly degraded
                # instead of collecting into a writer that is already leaving (F32).
                self._error = "stop_timeout"
                return
            if writer is None:
                writer = ProfileWriter(self._log_path)
                try:
                    writer.start()
                except OSError as failure:
                    # Requested but not effective: the GUI must show that, not a saved boolean.
                    self._error = _error_code(failure)
                    return
            self._writer = writer
            self._error = None
            self._collector.set_writer(writer)
            self._collector.set_enabled(True)
            self._collector.note_state(
                "on",
                enabled_requested=True,
                enabled_effective=True,
                settings_revision=self._revision,
            )

    def shutdown(self) -> bool:
        """Stop collection, close open traces as incomplete and drain for at most a second."""
        with self._toggle:
            self._collector.set_enabled(False)
            self._collector.close_all(status="profiling_stopped")
            self._collector.note_dropped("shutdown")
            self._collector.set_writer(None)
            complete = self._release_writer()
            self._close_scratch()
        return complete

    # ------------------------------------------------------------------ ProfilerControl

    def status(self) -> ProfileStatus:
        writer = self._writer
        dropped = self._collector.dropped_records + (writer.dropped_records if writer else 0)
        if writer is None:
            # No writer and nothing known to be wrong is the one honest "off". A preference that
            # could not be read, or a switch that asked for collection and could not start it, is
            # an error: it must not read as the owner's deliberate choice of "off" (§12).
            failed = bool(self._requested or self._error)
            state, effective = ("error", False) if failed else ("off", False)
        elif not self._requested:
            # Only a writer whose thread outlived its stop is still held here: it owns the file,
            # but nothing is being collected for the owner, so "on" would be a lie.
            state, effective = "degraded", False
        elif not writer.running or writer.stopping:
            # The held writer is not collecting: its stop already began (F32) or its thread has
            # left. "on" here would hide that every record is now refused and only counted.
            state, effective = "degraded", False
        elif writer.state == "degraded":
            state, effective = "degraded", False
        else:
            state, effective = "on", True
        last_error = (writer.last_error_code if writer is not None else None) or self._error
        return ProfileStatus(
            enabled_requested=self._requested,
            enabled_effective=effective,
            state=state,
            settings_revision=self._revision,
            dropped_records=dropped,
            last_error_code=last_error,
            log_path=str(self._log_path),
            active_traces=self._collector.active_traces,
        )

    def _reusable_writer(self) -> ProfileWriter | None:
        """The held writer a start may keep, or ``None`` when a fresh one may open (F32).

        A writer that already began its ``stop`` is not reusable: its loop ends on that flag, so
        it would accept a few records and then refuse every later one while ``status`` said "on".
        It is waited out here — this runs in a worker thread — and replaced by a fresh writer on
        the same path, so the log keeps exactly one owner. Raises ``_WriterStuck`` when it will
        not leave at all, because a second writer would then rotate the file under the first.
        """
        writer = self._writer
        if writer is None:
            return None
        if not writer.running:
            self._writer = None
            return None
        if not writer.stopping:
            return writer
        writer.stop()
        if writer.running:
            raise _WriterStuck
        self._writer = None
        return None

    def _release_writer(self) -> bool:
        """Stop the writer; a thread that will not stop keeps its own reference and file.

        Two writers appending and rotating one log would interleave, so a writer whose thread is
        still alive after its bound is kept here rather than replaced: ``_reusable_writer`` waits
        it out or refuses, and never opens a second one on the same path. Its file is left to
        that thread, which closes it when it finally drains.
        """
        writer = self._writer
        if writer is None:
            return True
        complete = writer.stop()
        if writer.running:
            self._error = self._error or "stop_timeout"
            return False
        self._writer = None
        return complete

    def _close_scratch(self) -> None:
        """Remove a throwaway directory a build without a data directory made for this switch."""
        scratch, self._scratch = self._scratch, None
        if scratch is not None:
            scratch.cleanup()

    async def set_enabled(
        self, enabled: bool, *, expected_revision: int | None = None
    ) -> ProfileStatus:
        """Persist the preference and publish a generation; ``ValueError``/``OSError`` if not."""
        return await asyncio.to_thread(self._set_enabled_sync, enabled, expected_revision)

    def _set_enabled_sync(self, enabled: bool, expected_revision: int | None) -> ProfileStatus:
        with self._toggle:
            if expected_revision is not None and expected_revision != self._revision:
                raise ValueError("profiling settings revision conflict")
            if enabled == self._requested and (not enabled or self._writer is not None):
                return self.status()
            revision = self._revision + 1
            if enabled:
                self._enable(revision)
            else:
                self._disable(revision)
            return self.status()

    # ------------------------------------------------------------------ transitions

    def _enable(self, revision: int) -> None:
        # A writer whose thread outlived its stop still owns the log: it is waited out and
        # replaced, never reused (F32), and never joined by a second writer on the same path.
        try:
            writer = self._reusable_writer()
        except _WriterStuck as stuck:
            self._error = "stop_timeout"
            raise OSError("the previous profile log has not closed") from stuck
        if writer is None:
            writer = ProfileWriter(self._log_path)
            try:
                writer.start()
            except OSError as failure:
                # Nothing was saved: the preference still asks for nothing, so nothing changed.
                self._error = _error_code(failure)
                raise
        try:
            _write_settings(self._settings_path, revision=revision, enabled=True)
        except OSError as failure:
            writer.stop()
            self._error = _error_code(failure)
            raise
        self._writer = writer
        self._collector.set_writer(writer)
        self._collector.set_enabled(True)
        self._revision = revision
        self._requested = True
        self._error = None
        self._collector.note_state(
            "on", enabled_requested=True, enabled_effective=True, settings_revision=revision
        )

    def _disable(self, revision: int) -> None:
        try:
            _write_settings(self._settings_path, revision=revision, enabled=False)
        except OSError as failure:
            # The preference still asks for collection, so keep collecting: no false success.
            self._error = _error_code(failure)
            raise
        self._collector.set_enabled(False)
        self._collector.note_state(
            "off", enabled_requested=False, enabled_effective=False, settings_revision=revision
        )
        self._collector.set_writer(None)
        self._revision = revision
        self._requested = False
        self._error = None
        self._release_writer()


def provider_observer(profiling: ProfilingWiring) -> UsageObserver:
    """One atom per real call, from the transport's own numbers (#1530 §8.2).

    The client hands over the raw ``usage`` block, before any zero default is applied, so a field
    the provider omitted stays unknown instead of becoming a spent zero. This is where the host
    decides that a call's tokens are recorded once: with an observer installed the wiring is
    ``PROVIDER``, and the Core's ``Asks`` then records no aggregate of its own. The check costs one
    attribute read when collection is off.
    """

    def observe(usage: ProviderUsage) -> None:
        profiler = profiling.profiler
        if not profiler.enabled:
            return
        profiler.observe_usage(
            UsageObservation(
                mode=profiling.usage_mode,
                source=UsageSource.PROVIDER,
                status=usage.status,
                engine_kind=usage.engine_kind or profiling.engine_kind,
                role=profiling.role,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                calls=1,
                model_label=usage.model_label,
            )
        )

    return observe


def _read_settings(path: Path) -> tuple[int, bool, str | None]:
    """``(revision, enabled, error_code)``; an absent file is the default (0, off, no error)."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return 0, False, None
    except OSError:
        return 0, False, "settings_unreadable"
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return 0, False, "settings_corrupt"
    if not isinstance(data, dict) or data.get("schema_version") != SETTINGS_SCHEMA_VERSION:
        return 0, False, "settings_corrupt"
    revision = data.get("revision")
    enabled = data.get("enabled")
    if isinstance(revision, bool) or not isinstance(revision, int) or not isinstance(enabled, bool):
        return 0, False, "settings_corrupt"
    return revision, enabled, None


def _write_settings(path: Path, *, revision: int, enabled: bool) -> None:
    """Replace the preference atomically, owner-only; ``OSError`` when the disk refuses."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = json.dumps(
        {"schema_version": SETTINGS_SCHEMA_VERSION, "revision": revision, "enabled": enabled},
        separators=(",", ":"),
    ).encode("ascii")
    temporary = path.with_name(f".{path.name}.tmp")
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0),
        0o600,
    )
    try:
        _write_all(fd, payload)
        os.fsync(fd)
    except OSError:
        os.close(fd)
        _unlink(temporary)
        raise
    os.close(fd)
    try:
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except OSError:
        _unlink(temporary)
        raise


def _write_all(fd: int, payload: bytes) -> None:
    """Write every byte of ``payload`` or raise: a short write is not a saved preference (F18).

    ``os.write`` on a regular file may write less than asked. A truncated payload would be
    chmod-ed and renamed into place as the owner's preference, and the next start would report
    ``settings_corrupt`` with the previous good file already gone, so the loop is the difference
    between a retryable failure and silent loss. A write that reports no progress would spin here
    forever while holding the switch lock, so it is a failure like the writer's own (F28).
    """
    view = memoryview(payload)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("profiling settings write made no progress")
        view = view[written:]


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        return


def _error_code(error: OSError) -> str:
    if error.errno == 28:  # errno.ENOSPC
        return "disk_full"
    if error.errno in (1, 13):  # errno.EPERM, errno.EACCES
        return "permission_denied"
    return "unwritable"
