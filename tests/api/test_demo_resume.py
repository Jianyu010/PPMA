"""Resumable demo takes: ``--take-dir``, ``clock.json`` and ``--resume`` (PPMA#227).

Runs the real ``ppma.bootstrap.build("demo")`` on the fake agent, writes and reopens a take
directory, and drives the app with the controllable virtual clock. No network, no real sleep.
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from ppma.missions.sandbox import Sandbox
from ppma.runtime.demo.ids import SequentialIds
from ppma.runtime.take import TakeDirectory
from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers

AUTH = helpers.AUTH
JSON = helpers.JSON_HEADERS
DEMO = "demo"
_ULID_KEYS = ("decision_id", "statement_id", "command_id")


@asynccontextmanager
async def running_take(take_dir: Path, *, resume: bool = False) -> AsyncIterator[Any]:
    """Build a demo app over ``take_dir`` and run its lifespan (starts/stops the controller)."""
    app = build("demo", take_dir=take_dir, resume=resume)
    async with app.router.lifespan_context(app):
        yield app


async def _ingest(app: Any, space: str, message: Any) -> Any:
    return await helpers.request(
        app,
        "POST",
        f"/v0/spaces/{space}/messages",
        headers={**AUTH, **JSON},
        body=helpers.json_body(MessageBatch(messages=[message])),
    )


async def _ledger(app: Any, *, space: str = DEMO, limit: int = 10000) -> Any:
    response = await helpers.request(app, "GET", f"/_demo/ledger?space={space}&limit={limit}")
    assert response.status == 200, response.body
    return response.json()


async def _clock_now(app: Any) -> str:
    response = await helpers.request(app, "GET", "/_demo/clock")
    assert response.status == 200, response.body
    return str(response.json()["now"])


async def _post_clock(app: Any, body: dict[str, Any]) -> Any:
    return await helpers.request(
        app, "POST", "/_demo/clock", headers=JSON, body=helpers.json_body(body)
    )


async def _reset(app: Any) -> Any:
    return await helpers.request(app, "POST", "/_demo/reset", headers=JSON, body=b"")


async def _wait_for(app: Any, predicate: Any, *, timeout: float = 5.0) -> list[dict[str, Any]]:
    import anyio

    with anyio.fail_after(timeout):
        while True:
            entries: list[dict[str, Any]] = (await _ledger(app))["entries"]
            if predicate(entries):
                return entries
            await anyio.sleep(0.02)


def _ppma_ids(entries: list[dict[str, Any]]) -> set[str]:
    """Every id the demo id factory issued, from the tap's decision, memory and command rows."""
    return {
        value for entry in entries for key in _ULID_KEYS if isinstance(value := entry.get(key), str)
    }


# ------------------------------------------------------------------ flags


@pytest.mark.anyio
async def test_take_dir_fresh_works_then_a_non_empty_dir_without_resume_errors(
    tmp_path: Path,
) -> None:
    take = tmp_path / "take"
    async with running_take(take) as app:
        assert (await _clock_now(app)).startswith("2026-10-13T06:00:00")
    assert (take / "take.sqlite").exists()
    with pytest.raises(ValueError, match="take dir not empty"):
        build("demo", take_dir=take)


def test_non_demo_profiles_reject_the_take_flags(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="demo"):
        build("fake", take_dir=tmp_path / "take")
    with pytest.raises(ValueError, match="demo"):
        build("fake", resume=True)
    with pytest.raises(ValueError, match="take_dir"):
        build("demo", resume=True)


@pytest.mark.anyio
async def test_resume_requires_both_the_store_and_the_clock(tmp_path: Path) -> None:
    take = tmp_path / "take"
    take.mkdir()
    with pytest.raises(ValueError, match=r"take\.sqlite"):
        build("demo", take_dir=take, resume=True)
    (take / "take.sqlite").write_bytes(b"")
    with pytest.raises(ValueError, match=r"clock\.json"):
        build("demo", take_dir=take, resume=True)


# ------------------------------------------------------------------ take dir safety


def test_prepare_refuses_a_non_empty_dir_that_is_not_a_take(tmp_path: Path) -> None:
    directory = tmp_path / "take"
    directory.mkdir()
    keep = directory / "unrelated.txt"
    keep.write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="not a take dir"):
        TakeDirectory(directory).prepare(resume=False)
    assert keep.read_text(encoding="utf-8") == "keep"


