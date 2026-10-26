"""Commander Mission controls end to end (#1560, part of #1492).

The real Commander reads the committed ``MISSIONS`` list, proposes one bounded lifecycle
operation, and the Core revalidates that authority at the decision's commit. The existing
durable control and its outbox intent are committed in the same decision as the Commander's
move; delivery to the real Mission Host stays asynchronous, so these tests drain the runtime's
outbox sender and wait for the committed lifecycle and the confirmed physical stop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.common import mission_protocol as wire
from ppma.core.commander import mission_ops
from ppma.core.commander.wakes import WokeBy
from ppma.core.decisions import Delta
from ppma.core.facade.wake import WakeInput
from ppma.core.mission_control.operations import MissionOperation
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness, _agent, _start


@pytest.fixture(autouse=True)
def managed_missions(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests exercise the explicitly enabled managed execution path."""
    monkeypatch.setenv("PPMA_MISSIONS", "on")


class ObservedHarness(ControlledHarness):
    """``ControlledHarness`` that records the executor physically cancelling its run."""

    def __init__(self) -> None:
        super().__init__()
        self.cancelled = asyncio.Event()

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        try:
            return await super().run(envelope)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def _marker(name: str) -> str:
    """A wake text only these tests use, so background report wakes never answer for them."""
    return f"test: commander mission {name}"


def _script(
    agent: Any,
    marker: str,
    answer: dict[str, Any] | Callable[[AskRequest], dict[str, Any]],
) -> None:
    """Reset ``command.decide`` to a callable for this test's own user-request wake.

    A pause/revoke produces a Mission report, which wakes the Commander again; those background
    wakes get a silent answer instead of re-running the test's control.
    """

    def respond(request: AskRequest) -> dict[str, Any]:
        woke = v0.block(request, "WOKE_BY")
        kinds = woke.get("kinds", ()) if isinstance(woke, dict) else ()
        text = str(woke.get("text", "")) if isinstance(woke, dict) else ""
        if "user_request" not in kinds or marker not in text.splitlines():
            return v0.decide(review="Background mission report reviewed", silence="report only")
        return answer(request) if callable(answer) else answer

    agent._script["command.decide"] = respond


def _mission_answer(review: str, *missions: dict[str, Any]) -> dict[str, Any]:
    """One Commander answer carrying the new ``missions`` list."""
    return {**v0.decide(review=review), "missions": list(missions)}


async def _wake(app: Any, marker: str) -> Any:
    """One real Commander wake with the test's own user-request text."""
    handled = await app.state.core._wake.run(
        v0.SPACE, trigger="test", extra=WakeInput(kinds=("user_request",), text=marker)
    )
    assert handled is not None, "the Commander decides a user_request wake"
    return handled


def _nudge_delivery(app: Any) -> None:
    """Wake the runtime's real outbox sender; the drain itself belongs to the runtime."""
    delivery = app.state.runtime.mission_delivery
    assert delivery is not None, "PPMA_MISSIONS=on installs the real outbox sender"
    delivery.wake()


async def _task(app: Any, task_id: str) -> dict[str, Any]:
    tasks = await v0.records(app, "mission_tasks/")
    return tasks[f"mission_tasks/{task_id}"]


