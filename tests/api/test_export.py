"""``GET /_local/export`` and ``ppma export`` over the real app (#462, ADR-0035).

Runs ``ppma.bootstrap.build`` on the fake agent: a small space gets a user request and an
imported PDF, then the export is read back and checked against the stores directly (every
entry, every recorded event, every imported file). The route is loopback- and owner-only; the
command reads the data directory while the server holds it.
"""

import asyncio
import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

import ppma.bootstrap.export as exporting
import ppma.cli as cli
from ppma.core.history import inline_history
from ppma.storage.adapters.sqlite import SqliteEventLedger
from tests.api import helpers
from tests.api.test_imports import PDF, _upload
from tests.api.test_local import OWNER, SPACE, _get, _ingest, _register, _settle, running

AUTH = helpers.AUTH


async def _small_space(app: FastAPI) -> None:
    await _register(app)
    await _ingest(app, helpers.event(SPACE, "user.request", payload={"text": "remind me to run"}))
    response = await _upload(app, [("plan.pdf", "application/pdf", PDF)])
    assert response.status == 202, response.body
    await _settle(app)


async def _export(app: FastAPI, **kwargs: Any) -> helpers.Response:
    return await helpers.request(app, "GET", f"/_local/export?space={SPACE}", **kwargs)


def _lines(archive: zipfile.ZipFile, name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in archive.read(name).decode("utf-8").splitlines()]


async def _check_round_trip(app: FastAPI, archive: zipfile.ZipFile) -> None:
    """Every entry, event and imported file of the space is in the zip."""
    exporter = app.state.local.exporter
    state, ledger = exporter._state, exporter._ledger
    ledger_rows = await ledger.read(SPACE, limit=100_000)
    entries = await state.list(SPACE, prefix="surface/entries/")
    assert entries
    exported = {row["key"]: row["value"] for row in _lines(archive, "memory/entries.jsonl")}
    snapshot = inline_history(await state.list(SPACE))
    assert exported == {
        record.key: dict(record.value)
        for record in snapshot
        if record.key.startswith("surface/entries/")
    }

    events = _lines(archive, "ledger/events.jsonl")
    assert [e["message"]["id"] for e in events] == [r.message.id for r in ledger_rows]
    assert [e["seq"] for e in events] == [r.seq for r in ledger_rows]

    (index,) = json.loads(archive.read("files/index.json"))
    assert archive.read(index["path"]) == PDF
    assert index["mime_type"] == "application/pdf"

    about_me = await _get(app, f"/v0/spaces/{SPACE}/memory/views/about_me")
    exported_about_me = json.loads(archive.read("surfaces/about_me.json"))
    assert exported_about_me["statements"] == about_me["statements"]

    decisions = await state.list(SPACE, prefix="decisions/")
    assert len(_lines(archive, "decisions.jsonl")) == len(decisions) > 0
    commands = _lines(archive, "commands.jsonl")
    assert len(commands) == len(await state.list(SPACE, prefix="commands/")) > 0
    nodes = await state.list(SPACE, prefix="skeleton/nodes/")
    assert len(_lines(archive, "skeleton/nodes.jsonl")) == len(nodes) > 0


@pytest.mark.anyio
@pytest.mark.parametrize("profile", ["default", "fake"])
async def test_the_export_route_round_trips_a_small_space(tmp_path: Path, profile: str) -> None:
    async with running(tmp_path, profile) as app:
        await _small_space(app)
        response = await _export(app, headers=AUTH)
        assert response.status == 200, response.body
        assert response.header("content-type") == "application/zip"
        assert response.header("cache-control") == "no-store"
        assert response.header("x-ppma-export-version") == "1"
        disposition = response.header("content-disposition") or ""
        assert disposition.startswith('attachment; filename="ppma-export-')
        archive = zipfile.ZipFile(io.BytesIO(response.body))
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["space"] == SPACE
        assert manifest["plaintext"] is True
        await _check_round_trip(app, archive)


@pytest.mark.anyio
@pytest.mark.parametrize("client", ["10.0.0.7", "192.168.1.20", "testclient"])
async def test_the_export_route_serves_loopback_clients_only(tmp_path: Path, client: str) -> None:
    async with running(tmp_path, "fake") as app:
        response = await _export(app, headers=AUTH, client=(client, 40000))
        assert response.status == 403
        local = await _export(app, headers=AUTH, client=("127.0.0.1", 40000))
        assert local.status == 200


