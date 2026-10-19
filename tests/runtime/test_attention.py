"""Attention cohorts: censored outcomes, honest denominators and durable reconstruction."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core.commit import Committer
from ppma.core.records import SYSTEM_SPACE
from ppma.runtime.observe.attention import AttentionMetrics
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore
from ppma.storage.ports.read import CommitProvenance, LedgerEntry
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import ToolDecl, ToolEffect
from tests.api import helpers

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)


def command(type_: str = "notes.create", confidence: float = 0.8) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space="me",
        source=Source(app="ppma", app_version="0.0.0"),
        target="notes",
        occurred_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        confidence=confidence,
        rationale="private rationale",
        decision_id=new_ulid(),
        payload={"text": "secret"},
    )


def event(
    type_: str, *, cause: str | None = None, source: str = "notes", **payload: Any
) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space="me",
        source=Source(app=source, app_version="0.0.0"),
        occurred_at=NOW,
        causation_id=cause,
        payload=payload,
    )


@pytest.mark.anyio
async def test_cohort_denominators_and_correctness_proxy() -> None:
    ledger, state = InMemoryEventLedger(clock=lambda: NOW), InMemoryStateStore()
    manifest = helpers.manifest("notes")
    tool = ToolDecl(
        name="notes.create", description="Create", input_schema={}, effect="create", reversible=True
    )
    query = tool.model_copy(update={"name": "notes.query", "effect": ToolEffect.NONE})
    await Committer(ledger, state).register_manifest(
        manifest.model_copy(update={"tools": (tool, query)})
    )
    commands = [command(confidence=p) for p in (0.8, 1.0, 0.2, 0.9, 0.5)]
    for message in commands:
        await ledger.append("me", message)
    for message, status, path in zip(
        commands,
        ["executed", "executed", "rejected", "modified", "failed"],
        ["auto", "asked", "asked", "asked", "auto"],
        strict=True,
    ):
        await ledger.append(
            "me", event("command.outcome", cause=message.id, status=status, path=path)
        )
    # Duplicate outcome and a foreign app cannot inflate the sample or reverse its first answer.
    await ledger.append(
        "me", event("command.outcome", cause=commands[0].id, status="rejected", path="asked")
    )
    await ledger.append("me", command("notes.query"))
    await ledger.append("me", command("notes.unknown"))
    await ledger.append("me", command("ui.notify"))
    question = command("ui.ask").model_copy(update={"expires_at": NOW - timedelta(seconds=1)})
    await ledger.append("me", question)
    await ledger.append(
        "me",
        event(
            "command.outcome", cause=question.id, source="foreign", status="executed", path="asked"
        ),
    )
    dismissed = command("ui.ask")
    await ledger.append("me", dismissed)
    await ledger.append(
        "me", event("command.outcome", cause=dismissed.id, status="dismissed", path="asked")
    )
    for type_, payload in [
        ("user.request", {}),
        ("user.correction", {}),
        ("converse.turn", {"role": "user"}),
        ("converse.turn", {"role": "assistant"}),
    ]:
        await ledger.append("me", event(type_, **payload))
    await ledger.append("other", command().model_copy(update={"space": "other"}))
    result = await AttentionMetrics(ledger, state, clock=lambda: NOW).snapshot("me", days=2)
    counts = result["totals"]
    assert counts["explicit_inputs"] == 7
    assert counts["actions_issued"] == 5
    assert counts["actions_executed"] == 2
    assert counts["autonomous_share"] == 0.5
    assert counts["unknown_tools"] == 1
    assert counts["calibration_samples"] == 4
    assert counts["outcome_proxy_brier"] == pytest.approx((0.04 + 0 + 0.04 + 0.81) / 4)
    assert counts["reliability"][-1]["count"] == 2
    assert counts["questions"] == 2
    assert counts["questions_dismissed"] == 1
    assert counts["questions_unanswered_expired"] == 1
    assert result["daily"][0]["autonomous_share"] is None
    assert "secret" not in str(result)
    assert "private rationale" not in str(result)


@pytest.mark.anyio
async def test_sqlite_reopen_and_utc_boundary(tmp_path: Path) -> None:
    path = tmp_path / "metrics.sqlite"
    before = NOW.replace(hour=0) - timedelta(microseconds=1)
    ledger, state = SqliteEventLedger(path, clock=lambda: before), SqliteStateStore(path)
    await ledger.append("me", event("user.request"))  # recording time, not occurred_at
    await ledger.close()
    await state.close()
    ledger, state = SqliteEventLedger(path, clock=lambda: NOW), SqliteStateStore(path)
    try:
        await ledger.append("me", event("user.correction"))
        metrics = AttentionMetrics(ledger, state, clock=lambda: NOW)
        report = await metrics.snapshot("me", days=2)
        assert [day["explicit_inputs"] for day in report["daily"]] == [1, 1]
        assert report["totals"]["outcome_proxy_brier"] is None
        assert (await metrics.snapshot("me", days=1))["totals"]["explicit_inputs"] == 1
        assert (await metrics.snapshot("other"))["head"] == 0
    finally:
        await ledger.close()
        await state.close()


@pytest.mark.anyio
async def test_bounded_pages_and_fixed_head(monkeypatch: pytest.MonkeyPatch) -> None:
    import ppma.runtime.observe.attention as module

    monkeypatch.setattr(module, "PAGE_SIZE", 2)
    ledger, state = InMemoryEventLedger(clock=lambda: NOW), InMemoryStateStore()
    for _ in range(5):
        await ledger.append("me", event("user.request"))
    read = ledger.read
    calls: list[int] = []

    async def growing_read(space: str, *, after: int = 0, limit: int = 100) -> Any:
        calls.append(limit)
        await ledger.append("me", event("user.request"))
        return await read(space, after=after, limit=limit)

    monkeypatch.setattr(ledger, "read", growing_read)
    result = await AttentionMetrics(ledger, state, clock=lambda: NOW).snapshot("me")
    assert result["head"] == 5
    assert result["truncated"] is False
    assert result["totals"]["explicit_inputs"] == 5
    assert calls == [2, 2, 2]


@pytest.mark.anyio
async def test_unreadable_page_returns_a_flagged_report(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ledger that cannot read up to its own head yields the readable report, flagged.

    A conforming ledger is gapless, so this is a retention or head/read mismatch: the observer
    endpoint still answers instead of raising through the route (review F3).
    """
    ledger, state = InMemoryEventLedger(clock=lambda: NOW), InMemoryStateStore()
    for _ in range(3):
        await ledger.append("me", event("user.request"))

    async def empty_read(space: str, *, after: int = 0, limit: int = 100) -> Any:
        return []

    monkeypatch.setattr(ledger, "read", empty_read)
    result = await AttentionMetrics(ledger, state, clock=lambda: NOW).snapshot("me", days=1)
    assert result["head"] == 3
    assert result["truncated"] is True
    assert result["totals"]["explicit_inputs"] == 0


