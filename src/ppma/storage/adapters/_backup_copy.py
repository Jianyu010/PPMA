"""One backup copy on disk: write it, check it, restore from it (#461, ADR-0035 §2).

Not a port implementation: ``ppma.storage.adapters.backup`` keeps the copies of a backup root
and swaps them. A copy is a directory:

```text
copy-<time>-<id>/
  manifest.json   format, PPMA version, schema, spaces, time, fingerprint, every file's sha256
  ppma.sqlite     SQLite online backup of the store (one file: no -wal to tear)
  files/          the file store as it was, content-addressed blobs and their metadata
```

The database is copied first and the files after it, so every file the copied ledger names is
in the copy (a file is stored before the event that names it). An unchanged blob is hard-linked
from the previous copy (blobs never change under their digest) and only a new one is copied;
a blob the store no longer has is simply not carried over. Everything here is blocking: the
callers run it in a worker thread.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ppma.storage.adapters.sqlite import BUDGET_LAYOUT, SCHEMA_VERSION

FORMAT = 1
"""The copy's layout and manifest version (``format`` in the manifest)."""

MANIFEST = "manifest.json"
DATABASE = "ppma.sqlite"
FILES = "files"

_BLOB = re.compile(r"^sha256/[0-9a-f]{64}$")
_CHUNK = 1 << 20


class BackupError(RuntimeError):
    """A copy could not be made, failed its check, or cannot be restored."""


@dataclass(frozen=True, slots=True)
class Manifest:
    """A copy's manifest, as read back."""

    ppma_version: str
    schema: int
    created_at: datetime
    spaces: tuple[str, ...]
    fingerprint: str
    database_sha256: str
    files: Mapping[str, str]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def fsync(path: Path) -> None:
    """Flush a file (or, on POSIX, a directory entry) to disk; a no-op where unsupported."""
    flags = os.O_RDONLY | (os.O_DIRECTORY if path.is_dir() and hasattr(os, "O_DIRECTORY") else 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        with contextlib.suppress(OSError):
            os.fsync(fd)
    finally:
        os.close(fd)


def fingerprint(connection: sqlite3.Connection) -> str:
    """Snapshot identity for Core commits *and* standalone S2 budget liabilities.

    Budget reservations and settlements do not bump Core space_versions/events.
    Prefer O(1) revision reads for the budget portion; the existing Core
    SUM(space_versions) and COUNT(events) remain unchanged. The revision's
    durable generation changes on trigger repair, preventing old counters from
    matching a stale backed-up marker. Without complete triggers, hash rows to protect legacy and
    partially migrated stores from missing new/unknown liabilities.
    """
    try:
        versions = connection.execute("SELECT COALESCE(SUM(version), 0) FROM space_versions")
        version_sum = int(versions.fetchone()[0])
    except sqlite3.OperationalError:
        version_sum = 0
    try:
        events = int(connection.execute("SELECT COUNT(*) FROM events").fetchone()[0])
    except sqlite3.OperationalError:
        events = 0
    base = f"v{version_sum}:e{events}"
    tables = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('budget_days', 'budget_dispatches', 'budget_reservations')"
        )
    }
    if not tables:
        return base
    # A transactionally maintained revision is constant-time even with years of
    # reservations. Trust it only if *all nine* mutation triggers are installed.
    # On older/unmigrated or partially upgraded SQLite files, retain the full
    # row hash fallback; never silently omit untracked financial liabilities.
    if (
        len(tables) == 3
        and connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'budget_revision'"
        ).fetchone()
        is not None
    ):
        # Only the exact trigger DDL installed by SqliteMonetaryBudget
        # certifies this marker. Substrings can be hidden in WHEN 0 clauses,
        # UPDATE OF restrictions, comments or inert SELECT string literals.
        # An unfamiliar trigger is safe but slower: fall back to hashing.
        present = {
            (str(row[0]), str(row[1]), " ".join(str(row[2]).lower().split()))
            for row in connection.execute(
                "SELECT name, tbl_name, sql FROM sqlite_master "
                "WHERE type = 'trigger' AND name LIKE 'budget_rev_%'"
            )
            if row[2] is not None
        }
        required = {
            (
                f"budget_rev_{table}_{event}",
                table,
                f"create trigger budget_rev_{table}_{event} "
                f"after {event} on {table} begin "
                "update budget_revision set revision = revision + 1 where id = 1; end",
            )
            for table in tables
            for event in ("insert", "update", "delete")
        }
        if required.issubset(present):
            try:
                row = connection.execute(
                    "SELECT revision, generation FROM budget_revision WHERE id = 1"
                ).fetchone()
            except (sqlite3.OperationalError, ValueError, TypeError):
                row = None
            if row is not None:
                try:
                    return f"{base}:g{row[1]!s}:r{int(row[0])}"
                except (ValueError, TypeError, OverflowError):
                    # A corrupt non-finite REAL revision is not a trusted marker.
                    pass
    # A reservation can change pending -> unknown -> settled without changing
    # the row count. Hash every persisted obligation and ceiling (not just SUM),
    # streaming rows to avoid materialising the ledger in memory.
    budget = hashlib.sha256()
    for table, order in (
        ("budget_days", "space, utc_day"),
        ("budget_dispatches", "dispatch_id"),
        ("budget_reservations", "attempt_id"),
    ):
        if table not in tables:
            continue
        budget.update(table.encode("ascii"))
        budget.update(b"\0")
        for row in connection.execute(f"SELECT * FROM {table} ORDER BY {order}"):
            budget.update(repr(row).encode("utf-8"))
            budget.update(b"\0")
    return f"{base}:b{budget.hexdigest()}"


