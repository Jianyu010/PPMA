"""A real Commander atomically commits Mission controls through the Core (#1560)."""

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.core.commander.mission_ops import MissionCommand
from ppma.core.commander.proposal import CommandProposal
from ppma.core.facade.wake import WakeInput
from ppma.hyper_agent.ports.ask import AskRequest
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent, _control, _start
from tests.scenarios.missions_observation import observe


@pytest.fixture(autouse=True)
def managed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Controls must exercise the opt-in stack, never change its product default."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")


async def _ask_control(app: Any, agent: Any, task_id: str, operation: str) -> Any:
    seen: list[dict[str, Any]] = []
    marker = f"test:control:{operation}"

    def answer(request: AskRequest) -> dict[str, Any]:
        wake = v0.block(request, "WOKE_BY")
        if not isinstance(wake, dict) or marker not in str(wake.get("text", "")):
            return v0.SILENT_DECIDE
        rows = json.loads(next(b.content for b in request.context if b.label == "MISSIONS"))
        seen.extend(rows)
        return {
            "review": "Handle the owner's task request",
            "missions": [
                {"op": operation, "task_id": task_id},
            ],
        }

    agent._script["command.decide"] = answer
    handled = await app.state.core._wake.run(
        v0.SPACE,
        trigger="test:commander-control",
        extra=WakeInput(kinds=("user_request",), text=f"{operation} the brief\n{marker}"),
    )
    agent._script["command.decide"] = v0.SILENT_DECIDE
    assert seen
    assert any(item["task_id"] == task_id for item in seen)
    assert handled is not None
    delivery = app.state.runtime.mission_delivery
    assert delivery is not None
    delivery.wake()
    return handled


@pytest.mark.anyio
async def test_commander_pause_resume_revoke_reaches_real_execution(tmp_path: Path) -> None:
    agent = _agent()
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        task_id = task["task_id"]
        first_attempt = task["binding"]["attempt_id"]
        first_epoch = task["owner_epoch"]

        async def snapshot(lifecycle: str, execution: str) -> dict[str, Any] | None:
            rows = await v0.records(app, "mission_tasks/")
            item = rows[f"mission_tasks/{task_id}"]
            return (
                item if (item["lifecycle"], item["execution"]) == (lifecycle, execution) else None
            )

        paused = await _ask_control(app, agent, task_id, "pause")
        assert paused.mission_work
        assert any(delta.key.startswith("mission_controls/") for delta in paused.decision.deltas)
        assert any(delta.key.startswith("mission_outbox/") for delta in paused.decision.deltas)
        paused_task = await v0.wait_for(lambda: snapshot("paused", "stopped"))

        async def reviewed() -> bool:
            staged = await v0.records(app, "staged_mission_results/")
            result = staged.get("staged_mission_results/" + first_attempt)
            return result is not None and bool(result["reviewed"])

        # A physical stop is not the Core's completed review of the cancelled execution.
        # Resume deliberately refuses while that result is still awaiting review.
        await v0.wait_for(reviewed)

        resumed = await _ask_control(app, agent, task_id, "resume")
        assert resumed.mission_work, resumed.decision.rationale
        running = await v0.wait_for(lambda: snapshot("running", "running"))
        assert running["binding"]["attempt_id"] != first_attempt
        await v0.wait_for(lambda: len(harness.envelopes) == 2)
        assert len(harness.envelopes) == 2

        revoked = await _ask_control(app, agent, task_id, "revoke")
        assert revoked.mission_work
        stopped = await v0.wait_for(lambda: snapshot("revoked", "stopped"))
        assert stopped["owner_epoch"] == first_epoch + 1

        async def unlocked() -> bool:
            return not await v0.records(app, "mission_resource_locks/")

        await v0.wait_for(unlocked)
        observe(
            commander_pause_confirmed=paused_task["execution"] == "stopped",
            commander_new_attempt=running["binding"]["attempt_id"] != first_attempt,
            commander_revoke_fenced=stopped["owner_epoch"] == first_epoch + 1,
            lifecycle=stopped["lifecycle"],
        )


@pytest.mark.anyio
async def test_commit_rechecks_authority_and_preserves_unrelated_decision(tmp_path: Path) -> None:
    """A proposal from before an owner pause cannot resume or revoke its newer epoch."""
    agent = _agent()
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        await _control(app, task, "pause")
        controls_before = await v0.records(app, "mission_controls/")
        original = app.state.core._wake._commander.wake

        async def stale(*args: Any, **kwargs: Any) -> CommandProposal:
            return CommandProposal(
                review="An unrelated user decision is still committed",
                missions=(
                    MissionCommand(
                        "revoke", task["task_id"], task["task_revision"], task["owner_epoch"]
                    ),
                ),
            )

        app.state.core._wake._commander.wake = stale
        try:
            handled = await app.state.core._wake.run(
                v0.SPACE,
                trigger="test:stale-mission-control",
                extra=WakeInput(kinds=("user_request",), text="Cancel the old task"),
            )
        finally:
            app.state.core._wake._commander.wake = original
        assert handled is not None
        assert "refused: task revision changed" in handled.decision.rationale
        assert set(await v0.records(app, "mission_controls/")) == set(controls_before)
        assert not handled.mission_work


