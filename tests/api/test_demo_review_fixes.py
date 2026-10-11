"""Regression tests for reviewed demo-path defects (clock order, ids, phases, attention)."""

from pathlib import Path
from typing import Any

import pytest

from tests.api.test_demo import _post_clock, _wait_for, running_demo
from tests.api.test_demo_scenarios import command, event, register, send


@pytest.mark.anyio
async def test_a_big_jump_runs_held_work_at_its_own_due_time(tmp_path: Path) -> None:
    async with running_demo(tmp_path) as app:
        await register(app)
        assert (await _post_clock(app, {"now": "2026-10-15T02:14:00Z"})).status == 200
        await send(
            app,
            event(
                "health",
                "health.anomaly_detected",
                "2026-10-15T02:14:00Z",
                {"kind": "irregular_rhythm", "severity": "warning", "episodes": []},
            ),
        )
        await _wait_for(app, lambda rows: any(row["kind"] == "timer" for row in rows))
        # One move past the wake hour, the ask deadline and its expiry grace.
        assert (await _post_clock(app, {"now": "2026-10-16T12:00:00Z"})).status == 200
        notify = await command(app, "ui.notify")
        ask = await command(app, "ui.ask")
        # Held work ran when its hold timer was due (07:00), not at the jump target.
        assert notify["at"] == "2026-10-15T07:00:00+00:00"
        assert notify["expires_at"] == "2026-10-15T08:00:00+00:00"
        assert ask["at"] == "2026-10-15T07:00:00+00:00"
        ref = "expiry:" + ask["command_id"]

        def silence(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
            return next(
                (
                    row
                    for row in rows
                    if row["kind"] == "decision" and any(b["ref"] == ref for b in row["basis"])
                ),
                None,
            )

        expired = silence(await _wait_for(app, lambda rows: silence(rows) is not None))
        assert expired is not None
        # PPMA's own expiry for the ask ran at its deadline plus grace.
        assert expired["at"] == "2026-10-15T10:01:00+00:00"


async def ignored_watch_ask(app: Any) -> dict[str, Any]:
    """S2 to beat 3: the anomaly is held to the wake hour, then its ask is left unanswered."""
    await register(app)
    assert (await _post_clock(app, {"now": "2026-10-15T02:14:00Z"})).status == 200
    await send(
        app,
        event(
            "health",
            "health.anomaly_detected",
            "2026-10-15T02:14:00Z",
            {"kind": "irregular_rhythm", "severity": "warning", "episodes": []},
        ),
    )
    assert (await _post_clock(app, {"now": "2026-10-15T07:00:00Z"})).status == 200
    return await command(app, "ui.ask")


@pytest.mark.anyio
async def test_commands_and_a_dispatch_proposed_together_are_both_recorded(
    tmp_path: Path,
) -> None:
    async with running_demo(tmp_path) as app:
        ask = await ignored_watch_ask(app)
        assert (await _post_clock(app, {"now": "2026-10-15T10:00:00Z"})).status == 200
        await send(
            app,
            event(
                "megaentrance",
                "command.outcome",
                "2026-10-15T10:00:00Z",
                {"status": "expired", "path": "asked"},
                ask["command_id"],
            ),
        )
        high = await command(app, "health.set_monitoring")
        # No outcome for the monitoring command yet: the review must not wait for another pass.
        entries = await _wait_for(
            app,
            lambda rows: any(
                row["kind"] == "dispatch" and row["decision_id"] == high["decision_id"]
                for row in rows
            ),
        )
        decision = next(
            row
            for row in entries
            if row["kind"] == "decision" and row["decision_id"] == high["decision_id"]
        )
        assert decision["activation"] == "issue_command"
        assert high["command_id"] in decision["command_ids"]