@pytest.mark.anyio
async def test_a_page_past_the_head_cannot_spin_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    """A page holding only entries past the captured head ends the scan, flagged, at once.

    ``cursor`` advances only past entries at or below the head, so a reader answering with
    nothing but later entries would be handed the same page forever (review F4).
    """
    ledger, state = InMemoryEventLedger(clock=lambda: NOW), InMemoryStateStore()
    for _ in range(3):
        await ledger.append("me", event("user.request"))
    calls = 0

    async def beyond_head_read(space: str, *, after: int = 0, limit: int = 100) -> Any:
        nonlocal calls
        calls += 1
        assert calls == 1, "the scan re-read a page it could not advance past"
        return [LedgerEntry(space=space, seq=9, message=event("user.request"), recorded_at=NOW)]

    monkeypatch.setattr(ledger, "read", beyond_head_read)
    result = await AttentionMetrics(ledger, state, clock=lambda: NOW).snapshot("me", days=1)
    assert result["head"] == 3
    assert result["truncated"] is True
    assert result["totals"]["explicit_inputs"] == 0


@pytest.mark.anyio
async def test_malformed_manifest_records_are_skipped() -> None:
    """A ``.../manifest`` record that is not a manifest costs its own tools, not the report.

    Every field of the opaque record value is read defensively, so a partial or non-manifest
    record is skipped and its tools are counted as unknown (review F2).
    """
    ledger, state = InMemoryEventLedger(clock=lambda: NOW), InMemoryStateStore()
    manifest = helpers.manifest("notes")
    tool = ToolDecl(
        name="notes.create", description="Create", input_schema={}, effect="create", reversible=True
    )
    await Committer(ledger, state).register_manifest(manifest.model_copy(update={"tools": (tool,)}))
    provenance = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)
    malformed: list[tuple[str, dict[str, Any]]] = [
        ("apps/no_app/manifest", {"tools": [{"name": "no_app.create", "effect": "create"}]}),
        ("apps/odd_tools/manifest", {"app": "odd_tools", "tools": ["not-a-tool", 7]}),
        ("apps/no_effect/manifest", {"app": "no_effect", "tools": [{"name": "no_effect.create"}]}),
    ]
    for key, value in malformed:
        await state.commit(SYSTEM_SPACE, [StateChange(key=key, value=value)], provenance)
    await ledger.append("me", command("notes.create"))
    await ledger.append("me", command("no_app.create"))
    result = await AttentionMetrics(ledger, state, clock=lambda: NOW).snapshot("me", days=1)
    assert result["totals"]["actions_issued"] == 1
    assert result["totals"]["unknown_tools"] == 1


