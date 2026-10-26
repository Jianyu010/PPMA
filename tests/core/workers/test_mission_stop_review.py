"""Owner stops preserve reviewed Worker checkpoints without retaining execution (#1477 F4)."""

import asyncio
from datetime import timedelta

import pytest

from ppma.core import records
from ppma.core.mission_control.plan import MissionWrite
from ppma.core.mission_control.worker_checkpoint import resume_worker
from ppma.core.workers import MessageKind, WorkerStatus
from tests.core.workers import helpers as h


@pytest.mark.parametrize("lifecycle", ["pausing", "paused", "revoked"])
@pytest.mark.parametrize("has_pending", [False, True])
def test_stopped_mission_review_releases_worker_and_preserves_checkpoint(
    lifecycle: str, has_pending: bool
) -> None:
    """The stop guard runs after reviewed(), so it retains no stale running dispatch."""

    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "stopped")
        if has_pending:
            await h.dispatch(state, "waiting", h.request("Waiting work"), minutes=1)
        before = await h.worker(state)
        await h.commit(
            state,
            {
                records.dispatch_key("stopped"): {"mission_task_id": "mission"},
                "mission_tasks/mission": {"lifecycle": lifecycle},
            },
        )

        settled = await h.review(state, "stopped")

        assert settled is not None
        assert settled.request is None, "owner stop must not start pending work automatically"
        after = await h.worker(state)
        assert after.running is None
        assert after.current is None
        assert after.status is (WorkerStatus.PENDING if has_pending else WorkerStatus.IDLE)
        assert after.pending == before.pending
        assert after.transcript[: len(before.transcript)] == before.transcript
        assert [message.kind for message in after.transcript[len(before.transcript) :]] == [
            MessageKind.INPUT,
            MessageKind.REPORT,
            MessageKind.VERDICT,
        ]
        assert after.handoff_note is not None

    asyncio.run(scenario())


def test_confirmed_pauses_allow_repeated_explicit_worker_resumes() -> None:
    """A second pause/resume retains the checkpoint and does not hit a stale Worker owner."""

    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "first")
        await h.dispatch(state, "waiting", h.request("Pending user work"), minutes=1)
        pending = (await h.worker(state)).pending
        for index, (old_dispatch, new_dispatch) in enumerate(
            (("first", "second"), ("second", "third")), start=1
        ):
            await h.commit(
                state,
                {
                    records.dispatch_key(old_dispatch): {"mission_task_id": "mission"},
                    "mission_tasks/mission": {"lifecycle": "paused", "execution": "stopped"},
                },
            )
            settled = await h.review(state, old_dispatch)
            assert settled is not None
            checkpoint = await h.worker(state)
            assert checkpoint.running is None
            writes = await resume_worker(
                state,
                h.SPACE,
                new_dispatch,
                (
                    MissionWrite(
                        records.dispatch_key(new_dispatch),
                        records.dispatch_request_fields(h.request("Explicitly resumed")),
                    ),
                ),
                now=h.NOW + timedelta(minutes=30 + index),
            )
            assert len(writes) == 1
            await h.commit(state, {item.key: item.value for item in writes})
            resumed = await h.worker(state)
            assert resumed.running == new_dispatch
            assert resumed.status is WorkerStatus.RUNNING
            assert resumed.pending == pending
            assert resumed.transcript == checkpoint.transcript
            assert resumed.handoff_note == checkpoint.handoff_note
            assert resumed.missions == index + 1

    asyncio.run(scenario())
