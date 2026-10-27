"""Default bootstrap: real Core, Host and Missions peers, with fake models/execution only."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.harness import (
    Artifact,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma_contracts.converse import ConverseRequest
from tests.api import helpers
from tests.api import system_helpers as v0


@pytest.fixture(autouse=True)
def managed_missions(monkeypatch: pytest.MonkeyPatch) -> None:
    """This suite exercises the explicitly enabled managed execution path."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")


def _dispatch(request: AskRequest) -> dict[str, Any]:
    return v0.decide(
        dispatch={
            "goal": "Write a short local brief",
            "context": "Recorded plan",
            "tools": [],
            "about": v0.external_ids(request)[:1],
            "deadline": None,
        },
        review="Delegate the requested brief",
    )


def _agent() -> FakeAgent:
    return FakeAgent(
        {"ingest.extract": v0.extract_title, "command.decide": [_dispatch, v0.SILENT_DECIDE]},
        clock=v0.utcnow,
    )


class ControlledHarness:
    """A real execution port that can remain live while owner controls are exercised."""

    name = "mission-integration-fake"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.envelopes: list[DispatchEnvelope] = []

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.envelopes.append(envelope)
        self.started.set()
        await self.finish.wait()
        (envelope.workspace / "brief.md").write_text(
            "The plan still needs a deadline.", encoding="utf8"
        )
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="The brief is saved; the plan still needs a deadline.",
            evidence=(),
            artifacts=(Artifact(Path("brief.md"), "text/markdown", "Local brief"),),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter=self.name, model=None, at=datetime.now(UTC)),
        )


async def _start(app: Any, harness: ControlledHarness) -> dict[str, Any]:
    runtime = app.state.runtime
    assert runtime.mission_host is not None
    runtime.mission_host.executor._harness = harness
    await v0.register(app, v0.manifest())
    await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
    await asyncio.wait_for(harness.started.wait(), timeout=10)

    async def running() -> dict[str, Any] | None:
        tasks = await v0.records(app, "mission_tasks/")
        return next((t for t in tasks.values() if t["execution"] == "running"), None)

    return cast(dict[str, Any], await v0.wait_for(running))


async def _control(app: Any, task: dict[str, Any], operation: str, **extra: Any) -> dict[str, Any]:
    response = await helpers.request(
        app,
        "POST",
        f"/_local/missions/{task['task_id']}/control/{operation}?space={v0.SPACE}",
        headers={**v0.AUTH, **v0.JSON},
        body=json.dumps(
            {"task_revision": task["task_revision"], "owner_epoch": task["owner_epoch"], **extra}
        ).encode(),
    )
    assert response.status == 200, response.body
    read = response.json()
    if read["snapshot"] is not None:
        return cast(dict[str, Any], read["snapshot"])
    assert read["status"] == "not_ready", read

    async def ready_snapshot() -> dict[str, Any] | None:
        # The operation already committed. Retry only the read, never the owner control.
        listing = await helpers.request(
            app, "GET", f"/_local/missions?space={v0.SPACE}", headers=v0.AUTH
        )
        assert listing.status == 200
        return next((item for item in listing.json() if item["task_id"] == task["task_id"]), None)

    return cast(dict[str, Any], await v0.wait_for(ready_snapshot))


