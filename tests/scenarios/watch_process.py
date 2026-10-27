"""Child service the watch-restart acceptance case kills mid-watch (PPMA#171).

It publishes readiness only once the Commander's watch is committed — the task is waiting with
its lifetime, review date and installed route — and then idles until the parent kills it. The
parent restarts over the same data directory and asserts the watch resumed where it was.
"""

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.manifest import EventTypeDecl
from tests.api import system_helpers as v0
from tests.api.test_missions_integration_loop import ControlledHarness

MISSION_RECORDS = (
    "mission_tasks/",
    "mission_routes/",
    "mission_scopes/",
    "mission_attempts/",
    "mission_outbox/",
)


def watching(until: datetime, review_at: datetime) -> Any:
    """The Commander's own dispatch, carrying the bounded watch it proposed for the owner."""

    def dispatch(request: AskRequest) -> dict[str, Any]:
        owner = v0.external_ids(request)[0]
        return v0.decide(
            dispatch={
                "goal": "Observe changes and assess whether more analysis is useful",
                "about": [owner],
                "completion_criteria": ["Review the available observations"],
                "stop_conditions": ["The Core withdraws the assignment"],
                "watch": {
                    "owner_entry": owner,
                    "until": until.isoformat(),
                    "review_at": review_at.isoformat(),
                    "matcher": {"clauses": [{"app": "notes", "event_type": "notes.page_saved"}]},
                },
            }
        )

    return dispatch


def watch_manifest() -> Any:
    return v0.manifest().model_copy(
        update={
            "emits": (
                EventTypeDecl(
                    type="notes.page_saved",
                    description="Updated observation",
                    payload_schema={"type": "object"},
                ),
            ),
        }
    )


async def waiting_task(app: Any, task_id: str) -> dict[str, Any] | None:
    """The committed task while it waits on its watch: analysis done, lifetime still running."""
    row = (await v0.records(app, "mission_tasks/")).get("mission_tasks/" + task_id)
    return row if row and row["lifecycle"] == "waiting" and row["execution"] == "stopped" else None


async def mission_records(app: Any) -> dict[str, Any]:
    return {prefix: await v0.records(app, prefix) for prefix in MISSION_RECORDS}


async def stable_records(app: Any) -> dict[str, Any]:
    """The mission records as the service agrees them: two settled reads with no commit between.

    The service keeps running while the snapshot is read, so a prefix-by-prefix read is no single
    instant. Settling first and requiring both passes to agree keeps a commit that lands mid-read
    out of the snapshot (#1781 review F4).
    """
    await app.state.runtime.settle(10)
    previous = await mission_records(app)
    for _ in range(20):
        await app.state.runtime.settle(10)
        current = await mission_records(app)
        if current == previous:
            return current
        previous = current
    raise AssertionError("mission records kept changing while they were read")


async def run(root: Path) -> None:
    """Commit a watch, wait until it is the resting state, then stay alive to be killed."""
    until, review_at = datetime.now(UTC) + timedelta(days=5), datetime.now(UTC) + timedelta(hours=3)
    agent = FakeAgent(
        {"command.decide": [watching(until, review_at), v0.SILENT_DECIDE]}, clock=v0.utcnow
    )
    harness = ControlledHarness()
    harness.finish.set()  # The bounded analysis completes at once; the watch then waits.
    async with v0.v0_backend(root, agent) as app:
        app.state.runtime.mission_host.executor._harness = harness
        await v0.register(app, watch_manifest())
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        await asyncio.wait_for(harness.started.wait(), timeout=10)
        tasks = await v0.records(app, "mission_tasks/")
        assert tasks, "the Commander's dispatch did not commit a mission"
        task_id = next(iter(tasks.values()))["task_id"]
        await v0.wait_for(lambda: waiting_task(app, task_id))
        snapshot = await stable_records(app)
        staged = root / "ready.json.tmp"
        staged.write_text(
            json.dumps(
                {
                    "task_id": task_id,
                    "until": until.isoformat(),
                    "review_at": review_at.isoformat(),
                    "records": snapshot,
                }
            ),
            encoding="utf-8",
        )
        # Publish in one step: the parent may SIGKILL the moment the file appears (#1781 F3).
        os.replace(staged, root / "ready.json")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1])))
