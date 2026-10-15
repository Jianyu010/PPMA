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
from tests.api.test_demo_scenarios import outcome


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
async def test_beat_markers_report_budget_and_reset_with_the_take(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        start = await helpers.request(
            app,
            "POST",
            "/_demo/beat",
            headers={"Content-Type": "application/json"},
            body=helpers.json_body(
                {
                    "name": "history",
                    "phase": "start",
                    "budget_seconds": 300,
                }
            ),
        )
        assert start.status == 200, start.body
        assert start.json()["current_beat"] == "history"
        end = await helpers.request(
            app,
            "POST",
            "/_demo/beat",
            headers={"Content-Type": "application/json"},
            body=helpers.json_body(
                {
                    "name": "history",
                    "phase": "end",
                }
            ),
        )
        assert end.status == 200, end.body
        assert end.json()["beats"]["history"]["complete"] is True
        assert end.json()["beats"]["history"]["within_budget"] is True
        assert (await _status(app))["metrics"]["beats"]["history"]["calls"] == 0
        assert (await _reset(app)).status == 200
        assert (await _status(app))["metrics"]["take"] is None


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
        await _register(app, "megaentrance")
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
        assert pending["target"] == "megaentrance"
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
        await outcome(app, issued, {"ok": True})
        await _settled(app)

        after = await _status(app)
        assert not any(
            wait["kind"] == "command" and wait["id"] == pending["id"]
            for wait in after["waiting_for"]
        )
