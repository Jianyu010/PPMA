"""The default path's data directory: where a PPMA install keeps everything (#113, ADR-0031).

One fixed per-user directory, ``~/.local/share/ppma``; ``--data-dir`` overrides it for tests only.

```text
<data dir>/
  ppma.lock      held while a server runs (one server per directory)
  ppma.sqlite    the ledger and authoritative state (Storage, SQLite adapter)
  files/         imported files, content-addressed (#354)
  sandbox/       dispatch workspaces (Missions)
```
"""

import errno
import fcntl
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO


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
    def sandbox(self) -> Path:
        """Dispatch workspaces."""
        return self.path / "sandbox"

    def acquire(self) -> None:
        """Create the layout and take the lock; ``DataDirInUse`` if another server holds it."""
        for directory in (self.path, self.files, self.sandbox):
            directory.mkdir(parents=True, exist_ok=True)
        handle = (self.path / "ppma.lock").open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno in (errno.EAGAIN, errno.EACCES):
                raise DataDirInUse(
                    f"another PPMA server is using {self.path}; stop it first"
                ) from exc
            raise
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        self._lock = handle

    def release(self) -> None:
        """Drop the lock (the server stopped)."""
        if self._lock is not None:
            fcntl.flock(self._lock.fileno(), fcntl.LOCK_UN)
            self._lock.close()
            self._lock = None
