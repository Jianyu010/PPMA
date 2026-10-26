"""Stale mission questions cannot discard coalesced user decisions (#1477 B6)."""

from typing import Any

import pytest

from ppma.common.mission_protocol import TaskLifecycle
from ppma.core import proactivity
from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.wakes import WokeBy, wake_key
from ppma.core.decisions import CommandDraft
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import DecisionStatus, MissionDecisionRequest
from tests.core.facade import test_fast_wake as h
from tests.core.mission_control.test_models import mission_task

QUESTION = "May the old Mission read a broader scope?"
USER_TEXT = "Give me my requested update."


async def _seed_mission(built: h.Built, *, stale: bool = False) -> MissionDecisionRequest:
    task = mission_task().model_copy(update={"space": h.SPACE})
    request = MissionDecisionRequest(
        request_id="question-1",
        task_id=task.task_id,
        owner_epoch=task.owner_epoch,
        task_revision=task.task_revision - int(stale),
        question=QUESTION,
        status=DecisionStatus.READY,
        wake_ref=wake_key("mission-question"),
        created_at=h.NOW,
        updated_at=h.NOW,
    )
    await h._seed(built, keys.task_key(task.task_id), task.model_dump(mode="json"))
    await h._seed(
        built, keys.decision_request_key(request.request_id), request.model_dump(mode="json")
    )
    assert request.wake_ref is not None
    await h._seed(
        built,
        request.wake_ref,
        {
            "kinds": ["mission_decision"],
            "refs": [request.request_id],
            "at": h.NOW.isoformat(),
            "text": QUESTION,
            "mission_request_id": request.request_id,
        },
    )
    return request


@pytest.mark.anyio
@pytest.mark.parametrize("race", ["revision", "request_removed", "task_removed", "resolved"])
async def test_mission_authority_race_reconsiders_and_preserves_user_action(
    monkeypatch: pytest.MonkeyPatch, race: str
) -> None:
    built = await h._build({}, fast=False)
    request = await _seed_mission(built)
    await h._seed(
        built,
        wake_key("user"),
        {"kinds": ["user_request"], "refs": [], "text": USER_TEXT, "at": h.NOW.isoformat()},
    )
    asks: list[WokeBy] = []

    async def decide(space: str, woke_by: WokeBy, **kwargs: Any) -> CommandProposal:
        asks.append(woke_by)
        if len(asks) == 1:
            assert QUESTION in woke_by.text
            assert USER_TEXT in woke_by.text
            if race == "revision":
                assert request.task_revision is not None
                task = mission_task().model_copy(
                    update={"space": h.SPACE, "task_revision": request.task_revision + 1}
                )
                await h._seed(built, keys.task_key(request.task_id), task.model_dump(mode="json"))
            elif race == "task_removed":
                await h._seed(built, keys.task_key(request.task_id), None)
            elif race == "request_removed":
                await h._seed(built, keys.decision_request_key(request.request_id), None)
            else:
                await h._seed(
                    built,
                    keys.decision_request_key(request.request_id),
                    request.model_copy(
                        update={"status": DecisionStatus.RESOLVED, "resolution_ref": "prior"}
                    ).model_dump(mode="json"),
                )
        else:
            assert QUESTION not in woke_by.text
            assert USER_TEXT in woke_by.text
        return CommandProposal(
            review="Answer the unrelated user's request",
            commands=(
                CommandDraft(
                    target=h.DIET,
                    type="ui.notify",
                    args={"title": "Requested update", "body": "Done", "severity": "info"},
                    confidence=0.9,
                    calibrated=False,
                    rationale="The user asked for an update",
                ),
            ),
        )

    monkeypatch.setattr(built.core._wake._commander, "wake", decide)
    handled = await built.core._wake.run(h.SPACE, trigger="review-race")

    assert handled is not None
    assert len(asks) == 2, "the invalid combined proposal must be reconsidered without the Mission"
    assert len(handled.decision.commands) == 1
    assert handled.decision.commands[0].args["title"] == "Requested update"
    assert await built.core._wake.due(h.SPACE) == []
    found = await built.state.get(h.SPACE, keys.decision_request_key(request.request_id))
    if race == "request_removed":
        assert found is None
    elif race == "resolved":
        assert found is not None
        assert found.value["resolution_ref"] == "prior"
    else:
        assert found is not None
        assert found.value["status"] == "blocked"
        assert found.value["resolution_ref"] is None
    assert await built.core._wake.run(h.SPACE, trigger="repeat") is None
    assert len(asks) == 2, "a stale wake cannot repeatedly fail or ask again"
    from tests.scenarios.missions_observation import observe

    observe(user_command_count=len(handled.decision.commands), reconsidered_asks=len(asks))


@pytest.mark.anyio
async def test_already_stale_mission_wake_is_retired_without_an_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = await h._build({}, fast=False)
    request = await _seed_mission(built, stale=True)

    async def unexpected(space: str, woke_by: WokeBy, **kwargs: Any) -> CommandProposal:
        pytest.fail("an already-stale Mission must not consume a Commander ask")

    monkeypatch.setattr(built.core._wake._commander, "wake", unexpected)
    handled = await built.core._wake.run(h.SPACE, trigger="stale-only")

    assert handled is not None
    assert not handled.decision.commands
    assert await built.core._wake.due(h.SPACE) == []
    found = await built.state.get(h.SPACE, keys.decision_request_key(request.request_id))
    assert found is not None
    assert found.value["status"] == "blocked"
    assert found.value["resolution_ref"] is None


@pytest.mark.anyio
async def test_terminal_task_cannot_resolve_a_mission_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = await h._build({}, fast=False)
    request = await _seed_mission(built)
    task = mission_task().model_copy(update={"space": h.SPACE, "lifecycle": TaskLifecycle.REVOKED})
    await h._seed(built, keys.task_key(task.task_id), task.model_dump(mode="json"))

    async def unexpected(space: str, woke_by: WokeBy, **kwargs: Any) -> CommandProposal:
        pytest.fail("a revoked Mission cannot request another decision")

    monkeypatch.setattr(built.core._wake._commander, "wake", unexpected)
    handled = await built.core._wake.run(h.SPACE, trigger="revoked-question")

    assert handled is not None
    found = await built.state.get(h.SPACE, keys.decision_request_key(request.request_id))
    assert found is not None
    assert found.value["status"] == "blocked"
    assert found.value["resolution_ref"] is None


@pytest.mark.anyio
async def test_held_wake_cannot_overwrite_a_concurrently_resolved_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = await h._build({}, fast=False)
    request = await _seed_mission(built, stale=True)
    await h._seed(built, proactivity.PROACTIVITY_KEY, {"value": 0.0})
    await h._seed(
        built,
        wake_key("held-work"),
        {"kinds": ["act"], "refs": [], "text": "optional action", "at": h.NOW.isoformat()},
    )
    held = built.core._wake._held
    calls = 0

    async def raced(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            await h._seed(
                built,
                keys.decision_request_key(request.request_id),
                request.model_copy(
                    update={
                        "status": DecisionStatus.RESOLVED,
                        "resolution_ref": "concurrent-decision",
                    }
                ).model_dump(mode="json"),
            )
        return await held(*args, **kwargs)

    monkeypatch.setattr(built.core._wake, "_held", raced)
    await built.core._wake.run(h.SPACE, trigger="held-race")
    stored = await built.state.get(h.SPACE, keys.decision_request_key(request.request_id))
    assert stored is not None
    assert stored.value["status"] == "resolved"
    assert stored.value["resolution_ref"] == "concurrent-decision"
    assert await built.core._wake.due(h.SPACE) == []