async def _wait_task(
    app: Any,
    task_id: str,
    check: Callable[[dict[str, Any]], bool],
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    async def found() -> dict[str, Any] | None:
        task = await _task(app, task_id)
        return task if check(task) else None

    return cast(dict[str, Any], await v0.wait_for(found, timeout=timeout))


async def _attempt(app: Any, attempt_id: str) -> dict[str, Any]:
    attempts = await v0.records(app, "mission_attempts/")
    return attempts[f"mission_attempts/{attempt_id}"]


def _written(deltas: Sequence[Delta], prefix: str) -> dict[str, Any]:
    """The one value the decision wrote under ``prefix``."""
    values = [delta.value for delta in deltas if delta.key.startswith(prefix)]
    assert len(values) == 1, f"expected one {prefix} delta, saw {len(values)}"
    value = values[0]
    assert isinstance(value, dict)
    return value


@pytest.mark.anyio
async def test_commander_reads_the_running_task_from_missions(tmp_path: Path) -> None:
    """The real decide ask carries task id, goal, lifecycle, execution, revision and epoch."""
    harness = ControlledHarness()
    agent = _agent()
    marker = _marker("status")
    seen: list[tuple[AskRequest, list[dict[str, Any]]]] = []

    def answer(request: AskRequest) -> dict[str, Any]:
        rows = v0.block(request, "MISSIONS")
        assert isinstance(rows, list), "MISSIONS is a JSON list"
        seen.append((request, rows))
        return v0.decide(review="The listed task is running", silence="status only")

    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        _script(agent, marker, answer)
        await _wake(app, marker)

        request, rows = seen[0]
        row = next(item for item in rows if item["task_id"] == task["task_id"])
        assert set(row) == {
            "task_id",
            "goal",
            "lifecycle",
            "execution",
            "task_revision",
            "owner_epoch",
        }
        assert row["goal"] == "Write a short local brief"
        assert row["lifecycle"] == "running"
        assert row["execution"] == "running"
        assert row["task_revision"] == task["task_revision"]
        assert row["owner_epoch"] == task["owner_epoch"]
        assert "MISSIONS lists existing managed tasks" in request.instructions
        assert "missions:" in request.instructions


@pytest.mark.anyio
async def test_commander_pause_commits_control_with_decision_and_confirms_stop(
    tmp_path: Path,
) -> None:
    """One decision atomically publishes the pause control/outbox; delivery then proves stop."""
    harness = ObservedHarness()
    agent = _agent()
    marker = _marker("pause")
    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        task_id, old_attempt = task["task_id"], task["binding"]["attempt_id"]
        old_revision, old_epoch = task["task_revision"], task["owner_epoch"]
        _script(
            agent,
            marker,
            _mission_answer(
                "Pause the listed task",
                # Model-supplied authority is ignored: the Core copies it from MISSIONS.
                {
                    "op": "pause",
                    "task_id": task_id,
                    "task_revision": 999,
                    "owner_epoch": 999,
                },
            ),
        )

        handled = await _wake(app, marker)
        deltas = handled.decision.deltas
        written = _written(deltas, "mission_tasks/")
        assert written["lifecycle"] == "pausing"
        assert written["task_revision"] == old_revision + 1
        assert written["owner_epoch"] == old_epoch
        assert _written(deltas, "mission_controls/")["operation"] == "pause"
        assert _written(deltas, "mission_outbox/")["owner_epoch"] == old_epoch
        assert handled.mission_work is True
        assert "control requested; await execution confirmation" in handled.decision.rationale

        _nudge_delivery(app)
        paused = await _wait_task(app, task_id, lambda current: current["lifecycle"] == "paused")
        assert paused["execution"] == "stopped"
        attempt = await _attempt(app, old_attempt)
        assert attempt["condition"] == "stopped"
        assert attempt["stop_confirmed_at"] is not None
        await v0.wait_for(harness.cancelled.is_set, timeout=15.0)


@pytest.mark.anyio
async def test_commander_resume_after_confirmed_pause_starts_a_new_attempt(
    tmp_path: Path,
) -> None:
    """A resume is accepted only after the pause is confirmed by a stopped execution."""
    harness = ObservedHarness()
    agent = _agent()
    pause_marker, resume_marker = _marker("pause for resume"), _marker("resume")
    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        task_id, old_attempt = task["task_id"], task["binding"]["attempt_id"]

        _script(
            agent,
            pause_marker,
            _mission_answer("Pause the listed task", {"op": "pause", "task_id": task_id}),
        )
        await _wake(app, pause_marker)
        _nudge_delivery(app)
        paused = await _wait_task(app, task_id, lambda current: current["lifecycle"] == "paused")
        assert paused["binding"]["attempt_id"] == old_attempt

        async def reviewed() -> dict[str, Any] | None:
            staged = (await v0.records(app, "staged_mission_results/")).get(
                f"staged_mission_results/{old_attempt}"
            )
            return staged if staged is not None and staged["reviewed"] else None

        await v0.wait_for(reviewed, timeout=15.0)
        old_revision = paused["task_revision"]

        _script(
            agent,
            resume_marker,
            _mission_answer("Resume the listed task", {"op": "resume", "task_id": task_id}),
        )
        handled = await _wake(app, resume_marker)
        written = _written(handled.decision.deltas, "mission_tasks/")
        new_attempt = written["binding"]["attempt_id"]
        assert written["lifecycle"] == "running"
        assert written["task_revision"] == old_revision + 1
        assert new_attempt != old_attempt
        assert handled.mission_work is True

        _nudge_delivery(app)

        async def launched() -> dict[str, Any] | None:
            attempt = await _attempt(app, new_attempt)
            return attempt if attempt["launch_claimed"] else None

        attempt = await v0.wait_for(launched, timeout=15.0)
        assert attempt["condition"] in ("starting", "running")
        await v0.wait_for(lambda: len(harness.envelopes) == 2, timeout=15.0)
        current = await _wait_task(app, task_id, lambda task: task["lifecycle"] == "running")
        assert current["binding"]["attempt_id"] == new_attempt


@pytest.mark.anyio
async def test_commander_revoke_fences_the_epoch_and_stops_the_execution(
    tmp_path: Path,
) -> None:
    """Revoke advances the owner epoch in the decision and physically stops the old attempt."""
    harness = ObservedHarness()
    agent = _agent()
    marker = _marker("revoke")
    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        task_id, old_attempt = task["task_id"], task["binding"]["attempt_id"]
        old_revision, old_epoch = task["task_revision"], task["owner_epoch"]
        _script(
            agent,
            marker,
            _mission_answer("Revoke the listed task", {"op": "revoke", "task_id": task_id}),
        )

        handled = await _wake(app, marker)
        deltas = handled.decision.deltas
        written = _written(deltas, "mission_tasks/")
        assert written["lifecycle"] == "revoked"
        assert written["task_revision"] == old_revision + 1
        assert written["owner_epoch"] == old_epoch + 1
        control = _written(deltas, "mission_controls/")
        assert control["operation"] == "revoke"
        assert control["current_epoch"] == old_epoch + 1
        assert control["target_epoch"] == old_epoch
        assert _written(deltas, "mission_outbox/")["owner_epoch"] == old_epoch
        assert handled.mission_work is True

        _nudge_delivery(app)

        async def stopped() -> bool:
            attempts = await v0.records(app, "mission_attempts/")
            return bool(attempts) and all(
                record["condition"] == "stopped" for record in attempts.values()
            )

        async def no_locks() -> bool:
            return not await v0.records(app, "mission_resource_locks/")

        revoked = await _wait_task(
            app,
            task_id,
            lambda current: current["lifecycle"] == "revoked" and current["execution"] == "stopped",
        )
        assert revoked["owner_epoch"] == old_epoch + 1
        await v0.wait_for(stopped, timeout=15.0)
        await v0.wait_for(harness.cancelled.is_set, timeout=15.0)
        await v0.wait_for(no_locks, timeout=15.0)
        assert len(harness.envelopes) == 1
        attempt = await _attempt(app, old_attempt)
        assert attempt["condition"] == "stopped"
        assert attempt["stop_confirmed_at"] is not None


@pytest.mark.anyio
async def test_invented_task_id_cannot_mutate_the_real_task(tmp_path: Path) -> None:
    """A task id the model invents is unmet; no Mission record for the real task changes."""
    harness = ControlledHarness()
    agent = _agent()
    marker = _marker("invented")
    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        task_id = task["task_id"]
        before = await v0.records(app, "mission_tasks/")
        _script(
            agent,
            marker,
            _mission_answer(
                "Pause the task the model named",
                {"op": "pause", "task_id": "task-the-model-invented"},
            ),
        )

        handled = await _wake(app, marker)
        assert handled.mission_work is False
        assert any(
            ref.kind == "unmet"
            and ref.ref == "mission control"
            and "not in MISSIONS" in (ref.note or "")
            for ref in handled.decision.basis
        )
        assert not any(
            delta.key.startswith(("mission_tasks/", "mission_controls/", "mission_outbox/"))
            for delta in handled.decision.deltas
        )
        assert await v0.records(app, "mission_tasks/") == before
        assert (await _task(app, task_id))["lifecycle"] == "running"


@pytest.mark.anyio
async def test_stale_commander_authority_is_refused_at_commit(tmp_path: Path) -> None:
    """Authority captured before a committed change is revalidated and refused, not applied."""
    harness = ControlledHarness()
    agent = _agent()
    marker = _marker("stale")
    async with v0.v0_backend(tmp_path, agent) as app:
        task = await _start(app, harness)
        task_id = task["task_id"]
        _script(
            agent,
            marker,
            _mission_answer("Pause the listed task", {"op": "pause", "task_id": task_id}),
        )

        proposal = await app.state.core._wake._commander.wake(
            v0.SPACE, WokeBy(kinds=("user_request",), refs=(), text=marker)
        )
        assert len(proposal.missions) == 1
        stale = proposal.missions[0]
        assert stale.task_revision == task["task_revision"]
        assert stale.owner_epoch == task["owner_epoch"]

        operations = app.state.core._mission_operations
        committed = await operations.handle(
            v0.SPACE,
            MissionOperation(
                kind="mission.grant",
                task_id=task_id,
                expected_revision=task["task_revision"],
                expected_epoch=task["owner_epoch"],
                matcher=wire.MissionMatcher(
                    clauses=(wire.MatchClause(app="notes", event_type="notes.page_saved"),)
                ),
                expires_at=v0.utcnow() + timedelta(hours=1),
            ),
        )
        assert committed.decision.rationale == "mission.grant"
        advanced = await _task(app, task_id)
        assert advanced["task_revision"] == task["task_revision"] + 1

        tasks_before = await v0.records(app, "mission_tasks/")
        controls_before = await v0.records(app, "mission_controls/")
        outbox_before = await v0.records(app, "mission_outbox/")
        deltas, notes, sends = await mission_ops.plan(operations, v0.SPACE, proposal.missions)
        assert deltas == ()
        assert sends is False
        assert any("refused: task revision changed" in note for note in notes)

        assert await v0.records(app, "mission_tasks/") == tasks_before
        assert await v0.records(app, "mission_controls/") == controls_before
        assert await v0.records(app, "mission_outbox/") == outbox_before
        assert (await _task(app, task_id))["lifecycle"] == "running"