@pytest.mark.anyio
async def test_human_answer_to_older_question_counts_on_answer_day() -> None:
    at = NOW - timedelta(days=3)
    ledger, state = InMemoryEventLedger(clock=lambda: at), InMemoryStateStore()
    old_question = command("ui.ask")
    already_answered = command("ui.ask")
    await ledger.append("me", old_question)
    await ledger.append("me", already_answered)
    await ledger.append(
        "me", event("command.outcome", cause=already_answered.id, status="executed", path="asked")
    )
    at = NOW
    await ledger.append(
        "me", event("command.outcome", cause=old_question.id, status="executed", path="asked")
    )
    # The second outcome of an old question is not a second human input.
    await ledger.append(
        "me", event("command.outcome", cause=already_answered.id, status="executed", path="asked")
    )
    result = await AttentionMetrics(ledger, state, clock=lambda: NOW).snapshot("me", days=1)
    assert result["totals"]["explicit_inputs"] == 1
    assert result["totals"]["questions"] == 0


@pytest.mark.anyio
async def test_missing_outcomes_are_censored_and_expired_questions_are_proxies() -> None:
    at = NOW - timedelta(days=1)
    ledger, state = InMemoryEventLedger(clock=lambda: at), InMemoryStateStore()
    manifest = helpers.manifest("notes")
    tool = ToolDecl(
        name="notes.create", description="Create", input_schema={}, effect="create", reversible=True
    )
    await Committer(ledger, state).register_manifest(manifest.model_copy(update={"tools": (tool,)}))
    await ledger.append("me", command())
    awaiting = command("ui.ask").model_copy(update={"expires_at": NOW + timedelta(seconds=1)})
    expired = command("ui.ask").model_copy(update={"expires_at": NOW - timedelta(seconds=1)})
    await ledger.append("me", awaiting)
    await ledger.append("me", expired)
    at = NOW
    await ledger.append(
        "me", event("command.outcome", cause=expired.id, status="expired", path="asked")
    )
    result = await AttentionMetrics(ledger, state, clock=lambda: NOW).snapshot("me", days=2)
    assert result["totals"]["actions_issued"] == 1
    assert result["totals"]["calibration_samples"] == 0
    assert result["totals"]["outcome_proxy_brier"] is None
    assert result["totals"]["questions_unanswered_expired"] == 1
    assert result["totals"]["explicit_inputs"] == 0
    assert result["daily"][0]["questions_unanswered_expired"] == 1


@pytest.mark.anyio
async def test_direct_days_validation() -> None:
    metrics = AttentionMetrics(InMemoryEventLedger(), InMemoryStateStore(), clock=lambda: NOW)
    for days in (0, 367):
        with pytest.raises(ValueError, match="days"):
            await metrics.snapshot("me", days=days)
