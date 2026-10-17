"""Backup and restore of the default path's data directory (#461, ADR-0035 §2).

``ppma serve`` backs itself up into ``<data dir>-backup`` (``~/.local/share/ppma-backup``;
``--backup-dir`` elsewhere, ``none`` for off) through the Runtime's backup timer;
``ppma backup <path>`` makes one copy elsewhere in the same format, and ``ppma restore <path>``
puts one into an empty data directory no server holds (ADR-0031's lock).
"""

import shutil
from datetime import timedelta
from importlib import metadata
from pathlib import Path

from ppma.bootstrap.data_dir import DataDir
from ppma.storage.adapters.backup import KEEP_PREVIOUS, BackupError, BackupRoot, restore
from ppma.storage.ports.backup import BackupReport

__all__ = [
    "BackupError",
    "backup_once",
    "backup_root",
    "check_backup_dir",
    "default_backup_dir",
    "ppma_version",
    "refuse_interrupted_restore",
    "restore_into",
]


def ppma_version() -> str:
    """The installed PPMA's version (``0.0.0`` when it is not installed as a package)."""
    try:
        return metadata.version("ppma")
    except metadata.PackageNotFoundError:
        return "0.0.0"


def default_backup_dir(data_dir: Path) -> Path:
    """``<data dir>-backup``, next to the data directory and outside it
    (``~/.local/share/ppma-backup`` for the default one)."""
    return data_dir.with_name(f"{data_dir.name}-backup")


def check_backup_dir(backup_dir: Path, data_dir: Path) -> None:
    """``ValueError`` unless the backup and data directories are apart (neither inside the
    other): a copy inside the data directory is lost with it."""
    backup, data = backup_dir.expanduser().resolve(), data_dir.expanduser().resolve()
    if backup == data or backup.is_relative_to(data) or data.is_relative_to(backup):
        raise ValueError(f"the backup directory {backup_dir} must be outside the data directory")


def backup_root(
    backup_dir: Path,
    data_dir: DataDir,
    *,
    version: str | None = None,
    keep_previous: timedelta = KEEP_PREVIOUS,
) -> BackupRoot:
    """The backup root ``backup_dir`` over ``data_dir``'s store and files, created owner-only
    now, so an agent's sandbox hides it from the first ask (it hides only paths that exist)."""
    check_backup_dir(backup_dir, data_dir.path)
    root = backup_dir.expanduser()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return BackupRoot(
        root,
        store=data_dir.store,
        files=data_dir.files,
        ppma_version=version or ppma_version(),
        keep_previous=keep_previous,
    )


def backup_once(target: Path, data_dir: Path) -> BackupReport:
    """``ppma backup <path>``: one copy of ``data_dir`` into ``target`` now (a running server
    may hold the data directory; the SQLite online backup reads it consistently)."""
    directory = DataDir(data_dir.expanduser())
    if not directory.store.is_file():
        raise BackupError(f"there is no PPMA data in {directory.path}")
    report = backup_root(target, directory).run_now(force=True)
    assert report is not None  # a forced run always reports
    return report


_EMPTY_OK = {
    "ppma.lock",
    "ppma.sqlite",
    "ppma.sqlite-wal",
    "ppma.sqlite-shm",
    "files",
    "sandbox",
    "ppma.restoring",
}


def _clear_partial_restore(directory: DataDir) -> None:
    """Remove what a cut-off restore left (its marker says the data is the restore's, not
    the owner's), so the retry starts from an empty directory."""
    shutil.rmtree(directory.files, ignore_errors=True)
    for name in ("ppma.sqlite", "ppma.sqlite-wal", "ppma.sqlite-shm", ".ppma.sqlite.restoring"):
        (directory.path / name).unlink(missing_ok=True)
    directory.prepare()


def refuse_interrupted_restore(directory: DataDir) -> None:
    """``BackupError`` if an interrupted restore left ``directory`` half-written: a server
    must not run on it (and commit data the next restore would clear)."""
    if directory.restoring.exists():
        raise BackupError(
            f"an interrupted restore left {directory.path} half-written; run `ppma restore` "
            "again to finish it, or delete the directory"
        )


def _is_empty(directory: DataDir) -> bool:
    """No data yet: only the layout ``DataDir.prepare`` makes, with an empty database."""
    for child in directory.path.iterdir():
        if child.name not in _EMPTY_OK:
            return False
        if child.is_dir() and any(child.iterdir()):
            return False
        if child.is_file() and child.name.startswith("ppma.sqlite") and child.stat().st_size:
            return False
    return True


def restore_into(source: Path, data_dir: Path) -> BackupReport:
    """``ppma restore <path>``: check the backup at ``source`` and put it into ``data_dir``.

    Refused while a server holds the data directory (``DataDirInUse``), when the directory
    already holds data, or for a backup a newer PPMA made (``BackupError``). The next
    ``ppma serve`` catches up on the time that passed (``Core.start``, ADR-0031 point 4).
    """
    directory = DataDir(data_dir.expanduser())
    directory.acquire()
    try:
        marker = directory.restoring
        if marker.exists():
            _clear_partial_restore(directory)
        if not _is_empty(directory):
            raise BackupError(
                f"{directory.path} already holds PPMA data; restore into an empty directory"
            )
        marker.touch(mode=0o600)
        try:
            manifest = restore(
                source.expanduser(),
                store=directory.store,
                files=directory.files,
                ppma_version=ppma_version(),
            )
        except BaseException:
            if _is_empty(directory):  # refused before writing anything: nothing to finish
                marker.unlink(missing_ok=True)
            raise
        directory.prepare()  # the restored files owner-only, as the server keeps them
        marker.unlink()
    finally:
        directory.release()
    return BackupReport(
        at=manifest.created_at, outcome="ok", copy=str(source), ppma_version=manifest.ppma_version
    )
