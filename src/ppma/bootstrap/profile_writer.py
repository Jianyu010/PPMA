"""The bounded, non-blocking JSONL sink behind the internal profiler (#1530 §11).

A producer (a lane worker, the Core, a Missions thread) only builds a bounded numeric record and
calls :meth:`ProfileWriter.submit`, which is ``put_nowait`` on a stdlib queue: it never awaits the
writer, never opens or flushes a file and never blocks on a slow disk. One daemon thread owns the
file: it serializes a batch, appends it, rotates at the size bound and drains on shutdown.

Everything here is deliberately bounded. The queue holds at most :data:`QUEUE_CAPACITY` records;
a record longer than :data:`MAX_RECORD_BYTES` after serialization is dropped, not grown; the log
keeps :data:`BACKUP_COUNT` rotations of :data:`MAX_ACTIVE_BYTES`; a full disk or a permission
error puts the writer in ``degraded`` with a fixed error code instead of retrying every record
forever, and :meth:`ProfileWriter.stop` waits at most :data:`STOP_SECONDS` and reports whether the
log is complete rather than claiming a flush that did not happen.

This module knows nothing about PPMA: it takes mappings of already-bounded values and writes them.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import threading
import time
from collections.abc import Mapping
from pathlib import Path

__all__ = [
    "BACKUP_COUNT",
    "FLUSH_RECORDS",
    "FLUSH_SECONDS",
    "MAX_ACTIVE_BYTES",
    "MAX_RECORD_BYTES",
    "QUEUE_CAPACITY",
    "STOP_SECONDS",
    "ProfileWriter",
]

QUEUE_CAPACITY = 4096
"""The most records waiting for the writer; beyond it new diagnostics are dropped, not queued."""

MAX_RECORD_BYTES = 2048
"""The most bytes one serialized record may occupy; a longer one is dropped and counted."""

FLUSH_RECORDS = 128
"""How many records wake the writer early; otherwise it waits :data:`FLUSH_SECONDS`."""

FLUSH_SECONDS = 1.0
"""The longest a record waits in the queue before the writer takes its batch."""

MAX_ACTIVE_BYTES = 10 * 1024 * 1024
"""The size at which the active log rotates, so the whole set stays near 50 MiB."""

BACKUP_COUNT = 4
"""How many rotated files are kept (``profile.jsonl.1`` … ``profile.jsonl.4``)."""

STOP_SECONDS = 1.0
"""The most a shutdown waits for the writer; a timeout means the log is incomplete."""

_RETRY_LIMIT = 1
"""A failed write is not retried per record: the writer is degraded after this many failures."""

_DIR_MODE = 0o700
_FILE_MODE = 0o600

_BINARY = getattr(os, "O_BINARY", 0)
"""``os.open`` without this opens in text mode on Windows, and ``os.write`` then turns each
``\\n`` of a record into ``\\r\\n``: the JSONL log would carry CRLF endings that no POSIX run
writes, and its size bound would count the extra bytes (#466). Absent elsewhere, so it is 0."""

_DISK_FULL = (28,)  # errno.ENOSPC
_PERMISSION = (1, 13)  # errno.EPERM, errno.EACCES


class ProfileWriter:
    """One bounded JSONL file with one owning thread; safe to submit from any thread."""

    def __init__(
        self,
        path: Path,
        *,
        capacity: int = QUEUE_CAPACITY,
        max_record_bytes: int = MAX_RECORD_BYTES,
        flush_records: int = FLUSH_RECORDS,
        flush_seconds: float = FLUSH_SECONDS,
        max_active_bytes: int = MAX_ACTIVE_BYTES,
        backup_count: int = BACKUP_COUNT,
    ) -> None:
        self._path = path
        self._max_record_bytes = max_record_bytes
        self._flush_records = max(1, flush_records)
        self._flush_seconds = flush_seconds
        self._max_active_bytes = max_active_bytes
        self._backup_count = backup_count
        self._queue: queue.Queue[dict[str, object] | None] = queue.Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._closing = threading.Event()
        self._fd: int | None = None
        self._state = "idle"
        self._error: str | None = None
        self._dropped = 0
        self._accepted = 0
        self._written = 0
        self._failures = 0

    # ------------------------------------------------------------------ producer side

    def start(self) -> None:
        """Create the owner-only directory and open the log; ``OSError`` when it cannot.

        The caller turns that error into "requested but not effective": nothing is collected
        until a writer actually exists, so no trace is silently lost to a missing file. A line a
        previous run left half written is terminated first, so this run's records stay parseable.
        """
        with self._lock:
            if self._thread is not None:
                return
            parent = self._path.parent
            parent.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
            _ensure_mode(parent, _DIR_MODE)
            fd = os.open(
                self._path,
                os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0) | _BINARY,
                _FILE_MODE,
            )
            try:
                _ensure_mode(self._path, _FILE_MODE)
                _close_torn_line(self._path, fd)
            except OSError:
                os.close(fd)
                raise
            thread = threading.Thread(target=self._run, name="ppma-profile-writer", daemon=True)
            self._fd = fd
            self._thread = thread
            self._state = "writing"
            thread.start()

    def submit(self, record: Mapping[str, object]) -> bool:
        """Queue one record; ``False`` when it did not fit and the caller should mark a partial."""
        thread = self._thread
        if thread is None or not thread.is_alive():
            # Never started, or the owner already left (a stop that timed out ends here): a
            # record queued for a dead thread would be accepted and never written.
            return False
        try:
            self._queue.put_nowait(dict(record))
        except queue.Full:
            with self._lock:
                self._dropped += 1
            return False
        with self._lock:
            self._accepted += 1
        return True

    # ------------------------------------------------------------------ observer side

    @property
    def state(self) -> str:
        """``idle``, ``writing``, ``degraded`` or ``stopped``; ``degraded`` still drains."""
        with self._lock:
            return self._state

    @property
    def running(self) -> bool:
        """Whether the owner thread is still alive; ``False`` once it closed its file."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def stopping(self) -> bool:
        """Whether a ``stop`` was already asked for, so the thread leaves once it drains.

        A caller must never hand new records to such a writer (#1667 F32): its loop ends on this
        flag, so it would accept a few and then refuse every later one.
        """
        return self._closing.is_set()

    @property
    def last_error_code(self) -> str | None:
        """A fixed code for the last write failure, never an exception message."""
        with self._lock:
            return self._error

    @property
    def dropped_records(self) -> int:
        """Records dropped because the queue was full or the record was too large."""
        with self._lock:
            return self._dropped

    @property
    def written_records(self) -> int:
        """Records the file actually received; less than accepted when something was lost."""
        with self._lock:
            return self._written

    @property
    def queue_depth(self) -> int:
        """How many records are waiting; a number that must not grow without bound."""
        return self._queue.qsize()

    @property
    def path(self) -> Path:
        return self._path

    # ------------------------------------------------------------------ shutdown

    def stop(self, *, timeout: float = STOP_SECONDS) -> bool:
        """Ask the writer to drain and wait at most ``timeout`` in total; ``True`` when complete.

        The closing flag, not the sentinel, is what ends the thread: a full queue can reject the
        sentinel, and a sentinel that arrives after a rejection would never be read. One deadline
        covers the whole call, so a full queue cannot make shutdown wait twice its bound. A
        timeout, a degraded writer or any dropped record makes this ``False``: the caller reports
        an incomplete log instead of claiming a flush that did not happen.
        """
        thread = self._thread
        if thread is None:
            return True
        deadline = time.monotonic() + timeout
        self._closing.set()
        with contextlib.suppress(queue.Full):
            # Best effort: the flag above already makes the thread leave once it drains.
            self._queue.put_nowait(None)
        thread.join(max(0.0, deadline - time.monotonic()))
        alive = thread.is_alive()
        with self._lock:
            if not alive:
                # The thread closes its own descriptor; a writer that never started has none.
                self._thread = None
            complete = (
                not alive
                and self._error is None
                and self._dropped == 0
                and self._written == self._accepted
            )
        return complete

    # ------------------------------------------------------------------ the writer thread

    def _run(self) -> None:
        deadline = time.monotonic() + self._flush_seconds
        pending: list[dict[str, object]] = []
        try:
            while True:
                remaining = max(0.0, deadline - time.monotonic())
                try:
                    item = self._queue.get(timeout=remaining if pending else self._flush_seconds)
                except queue.Empty:
                    if pending:
                        self._write(pending)
                        pending = []
                    deadline = time.monotonic() + self._flush_seconds
                    if self._closing.is_set():
                        break
                    continue
                if item is None:
                    if pending:
                        self._write(pending)
                        pending = []
                    # Drain whatever arrived before the sentinel, then leave.
                    self._drain_rest()
                    break
                pending.append(item)
                if len(pending) >= self._flush_records or (
                    self._closing.is_set() and self._queue.empty()
                ):
                    self._write(pending)
                    pending = []
                    deadline = time.monotonic() + self._flush_seconds
                if self._closing.is_set() and self._queue.empty():
                    break
        finally:
            # The owner closes its own descriptor: a caller that stopped waiting never leaks it.
            with self._lock:
                self._state = "stopped" if self._error is None else "degraded"
            self._close()

    def _drain_rest(self) -> None:
        rest: list[dict[str, object]] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                rest.append(item)
        if rest:
            self._write(rest)

    def _write(self, batch: list[dict[str, object]]) -> None:
        if self._error is not None or self._fd is None:
            # Degraded: count the loss, never retry a failing disk per record.
            with self._lock:
                self._dropped += len(batch)
            return
        lines: list[bytes] = []
        for record in batch:
            line = self._serialize(record)
            if line is not None:
                lines.append(line)
        if not lines:
            return
        payload = b"\n".join(lines) + b"\n"
        try:
            self._rotate_if_needed(len(payload))
            self._write_all(payload)
        except OSError as error:
            self._fail(error, len(batch))
            return
        with self._lock:
            self._written += len(lines)
            self._failures = 0

    def _write_all(self, payload: bytes) -> None:
        """Write every byte of ``payload`` or raise: a short write is not a complete flush.

        ``os.write`` on a regular file may write less than asked; treating that as success would
        leave a torn JSONL line, report the batch as written and lose the rest uncounted. The
        caller counts a failure and degrades, so the loss is never silent.
        """
        if self._fd is None:  # never reached: the caller holds a live descriptor
            raise OSError("profile log is closed")
        view = memoryview(payload)
        while view:
            written = os.write(self._fd, view)
            if written <= 0:
                raise OSError("profile log write made no progress")
            view = view[written:]

    def _serialize(self, record: dict[str, object]) -> bytes | None:
        try:
            line = json.dumps(record, separators=(",", ":"), allow_nan=False).encode("ascii")
        except (TypeError, ValueError):
            # One record the encoder cannot represent is dropped and counted, never a reason to
            # stop the sink: the caller's records are built by this project, so this is a data
            # fault, and the remaining diagnostics are still worth writing (#1530 §11).
            with self._lock:
                self._dropped += 1
            return None
        if len(line) > self._max_record_bytes:
            with self._lock:
                self._dropped += 1
            return None
        return line

    def _rotate_if_needed(self, incoming: int) -> None:
        if self._fd is None:
            return
        try:
            size = os.fstat(self._fd).st_size
        except OSError:
            return
        if size + incoming <= self._max_active_bytes:
            return
        self._rotate()

    def _rotate(self) -> None:
        assert self._fd is not None
        os.close(self._fd)
        self._fd = None
        for index in range(self._backup_count, 1, -1):
            older = self._path.with_name(f"{self._path.name}.{index - 1}")
            newer = self._path.with_name(f"{self._path.name}.{index}")
            if older.exists():
                os.replace(older, newer)
        oldest = self._path.with_name(f"{self._path.name}.1")
        os.replace(self._path, oldest)
        self._fd = os.open(
            self._path,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0) | _BINARY,
            _FILE_MODE,
        )

    def _fail(self, error: OSError, lost: int) -> None:
        with self._lock:
            self._failures += 1
            self._dropped += lost
            self._error = _error_code(error)
            if self._failures >= _RETRY_LIMIT:
                self._state = "degraded"

    def _close(self) -> None:
        """Close the descriptor exactly once; safe from the owner thread and from a stop."""
        with self._lock:
            fd, self._fd = self._fd, None
        if fd is None:
            return
        with contextlib.suppress(OSError):
            os.fsync(fd)
        with contextlib.suppress(OSError):
            os.close(fd)


def _close_torn_line(path: Path, fd: int) -> None:
    """Terminate a line a previous run left half written, so this run's records stay parseable.

    The log is append-only, so a crash mid-write can leave a partial last line. Without a newline
    in front of it the next record would be glued to the torn text and lost with it; a reader
    skips the one unparsable line instead. Nothing is rewritten or removed: the file only grows.
    """
    size = path.stat().st_size
    if size == 0:
        return
    with path.open("rb") as handle:
        handle.seek(size - 1)
        if handle.read(1) == b"\n":
            return
    os.write(fd, b"\n")


def _error_code(error: OSError) -> str:
    if error.errno in _DISK_FULL:
        return "disk_full"
    if error.errno in _PERMISSION:
        return "permission_denied"
    return "write_failed"


def _ensure_mode(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        return