def live_fingerprint(store: Path) -> str | None:
    """The live store's fingerprint (``None`` when there is no store yet)."""
    if not store.is_file() or store.stat().st_size == 0:
        return None
    connection = sqlite3.connect(str(store), timeout=30.0)
    try:
        return fingerprint(connection)
    finally:
        connection.close()


def _spaces(connection: sqlite3.Connection) -> tuple[str, ...]:
    spaces: set[str] = set()
    for query in ("SELECT space FROM space_versions", "SELECT DISTINCT space FROM events"):
        with contextlib.suppress(sqlite3.OperationalError):
            spaces.update(str(row[0]) for row in connection.execute(query))
    return tuple(sorted(spaces))


def _obligations(connection: sqlite3.Connection) -> bool:
    """Whether the file holds any System-2 budget obligation: money already promised.

    Read from the copy, so a file a build before the stamp wrote is judged by the rows in it
    rather than by the header it never wrote (#157 B4, F4). A reservation, its dispatch's
    aggregate or its day's ceilings all count: every one of them is spending this build must not
    lose sight of.
    """
    for table in ("budget_days", "budget_dispatches", "budget_reservations"):
        try:
            if connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None:
                return True
        except sqlite3.OperationalError:
            continue  # a file from before that table
    return False


def _copy_database(store: Path, target: Path) -> tuple[str, tuple[str, ...], int]:
    """Online-backup ``store`` into ``target`` as one self-contained file.

    The fingerprint, spaces and layout version are read from the copy, so a manifest describes
    exactly what it holds rather than what this build would have written (#157 B4, F3). A file
    whose header predates the stamp but already holds budget obligations is named the least
    layout that reads them, :data:`BUDGET_LAYOUT` (#157 B4, F4/F6): the number is the least a
    reader must understand, and a file owing money must not be advertised as one that does not.
    A store whose layout is newer than this build's is refused before it is copied: such a file
    is not this build's to hand out as a backup, and a manifest naming a layout this build
    cannot open would let the restore appear to succeed and leave a data directory this build
    cannot use.
    """
    source = sqlite3.connect(str(store), timeout=30.0)
    try:
        written = int(source.execute("PRAGMA user_version").fetchone()[0])
        if written > SCHEMA_VERSION:
            raise BackupError(
                f"{store} was written with storage schema {written}; this PPMA reads up to "
                f"{SCHEMA_VERSION} — back it up with the PPMA that wrote it, or a later one"
            )
        copy = sqlite3.connect(str(target))
        try:
            source.backup(copy)
            # The copy is one file: no -wal next to it to lose.
            copy.execute("PRAGMA journal_mode = DELETE")
            copied = int(copy.execute("PRAGMA user_version").fetchone()[0])
            # The least layout that reads the rows, not this build's constant: after a later
            # layout change, an older build that still knows the money is not locked out (#157
            # B4, F6).
            schema = BUDGET_LAYOUT if copied < BUDGET_LAYOUT and _obligations(copy) else copied
            result = (fingerprint(copy), _spaces(copy), schema)
        finally:
            copy.close()
    finally:
        source.close()
    target.chmod(0o600)
    return result