@pytest.mark.anyio
async def test_the_export_route_serves_the_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    async with running(tmp_path, "fake", auth="strict") as app:
        assert (await _export(app)).status == 401
        wrong = await _export(app, headers={"authorization": "Bearer nope"})
        assert wrong.status == 401
        owner_headers = {"authorization": f"Bearer {OWNER}", **helpers.JSON_HEADERS}
        registered = await helpers.request(
            app,
            "PUT",
            "/v0/apps/notes/manifest",
            headers=owner_headers,
            body=helpers.json_body(helpers.manifest("notes")),
        )
        assert registered.status == 200, registered.body
        minted = await helpers.request(
            app,
            "POST",
            "/v0/apps/notes/token",
            headers=owner_headers,
            body=b"{}",
        )
        assert minted.status in {200, 201}, minted.body
        app_token = minted.json()["token"]
        as_app = await _export(app, headers={"authorization": f"Bearer {app_token}"})
        assert as_app.status == 403
        owner = await _export(app, headers={"authorization": f"Bearer {OWNER}"})
        assert owner.status == 200


@pytest.mark.anyio
async def test_the_command_exports_while_the_server_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    target = tmp_path / "out" / "me.zip"
    async with running(tmp_path, data_dir=data) as app:
        await _small_space(app)
        # The command opens the data directory itself (no lock): run it in a worker thread, as
        # its own event loop, while the server holds the directory.
        code = await asyncio.to_thread(cli.main, ["export", str(target), "--data-dir", str(data)])
        assert code == 0
        out, err = capsys.readouterr()
        assert "not encrypted" in err
        assert "Exported space 'me'" in out
        assert target.stat().st_mode & 0o777 == 0o600
        with zipfile.ZipFile(target) as archive:
            await _check_round_trip(app, archive)
        assert not list(target.parent.glob(".ppma-export-*"))

        again = await asyncio.to_thread(cli.main, ["export", str(target), "--data-dir", str(data)])
        assert again == 1
        assert "exists" in capsys.readouterr().err
        forced = await asyncio.to_thread(
            cli.main, ["export", str(target), "--data-dir", str(data), "--force"]
        )
        assert forced == 0


def test_the_command_refuses_a_directory_without_ppma_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    code = cli.main(["export", str(tmp_path / "x.zip"), "--data-dir", str(empty)])
    assert code == 1
    assert "no PPMA data" in capsys.readouterr().err
    assert not (empty / "ppma.sqlite").exists()
    assert not (tmp_path / "x.zip").exists()


def _data_dir(tmp_path: Path) -> Path:
    """A data directory holding a (still empty) PPMA database."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "ppma.sqlite").touch()
    return data


def test_the_command_refuses_a_directory_target_even_with_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _data_dir(tmp_path)
    target = tmp_path / "exports"
    target.mkdir()
    code = cli.main(["export", str(target), "--data-dir", str(data), "--force"])
    assert code == 1
    err = capsys.readouterr().err
    assert "is a directory" in err
    assert "Traceback" not in err
    assert list(target.iterdir()) == []


def test_the_command_reports_an_os_error_instead_of_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*args: Any, **kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tempfile, "mkstemp", full)
    code = cli.main(["export", str(tmp_path / "me.zip"), "--data-dir", str(_data_dir(tmp_path))])
    assert code == 1
    assert "No space left on device" in capsys.readouterr().err
    assert not (tmp_path / "me.zip").exists()


@pytest.mark.anyio
async def test_a_failed_store_open_closes_the_one_already_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[str] = []

    class Ledger(SqliteEventLedger):
        async def close(self) -> None:
            closed.append("ledger")
            await super().close()

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(exporting, "SqliteEventLedger", Ledger)
    monkeypatch.setattr(exporting, "SqliteStateStore", broken)
    with pytest.raises(sqlite3.DatabaseError, match="malformed"):
        await exporting.export_space(tmp_path / "me.zip", space="me", data_dir=_data_dir(tmp_path))
    assert closed == ["ledger"]


def test_the_command_reports_a_corrupt_database_instead_of_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _data_dir(tmp_path)
    (data / "ppma.sqlite").write_bytes(b"this is not a SQLite database" * 64)
    code = cli.main(["export", str(tmp_path / "me.zip"), "--data-dir", str(data)])
    assert code == 1
    err = capsys.readouterr().err
    assert "file is not a database" in err
    assert not (tmp_path / "me.zip").exists()
    assert not list(tmp_path.glob(".ppma-export-*"))


@pytest.mark.anyio
async def test_a_failed_store_close_after_the_write_keeps_the_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Ledger(SqliteEventLedger):
        async def close(self) -> None:
            await super().close()
            raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(exporting, "SqliteEventLedger", Ledger)
    target = tmp_path / "me.zip"
    manifest = await exporting.export_space(target, space="me", data_dir=_data_dir(tmp_path))
    assert manifest["space"] == "me"
    assert zipfile.is_zipfile(target)
    assert "closing an export store failed" in caplog.text
