"""The backup root (#461): create-then-swap, incremental files, the pre-upgrade copy, restore."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.storage.adapters import _backup_copy
from ppma.storage.adapters import backup as backup_module
from ppma.storage.adapters._backup_copy import check_copy, fingerprint
from ppma.storage.adapters.backup import BackupError, BackupRoot, find_copy, restore
from ppma.storage.adapters.monetary_budget import SqliteMonetaryBudget
from ppma.storage.adapters.sqlite import BUDGET_LAYOUT, SCHEMA_VERSION, SqliteStateStore

T0 = datetime(2026, 10, 17, 9, 0, tzinfo=UTC)
BLOB_A = "a" * 64
BLOB_B = "b" * 64


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def data(tmp_path: Path) -> Path:
    directory = tmp_path / "data"
    (directory / "files" / "sha256").mkdir(parents=True)
    return directory


async def _schema(store: Path) -> None:
    state = SqliteStateStore(store)
    await state.close()


def _commit(store: Path, space: str = "me") -> None:
    """A stand-in for a commit: the space's version moves."""
    connection = sqlite3.connect(store)
    connection.execute(
        "INSERT INTO space_versions (space, version) VALUES (?, 1) "
        "ON CONFLICT(space) DO UPDATE SET version = version + 1",
        (space,),
    )
    connection.commit()
    connection.close()


def _blob(data: Path, name: str, content: bytes) -> None:
    (data / "files" / "sha256" / name).write_bytes(content)


def _root(tmp_path: Path, data: Path, clock: Clock, version: str = "1.0.0") -> BackupRoot:
    return BackupRoot(
        tmp_path / "backup",
        store=data / "ppma.sqlite",
        files=data / "files",
        ppma_version=version,
        clock=clock,
    )


def _state(tmp_path: Path) -> dict[str, object]:
    return dict(json.loads((tmp_path / "backup" / "state.json").read_text()))


def _copies(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "backup").iterdir() if p.is_dir())


def _digest(content: bytes) -> str:
    import hashlib

    return hashlib.sha256(content).hexdigest()


@pytest.mark.anyio
async def test_a_backup_runs_only_after_a_commit(tmp_path: Path, data: Path) -> None:
    await _schema(data / "ppma.sqlite")
    _commit(data / "ppma.sqlite")
    clock = Clock()
    root = _root(tmp_path, data, clock)

    first = await root.run_if_due()
    assert first is not None
    assert first.outcome == "ok"
    assert await root.run_if_due() is None  # nothing committed since

    _commit(data / "ppma.sqlite")
    clock.now += timedelta(minutes=5)
    second = await root.run_if_due()
    assert second is not None
    assert second.outcome == "ok"
    assert second.copy != first.copy
    assert _copies(tmp_path) == [second.copy]  # the old copy went after the swap
    assert _state(tmp_path)["current"] == second.copy
    current = await root.current()
    assert current is not None
    assert current.copy == second.copy


