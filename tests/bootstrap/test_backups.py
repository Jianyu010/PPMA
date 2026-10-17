"""Automatic backup, ``ppma backup`` and ``ppma restore`` on the default path (#461)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.bootstrap.backups import (
    BackupError,
    check_backup_dir,
    default_backup_dir,
    restore_into,
)
from ppma.bootstrap.data_dir import DataDir, DataDirInUse, default_data_dir
from ppma.cli import main
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers

SPACE = "me"


async def _post(app: FastAPI, type_: str = "notes.page_saved") -> None:
    response = await helpers.request(
        app,
        "POST",
        f"/v0/spaces/{SPACE}/messages",
        headers={**helpers.AUTH, **helpers.JSON_HEADERS},
        body=helpers.json_body(MessageBatch(messages=[helpers.event(SPACE, type_)])),
    )
    assert response.status == 202
    assert await app.state.runtime.settle(5.0)


async def _status(app: FastAPI) -> dict[str, Any]:
    response = await helpers.request(app, "GET", "/_local/status", headers=helpers.AUTH)
    assert response.status == 200
    body = json.loads(response.body)
    assert isinstance(body, dict)
    return body


async def _backed_up(app: FastAPI, after: str | None = None) -> dict[str, object]:
    """Wait for a good automatic backup newer than ``after``; the status's ``backup``."""
    for _ in range(500):
        backup = (await _status(app))["backup"]
        assert isinstance(backup, dict)
        last = backup["last"]
        if isinstance(last, dict) and last["outcome"] == "ok" and last["copy"] != after:
            return backup
        await asyncio.sleep(0.01)
    raise AssertionError("no backup was made")


def test_the_backup_dir_sits_next_to_the_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert default_backup_dir(default_data_dir()) == tmp_path / ".local" / "share" / "ppma-backup"
    with pytest.raises(ValueError, match="outside the data directory"):
        check_backup_dir(tmp_path / "data" / "backup", tmp_path / "data")
    with pytest.raises(ValueError, match="outside the data directory"):
        build("default", data_dir=tmp_path / "d", backup_dir=tmp_path)


@pytest.mark.anyio
async def test_serve_backs_up_after_a_commit_and_restore_brings_it_back(tmp_path: Path) -> None:
    data, backups = tmp_path / "data", tmp_path / "backup"
    app = build("default", data_dir=data, backup_dir=backups, backup_interval=0.02)
    async with app.router.lifespan_context(app):
        await _post(app)
        status = await _backed_up(app)
        assert status["location"] == str(backups)
        timer = app.state.runtime.backups
        await timer.tick()  # everything committed so far is in the copy now
        head = await app.state.views._state.version(SPACE)
        copy = timer.snapshot()["last"]["copy"]
        await asyncio.sleep(0.1)  # quiet: no new copy without a new commit
        assert await timer.tick() is None
        assert timer.snapshot()["last"]["copy"] == copy
        assert sorted(p.name for p in backups.iterdir() if p.name.startswith("copy-")) == [copy]

    restored = tmp_path / "restored"
    report = restore_into(backups, restored)
    assert report.outcome == "ok"
    again = build("default", data_dir=restored)
    async with again.router.lifespan_context(again):
        assert await again.state.views._state.version(SPACE) == head
        assert (await _status(again))["backup"] is None  # off unless asked for


@pytest.mark.anyio
async def test_status_after_a_restart_shows_the_last_backup(tmp_path: Path) -> None:
    data, backups = tmp_path / "data", tmp_path / "backup"
    app = build("default", data_dir=data, backup_dir=backups, backup_interval=0.02)
    async with app.router.lifespan_context(app):
        await _post(app)
        await _backed_up(app)
    made = app.state.runtime.backups.snapshot()["last"]["copy"]
    again = build("default", data_dir=data, backup_dir=backups, backup_interval=60)
    async with again.router.lifespan_context(again):
        for _ in range(100):
            backup = (await _status(again))["backup"]
            assert isinstance(backup, dict)
            if backup["last"] is not None:
                break
            await asyncio.sleep(0.01)
        assert backup["last_ok_at"] is not None
        assert backup["last"]["copy"] == made


@pytest.mark.anyio
async def test_restore_refuses_a_locked_or_used_data_dir(tmp_path: Path) -> None:
    data, backups = tmp_path / "data", tmp_path / "backup"
    app = build("default", data_dir=data)
    async with app.router.lifespan_context(app):
        await _post(app)
        assert main(["backup", str(backups), "--data-dir", str(data)]) == 0
        with pytest.raises(DataDirInUse):
            restore_into(backups, data)
        target = tmp_path / "busy"
        holder = DataDir(target)
        holder.acquire()
        try:
            assert main(["restore", str(backups), "--data-dir", str(target)]) == 1
        finally:
            holder.release()
    with pytest.raises(BackupError, match="already holds PPMA data"):
        restore_into(backups, data)
    assert main(["restore", str(backups), "--data-dir", str(tmp_path / "fresh")]) == 0
    assert (tmp_path / "fresh" / "ppma.sqlite").stat().st_mode & 0o777 == 0o600


