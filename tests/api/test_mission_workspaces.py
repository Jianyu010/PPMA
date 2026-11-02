"""A mission's workspace lives as long as its dispatch (#455, ADR-0029).

The Runtime removes ``<data dir>/sandbox/<dispatch>/`` once the Core has reviewed the mission's
result and the dispatch is final (completed or failed); a dispatch a restart cut off keeps its
workspace until its last attempt ends; and a start clears leftover workspaces whose dispatch is
final or unknown. Fake agent, default path on a temporary data directory.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from tests.api import system_helpers as v0
from tests.api.test_restart import (
    MISSION,
    MissionHangs,
    NoModel,
    _cut_off_dispatch,
    _dispatch_once,
    _settled,
    serving,
)

FAILED_MISSION = {**MISSION, "outcome": "failed", "report": "Could not read the plan."}


class SeesWorkspace(FakeAgent):
    """Records, for each mission run, whether the workspace's ``notes.txt`` was still there."""

    def __init__(self, workspace: Path, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.workspace = workspace
        self.seen: list[bool] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task == "mission.run":
            self.seen.append((self.workspace / "notes.txt").is_file())
        return await super().ask(request)


async def _run_to_end(data: Path, mission: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "command.decide": [_dispatch_once, v0.SILENT_DECIDE],
            "mission.run": mission,
        },
        clock=v0.utcnow,
    )
    async with serving(data, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported, timeout=10.0)
        await _settled(app)
        dispatches = await v0.records(app, "dispatches/")
        assert len(dispatches) == 1
        key, record = next(iter(dispatches.items()))
    return key.removeprefix("dispatches/"), record


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("mission", "status"), [(MISSION, "completed"), (FAILED_MISSION, "failed")]
)
async def test_a_finished_dispatch_leaves_no_workspace(
    tmp_path: Path, mission: dict[str, Any], status: str
) -> None:
    data = tmp_path / "data"
    dispatch_id, record = await _run_to_end(data, mission)
    assert record["status"] == status
    assert not (data / "sandbox" / dispatch_id).exists()
    assert list((data / "sandbox").iterdir()) == []


@pytest.mark.anyio
async def test_a_resumed_dispatch_keeps_its_workspace_until_its_last_attempt_ends(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    dispatch_id = await _cut_off_dispatch(data)
    workspace = data / "sandbox" / dispatch_id
    (workspace / "notes.txt").write_text("half done", encoding="utf-8")

    # Attempt 2 is cut off too: the workspace survives that restart.
    hangs = MissionHangs(clock=v0.utcnow)
    async with serving(data, hangs, legacy_missions=True) as app:
        await asyncio.wait_for(hangs.running.wait(), 10.0)
    assert (workspace / "notes.txt").read_text(encoding="utf-8") == "half done"

    # Attempt 3 finishes: it ran in the kept workspace, which is then removed.
    last = SeesWorkspace(
        workspace, {"mission.run": MISSION, "command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow
    )
    async with serving(data, last, legacy_missions=True) as app:

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported, timeout=10.0)
        await _settled(app)
        record = (await v0.records(app, "dispatches/"))[f"dispatches/{dispatch_id}"]
        assert record["status"] == "completed"
        assert record["attempt"] == 3
    assert last.seen == [True]
    assert not workspace.exists()


@pytest.mark.anyio
async def test_a_dispatch_failed_by_a_restart_loses_its_workspace(tmp_path: Path) -> None:
    data = tmp_path / "data"
    dispatch_id = await _cut_off_dispatch(data)
    for _ in (2, 3):
        hangs = MissionHangs(clock=v0.utcnow)
        async with serving(data, hangs, legacy_missions=True) as app:
            await asyncio.wait_for(hangs.running.wait(), 10.0)
    assert (data / "sandbox" / dispatch_id).is_dir()
    async with serving(data, NoModel(), legacy_missions=True) as app:
        await _settled(app)
        record = (await v0.records(app, "dispatches/"))[f"dispatches/{dispatch_id}"]
        assert record["status"] == "failed"
    assert not (data / "sandbox" / dispatch_id).exists()


@pytest.mark.anyio
async def test_a_start_clears_a_failed_missions_leftover_workspace(tmp_path: Path) -> None:
    """A reviewed failure ended the execution too, so its leftover workspace is not in flight.

    The start keeps a workspace whose task may still be running. A task that settled as
    ``failed`` — the lifecycle authority's execution condition for a reviewed failure — is as
    finished as one that settled as ``stopped``.
    """
    data = tmp_path / "data"
    dispatch_id, record = await _run_to_end(data, FAILED_MISSION)
    assert record["status"] == "failed"
    leftover = data / "sandbox" / dispatch_id
    leftover.mkdir(mode=0o700)
    async with serving(data, NoModel(), legacy_missions=True) as app:
        await _settled(app)
    assert not leftover.exists()


@pytest.mark.anyio
async def test_a_start_clears_leftover_workspaces_and_keeps_in_flight_ones(
    tmp_path: Path,
) -> None:
    """Workspaces from before #455: a finished dispatch's and an unknown one go on start."""
    data = tmp_path / "data"
    cut_off = await _cut_off_dispatch(data)
    sandbox = data / "sandbox"
    unknown = sandbox / ("01J" + "Z" * 23)
    unknown.mkdir(mode=0o700)
    (unknown / "context.txt").write_text("personal data", encoding="utf-8")
    stray = sandbox / "not a dispatch id"
    stray.mkdir()

    hangs = MissionHangs(clock=v0.utcnow)
    async with serving(data, hangs, legacy_missions=True) as app:
        await asyncio.wait_for(hangs.running.wait(), 10.0)
        assert (sandbox / cut_off).is_dir(), "an in-flight dispatch keeps its workspace"
        assert not unknown.exists(), "a workspace no dispatch names is removed"

    finish = FakeAgent(
        {"mission.run": MISSION, "command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow
    )
    async with serving(data, finish, legacy_missions=True) as app:

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported, timeout=10.0)
        await _settled(app)
    assert not (sandbox / cut_off).exists()

    # A finished dispatch's workspace left over from before the fix goes on the next start.
    (sandbox / cut_off).mkdir(mode=0o700)
    async with serving(data, NoModel(), legacy_missions=True) as app:
        await _settled(app)
    assert not (sandbox / cut_off).exists()
    assert stray.is_dir(), "only dispatch workspaces are touched"