def test_prepare_creates_a_missing_dir_with_private_mode(tmp_path: Path) -> None:
    directory = tmp_path / "take"
    TakeDirectory(directory).prepare(resume=False)
    assert directory.stat().st_mode & 0o777 == 0o700


def test_clear_removes_only_take_owned_entries(tmp_path: Path) -> None:
    directory = tmp_path / "take"
    take = TakeDirectory(directory)
    take.prepare(resume=False)
    take.store.write_text("db", encoding="utf-8")
    (directory / "take.sqlite-wal").write_text("wal", encoding="utf-8")
    (directory / "take.sqlite-shm").write_text("shm", encoding="utf-8")
    take.clock_file.write_text("{}", encoding="utf-8")
    workspace = Sandbox(directory).create("dispatch-1")
    (workspace / "artifact.txt").write_text("artifact", encoding="utf-8")
    unrelated = directory / "notes.txt"
    unrelated.write_text("keep", encoding="utf-8")

    take.clear()

    assert directory.is_dir()
    for name in ("take.sqlite", "take.sqlite-wal", "take.sqlite-shm", "clock.json"):
        assert not (directory / name).exists()
    assert not workspace.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"


def test_sequential_ids_rejects_the_maximum_high_water_mark() -> None:
    with pytest.raises(ValueError, match="maximum ULID"):
        SequentialIds(lambda: datetime(2026, 10, 13, tzinfo=UTC), after="7" + "Z" * 25)


# ------------------------------------------------------------------ resume


@pytest.mark.anyio
async def test_resume_keeps_ledger_state_and_clock_and_issues_never_colliding_ids(
    tmp_path: Path,
) -> None:
    take = tmp_path / "take"
    first = helpers.event(DEMO, "user.correction", payload={"text": "prefers mornings"})
    async with running_take(take) as app:
        await _ingest(app, DEMO, first)
        await _wait_for(app, lambda page: any(e["kind"] == "memory" for e in page))
        old_ids = _ppma_ids((await _ledger(app))["entries"])
        assert old_ids
        assert (await _post_clock(app, {"advance_seconds": 3600})).status == 200
        saved = await _clock_now(app)

    assert json.loads((take / "clock.json").read_text(encoding="utf-8"))["now"] == saved

    async with running_take(take, resume=True) as app:
        assert await _clock_now(app) == saved
        # State survived: the committed memory view is still served.
        view = await helpers.request(
            app, "GET", f"/v0/spaces/{DEMO}/memory/views/about_me", headers=AUTH
        )
        assert view.status == 200, view.body
        assert any(statement["origin"] == "user" for statement in view.json()["statements"])
        # The ledger survived: re-posting the recorded message is a duplicate, not a fresh record.
        replay = await _ingest(app, DEMO, first)
        assert replay.json()["accepted"] == []
        assert first.id in replay.json()["duplicates"]

        await _ingest(
            app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "prefers evenings"})
        )
        entries = await _wait_for(app, lambda page: len(_ppma_ids(page)) >= 2)
        new_ids = _ppma_ids(entries)
        assert new_ids
        assert not new_ids & old_ids
        assert min(new_ids) > max(old_ids)


@pytest.mark.anyio
async def test_resume_ignores_a_model_request_id_stored_in_the_take(tmp_path: Path) -> None:
    take = tmp_path / "take"
    request_id = "02179196363590870224062686"
    async with running_take(take) as app:
        await _ingest(app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "first"}))
        entries = await _wait_for(app, lambda page: bool(_ppma_ids(page)))
        old_ids = _ppma_ids(entries)
        assert old_ids
        assert all(value.startswith("01M") for value in old_ids)
        assert (await _post_clock(app, {"advance_seconds": 3600})).status == 200

    state = SqliteStateStore(take / "take.sqlite")
    at = datetime(2026, 10, 13, 7, 0, tzinfo=UTC)
    try:
        await state.commit(
            DEMO,
            (
                StateChange(
                    key="memory/operations/op",
                    value={"model": {"request_id": request_id, "at": at.isoformat()}},
                ),
            ),
            CommitProvenance(
                actor="test",
                trigger=f"model:{request_id}",
                decision_id=None,
                basis=(f"model:{request_id}",),
                at=at,
            ),
        )
    finally:
        await state.close()

    async with running_take(take, resume=True) as app:
        await _ingest(app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "second"}))
        # the resumed take's tap starts empty: wait for the new event's own ids
        entries = await _wait_for(app, lambda page: bool(_ppma_ids(page)))
        new_ids = _ppma_ids(entries)
        assert new_ids - old_ids
        # The request id is not an id PPMA issued, so the factory continues after the take's real
        # ids (sim-time prefix ``01M``), never after the bogus 2041-encoded one.
        assert all(value.startswith("01M") for value in new_ids)
        assert min(new_ids) > max(old_ids)


