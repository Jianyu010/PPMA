"""A decision may not commit a proposal computed from an obsolete state version."""

from pathlib import Path

import pytest

from ppma.core.commit import Committer
from ppma.core.decisions import ActivationDecision, DecisionKind, Delta, StaleDecision
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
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
    from ppma.core.decisions import DispatchRequest
    from ppma.hyper_agent.ports.harness import Budget, ContextItem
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
        ),
    )
    await committer.apply(
        "demo", decision, trigger="surface:1", dispatch_id="d1", requested_by="megaentrance"
    )
    await committer.update_dispatch("demo", "d1", status=DispatchStatus.RUNNING)
    record = await state.get("demo", "dispatches/d1")
    assert record is not None
    assert record.value["tool_scope"] == ["mail.send"]
    assert record.value["context"] == [{"ref": "authorized_scope", "content": "{}"}]


@pytest.mark.anyio
@pytest.mark.parametrize("sqlite", [False, True])
async def test_burst_commits_do_not_exhaust_retries_or_duplicate_commands(
    tmp_path: Path,
    sqlite: bool,
) -> None:
    import asyncio
    from datetime import UTC, datetime, timedelta

    from ppma.core.calibration import FixedCalibrator
    from ppma.core.decisions import CommandDraft
    from ppma.core.expiry import ExpiryPolicy
    from ppma.core.facade.commits import Commit, decision
    from ppma.core.plugins.registry import PluginRegistry
    from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore

    path = tmp_path / "burst.sqlite"
    state = SqliteStateStore(path) if sqlite else InMemoryStateStore()
    ledger = SqliteEventLedger(path) if sqlite else InMemoryEventLedger()
    committer = Committer(ledger, state)
    now = datetime.now(UTC)
    commit = Commit(
        committer,
        state,
        PluginRegistry(state),
        calibrator=FixedCalibrator(),
        expiry=ExpiryPolicy(),
        clock=lambda: now,
        horizon=lambda: now,
    )

    async def intake(index: int) -> None:
        async def build(version: int) -> ActivationDecision:
            # Force the read/build/commit interleaving seen with async SQLite reads.
            await asyncio.sleep(0)
            return decision(
                f"burst-{index}",
                rationale="historical event",
                basis=(),
                deltas=(Delta(f"history/{index}", {"index": index}),),
                expected_version=version,
            )

        await commit.apply("demo", build, trigger=f"event-{index}")

    async def wake() -> None:
        decision_id = new_ulid()

        async def build(version: int) -> ActivationDecision:
            await asyncio.sleep(0)
            return decision(
                decision_id,
                rationale="review history",
                basis=(),
                commands=(
                    CommandDraft(
                        "notify",
                        "ui.notify",
                        {"title": "reviewed"},
                        1.0,
                        True,
                        "review history",
                        now + timedelta(hours=1),
                    ),
                ),
                expected_version=version,
            )

        await commit.apply("demo", build, trigger="surface:burst", confidences=(1.0,))

    try:
        await asyncio.gather(*(intake(i) for i in range(128)), wake())
        assert len(await state.list("demo", prefix="history/")) == 128
        assert len(await state.list("demo", prefix="decisions/")) == 129
        assert len(await state.list("demo", prefix="commands/")) == 1
        assert await state.version("demo") == 129
    finally:
        if isinstance(ledger, SqliteEventLedger):
            await ledger.close()
        if isinstance(state, SqliteStateStore):
            await state.close()