@pytest.mark.anyio
async def test_default_path_executes_and_reviews_the_real_missions_peer(tmp_path: Path) -> None:
    harness = ControlledHarness()
    agent = _agent()

    def artifact_reply(request: AskRequest) -> str:
        rows = json.loads(v0.block(request, "COMMITTED_TASK_ARTIFACTS"))
        assert rows[0]["available"] is True
        assert rows[0]["name"] == "brief.md"
        return f"Saved in PPMA: [brief.md]({rows[0]['download_url']})"

    agent._script["converse.reply"] = artifact_reply
    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        attempts = await v0.records(app, "mission_attempts/")
        attempt_id = task["binding"]["attempt_id"]
        assert attempts[f"mission_attempts/{attempt_id}"]["launch_claimed"]
        assert len(harness.envelopes) == 1
        assert harness.envelopes[0].instructions == MISSION_FRAMING
        assert harness.envelopes[0].answer_schema == MISSION_ANSWER_SCHEMA
        workspace = harness.envelopes[0].workspace
        harness.finish.set()

        async def reviewed() -> dict[str, Any] | None:
            staged = await v0.records(app, "staged_mission_results/")
            return next((r for r in staged.values() if r["reviewed"]), None)

        staged = await v0.wait_for(reviewed)
        tasks = await v0.records(app, "mission_tasks/")
        attempts = await v0.records(app, "mission_attempts/")
        assert tasks[f"mission_tasks/{task['task_id']}"]["lifecycle"] == "completed"
        assert attempts[f"mission_attempts/{attempt_id}"]["condition"] == "stopped"
        assert staged["artifacts"][0]["name"] == "brief.md"
        await v0.wait_for(lambda: not workspace.exists())
        file_id = staged["artifacts"][0]["file_id"]
        stored = await app.state.core._committer._files.read(v0.SPACE, file_id)
        assert stored is not None
        assert b"deadline" in stored
        assert not await v0.records(app, "mission_resource_locks/")
        artifacts = await app.state.views.artifacts.recent(v0.SPACE, "brief.md")
        url = artifacts[0]["download_url"]
        download = await helpers.request(app, "GET", url, headers=v0.AUTH)
        assert download.status == 200
        assert download.body == stored
        unauthorized = await helpers.request(app, "GET", url)
        assert unauthorized.status == 401
        assert download.header("content-type") == "application/octet-stream"
        assert download.header("x-content-type-options") == "nosniff"
        wrong_space = await helpers.request(
            app, "GET", url.replace(f"space={v0.SPACE}", "space=other"), headers=v0.AUTH
        )
        assert wrong_space.status == 404
        status, _, frames = await helpers.read_sse(
            app,
            "POST",
            f"/v0/spaces/{v0.SPACE}/converse",
            headers={**v0.AUTH, **v0.JSON},
            body=helpers.json_body(ConverseRequest(app="inbox", text="Where is brief.md saved?")),
        )
        assert status == 200
        assert url in "".join(frame.data for frame in frames)
        assert len(harness.envelopes) == 1
        from tests.scenarios.missions_observation import observe

        observe(
            workspace_reclaimed=not workspace.exists(),
            artifact_download_status=download.status,
            unauthorized_status=unauthorized.status,
        )

        # Keep a real committed PPMA trace beside pytest's retained temp data for manual review.
        snapshot = {
            "task": tasks[f"mission_tasks/{task['task_id']}"],
            "attempt": attempts[f"mission_attempts/{attempt_id}"],
            "staged_result": staged,
            "resource_locks": await v0.records(app, "mission_resource_locks/"),
            "artifact": {
                "file_id": file_id,
                "name": staged["artifacts"][0]["name"],
                "content_utf8": stored.decode("utf-8"),
                "workspace_reclaimed": not workspace.exists(),
            },
        }
        ledger = await helpers.request(
            app, "GET", f"/_local/ledger?space={v0.SPACE}&limit=10000", headers=v0.AUTH
        )
        missions = await helpers.request(
            app, "GET", f"/_local/missions?space={v0.SPACE}", headers=v0.AUTH
        )
        export = await helpers.request(
            app, "GET", f"/_local/export?space={v0.SPACE}", headers=v0.AUTH
        )
        assert ledger.status == missions.status == export.status == 200
        trace_path = tmp_path / "missions-acceptance-trace.json"
        trace_path.write_text(
            json.dumps(
                {
                    "task_id": task["task_id"],
                    "dispatch_id": task["source_dispatch_id"],
                    "attempt_id": attempt_id,
                    "mission_snapshot": missions.json(),
                    "core_ledger": ledger.json(),
                    "mission_state": snapshot,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (tmp_path / "ppma-export.zip").write_bytes(export.body)

    async with v0.v0_backend(tmp_path, _agent()) as restored:
        download = await helpers.request(restored, "GET", url, headers=v0.AUTH)
        assert download.status == 200
        assert download.body == stored


@pytest.mark.anyio
async def test_owner_pause_buffers_routed_events_and_resume_uses_a_new_attempt(
    tmp_path: Path,
) -> None:
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        task = await _start(app, harness)
        matcher = {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]}
        task = await _control(
            app,
            task,
            "grant",
            matcher=matcher,
            expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        )
        scope_id = task["scopes"][0]["scope_id"]
        response = await helpers.request(
            app,
            "POST",
            f"/_local/missions/{task['task_id']}/route-request?space={v0.SPACE}",
            headers={**v0.AUTH, **v0.JSON},
            body=json.dumps(
                {
                    "scope_id": scope_id,
                    "operation": "install",
                    "matcher": matcher,
                    "reason": "Watch requested plan updates",
                }
            ).encode(),
        )
        assert response.status == 200, response.body
        assert response.json()["status"] == "committed"
        await _control(app, task, "pause")

        async def paused() -> dict[str, Any] | None:
            tasks = await v0.records(app, "mission_tasks/")
            return next((t for t in tasks.values() if t["lifecycle"] == "paused"), None)

        task = await v0.wait_for(paused)
        workspace = harness.envelopes[0].workspace
        (workspace / "checkpoint.txt").write_text("kept across pause", encoding="utf-8")
        await app.state.runtime.mission_host.recover(v0.SPACE)
        assert workspace.is_dir()
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "A new date"}))

        async def pending() -> bool:
            return bool(await v0.records(app, "mission_inputs/"))

        await v0.wait_for(pending)
        old_attempt = task["binding"]["attempt_id"]
        task = await _control(app, task, "resume")
        assert task["binding"]["attempt_id"] != old_attempt
        await v0.wait_for(lambda: len(harness.envelopes) == 2)
        assert any("A new date" in item.content for item in harness.envelopes[-1].context)
        assert harness.envelopes[-1].workspace == workspace
        assert (workspace / "checkpoint.txt").read_text(encoding="utf-8") == "kept across pause"
        from tests.scenarios.missions_observation import observe

        observe(
            lifecycle=task["lifecycle"],
            new_attempt=task["binding"]["attempt_id"] != old_attempt,
            buffered_input_delivered=any(
                "A new date" in i.content for i in harness.envelopes[-1].context
            ),
        )
        harness.finish.set()
        await v0.wait_for(lambda: not workspace.exists())


