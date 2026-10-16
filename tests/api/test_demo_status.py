"""PPMA#116: ``GET /_demo/status`` reports idle / working / waiting for the stage."""

from pathlib import Path
from typing import Any, cast

import pytest

from ppma.bootstrap import build
from tests.api import helpers
from tests.api.test_demo import (
    DEMO,
    _ingest,
    _ledger,
    _register,
    _reset,
    _settled,
    _wait_for,
    running_demo,
)


async def _status(app: Any, *, space: str = DEMO) -> dict[str, Any]:
    response = await helpers.request(app, "GET", f"/_demo/status?space={space}")
    assert response.status == 200, response.body
    return cast(dict[str, Any], response.json())


@pytest.mark.anyio
async def test_fake_profile_serves_no_status_route(tmp_path: Path) -> None:
    app = build("fake", sandbox_root=tmp_path)
    response = await helpers.request(app, "GET", "/_demo/status")
    assert response.status == 404


@pytest.mark.anyio
async def test_status_is_idle_with_head_zero_after_reset(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _ingest(app, DEMO, helpers.event(DEMO, "notes.ping"))
        await _settled(app)
        assert (await _reset(app)).status == 200

        status = await _status(app)
        assert status["space"] == DEMO
        assert isinstance(status["epoch"], str)
        assert status["clock"].startswith("2026-10-13T06:00:00")
        assert status["state"] == "idle"
        assert status["current"] is None
        assert status["waiting_for"] == []
        assert status["head"] == 0
        assert status["recent"] == []


@pytest.mark.anyio
async def test_status_records_intake_and_action_then_a_waiting_command(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await _register(app, "notes")
        await _ingest(
            app, DEMO, helpers.event(DEMO, "user.correction", payload={"text": "prefers mornings"})
        )
        await _ingest(app, DEMO, helpers.event(DEMO, "user.request", payload={"text": "remind me"}))
        await _wait_for(app, lambda page: any(entry["kind"] == "command" for entry in page))
        await _settled(app)

        status = await _status(app)
        phases = [activity["phase"] for activity in status["recent"]]
        assert "intake" in phases
        assert "action" in phases
        seqs = [activity["seq"] for activity in status["recent"]]
        assert seqs == sorted(seqs)
        assert all(activity["ended_wall"] is not None for activity in status["recent"])
        intake = next(activity for activity in status["recent"] if activity["phase"] == "intake")
        assert intake["summary"].startswith("taking in ")

        commands = [wait for wait in status["waiting_for"] if wait["kind"] == "command"]
        assert status["state"] == "waiting"
        assert commands
        pending = commands[0]
        assert pending["target"] == "notes"
        assert pending["type"] == "ui.notify"

        # Status is read-only: it never adds a ledger entry.
        before = (await _ledger(app, limit=10000))["head"]
        await _status(app)
        assert (await _ledger(app, limit=10000))["head"] == before

        issued = next(
            entry
            for entry in (await _ledger(app, limit=10000))["entries"]
            if entry["kind"] == "command" and entry["command_id"] == pending["id"]
        )
        await _ingest(
            app,
            DEMO,
            helpers.event(
                DEMO,
                "command.outcome",
                payload={"status": "executed", "path": "auto", "result": {"ok": True}},
                causation_id=issued["command_id"],
            ),
        )
        await _settled(app)

        after = await _status(app)
        assert not any(
            wait["kind"] == "command" and wait["id"] == pending["id"]
            for wait in after["waiting_for"]
        )


@pytest.mark.anyio
async def test_status_counts_live_calls_and_cassette_hits(tmp_path: Path) -> None:
    """PPMA#324: the take reports its mode and how many answers were live or cassette hits."""
    async with running_demo(tmp_path) as app:
        status = await _status(app)
        assert status["inference"]["mode"] == "live"
        assert status["inference"]["cassette"] is None
        assert status["inference"]["live"]["asks"] == 0
        await _register(app, "notes")
        await _ingest(app, DEMO, helpers.event(DEMO, "user.request", payload={"text": "remind me"}))
        await _wait_for(app, lambda page: any(entry["kind"] == "command" for entry in page))
        await _settled(app)
        status = await _status(app)
        assert status["inference"]["live"]["asks"] > 0
        assert status["inference"]["hits"]["asks"] == 0
        assert status["inference"]["misses"] == 0


@pytest.mark.anyio
async def test_status_of_a_replayed_take_counts_hits_only(tmp_path: Path) -> None:
    cassette = tmp_path / "take.json"
    # A replay matches the request byte for byte, so the take's inputs are the same both times:
    # one message (fixed id and time) on the demo clock with its sequential ids.
    message = helpers.event(DEMO, "user.request", payload={"text": "remind me"})
    asked = 0
    for mode in ("record", "replay"):
        app = build("demo", sandbox_root=tmp_path / mode, inference=mode, cassette=cassette)
        async with app.router.lifespan_context(app):
            await _register(app, "notes")
            await _ingest(app, DEMO, message)
            await _wait_for(app, lambda page: any(entry["kind"] == "command" for entry in page))
            await _settled(app)
            inference = (await _status(app))["inference"]
            assert inference["mode"] == mode
            if mode == "record":
                assert inference["live"]["asks"] > 0
                asked = inference["live"]["asks"]
            else:
                assert inference["live"]["asks"] == 0
                assert inference["hits"]["asks"] == asked
                assert inference["misses"] == 0
