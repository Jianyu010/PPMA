"""A decision may not commit a proposal computed from an obsolete state version."""

import pytest

from ppma.adapters.storage.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.epistemic.commit import Committer
from ppma.epistemic.decisions import ActivationDecision, DecisionKind, Delta, StaleDecision
from ppma_contracts.ids import new_ulid


@pytest.mark.anyio
async def test_stale_decision_never_overwrites_newer_state() -> None:
    state = InMemoryStateStore()
    committer = Committer(InMemoryEventLedger(), state)
    first = ActivationDecision(
        decision_id=new_ulid(),
        kind=DecisionKind.UPDATE_STATE,
        rationale="new evidence",
        deltas=(Delta("memory/test/statements/s1", {"text": "new"}),),
    )
    await committer.apply("demo", first, trigger="e1")
    stale = ActivationDecision(
        decision_id=new_ulid(),
        kind=DecisionKind.UPDATE_STATE,
        rationale="old proposal",
        deltas=(Delta("memory/test/statements/s1", {"text": "old"}),),
        expected_version=0,
    )
    with pytest.raises(StaleDecision):
        await committer.apply("demo", stale, trigger="e0")
    record = await state.get("demo", "memory/test/statements/s1")
    assert record is not None
    assert record.value["text"] == "new"
    assert await state.version("demo") == 1
    assert await state.get("demo", f"decisions/{stale.decision_id}") is None


@pytest.mark.anyio
async def test_dispatch_lifecycle_preserves_accepted_scope() -> None:
    from ppma.epistemic.decisions import DispatchRequest
    from ppma.gateway.harness import Budget, ContextItem
    from ppma_contracts.dispatches import DispatchStatus

    state = InMemoryStateStore()
    committer = Committer(InMemoryEventLedger(), state)
    decision = ActivationDecision(
        new_ulid(),
        DecisionKind.DISPATCH,
        "draft",
        dispatch=DispatchRequest(
            "Draft",
            "Draft invitations",
            ("Stay in scope",),
            (ContextItem("authorized_scope", "{}"),),
            Budget(30),
            ("mail.send",),
            effect_key="invitation1",
        ),
    )
    await committer.apply(
        "demo", decision, trigger="surface:1", dispatch_id="d1", requested_by="megaentrance"
    )
    await committer.update_dispatch("demo", "d1", status=DispatchStatus.RUNNING)
    record = await state.get("demo", "dispatches/d1")
    assert record is not None
    assert record.value["effect_key"] == "invitation1"
    assert record.value["tool_scope"] == ["mail.send"]
    assert record.value["context"] == [{"ref": "authorized_scope", "content": "{}"}]
