"""The default path's data directory: where a PPMA install keeps everything (#113, ADR-0031).

One fixed per-user directory, ``~/.local/share/ppma``; ``--data-dir`` overrides it for tests only.
It holds a person's memory, so it is private: the directories are ``0700`` and the database files
``0600`` (SQLite gives its ``-wal``/``-shm`` files the database file's mode).

```text
<data dir>/
  ppma.lock      held while a server runs (one server per directory)
  ppma.sqlite    the ledger and authoritative state (Storage, SQLite adapter)
  files/         imported files, content-addressed (#354)
  sandbox/       dispatch workspaces (Missions)
  cassettes/     ``--inference record`` cassettes when ``--cassette`` is unset (#463)
  logs/          the internal profiler's JSONL log when the owner turns it on (#1530)
```

The automatic backup lives outside it, in ``<data dir>-backup`` (``bootstrap.backups``, #461).
"""

import contextlib
import errno
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


def default_data_dir() -> Path:
    """``~/.local/share/ppma`` (no configuration needed; tests pass ``--data-dir``)."""
    return Path.home() / ".local" / "share" / "ppma"


class DataDirInUse(RuntimeError):
    """Another PPMA server holds the directory's lock."""


@dataclass(slots=True)
class DataDir:
    """A data directory and the lock that keeps a second server off it."""

    path: Path
    _lock: IO[str] | None = field(default=None, repr=False)

    @property
    def store(self) -> Path:
        """The SQLite file holding the ledger and state."""
        return self.path / "ppma.sqlite"

    @property
    def files(self) -> Path:
        """Imported files, content-addressed."""
        return self.path / "files"

    @property
    def restoring(self) -> Path:
        """Present while ``ppma restore`` writes here (#461): what the directory holds is a
        restore's, so no server may start on it and the next restore clears it."""
        return self.path / "ppma.restoring"

    @property
    def sandbox(self) -> Path:
        """Dispatch workspaces."""
        return self.path / "sandbox"

    @property
    def logs(self) -> Path:
        """Diagnostic logs, notably the internal profiler's ``profile.jsonl`` (#1530).

        Created on demand by whatever writes there, so an installation that never turns the
        profiler on has no empty directory to explain.
        """
        return self.path / "logs"

    def prepare(self) -> None:
        """Create the layout owner-only, before any store opens it (idempotent)."""
        for directory in (self.path, self.files, self.sandbox):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory.chmod(0o700)
        for name in ("ppma.sqlite", "ppma.sqlite-wal", "ppma.sqlite-shm"):
            database = self.path / name
            if name == "ppma.sqlite" and not database.exists():
                os.close(os.open(database, os.O_CREAT | os.O_WRONLY, 0o600))
            if database.exists():
                database.chmod(0o600)

    def acquire(self) -> None:
        """Take the lock; ``DataDirInUse`` if another server holds it."""
        self.prepare()
        lock = self.path / "ppma.lock"
        handle = os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR, 0o600), "r+", encoding="utf-8")
        try:
            if sys.platform == "win32":
                # Lock the first byte; locking past EOF is supported by Windows.
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            holder = _holder(handle)
            handle.close()
            if exc.errno in (errno.EAGAIN, errno.EACCES):
                # The desktop shell reads "(pid N)" to name a server that stopped answering.
                who = f" (pid {holder})" if holder else ""
                raise DataDirInUse(
                    f"another PPMA server{who} is using {self.path}; stop it first"
                ) from exc
            raise
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        self._lock = handle

    def release(self) -> None:
        """Drop the lock (the server stopped); the pid goes first, so no one reads a stale one."""
        if self._lock is not None:
            with contextlib.suppress(OSError):  # best effort: the unlock below must still run
                self._lock.seek(0)
                self._lock.truncate()
                self._lock.flush()
            if sys.platform == "win32":
                self._lock.seek(0)
                msvcrt.locking(self._lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self._lock.fileno(), fcntl.LOCK_UN)
            self._lock.close()
            self._lock = None


def _holder(handle: IO[str]) -> int | None:
    """The pid the lock's holder wrote into the lock file, if it reads as one."""
    try:
        handle.seek(0)
        text = handle.read(32).strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None