@pytest.mark.anyio
async def test_owner_revoke_fences_epoch_and_stops_the_actual_execution(tmp_path: Path) -> None:
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        task = await _start(app, harness)
        old_epoch = task["owner_epoch"]
        task = await _control(app, task, "revoke")
        assert task["owner_epoch"] == old_epoch + 1
        assert task["lifecycle"] == "revoked"

        async def stopped() -> bool:
            attempts = await v0.records(app, "mission_attempts/")
            return all(a["condition"] == "stopped" for a in attempts.values())

        await v0.wait_for(stopped)
        await v0.wait_for(lambda: _no_locks(app))
        assert len(harness.envelopes) == 1
        from ppma.common import mission_protocol as wire
        from ppma_contracts.ids import new_ulid
        from tests.scenarios.missions_observation import observe

        before = await v0.records(app, "mission_tasks/")
        late = await app.state.runtime.missions.submit(
            wire.MissionToCore(
                message_id=new_ulid(),
                space=v0.SPACE,
                task_id=task["task_id"],
                owner_epoch=old_epoch,
                task_revision=task["task_revision"],
                dispatch_id=task["binding"]["dispatch_id"],
                attempt_id=task["binding"]["attempt_id"],
                occurred_at=datetime.now(UTC),
                type="input.progress",
                payload=wire.InputProgressPayload(
                    delivery_keys=("late-logical-input",), phase=wire.InputPhase.FAILED
                ),
            )
        )
        assert late.status is wire.SubmitStatus.REJECTED
        assert late.error is not None
        assert late.error.code is wire.MissionErrorCode.STALE_OWNER
        assert await v0.records(app, "mission_tasks/") == before
        observe(
            lifecycle=task["lifecycle"],
            epoch_advanced=task["owner_epoch"] == old_epoch + 1,
            stop_confirmed=await stopped(),
            stale_epoch_rejected=late.error.code is wire.MissionErrorCode.STALE_OWNER,
        )


async def _no_locks(app: Any) -> bool:
    return not await v0.records(app, "mission_resource_locks/")


