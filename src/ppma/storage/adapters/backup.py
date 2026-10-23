"""A backup root: one current copy, made create-then-swap, and a kept pre-upgrade copy (#461).

Implements the ``BackupJob`` port over a directory (``~/.local/share/ppma-backup`` by default,
outside the data directory; ADR-0035 §2):

```text
<backup root>/
  backup.lock        held while a run writes here (one run at a time)
  state.json         {"current": <copy>, "previous": {copy, ppma_version, since} | null}
  copy-<time>-<id>/  a complete copy (``_backup_copy``)
  .ppma-new-<id>/    a run in progress (removed by the next run if it was cut off)
```

A run writes a complete new copy next to the current one, checks it, then makes it current by
atomically replacing ``state.json``; only after that is the old copy removed. A failed or
interrupted run leaves the old copy current and untouched. After a PPMA version change the
copy the previous version made is kept (``previous``) until the new version has run for
``keep_previous`` (7 days) with a successful backup of its own; at most two copies are kept.
Only directories this module named are ever removed from the root.
"""

import asyncio
import contextlib
import errno
import json
import os
import re
import secrets
import shutil
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any

from ppma.storage.adapters._backup_copy import (
    MANIFEST,
    BackupError,
    Manifest,
    check_copy,
    fsync,
    live_fingerprint,
    read_manifest,
    restore_copy,
    write_copy,
)
from ppma.storage.adapters.sqlite import SCHEMA_VERSION
from ppma.storage.ports.backup import BackupReport

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

__all__ = ["BackupError", "BackupRoot", "find_copy", "newer_version", "restore"]

KEEP_PREVIOUS = timedelta(days=7)
"""How long the new version runs before the pre-upgrade copy goes."""

STATE = "state.json"
_COPY = re.compile(r"^copy-[0-9TZ]+-[0-9a-f]+$")
_NEW_PREFIX = ".ppma-new-"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _release(version: str) -> tuple[tuple[int, ...], int]:
    """The release numbers and the dev number (a dev build sorts before its release, PEP 440;
    ADR-0021 Amendment 13); a local ``+…`` part is ignored."""
    text = version.strip().lstrip("v")
    match = re.match(r"\d+(?:\.\d+)*", text)
    parts = [int(part) for part in match.group().split(".")] if match else [0]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    dev = re.match(r"\.?dev(\d+)", text[match.end() :]) if match else None
    return tuple(parts), int(dev.group(1)) if dev else sys.maxsize


def newer_version(candidate: str, running: str) -> bool:
    """Whether ``candidate`` is a later build than ``running`` (release, then dev number)."""
    return _release(candidate) > _release(running)