def _copy_file(source: Path, target: Path, *, link_from: Path | None) -> bool:
    """Copy one file, owner-only; hard-link it from ``link_from`` when given. ``True`` if linked."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if link_from is not None:
        try:
            os.link(link_from, target)
            return True
        except OSError:
            pass  # another filesystem, or links unsupported: copy instead
    shutil.copyfile(source, target)
    target.chmod(0o600)
    return False


def write_copy(
    store: Path,
    files: Path,
    target: Path,
    *,
    previous: Path | None,
    ppma_version: str,
    now: datetime,
) -> set[str]:
    """Write a complete copy of ``store`` and ``files`` into the new directory ``target``.

    ``previous`` is the current copy, whose unchanged blobs are hard-linked. Returns the
    relative paths that were linked (already checked when ``previous`` was made). The manifest's
    ``schema`` is the version the copied file itself records, so a restore refuses the copy by
    what it holds, not by what this build assumes it holds (#157 B4, F3).
    """
    target.mkdir(mode=0o700)
    if not store.is_file():
        raise BackupError(f"no store at {store}")
    database = target / DATABASE
    marker, spaces, schema = _copy_database(store, database)
    linked: set[str] = set()
    hashes: dict[str, str] = {}
    if files.is_dir():
        for source in sorted(files.rglob("*")):
            relative = source.relative_to(files).as_posix()
            if not source.is_file() or source.name.startswith(".tmp-"):
                continue  # a directory, or a write the file store has not finished
            destination = target / FILES / relative
            old = previous / FILES / relative if previous is not None else None
            blob = _BLOB.match(relative) is not None
            reuse = (
                old
                if blob
                and old is not None
                and old.is_file()
                and old.stat().st_size == source.stat().st_size
                else None
            )
            try:
                if _copy_file(source, destination, link_from=reuse):
                    linked.add(relative)
            except FileNotFoundError:
                continue  # gone since the walk listed it
            # A blob's name is its digest (checked by ``check_copy``); metadata is hashed here.
            hashes[relative] = relative[7:] if blob else sha256_of(destination)
    manifest = {
        "format": FORMAT,
        "ppma_version": ppma_version,
        "schema": schema,
        "created_at": now.isoformat(),
        "spaces": list(spaces),
        "fingerprint": marker,
        "database": {"path": DATABASE, "sha256": sha256_of(database)},
        "files": hashes,
    }
    manifest_path = target / MANIFEST
    manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
    manifest_path.chmod(0o600)
    for path in (database, manifest_path, target):
        fsync(path)
    return linked


def _safe(relative: str) -> str:
    """``relative`` if it names a file inside a copy's ``files/``; ``BackupError`` for anything
    that could reach outside it (a backup may come from untrusted media)."""
    parts = relative.split("/")
    if (
        not relative
        or "\\" in relative
        or "\0" in relative
        or relative.startswith("/")
        or re.match(r"^[A-Za-z]:", relative)
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise BackupError(f"the manifest names an unsafe path: {relative!r}")
    return relative


def read_manifest(copy: Path) -> Manifest:
    """The manifest of ``copy``; ``BackupError`` if it is missing, unreadable or of a newer
    format."""
    try:
        raw: dict[str, Any] = json.loads((copy / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"{copy} has no readable {MANIFEST}: {exc}") from exc
    try:
        if int(raw["format"]) > FORMAT:
            raise BackupError(
                f"{copy} is in backup format {raw['format']}; this PPMA reads up to {FORMAT}"
            )
        return Manifest(
            ppma_version=str(raw["ppma_version"]),
            schema=int(raw["schema"]),
            created_at=datetime.fromisoformat(str(raw["created_at"])),
            spaces=tuple(str(space) for space in raw["spaces"]),
            fingerprint=str(raw["fingerprint"]),
            database_sha256=str(raw["database"]["sha256"]),
            files={_safe(str(key)): str(value) for key, value in dict(raw["files"]).items()},
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise BackupError(f"{copy}/{MANIFEST} is malformed: {exc}") from exc


def check_copy(copy: Path, *, trusted: Collection[str] = frozenset()) -> Manifest:
    """Check ``copy`` against its manifest: ``PRAGMA integrity_check``, the database's hash,
    every listed file present and its hash. Files in ``trusted`` (hard links to a copy already
    checked) are only checked for presence. ``BackupError`` on any mismatch.

    The layout is checked twice — the manifest's ``schema`` and the database's own
    ``user_version`` — and a copy is refused when either is newer than this build reads, or when
    the manifest understates the database it describes (#157 B4, F3). A manifest may name a
    newer layout than the header it describes: a file from before the stamp that already holds
    budget obligations is recorded as the layout that reads them (#157 B4, F4). It may not name
    one this build cannot read, whatever its database says (#157 B4, F5).
    """
    manifest = read_manifest(copy)
    database = copy / DATABASE
    if not database.is_file():
        raise BackupError(f"{copy} has no {DATABASE}")
    if sha256_of(database) != manifest.database_sha256:
        raise BackupError(f"{copy}/{DATABASE} does not match its manifest")
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        verdict = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
        written = int(connection.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"{copy}/{DATABASE} is not a readable database: {exc}") from exc
    finally:
        connection.close()
    if verdict != ["ok"]:
        raise BackupError(f"{copy}/{DATABASE} failed its integrity check: {verdict[:3]}")
    if written > SCHEMA_VERSION:
        raise BackupError(
            f"{copy} was written with storage schema {written}; this PPMA reads up to "
            f"{SCHEMA_VERSION} — restore it with the PPMA that wrote it, or a later one"
        )
    if manifest.schema > SCHEMA_VERSION:
        raise BackupError(
            f"{copy}/{MANIFEST} names storage schema {manifest.schema}; this PPMA reads up to "
            f"{SCHEMA_VERSION}"
        )
    if manifest.schema < written:
        raise BackupError(
            f"{copy}/{MANIFEST} names storage schema {manifest.schema}, but the database in it "
            f"is {written}"
        )
    for relative, expected in manifest.files.items():
        path = copy / FILES / relative
        if not path.is_file():
            raise BackupError(f"{copy} is missing {FILES}/{relative}")
        if relative not in trusted and sha256_of(path) != expected:
            raise BackupError(f"{copy}/{FILES}/{relative} does not match its manifest")
    return manifest


def restore_copy(copy: Path, store: Path, files: Path) -> None:
    """Put a checked ``copy`` into a data directory: the files under ``files`` first, then the
    database at ``store`` (written to a temporary name, then renamed: the commit point, so a
    cut-off restore never leaves a database without its files). The caller checked the copy
    and holds the data directory's lock."""
    manifest = read_manifest(copy)
    for relative in manifest.files:
        _copy_file(copy / FILES / relative, files / relative, link_from=None)
    temporary = store.with_name(f".{store.name}.restoring")
    shutil.copyfile(copy / DATABASE, temporary)
    temporary.chmod(0o600)
    fsync(temporary)
    for suffix in ("-wal", "-shm"):
        store.with_name(store.name + suffix).unlink(missing_ok=True)
    os.replace(temporary, store)
    fsync(store.parent)
