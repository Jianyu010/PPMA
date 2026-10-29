"""The default path (#113, ADR-0031): kept in the data directory, one server per directory."""

import os
import sys
from pathlib import Path

import pytest

from ppma.bootstrap import build
from ppma.bootstrap.data_dir import DataDir, DataDirInUse, default_data_dir
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers

SPACE = "me"


def test_the_data_dir_is_fixed_per_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert default_data_dir() == tmp_path / ".local" / "share" / "ppma"


@pytest.mark.anyio
async def test_state_survives_a_restart(tmp_path: Path) -> None:
    data = tmp_path / "data"
    app = build("default", data_dir=data)
    async with app.router.lifespan_context(app):
        response = await helpers.request(
            app,
            "POST",
            f"/v0/spaces/{SPACE}/messages",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body(
                MessageBatch(messages=[helpers.event(SPACE, "notes.page_saved")])
            ),
        )
        assert response.status == 202
        assert await app.state.runtime.settle(5.0)
        head = await app.state.views._state.version(SPACE)
        assert head > 0
    assert (data / "ppma.sqlite").is_file()
    assert (data / "files").is_dir()
    assert (data / "sandbox").is_dir()

    again = build("default", data_dir=data)
    async with again.router.lifespan_context(again):
        assert await again.state.views._state.version(SPACE) == head


@pytest.mark.anyio
async def test_a_second_server_on_the_same_data_dir_refuses_to_start(tmp_path: Path) -> None:
    data = tmp_path / "data"
    first = build("default", data_dir=data)
    async with first.router.lifespan_context(first):
        second = build("default", data_dir=data)
        with pytest.raises(DataDirInUse, match="another PPMA server"):
            async with second.router.lifespan_context(second):
                pass
    # Released on stop: the next server starts.
    third = build("default", data_dir=data)
    async with third.router.lifespan_context(third):
        pass


def test_the_lock_is_released_and_retaken(tmp_path: Path) -> None:
    directory = DataDir(tmp_path / "d")
    directory.acquire()
    with pytest.raises(DataDirInUse) as refused:
        DataDir(tmp_path / "d").acquire()
    if sys.platform != "win32":  # Windows locks the byte that holds the pid
        assert f"(pid {os.getpid()})" in str(refused.value)
    directory.release()
    # A released lock names no holder: the next refusal never names a process that is gone.
    assert (tmp_path / "d" / "ppma.lock").read_text() == ""
    other = DataDir(tmp_path / "d")
    other.acquire()
    other.release()


@pytest.mark.anyio
async def test_fake_keeps_nothing_between_boots(tmp_path: Path) -> None:
    for _ in range(2):
        app = build("fake")
        async with app.router.lifespan_context(app):
            assert await app.state.views._state.version(SPACE) == 0
            await helpers.request(
                app,
                "POST",
                f"/v0/spaces/{SPACE}/messages",
                headers={**helpers.AUTH, **helpers.JSON_HEADERS},
                body=helpers.json_body(
                    MessageBatch(messages=[helpers.event(SPACE, "notes.page_saved")])
                ),
            )


@pytest.mark.anyio
async def test_the_data_dir_is_private(tmp_path: Path) -> None:
    data = tmp_path / "data"
    app = build("default", data_dir=data)
    async with app.router.lifespan_context(app):
        for directory in (data, data / "files", data / "sandbox"):
            assert directory.stat().st_mode & 0o777 == 0o700, directory
        for name in ("ppma.sqlite", "ppma.lock"):
            assert (data / name).stat().st_mode & 0o777 == 0o600, name


@pytest.mark.anyio
async def test_a_failed_start_closes_the_stores_and_frees_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    app = build("default", data_dir=data)
    closed: list[str] = []
    runtime = app.state.runtime
    runtime._close = (*runtime._close, lambda: _note(closed))

    async def boom() -> None:
        raise RuntimeError("start failed")

    monkeypatch.setattr(runtime._core, "start", boom)
    with pytest.raises(RuntimeError, match="start failed"):
        async with app.router.lifespan_context(app):
            pass
    assert closed == ["closed"]
    again = build("default", data_dir=data)
    async with again.router.lifespan_context(again):
        pass


async def _note(closed: list[str]) -> None:
    closed.append("closed")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure", [OSError("the install records are unreadable"), RuntimeError("unexpected")]
)
async def test_a_local_runtime_that_will_not_come_back_does_not_stop_the_server(
    failure: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.1: startup restores the saved local engine, and a restore that raises is only logged."""
    from ppma.bootstrap.engine_runtime import EngineManager
    from tests.hyper_agent.test_engine_runtime import MemorySecrets

    calls: list[int] = []

    async def failing(self: EngineManager) -> None:
        calls.append(1)
        raise failure

    monkeypatch.setattr(EngineManager, "restore_local", failing)
    data = tmp_path / "data"
    app = build(
        "default",
        data_dir=data,
        agent="configured",
        engine_settings_path=tmp_path / "engines.json",
        engine_secrets=MemorySecrets(),
    )
    async with app.router.lifespan_context(app):
        # Restored once, at startup, and the server still answers while that engine is gone.
        response = await helpers.request(
            app, "GET", f"/_local/status?space={SPACE}", headers=helpers.AUTH
        )
        assert response.status == 200
    assert calls == [1]