@pytest.mark.anyio
async def test_resume_rejects_a_clock_set_before_the_saved_instant(tmp_path: Path) -> None:
    take = tmp_path / "take"
    async with running_take(take) as app:
        assert (await _post_clock(app, {"advance_seconds": 3600})).status == 200
        saved = await _clock_now(app)

    async with running_take(take, resume=True) as app:
        assert await _clock_now(app) == saved
        earlier = datetime.fromisoformat(saved) - timedelta(seconds=60)
        response = await _post_clock(app, {"now": earlier.isoformat()})
        assert response.status == 409, response.body


@pytest.mark.anyio
async def test_reset_on_a_resumed_take_issues_ids_after_every_earlier_id(
    tmp_path: Path,
) -> None:
    take = tmp_path / "take"
    async with running_take(take) as app:
        await _ingest(app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "first"}))
        entries = await _wait_for(app, lambda page: bool(_ppma_ids(page)))
        before = _ppma_ids(entries)
        assert before
        assert (await _post_clock(app, {"advance_seconds": 3600})).status == 200

    async with running_take(take, resume=True) as app:
        await _ingest(app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "second"}))
        entries = await _wait_for(app, lambda page: bool(_ppma_ids(page)))
        high = max(before | _ppma_ids(entries))

        assert (await _reset(app)).status == 200
        await _ingest(app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "third"}))
        fresh_entries = await _wait_for(app, lambda page: bool(_ppma_ids(page)))
        fresh = _ppma_ids(fresh_entries)
        assert fresh
        # The reset take's ids must sort after every id the take issued before it, including the
        # take from the earlier process (clock rewind from 07:00 to 06:00 would otherwise collide).
        assert min(fresh) > high


@pytest.mark.anyio
async def test_resume_recovers_a_committed_pending_timer(tmp_path: Path) -> None:
    take = tmp_path / "take"
    async with running_take(take) as app:
        assert (await _clock_now(app)).startswith("2026-10-13T06:00:00")

    state = SqliteStateStore(take / "take.sqlite")
    due = datetime(2026, 10, 13, 7, 0, tzinfo=UTC)
    try:
        await state.commit(
            DEMO,
            (
                StateChange(
                    key="scheduler/timers/expiry:c1",
                    value={
                        "timer_id": "expiry:c1",
                        "due_at": due.isoformat(),
                        "status": "pending",
                        "payload": {"kind": "command_expiry", "command_id": "c1"},
                    },
                ),
            ),
            CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=due),
        )
    finally:
        await state.close()

    async with running_take(take, resume=True) as app:
        assert (await _clock_now(app)).startswith("2026-10-13T06:00:00")
        assert (await _post_clock(app, {"advance_seconds": 3600})).status == 200
        entries = await _wait_for(
            app,
            lambda page: any(e["kind"] == "timer" and e.get("status") == "completed" for e in page),
        )
        completed = next(
            e for e in entries if e["kind"] == "timer" and e.get("status") == "completed"
        )
        assert completed["timer_id"] == "expiry:c1"


@pytest.mark.anyio
async def test_reset_on_a_resumed_take_starts_fresh_and_resets_the_clock(tmp_path: Path) -> None:
    take = tmp_path / "take"
    async with running_take(take) as app:
        assert (await _post_clock(app, {"advance_seconds": 7200})).status == 200

    async with running_take(take, resume=True) as app:
        assert (await _post_clock(app, {"advance_seconds": 60})).status == 200
        assert (await _reset(app)).status == 200
        assert (await _clock_now(app)).startswith("2026-10-13T06:00:00")
        assert (await _ledger(app))["head"] == 0

    assert (
        json.loads((take / "clock.json").read_text(encoding="utf-8"))["now"]
        == "2026-10-13T06:00:00+00:00"
    )