@pytest.mark.anyio
async def test_owner_request_box_can_pause_a_mission_and_get_core_feedback(tmp_path: Path) -> None:
    """The ordinary owner request path needs no PowerShell Mission control call."""
    agent = _agent()
    harness = ControlledHarness()
    async with v0.v0_backend(tmp_path, agent) as app:
        app.state.runtime.mission_host.executor._harness = harness
        await v0.register(app, v0.manifest())
        await v0.post(
            app, v0.event("notes.page_saved", payload={"title": "Brief"}, space="me"), space="me"
        )

        async def snapshot() -> dict[str, Any] | None:
            tasks = await v0.records(app, "mission_tasks/", space="me")
            return next(iter(tasks.values()), None)

        async def running() -> dict[str, Any] | None:
            task = await snapshot()
            return task if task and task["execution"] == "running" else None

        task = await v0.wait_for(running)
        assert len(harness.envelopes) == 1

        def pause(request: AskRequest) -> dict[str, Any]:
            assert "MISSIONS" in {block.label for block in request.context}
            agent._script["command.decide"] = v0.SILENT_DECIDE
            return {
                "missions": [{"op": "pause", "task_id": task["task_id"]}],
                "commands": [
                    {
                        "target": "inbox",
                        "type": "ui.notify",
                        "args": {"title": "Paused", "body": "Already paused", "severity": "info"},
                    }
                ],
            }

        agent._script["command.decide"] = pause
        response = await helpers.request(
            app,
            "POST",
            "/_local/requests",
            headers={**v0.AUTH, **v0.JSON},
            body=helpers.json_body({"text": "Pause the brief you are working on"}),
        )
        assert response.status == 202, response.body

        async def paused() -> dict[str, Any] | None:
            item = await snapshot()
            return (
                item
                if item and (item["lifecycle"], item["execution"]) == ("paused", "stopped")
                else None
            )

        await v0.wait_for(paused)
        ledger = await app.state.core._ledger.read("me", after=0, limit=1000)
        texts = [
            str(entry.message.payload) for entry in ledger if entry.message.type == "ui.notify"
        ]
        assert any("Pause requested. Waiting for execution confirmation." in text for text in texts)
        assert all("Already paused" not in text for text in texts)


@pytest.mark.anyio
async def test_invalid_control_preserves_an_unrelated_question(tmp_path: Path) -> None:
    """Per-item Mission refusal cannot discard the rest of the user's decision."""
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        agent._script["command.decide"] = {
            "missions": [{"op": "pause", "task_id": "not-a-task"}],
            "commands": [
                {
                    "target": "inbox",
                    "type": "ui.ask",
                    "args": {
                        "question": "Which existing task do you mean?",
                        "allow_free_text": True,
                    },
                },
                {
                    "target": "inbox",
                    "type": "ui.notify",
                    "args": {
                        "title": "Model notice",
                        "body": "Original body",
                        "severity": "info",
                    },
                    # Only a typed Core notice may have its text rewritten at commit (#1569 F3).
                    "reason": "core Mission control result",
                    "about": [],
                },
            ],
        }
        handled = await app.state.core._wake.run(
            "me",
            trigger="test:invalid-control",
            extra=WakeInput(kinds=("user_request",), text="Pause the task and clarify its name"),
        )
        assert handled is not None
        assert not handled.mission_work
        assert any(draft.type == "ui.ask" for draft in handled.decision.commands)
        assert any(
            draft.type == "ui.notify" and "not available in this space" in draft.args["body"]
            for draft in handled.decision.commands
        )
        assert any(
            draft.type == "ui.notify" and draft.args.get("body") == "Original body"
            for draft in handled.decision.commands
        ), "a model reason that imitates Core wording was rewritten after validation"
        assert not await v0.records(app, "mission_controls/", space="me")


@pytest.mark.anyio
async def test_owner_status_question_reads_missions_before_commander_wakes(tmp_path: Path) -> None:
    """Request-box status replies must see task evidence, not suppress a later correct answer."""
    agent = _agent()
    harness = ControlledHarness()
    seen: list[AskRequest] = []

    def status(request: AskRequest) -> str:
        seen.append(request)
        block = next((item for item in request.context if item.label == "MISSIONS"), None)
        if block is None:
            return "Task status is unavailable."
        rows = json.loads(block.content)
        assert rows[0]["execution"] == "running"
        return "Your brief is running."

    agent._script["converse.reply"] = status
    async with v0.v0_backend(tmp_path, agent) as app:
        app.state.runtime.mission_host.executor._harness = harness
        await v0.register(app, v0.manifest())
        await v0.post(
            app, v0.event("notes.page_saved", payload={"title": "Brief"}, space="me"), space="me"
        )
        await v0.wait_for(harness.started.is_set)

        async def running() -> bool:
            tasks = await v0.records(app, "mission_tasks/", space="me")
            return any(task["execution"] == "running" for task in tasks.values())

        await v0.wait_for(running)
        agent._script["command.decide"] = v0.SILENT_DECIDE
        controls = await v0.records(app, "mission_controls/", space="me")
        response = await helpers.request(
            app,
            "POST",
            "/_local/requests",
            headers={**v0.AUTH, **v0.JSON},
            body=helpers.json_body({"text": "What is the status of my brief?"}),
        )
        assert response.status == 202

        async def answered() -> list[dict[str, Any]]:
            feed = await helpers.request(app, "GET", "/_local/feed", headers=v0.AUTH)
            return [row for row in feed.json() if row["kind"] == "answer"]

        answers = await v0.wait_for(answered)
        assert seen
        assert answers[0]["body"] == "Your brief is running."
        assert "read-only" in seen[0].instructions
        assert await v0.records(app, "mission_controls/", space="me") == controls