@pytest.mark.anyio
async def test_owner_update_requires_confirmed_pause_and_preserves_revision_fence(
    tmp_path: Path,
) -> None:
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        task = await _start(app, harness)
        endpoint = f"/_local/missions/{task['task_id']}/control/update?space={v0.SPACE}"
        rejected = await helpers.request(
            app,
            "POST",
            endpoint,
            headers={**v0.AUTH, **v0.JSON},
            body=json.dumps(
                {
                    "task_revision": task["task_revision"],
                    "owner_epoch": task["owner_epoch"],
                    "spec": {"tool_scope": []},
                }
            ).encode(),
        )
        assert rejected.status == 409
        await _control(app, task, "pause")

        async def paused() -> dict[str, Any] | None:
            tasks = await v0.records(app, "mission_tasks/")
            return next((t for t in tasks.values() if t["lifecycle"] == "paused"), None)

        task = await v0.wait_for(paused)
        old_revision = task["task_revision"]
        updated = await _control(app, task, "update", spec={"tool_scope": []})
        assert updated["task_revision"] == old_revision + 1
        assert updated["task_spec"]["tool_scope"] == []
        stale = await helpers.request(
            app,
            "POST",
            endpoint,
            headers={**v0.AUTH, **v0.JSON},
            body=json.dumps(
                {
                    "task_revision": old_revision,
                    "owner_epoch": task["owner_epoch"],
                    "spec": {"tool_scope": []},
                }
            ).encode(),
        )
        assert stale.status == 409
        widened = await helpers.request(
            app,
            "POST",
            endpoint,
            headers={**v0.AUTH, **v0.JSON},
            body=json.dumps(
                {
                    "task_revision": updated["task_revision"],
                    "owner_epoch": task["owner_epoch"],
                    "spec": {"tool_scope": ["shell"]},
                }
            ).encode(),
        )
        assert widened.status == 409
        assert len(harness.envelopes) == 1


@pytest.mark.anyio
async def test_fresh_host_does_not_relaunch_a_claimed_attempt_or_invent_stop(
    tmp_path: Path,
) -> None:
    from ppma.runtime.mission_host import MissionHost

    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, _agent()) as app:
        task = await _start(app, harness)
        original = app.state.runtime.mission_host
        fresh = MissionHost(
            original.core,
            original.state,
            original.gateway,
            ControlledHarness(),
            original.sandbox,
            original.submit,
            clock=original.clock,
        )

        async def inspected() -> dict[str, Any] | None:
            await fresh.recover(v0.SPACE)
            attempts = await v0.records(app, "mission_attempts/")
            found = attempts["mission_attempts/" + task["binding"]["attempt_id"]]
            return found if found["condition"] == "unknown" else None

        attempt = await v0.wait_for(inspected)
        assert attempt["condition"] == "unknown"
        assert attempt["stop_confirmed_at"] is None
        assert await v0.records(app, "mission_resource_locks/")
        await fresh.start_dispatch(v0.SPACE, task["source_dispatch_id"])
        assert not fresh.busy()
        assert len(harness.envelopes) == 1
        await fresh.close()
        harness.finish.set()


@pytest.mark.anyio
async def test_owner_missions_list_ignores_unreadable_records(tmp_path: Path) -> None:
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite

    async with v0.v0_backend(tmp_path, _agent()) as app:
        task = await _start(app, ControlledHarness())
        host = app.state.runtime.mission_host
        await host.core._mission_operations.committer.commit_mission(
            v0.SPACE,
            MissionCommit(
                extra=(MissionWrite("mission_tasks/unreadable", {"schema_version": 999}),)
            ),
            trigger="test.corrupt_task",
        )
        listing = await helpers.request(
            app, "GET", f"/_local/missions?space={v0.SPACE}", headers=v0.AUTH
        )
        assert listing.status == 200
        assert any(row["task_id"] == task["task_id"] for row in listing.json())


@pytest.mark.anyio
async def test_owner_missions_list_keeps_a_task_read_during_a_concurrent_commit(
    tmp_path: Path,
) -> None:
    from ppma.core.mission_control.plan import MissionCommit, MissionWrite

    async with v0.v0_backend(tmp_path, _agent()) as app:
        task = await _start(app, ControlledHarness())
        host = app.state.runtime.mission_host
        messages = host.core._mission_messages
        read_records = messages._records
        raced = False

        async def racing_records(space: str) -> Any:
            # An unrelated commit lands between the snapshot's two version reads (#1608).
            nonlocal raced
            found = await read_records(space)
            if not raced:
                raced = True
                await host.core._mission_operations.committer.commit_mission(
                    space,
                    MissionCommit(extra=(MissionWrite("mission_tasks/unreadable", {}),)),
                    trigger="test.concurrent_commit",
                )
            return found

        messages._records = racing_records
        listing = await helpers.request(
            app, "GET", f"/_local/missions?space={v0.SPACE}", headers=v0.AUTH
        )
        assert raced
        assert listing.status == 200
        assert [row["task_id"] for row in listing.json()] == [task["task_id"]]
