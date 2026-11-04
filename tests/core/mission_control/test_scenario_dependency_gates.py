"""Scenario entrypoint: blocked, failed or cross-space prerequisites never authorize (#2051).

Assembled through the real mission-message intake: a mission decision request whose
``requires_commits`` references are failed, cross-space, forged, held or unanswered is recorded
with no wake, so it can never authorize execution; only an all-satisfied request becomes READY,
is committed and earns its wake. No model is consulted.
"""

import asyncio
from typing import Any

from ppma.common.mission_protocol import DecisionRequestPayload, SubmitStatus
from ppma.core.facade.mission_messages import MissionMessages, sender_key
from ppma.core.mission_control import dependencies, keys
from ppma.core.mission_control.models import DecisionStatus, DependencyState
from ppma.core.triggers import MissionMessageTrigger
from tests.core.facade.test_mission_messages import AT, TASK_ID, Harness, _message
from tests.scenarios.missions_observation import observe

SPACE = "me"


class _Evidence:
    """RefEvidence under the test's control, keyed by the rendered reference."""

    def __init__(self, states: dict[str, dependencies.RefEvidence]) -> None:
        self._states = states

    async def evidence(self, space: str, ref: dependencies.CommitRef) -> dependencies.RefEvidence:
        return self._states.get(ref.render(), dependencies.RefEvidence(found=False))


def test_dependency_gates_refuse_authorization_until_every_reference_is_satisfied() -> None:
    async def scenario() -> None:
        harness = Harness()
        await harness.seed(await harness.task())
        evidence = _Evidence(
            {
                "ledger:1": dependencies.RefEvidence(found=True, failed=True),
                # Held but otherwise complete: every satisfaction signal is present, so only
                # the hold can keep it unsatisfied (I03).
                "ledger:9": dependencies.RefEvidence(found=True, resolved=True, held=True),
                "entry:e1": dependencies.RefEvidence(
                    found=True, resolved=True, ingested=True, review_visible=True, same_space=False
                ),
                "ledger:2": dependencies.RefEvidence(found=True, resolved=True),
            }
        )
        messages = MissionMessages(
            harness.committer,
            harness.state,
            ids=lambda: next(harness.ids),
            clock=lambda: AT,
            evidence=evidence,
        )

        async def submit(request_id: str, refs: tuple[str, ...]) -> dict[str, Any]:
            envelope = _message(
                DecisionRequestPayload(
                    request_id=request_id, question="may I proceed?", requires_commits=refs
                )
            )
            await messages.handle(MissionMessageTrigger(space=SPACE, message=envelope))
            return await harness.stored(
                keys.receipt_key(sender_key(TASK_ID), envelope.message_id or "")
            )

        blocked_receipt = await submit("blocked", ("ledger:1",))
        blocked = await harness.stored(keys.decision_request_key("blocked"))
        assert blocked_receipt["receipt"]["status"] == SubmitStatus.RECORDED.value
        assert blocked["status"] == DecisionStatus.BLOCKED.value
        assert blocked["dependencies"][0]["state"] == DependencyState.FAILED.value
        assert "ledger:1" in (blocked["blocked_reason"] or "")

        cross_receipt = await submit("cross-space", ("entry:e1",))
        cross = await harness.stored(keys.decision_request_key("cross-space"))
        assert cross_receipt["receipt"]["status"] == SubmitStatus.RECORDED.value
        assert cross["dependencies"][0]["state"] == DependencyState.UNAVAILABLE.value

        held_receipt = await submit("held", ("ledger:9",))
        held = await harness.stored(keys.decision_request_key("held"))
        assert held_receipt["receipt"]["status"] == SubmitStatus.RECORDED.value
        assert held["status"] == DecisionStatus.RECORDED.value
        assert held["dependencies"][0]["state"] == DependencyState.PENDING.value

        pending_receipt = await submit("pending", ("decision:d1",))
        pending = await harness.stored(keys.decision_request_key("pending"))
        assert pending_receipt["receipt"]["status"] == SubmitStatus.RECORDED.value
        assert pending["status"] == DecisionStatus.RECORDED.value
        assert pending["dependencies"][0]["state"] == DependencyState.PENDING.value

        forged_receipt = await submit("forged", ("cassette:9",))
        forged = await harness.stored(keys.decision_request_key("forged"))
        assert forged_receipt["receipt"]["status"] == SubmitStatus.RECORDED.value
        assert forged["dependencies"][0]["state"] == DependencyState.UNAVAILABLE.value
        assert "scheme" in (forged["dependencies"][0]["detail"] or "")

        assert not await harness.state.list(SPACE, prefix="surface/wake/"), (
            "no unmet request may carry an execution wake"
        )

        satisfied_receipt = await submit("satisfied", ("ledger:2",))
        satisfied = await harness.stored(keys.decision_request_key("satisfied"))
        assert satisfied_receipt["receipt"]["status"] == SubmitStatus.COMMITTED.value
        assert satisfied["status"] == DecisionStatus.READY.value
        assert satisfied["wake_ref"] is not None
        wakes = await harness.state.list(SPACE, prefix="surface/wake/")
        assert len(wakes) == 1

        observe(
            failed_dependency_blocked=blocked["status"] == DecisionStatus.BLOCKED.value,
            cross_space_unavailable=cross["dependencies"][0]["state"]
            == DependencyState.UNAVAILABLE.value,
            pending_decision_recorded=pending["status"] == DecisionStatus.RECORDED.value,
            forged_scheme_unavailable=forged["dependencies"][0]["state"]
            == DependencyState.UNAVAILABLE.value,
            held_prerequisite_recorded=held["status"] == DecisionStatus.RECORDED.value
            and held["dependencies"][0]["state"] == DependencyState.PENDING.value,
            blocked_wake_count=0,
            satisfied_ready=satisfied["status"] == DecisionStatus.READY.value,
            satisfied_wake_committed=len(wakes) == 1,
        )

    asyncio.run(scenario())