@pytest.mark.anyio
async def test_a_failed_run_keeps_the_old_copy(
    tmp_path: Path, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _schema(data / "ppma.sqlite")
    _blob(data, _digest(b"one"), b"one")
    clock = Clock()
    root = _root(tmp_path, data, clock)
    good = root.run_now()
    assert good is not None
    assert good.copy is not None
    before = sorted(p.relative_to(tmp_path) for p in (tmp_path / "backup" / good.copy).rglob("*"))

    def broken(copy: Path, *, trusted: object = ()) -> None:
        raise BackupError("the check failed")

    monkeypatch.setattr(backup_module, "check_copy", broken)
    _commit(data / "ppma.sqlite")
    failed = await root.run_if_due()
    assert failed is not None
    assert failed.outcome == "failed"
    assert failed.error == "the check failed"
    assert _state(tmp_path)["current"] == good.copy
    assert _copies(tmp_path) == [good.copy]  # no half-made copy left behind
    after = sorted(p.relative_to(tmp_path) for p in (tmp_path / "backup" / good.copy).rglob("*"))
    assert after == before


@pytest.mark.anyio
async def test_an_interrupted_run_is_swept_and_the_copy_stands(tmp_path: Path, data: Path) -> None:
    await _schema(data / "ppma.sqlite")
    root = _root(tmp_path, data, Clock())
    good = root.run_now()
    assert good is not None
    cut_off = tmp_path / "backup" / ".ppma-new-deadbeef0000"
    (cut_off / "files").mkdir(parents=True)
    unrelated = tmp_path / "backup" / "copy-of-my-notes"
    unrelated.mkdir()

    assert await root.run_if_due() is None
    assert not cut_off.exists()
    assert unrelated.is_dir()  # never ours: never removed
    assert _state(tmp_path)["current"] == good.copy


@pytest.mark.anyio
async def test_a_copy_is_checked_against_its_manifest(tmp_path: Path, data: Path) -> None:
    await _schema(data / "ppma.sqlite")
    _blob(data, BLOB_A, b"not what the name says")
    report = _root(tmp_path, data, Clock()).run_now()
    assert report is not None
    assert report.outcome == "failed"
    assert "does not match its manifest" in str(report.error)
    assert not (tmp_path / "backup" / "state.json").exists()


@pytest.mark.anyio
async def test_files_are_copied_incrementally(tmp_path: Path, data: Path) -> None:
    await _schema(data / "ppma.sqlite")
    kept, dropped, added = b"kept photo", b"dropped pdf", b"new export"
    _blob(data, _digest(kept), kept)
    _blob(data, _digest(dropped), dropped)
    clock = Clock()
    root = _root(tmp_path, data, clock)
    first = root.run_now()
    assert first is not None
    assert first.copy is not None
    kept_inode = (tmp_path / "backup" / first.copy / "files" / "sha256" / _digest(kept)).stat()

    (data / "files" / "sha256" / _digest(dropped)).unlink()
    _blob(data, _digest(added), added)
    _commit(data / "ppma.sqlite")
    clock.now += timedelta(minutes=5)
    second = await root.run_if_due()
    assert second is not None
    assert second.copy is not None
    blobs = tmp_path / "backup" / second.copy / "files" / "sha256"
    assert sorted(p.name for p in blobs.iterdir()) == sorted([_digest(kept), _digest(added)])
    # The unchanged blob was linked, not copied again.
    assert (blobs / _digest(kept)).stat().st_ino == kept_inode.st_ino
    manifest = json.loads((tmp_path / "backup" / second.copy / "manifest.json").read_text())
    assert set(manifest["files"]) == {f"sha256/{_digest(kept)}", f"sha256/{_digest(added)}"}


@pytest.mark.anyio
async def test_the_pre_upgrade_copy_is_kept_then_removed(tmp_path: Path, data: Path) -> None:
    await _schema(data / "ppma.sqlite")
    clock = Clock()
    old = _root(tmp_path, data, clock, version="1.0.0").run_now()
    assert old is not None

    upgraded = _root(tmp_path, data, clock, version="1.1.0")
    clock.now += timedelta(hours=1)
    assert await upgraded.run_if_due() is None  # nothing new: the old copy stays current
    _commit(data / "ppma.sqlite")
    first = await upgraded.run_if_due()
    assert first is not None
    assert first.ppma_version == "1.1.0"
    state = _state(tmp_path)
    assert state["current"] == first.copy
    assert state["previous"] == {
        "copy": old.copy,
        "ppma_version": "1.0.0",
        "since": clock.now.isoformat(),
    }

    for _ in range(3):  # more backups of the new version: still at most two copies
        _commit(data / "ppma.sqlite")
        clock.now += timedelta(days=1)
        latest = await upgraded.run_if_due()
        assert latest is not None
        assert _copies(tmp_path) == sorted([str(old.copy), str(latest.copy)])

    assert latest is not None
    clock.now += timedelta(days=4, minutes=1)  # 7 days since the upgrade's first backup
    assert await upgraded.run_if_due() is None
    assert _state(tmp_path)["previous"] is None
    assert _copies(tmp_path) == [str(latest.copy)]


@pytest.mark.anyio
async def test_restore_round_trip(tmp_path: Path, data: Path) -> None:
    await _schema(data / "ppma.sqlite")
    _commit(data / "ppma.sqlite", "me")
    _blob(data, _digest(b"photo"), b"photo")
    (data / "files" / "spaces" / "me").mkdir(parents=True)
    (data / "files" / "spaces" / "me" / f"{_digest(b'photo')}.json").write_text("{}")
    report = _root(tmp_path, data, Clock()).run_now()
    assert report is not None
    assert report.outcome == "ok"

    target = tmp_path / "restored"
    (target / "files").mkdir(parents=True)
    manifest = restore(
        tmp_path / "backup",
        store=target / "ppma.sqlite",
        files=target / "files",
        ppma_version="1.0.0",
    )
    assert manifest.spaces == ("me",)
    connection = sqlite3.connect(target / "ppma.sqlite")
    assert connection.execute("SELECT version FROM space_versions").fetchall() == [(1,)]
    connection.close()
    assert (target / "files" / "sha256" / _digest(b"photo")).read_bytes() == b"photo"
    assert (target / "files" / "spaces" / "me" / f"{_digest(b'photo')}.json").is_file()


@pytest.mark.anyio
async def test_restore_refuses_a_newer_or_damaged_backup(tmp_path: Path, data: Path) -> None:
    await _schema(data / "ppma.sqlite")
    _blob(data, _digest(b"photo"), b"photo")
    report = _root(tmp_path, data, Clock(), version="2.0.0").run_now()
    assert report is not None
    target = tmp_path / "restored"
    target.mkdir()
    kwargs = {"store": target / "ppma.sqlite", "files": target / "files"}

    with pytest.raises(BackupError, match=r"made by PPMA 2\.0\.0, newer"):
        restore(tmp_path / "backup", ppma_version="1.9.0", **kwargs)

    copy = find_copy(tmp_path / "backup")
    manifest = json.loads((copy / "manifest.json").read_text())
    (copy / "manifest.json").write_text(json.dumps({**manifest, "schema": 99}))
    with pytest.raises(BackupError, match="storage schema 99"):
        restore(tmp_path / "backup", ppma_version="2.0.0", **kwargs)

    (copy / "manifest.json").write_text(json.dumps(manifest))
    (copy / "files" / "sha256" / _digest(b"photo")).write_bytes(b"tampered")
    with pytest.raises(BackupError, match="does not match its manifest"):
        restore(copy, ppma_version="2.0.0", **kwargs)
    assert not (target / "ppma.sqlite").exists()


@pytest.mark.anyio
async def test_a_backup_names_the_layout_of_the_file_it_copied(tmp_path: Path, data: Path) -> None:
    """F3: the manifest describes the copied file, not the build that took the copy."""
    store = data / "ppma.sqlite"
    await _schema(store)
    _commit(store)
    with closing(sqlite3.connect(store)) as connection:  # a file from before the stamp
        connection.execute("PRAGMA user_version = 0")
        connection.commit()

    report = _root(tmp_path, data, Clock()).run_now()
    assert report is not None
    assert report.outcome == "ok"
    assert report.copy is not None
    manifest = json.loads((tmp_path / "backup" / report.copy / "manifest.json").read_text())
    assert manifest["schema"] == 0, "an unversioned file is not reported as this build's layout"


@pytest.mark.anyio
async def test_a_backup_of_an_unstamped_file_with_obligations_names_the_layout_that_reads_them(
    tmp_path: Path, data: Path
) -> None:
    """F4: a file written before the stamp can already hold promised money."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    with closing(sqlite3.connect(store)) as connection:  # as a build before the stamp left it
        connection.execute("PRAGMA user_version = 0")
        connection.commit()

    report = _root(tmp_path, data, Clock()).run_now()
    assert report is not None
    assert report.outcome == "ok"
    assert report.copy is not None
    manifest = json.loads((tmp_path / "backup" / report.copy / "manifest.json").read_text())
    assert manifest["schema"] == BUDGET_LAYOUT, (
        "a manifest naming 0 would let a layout-1 build restore promised money it cannot see"
    )
    assert BUDGET_LAYOUT <= SCHEMA_VERSION, "the least reading layout is one this build reads"


@pytest.mark.anyio
async def test_a_newer_database_is_not_backed_up(tmp_path: Path, data: Path) -> None:
    """F3: this build does not hand out a backup of a file it cannot open."""
    store = data / "ppma.sqlite"
    await _schema(store)
    _commit(store)
    with closing(sqlite3.connect(store)) as connection:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        connection.commit()

    report = _root(tmp_path, data, Clock()).run_now()
    assert report is not None
    assert report.outcome == "failed"
    assert "storage schema" in str(report.error)
    assert not list((tmp_path / "backup").glob("copy-*")), "no half-made copy is left behind"


@pytest.mark.anyio
async def test_a_restore_refuses_a_manifest_that_understates_its_database(
    tmp_path: Path, data: Path
) -> None:
    """F3: the manifest is not believed over the database's own header."""
    await _schema(data / "ppma.sqlite")
    _commit(data / "ppma.sqlite")
    report = _root(tmp_path, data, Clock()).run_now()
    assert report is not None
    assert report.copy is not None
    copy = tmp_path / "backup" / report.copy
    manifest = json.loads((copy / "manifest.json").read_text())
    assert manifest["schema"] == SCHEMA_VERSION
    (copy / "manifest.json").write_text(json.dumps({**manifest, "schema": SCHEMA_VERSION - 1}))
    target = tmp_path / "restored"
    target.mkdir()

    with pytest.raises(BackupError, match="names storage schema"):
        restore(
            tmp_path / "backup",
            store=target / "ppma.sqlite",
            files=target / "files",
            ppma_version="1.0.0",
        )
    assert not (target / "ppma.sqlite").exists()


@pytest.mark.anyio
async def test_a_copy_for_a_newer_layout_is_refused_by_the_check(
    tmp_path: Path, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F3: the check reads the copy's own version, independently of its manifest."""
    await _schema(data / "ppma.sqlite")
    report = _root(tmp_path, data, Clock()).run_now()
    assert report is not None
    assert report.copy is not None

    monkeypatch.setattr(_backup_copy, "SCHEMA_VERSION", SCHEMA_VERSION - 1)
    with pytest.raises(BackupError, match=f"written with storage schema {SCHEMA_VERSION}"):
        check_copy(tmp_path / "backup" / report.copy)


@pytest.mark.anyio
async def test_a_copy_naming_a_newer_layout_is_refused_by_the_check(
    tmp_path: Path, data: Path
) -> None:
    """F5: a manifest on untrusted media cannot claim a layout this build does not read."""
    await _schema(data / "ppma.sqlite")
    report = _root(tmp_path, data, Clock()).run_now()
    assert report is not None
    assert report.copy is not None
    copy = tmp_path / "backup" / report.copy
    manifest = json.loads((copy / "manifest.json").read_text())
    (copy / "manifest.json").write_text(json.dumps({**manifest, "schema": SCHEMA_VERSION + 1}))

    with pytest.raises(BackupError, match="names storage schema"):
        check_copy(copy)


def test_a_path_that_is_no_backup_is_refused(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="neither a PPMA backup"):
        find_copy(tmp_path)


def test_newer_version_compares_releases() -> None:
    assert backup_module.newer_version("0.2.0", "0.1.9")
    assert not backup_module.newer_version("0.1.0", "0.1")
    assert not backup_module.newer_version("0.1.0", "0.10.0")
    # Dev builds of the next nightly (ADR-0021 Amendment 14): after the last tag, before their
    # own nightly, in build order; a nightly before the next stable; a local part is ignored.
    assert backup_module.newer_version("0.1.1.dev140", "0.1.1.dev137+dirty")
    assert backup_module.newer_version("0.1.1.dev1", "0.1.0")
    assert backup_module.newer_version("0.1.1", "0.1.1.dev999")
    assert backup_module.newer_version("0.1.2.dev1", "0.1.1")
    assert backup_module.newer_version("0.2.0", "0.1.17")
    assert not backup_module.newer_version("0.1.1.dev5", "0.1.1")
    assert not backup_module.newer_version("0.1.0+unknown", "0.1.0")


@pytest.mark.anyio
@pytest.mark.parametrize("key", ["../../outside", "/etc/evil", "sha256/../../x", "spaces\\..\\x"])
async def test_restore_refuses_paths_outside_the_copy(tmp_path: Path, data: Path, key: str) -> None:
    await _schema(data / "ppma.sqlite")
    _root(tmp_path, data, Clock()).run_now()
    copy = find_copy(tmp_path / "backup")
    manifest = json.loads((copy / "manifest.json").read_text())
    manifest["files"][key] = _digest(b"payload")
    (copy / "manifest.json").write_text(json.dumps(manifest))
    target = tmp_path / "restored"
    target.mkdir()
    with pytest.raises(BackupError, match="unsafe path"):
        restore(copy, store=target / "ppma.sqlite", files=target / "files", ppma_version="1.0.0")
    assert not (tmp_path / "outside").exists()


def test_a_backup_root_naming_another_directory_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "backup"
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "manifest.json").write_text("{}")
    root.mkdir()
    (root / "state.json").write_text(json.dumps({"current": "../elsewhere"}))
    with pytest.raises(BackupError, match="no current backup copy"):
        find_copy(root)


@pytest.mark.anyio
async def test_restore_writes_the_database_last(
    tmp_path: Path, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _schema(data / "ppma.sqlite")
    _blob(data, _digest(b"photo"), b"photo")
    _root(tmp_path, data, Clock()).run_now()
    target = tmp_path / "restored"
    target.mkdir()

    def cut(*args: object, **kwargs: object) -> bool:
        raise OSError("the medium went away")

    from ppma.storage.adapters import _backup_copy

    monkeypatch.setattr(_backup_copy, "_copy_file", cut)
    with pytest.raises(OSError, match="went away"):
        restore(
            tmp_path / "backup",
            store=target / "ppma.sqlite",
            files=target / "files",
            ppma_version="1.0.0",
        )
    assert not (target / "ppma.sqlite").exists()  # no database without its files


@pytest.mark.anyio
async def test_a_state_file_a_cut_off_write_left_is_swept(tmp_path: Path, data: Path) -> None:
    await _schema(data / "ppma.sqlite")
    root = _root(tmp_path, data, Clock())
    root.run_now()
    orphan = tmp_path / "backup" / ".state.json.deadbeef"
    orphan.write_text("{}")
    unrelated = tmp_path / "backup" / "notes.txt"
    unrelated.write_text("mine")
    assert await root.run_if_due() is None
    assert not orphan.exists()
    assert unrelated.exists()  # never ours: never removed


@pytest.mark.anyio
async def test_due_backup_captures_budget_only_liability_changes(
    tmp_path: Path, data: Path
) -> None:
    """#157 B4: reserve/unknown/settle must trigger a backup without a Core commit."""
    store = data / "ppma.sqlite"
    await _schema(store)
    clock = Clock()
    root = _root(tmp_path, data, clock)
    first = await root.run_if_due()
    assert first is not None
    assert first.outcome == "ok"
    assert await root.run_if_due() is None

    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
        clock.now += timedelta(minutes=5)
        reserved = await root.run_if_due()
        assert reserved is not None
        assert reserved.outcome == "ok"
        assert reserved.copy != first.copy
        assert await root.run_if_due() is None

        await budget.mark_unknown("physical-1")
        clock.now += timedelta(minutes=5)
        unknown = await root.run_if_due()
        assert unknown is not None
        assert unknown.outcome == "ok"
        assert unknown.copy != reserved.copy
        assert await root.run_if_due() is None

        await budget.settle("physical-1", actual=20)
        clock.now += timedelta(minutes=5)
        settled = await root.run_if_due()
        assert settled is not None
        assert settled.outcome == "ok"
        assert settled.copy != unknown.copy
        assert await root.run_if_due() is None

    # The snapshot, not just the live file, must hold the final obligation.
    assert settled.copy is not None
    async with SqliteMonetaryBudget(root.root / settled.copy / "ppma.sqlite") as restored:
        attempt = await restored.get("physical-1")
        assert attempt is not None
        assert (attempt.status, attempt.actual, attempt.reserved) == ("settled", 20, 60)


@pytest.mark.anyio
async def test_budget_revision_fast_path_survives_backup_and_atomic_rollback(
    tmp_path: Path, data: Path
) -> None:
    """#157 B4: no full table scan, and rolled-back liabilities never advance a copy."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
        check = sqlite3.connect(store, isolation_level=None)
        try:
            statements: list[str] = []
            check.set_trace_callback(statements.append)
            marker = fingerprint(check)
            assert marker.endswith(":r3")  # day + dispatch + reservation.
            assert not any("FROM budget_reservations ORDER BY" in sql for sql in statements)
            check.set_trace_callback(None)
            check.execute("BEGIN IMMEDIATE")
            check.execute(
                "UPDATE budget_reservations SET status = 'unknown' WHERE attempt_id = ?",
                ("physical-1",),
            )
            assert fingerprint(check).endswith(":r4")
            check.execute("ROLLBACK")
            assert fingerprint(check) == marker
        finally:
            check.close()

        clock = Clock()
        root = _root(tmp_path, data, clock)
        initial = await root.run_if_due()
        assert initial is not None
        assert initial.outcome == "ok"
        assert await root.run_if_due() is None
        await budget.mark_unknown("physical-1")
        clock.now += timedelta(minutes=5)
        changed = await root.run_if_due()
        assert changed is not None
        assert changed.outcome == "ok"
        assert changed.copy is not None
        with closing(sqlite3.connect(root.root / changed.copy / "ppma.sqlite")) as copied:
            assert fingerprint(copied).endswith(":r4")
        assert await root.run_if_due() is None


@pytest.mark.anyio
async def test_legacy_budget_without_revision_triggers_upgrades_without_losing_changes(
    tmp_path: Path, data: Path
) -> None:
    """#157 B4: legacy fallback works until adapter initialization installs triggers."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as ledger:
        await ledger.reserve(
            "me",
            "dispatch-1",
            "legacy",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    connection = sqlite3.connect(store)
    try:
        for table in ("budget_days", "budget_dispatches", "budget_reservations"):
            for event in ("insert", "update", "delete"):
                connection.execute(f"DROP TRIGGER budget_rev_{table}_{event}")
        connection.execute("DROP TABLE budget_revision")
        connection.commit()
        assert ":b" in fingerprint(connection)
    finally:
        connection.close()

    clock = Clock()
    root = _root(tmp_path, data, clock)
    first = await root.run_if_due()
    assert first is not None
    assert first.outcome == "ok"
    async with SqliteMonetaryBudget(store) as migrated:
        # A migration changes the fingerprint even when no budget row changes.
        clock.now += timedelta(minutes=5)
        upgraded = await root.run_if_due()
        assert upgraded is not None
        assert upgraded.outcome == "ok"
        assert upgraded.copy != first.copy
        assert await root.run_if_due() is None
        await migrated.mark_unknown("legacy")
        clock.now += timedelta(minutes=5)
        changed = await root.run_if_due()
        assert changed is not None
        assert changed.outcome == "ok"
        assert changed.copy is not None
        with closing(sqlite3.connect(root.root / changed.copy / "ppma.sqlite")) as copied:
            assert fingerprint(copied).endswith(":r1")


@pytest.mark.parametrize("drop_revision", [False, True])
@pytest.mark.anyio
async def test_missing_budget_trigger_repair_cannot_hide_uncopied_liability(
    tmp_path: Path, data: Path, drop_revision: bool
) -> None:
    """#157 B4: a trigger gap cannot restore an old backup fingerprint."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    clock = Clock()
    root = _root(tmp_path, data, clock)
    first = await root.run_if_due()
    assert first is not None
    assert first.outcome == "ok"

    # Simulate a partially migrated / externally repaired store. The status
    # write happens with its UPDATE trigger absent, so the revision stays old.
    with closing(sqlite3.connect(store)) as connection:
        previous = fingerprint(connection)
        connection.execute("DROP TRIGGER budget_rev_budget_reservations_update")
        if drop_revision:
            connection.execute("DROP TABLE budget_revision")
        connection.execute(
            "UPDATE budget_reservations SET status = 'unknown' WHERE attempt_id = ?",
            ("physical-1",),
        )
        connection.commit()
        assert ":b" in fingerprint(connection)

    # The adapter repair must change the marker even without a further
    # budget mutation. A recreated tracking table gets a fresh generation.
    async with SqliteMonetaryBudget(store) as repaired:
        attempt = await repaired.get("physical-1")
        assert attempt is not None
        assert attempt.status == "unknown"
        clock.now += timedelta(minutes=5)
        restored = await root.run_if_due()
        assert restored is not None
        assert restored.outcome == "ok"
        assert restored.copy != first.copy
        assert restored.copy is not None
        with closing(sqlite3.connect(root.root / restored.copy / "ppma.sqlite")) as copied:
            assert fingerprint(copied) != previous
            status = copied.execute(
                "SELECT status FROM budget_reservations WHERE attempt_id = ?",
                ("physical-1",),
            ).fetchone()
            assert status is not None
            assert status[0] == "unknown"


@pytest.mark.parametrize("wrong_table", [True, False])
@pytest.mark.anyio
async def test_budget_revision_rejects_wrong_table_or_noop_triggers(
    data: Path, wrong_table: bool
) -> None:
    """F5: same-named triggers must not mask an untracked budget liability."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    with closing(sqlite3.connect(store)) as connection:
        before = fingerprint(connection)
        assert ":r" in before
        connection.execute("DROP TRIGGER budget_rev_budget_reservations_update")
        if wrong_table:
            connection.execute("CREATE TABLE budget_shadow (id INTEGER)")
            connection.execute(
                "CREATE TRIGGER budget_rev_budget_reservations_update "
                "AFTER UPDATE ON budget_shadow BEGIN "
                "UPDATE budget_revision SET revision = revision + 1 WHERE id = 1; END"
            )
        else:
            connection.execute(
                "CREATE TRIGGER budget_rev_budget_reservations_update "
                "AFTER UPDATE ON budget_reservations BEGIN SELECT 1; END"
            )
        connection.execute(
            "UPDATE budget_reservations SET status = 'unknown' WHERE attempt_id = ?",
            ("physical-1",),
        )
        connection.commit()
        after = fingerprint(connection)
        assert ":b" in after, "untrusted revision triggers must use full-row hashing"
        assert after != before


@pytest.mark.parametrize("missing_column", ["revision", "generation"])
@pytest.mark.anyio
async def test_budget_revision_schema_drift_falls_back_to_hash(
    data: Path, missing_column: str
) -> None:
    """F4: a foreign revision table must not disable budget backups."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    with closing(sqlite3.connect(store)) as connection:
        connection.execute("DROP TABLE budget_revision")
        if missing_column == "revision":
            connection.execute(
                "CREATE TABLE budget_revision (id INTEGER PRIMARY KEY, generation TEXT)"
            )
        else:
            connection.execute(
                "CREATE TABLE budget_revision (id INTEGER PRIMARY KEY, revision INTEGER)"
            )
        connection.execute("INSERT INTO budget_revision (id) VALUES (1)")
        connection.commit()
        before = fingerprint(connection)
        assert ":b" in before
        # With a foreign table the adapter triggers cannot update its counter;
        # remove the update trigger to simulate external untracked mutation.
        connection.execute("DROP TRIGGER budget_rev_budget_reservations_update")
        connection.execute(
            "UPDATE budget_reservations SET status = 'unknown' WHERE attempt_id = ?",
            ("physical-1",),
        )
        connection.commit()
        assert fingerprint(connection) != before


@pytest.mark.parametrize("variant", ["update_of", "when_false", "string_literal"])
@pytest.mark.anyio
async def test_budget_revision_rejects_restricted_or_inert_trigger(
    data: Path, variant: str
) -> None:
    """F6: substring matches do not prove every liability mutation was tracked."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    with closing(sqlite3.connect(store)) as connection:
        before = fingerprint(connection)
        assert ":r" in before
        connection.execute("DROP TRIGGER budget_rev_budget_reservations_update")
        prefix = "CREATE TRIGGER budget_rev_budget_reservations_update "
        if variant == "update_of":
            ddl = (
                prefix
                + "AFTER UPDATE OF reserved ON budget_reservations BEGIN "
                + "UPDATE budget_revision SET revision = revision + 1 WHERE id = 1; END"
            )
        elif variant == "when_false":
            ddl = (
                prefix
                + "AFTER UPDATE ON budget_reservations WHEN 0 BEGIN "
                + "UPDATE budget_revision SET revision = revision + 1 WHERE id = 1; END"
            )
        else:
            ddl = (
                prefix
                + "AFTER UPDATE ON budget_reservations BEGIN "
                + "SELECT 'UPDATE budget_revision SET revision = revision + 1 WHERE id = 1'; END"
            )
        connection.execute(ddl)
        connection.execute(
            "UPDATE budget_reservations SET status = 'unknown' WHERE attempt_id = ?",
            ("physical-1",),
        )
        connection.commit()
        after = fingerprint(connection)
        assert ":b" in after
        assert after != before


@pytest.mark.anyio
async def test_reopening_budget_repairs_noncanonical_trigger_before_next_liability(
    data: Path,
) -> None:
    """F9: an incorrect same-named trigger must be healed and rotate generation."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    with closing(sqlite3.connect(store)) as connection:
        before = fingerprint(connection)
        assert ":r" in before
        connection.execute("DROP TRIGGER budget_rev_budget_reservations_update")
        connection.execute(
            "CREATE TRIGGER budget_rev_budget_reservations_update "
            "AFTER UPDATE ON budget_reservations WHEN 0 BEGIN "
            "UPDATE budget_revision SET revision = revision + 1 WHERE id = 1; END"
        )
        connection.execute(
            "UPDATE budget_reservations SET status = 'unknown' WHERE attempt_id = ?",
            ("physical-1",),
        )
        connection.commit()
        assert ":b" in fingerprint(connection)

    async with SqliteMonetaryBudget(store) as repaired:
        attempt = await repaired.get("physical-1")
        assert attempt is not None
        assert attempt.status == "unknown"
    with closing(sqlite3.connect(store)) as connection:
        repaired_marker = fingerprint(connection)
        assert ":r" in repaired_marker
        assert repaired_marker != before, "trigger repair rotates the revision generation"
        connection.execute(
            "UPDATE budget_reservations SET status = 'pending' WHERE attempt_id = ?",
            ("physical-1",),
        )
        connection.commit()
        assert fingerprint(connection) != repaired_marker


@pytest.mark.parametrize(
    "foreign_body",
    [
        "UPDATE budget_revision SET revision = revision + 2 WHERE id = 1;",
        "UPDATE budget_revision SET revision = revision + 1 WHERE id = 1; SELECT 1;",
    ],
)
@pytest.mark.anyio
async def test_foreign_budget_revision_trigger_is_never_overwritten(
    data: Path, foreign_body: str
) -> None:
    """F10: unknown/newer trigger DDL fails closed, without downgrading its semantics."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    name = "budget_rev_budget_reservations_update"
    with closing(sqlite3.connect(store)) as connection:
        connection.execute(f"DROP TRIGGER {name}")
        connection.execute(
            f"CREATE TRIGGER {name} AFTER UPDATE ON budget_reservations BEGIN "
            + foreign_body
            + " END"
        )
        connection.commit()
        ddl = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?", (name,)
        ).fetchone()
        row = connection.execute(
            "SELECT revision, generation FROM budget_revision WHERE id=1"
        ).fetchone()
        assert ddl is not None
        assert row is not None
        assert ":b" in fingerprint(connection)
    with pytest.raises(ValueError, match="unknown budget revision trigger"):
        SqliteMonetaryBudget(store)
    with closing(sqlite3.connect(store)) as connection:
        after_ddl = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?", (name,)
        ).fetchone()
        after_row = connection.execute(
            "SELECT revision, generation FROM budget_revision WHERE id=1"
        ).fetchone()
        assert after_ddl == ddl
        assert after_row == row
        assert ":b" in fingerprint(connection)


@pytest.mark.anyio
async def test_foreign_revision_schema_refuses_budget_writes_but_allows_safe_backup_hash(
    data: Path,
) -> None:
    """F7: incompatible tracking tables must fail explicitly, never bypass admission."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    with closing(sqlite3.connect(store)) as connection:
        connection.execute("DROP TABLE budget_revision")
        connection.execute("CREATE TABLE budget_revision (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO budget_revision (id) VALUES (1)")
        connection.commit()
        assert ":b" in fingerprint(connection)
    with pytest.raises(ValueError, match="incompatible budget_revision schema"):
        SqliteMonetaryBudget(store)
    with closing(sqlite3.connect(store)) as connection:
        assert ":b" in fingerprint(connection)
        assert connection.execute(
            "SELECT status FROM budget_reservations WHERE attempt_id = ?",
            ("physical-1",),
        ).fetchone() == ("pending",)


@pytest.mark.anyio
async def test_nonfinite_budget_revision_falls_back_to_liability_hash(data: Path) -> None:
    """F14: a corrupt SQLite REAL infinity must not abort periodic backup checks."""
    store = data / "ppma.sqlite"
    await _schema(store)
    async with SqliteMonetaryBudget(store) as budget:
        await budget.reserve(
            "me",
            "dispatch-1",
            "physical-1",
            at=T0,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
    with closing(sqlite3.connect(store)) as connection:
        # SQLite accepts Inf in an INTEGER-affinity column (REAL storage class)
        # and int(float("inf")) raises OverflowError.
        connection.execute("UPDATE budget_revision SET revision = ? WHERE id = 1", (float("inf"),))
        connection.commit()
        row = connection.execute("SELECT revision FROM budget_revision WHERE id = 1").fetchone()
        assert row is not None
        assert row[0] == float("inf")
        before = fingerprint(connection)
        assert ":b" in before, "corrupt marker must fall back to complete budget-row hashing"
        connection.execute(
            "UPDATE budget_reservations SET status = 'unknown' WHERE attempt_id = ?",
            ("physical-1",),
        )
        connection.commit()
        after = fingerprint(connection)
        assert ":b" in after
        assert after != before, "unknown-cost liability must still trigger a backup"