def test_ppma_backup_without_data_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["backup", str(tmp_path / "b"), "--data-dir", str(tmp_path / "none")]) == 1
    assert "no PPMA data" in capsys.readouterr().err


@pytest.mark.anyio
async def test_an_interrupted_restore_can_be_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, backups = tmp_path / "data", tmp_path / "backup"
    app = build("default", data_dir=data)
    async with app.router.lifespan_context(app):
        await _post(app)
        assert main(["backup", str(backups), "--data-dir", str(data)]) == 0
    target = tmp_path / "target"
    from ppma.storage.adapters import _backup_copy

    real = _backup_copy.restore_copy

    def cut(copy: Path, store: Path, files: Path) -> None:
        (files / "sha256").mkdir(parents=True, exist_ok=True)
        (files / "sha256" / "partial").write_bytes(b"half")
        raise OSError("killed")

    monkeypatch.setattr("ppma.storage.adapters.backup.restore_copy", cut)
    with pytest.raises(OSError, match="killed"):
        restore_into(backups, target)
    monkeypatch.setattr("ppma.storage.adapters.backup.restore_copy", real)
    assert restore_into(backups, target).outcome == "ok"
    assert not (target / "files" / "sha256" / "partial").exists()
    assert not (target / "ppma.restoring").exists()


def test_a_nested_backup_dir_is_an_error_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    DataDir(data).prepare()
    assert main(["backup", str(data / "inside"), "--data-dir", str(data)]) == 1
    assert "outside the data directory" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["serve", "--data-dir", str(data), "--backup-dir", str(data / "inside")])
    assert "outside the data directory" in capsys.readouterr().err


def test_serve_refuses_a_directory_an_interrupted_restore_left(tmp_path: Path) -> None:
    data = tmp_path / "data"
    DataDir(data).prepare()
    (data / "ppma.restoring").touch()
    with pytest.raises(BackupError, match="interrupted restore"):
        build("default", data_dir=data)


@pytest.mark.anyio
async def test_a_restore_cut_off_in_the_database_copy_can_be_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, backups = tmp_path / "data", tmp_path / "backup"
    app = build("default", data_dir=data)
    async with app.router.lifespan_context(app):
        await _post(app)
        assert main(["backup", str(backups), "--data-dir", str(data)]) == 0
    target = tmp_path / "target"
    import shutil

    real_copy = shutil.copyfile

    def cut(source: Path, destination: Path) -> None:
        if Path(destination).name.endswith(".restoring"):
            Path(destination).write_bytes(b"half a database")
            raise KeyboardInterrupt  # killed: no cleanup code runs for a BaseException
        real_copy(source, destination)

    monkeypatch.setattr(shutil, "copyfile", cut)
    with pytest.raises(KeyboardInterrupt):
        restore_into(backups, target)
    monkeypatch.setattr(shutil, "copyfile", real_copy)
    assert restore_into(backups, target).outcome == "ok"
    assert not (target / ".ppma.sqlite.restoring").exists()


@pytest.mark.anyio
async def test_a_restore_refused_before_writing_leaves_no_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, backups = tmp_path / "data", tmp_path / "backup"
    app = build("default", data_dir=data)
    async with app.router.lifespan_context(app):
        await _post(app)
        assert main(["backup", str(backups), "--data-dir", str(data)]) == 0
    monkeypatch.setattr("ppma.bootstrap.backups.ppma_version", lambda: "0.0.0-old")
    monkeypatch.setattr("ppma.storage.adapters.backup.newer_version", lambda a, b: True)
    target = tmp_path / "target"
    with pytest.raises(BackupError, match="newer than this PPMA"):
        restore_into(backups, target)
    assert not (target / "ppma.restoring").exists()
    again = build("default", data_dir=target)  # a clean directory still serves
    async with again.router.lifespan_context(again):
        pass


@pytest.mark.anyio
async def test_the_server_rechecks_for_a_restore_once_it_holds_the_lock(tmp_path: Path) -> None:
    data = tmp_path / "data"
    app = build("default", data_dir=data)
    (data / "ppma.restoring").touch()  # a restore started after build() and was cut off
    with pytest.raises(BackupError, match="interrupted restore"):
        async with app.router.lifespan_context(app):
            pass
    holder = DataDir(data)
    holder.acquire()  # the refused server released the lock
    holder.release()