class BackupRoot:
    """``BackupJob`` over one backup root; see the module docstring."""

    def __init__(
        self,
        root: Path,
        *,
        store: Path,
        files: Path,
        ppma_version: str,
        clock: Callable[[], datetime] = _utcnow,
        keep_previous: timedelta = KEEP_PREVIOUS,
    ) -> None:
        self.root = root
        self._store = store
        self._files = files
        self._version = ppma_version
        self._clock = clock
        self._keep = keep_previous

    # ---------------------------------------------------------------- the port

    async def current(self) -> BackupReport | None:
        return await asyncio.to_thread(self._current_report)

    async def run_if_due(self) -> BackupReport | None:
        return await asyncio.to_thread(self.run_now, False)

    # ---------------------------------------------------------------- blocking

    def run_now(self, force: bool = True) -> BackupReport | None:
        """One run: a new copy if anything changed since the current one (always, with
        ``force``), then the pre-upgrade copy's prune. A failure is reported, never raised."""
        now = self._clock()
        try:
            with self._locked():
                self._sweep(self._read_state())
                state = self._read_state()
                report = None
                if force or self._changed(state):
                    report = self._make_copy(state, now)
                    state = self._read_state()
                self._prune(state, now)
                return report
        except (BackupError, OSError, ValueError) as exc:
            return BackupReport(at=now, outcome="failed", error=str(exc))
        except Exception as exc:  # sqlite3 errors and anything unforeseen: the old copy stands
            return BackupReport(at=now, outcome="failed", error=f"{type(exc).__name__}: {exc}")

    def _current_report(self) -> BackupReport | None:
        name = self._read_state().get("current")
        if not isinstance(name, str):
            return None
        try:
            manifest = read_manifest(self.root / name)
        except BackupError as exc:
            return BackupReport(at=self._clock(), outcome="failed", error=str(exc))
        return BackupReport(
            at=manifest.created_at, outcome="ok", copy=name, ppma_version=manifest.ppma_version
        )

    def _changed(self, state: dict[str, Any]) -> bool:
        name = state.get("current")
        if not isinstance(name, str):
            return True
        try:
            held = read_manifest(self.root / name).fingerprint
        except BackupError:
            return True
        return live_fingerprint(self._store) != held

    def _make_copy(self, state: dict[str, Any], now: datetime) -> BackupReport:
        old = state.get("current") if isinstance(state.get("current"), str) else None
        old_manifest = self._manifest_or_none(old)
        name = f"copy-{now.strftime('%Y%m%dT%H%M%S%fZ')}-{secrets.token_hex(4)}"
        work = self.root / f"{_NEW_PREFIX}{secrets.token_hex(6)}"
        try:
            linked = write_copy(
                self._store,
                self._files,
                work,
                previous=self.root / old if old_manifest is not None and old else None,
                ppma_version=self._version,
                now=now,
            )
            check_copy(work, trusted=linked)
            os.replace(work, self.root / name)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        fsync(self.root)
        previous = state.get("previous")
        if (
            old is not None
            and old_manifest is not None
            and old_manifest.ppma_version != (self._version)
        ):
            # The copy the previous version made stays until this version has proved itself.
            previous = {"copy": old, "ppma_version": old_manifest.ppma_version}
            previous["since"] = now.isoformat()
        self._write_state({"current": name, "previous": previous})
        self._sweep(self._read_state())
        return BackupReport(at=now, outcome="ok", copy=name, ppma_version=self._version)

    def _prune(self, state: dict[str, Any], now: datetime) -> None:
        previous = state.get("previous")
        if not isinstance(previous, dict):
            return
        current = self._manifest_or_none(state.get("current"))
        try:
            since = datetime.fromisoformat(str(previous["since"]))
        except (KeyError, ValueError):
            since = now
        if current is None or current.ppma_version != self._version or now - since < self._keep:
            return
        self._write_state({"current": state.get("current"), "previous": None})
        self._sweep(self._read_state())

    def _manifest_or_none(self, name: object) -> Manifest | None:
        if not isinstance(name, str):
            return None
        try:
            return read_manifest(self.root / name)
        except BackupError:
            return None

    def _sweep(self, state: dict[str, Any]) -> None:
        """Remove cut-off runs, copies ``state.json`` no longer names and the temporary file a
        cut-off ``_write_state`` left (only ours)."""
        if not self.root.is_dir():
            return
        previous = state.get("previous")
        keep = {state.get("current"), previous.get("copy") if isinstance(previous, dict) else None}
        for child in self.root.iterdir():
            if child.is_file() and child.name.startswith(f".{STATE}."):
                child.unlink(missing_ok=True)
                continue
            ours = child.name.startswith(_NEW_PREFIX) or (
                _COPY.match(child.name) is not None and (child / MANIFEST).is_file()
            )
            if child.is_dir() and ours and child.name not in keep:
                shutil.rmtree(child, ignore_errors=True)

    def _read_state(self) -> dict[str, Any]:
        try:
            state = json.loads((self.root / STATE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"current": None, "previous": None}
        except ValueError as exc:
            raise BackupError(f"{self.root / STATE} is unreadable: {exc}") from exc
        return state if isinstance(state, dict) else {"current": None, "previous": None}

    def _write_state(self, state: dict[str, Any]) -> None:
        temporary = self.root / f".{STATE}.{secrets.token_hex(4)}"
        temporary.write_text(json.dumps({"format": 1, **state}, indent=1), encoding="utf-8")
        temporary.chmod(0o600)
        fsync(temporary)
        os.replace(temporary, self.root / STATE)
        fsync(self.root)

    @contextlib.contextmanager
    def _locked(self) -> Any:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)
        path = self.root / "backup.lock"
        handle: IO[str] = os.fdopen(
            os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "r+", encoding="utf-8"
        )
        try:
            try:
                if sys.platform == "win32":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EACCES):
                    raise BackupError(f"another backup is writing to {self.root}") from exc
                raise
            try:
                yield
            finally:
                if sys.platform == "win32":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def find_copy(path: Path) -> Path:
    """The copy ``path`` names: a copy itself, or a backup root (its current copy)."""
    if (path / MANIFEST).is_file():
        return path
    try:
        state = json.loads((path / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"{path} is neither a PPMA backup nor a backup copy") from exc
    name = state.get("current") if isinstance(state, dict) else None
    if not isinstance(name, str) or not _COPY.match(name) or not (path / name / MANIFEST).is_file():
        raise BackupError(f"{path} holds no current backup copy")
    return path / name


def restore(path: Path, *, store: Path, files: Path, ppma_version: str) -> Manifest:
    """Check the backup at ``path`` and restore it into ``store`` and ``files``.

    Refuses a copy made by a newer PPMA or with a newer schema (a later version may have
    written what this one cannot read); an older one is taken as is (the startup migration
    brings it up to date). The caller holds the empty data directory's lock.
    """
    copy = find_copy(path)
    manifest = read_manifest(copy)
    if newer_version(manifest.ppma_version, ppma_version):
        raise BackupError(
            f"this backup was made by PPMA {manifest.ppma_version}, newer than this PPMA "
            f"({ppma_version}); restore it with that version or later"
        )
    if manifest.schema > SCHEMA_VERSION:
        raise BackupError(
            f"this backup has storage schema {manifest.schema}; this PPMA reads up to "
            f"{SCHEMA_VERSION}"
        )
    check_copy(copy)
    restore_copy(copy, store, files)
    return manifest
