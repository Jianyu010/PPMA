"""ADR-0045: asymmetric learning, durable dedupe and actionable confirmed changes."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.decisions import ActivationDecision, Delta
from ppma.core.expiry import ExpiryPolicy
from ppma.core.facade import events as events_facade
from ppma.core.facade.commits import Commit, decision
from ppma.core.facade.policy_learning import enrich, is_signal
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.policy_learning import PREFIX, floor, learn, tool_key
from ppma.core.records import policy_key
from ppma.core.triggers import BACKGROUND, EventTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, PolicyEntry, PolicyOrigin, ToolDecl, ToolEffect

NOW = datetime(2026, 10, 22, 12, tzinfo=UTC)


def tool(effect: str = "create", *, threshold: float = 0.8, reversible: bool = True) -> ToolDecl:
    return ToolDecl(
        name="calendar.add",
        description="Add an item",
        input_schema={"type": "object"},
        effect=ToolEffect(effect),
        reversible=reversible,
        default_threshold=threshold,
    )


class Rig:
    def __init__(self, path: Path | None = None) -> None:
        self.state = SqliteStateStore(path) if path else InMemoryStateStore()
        self.ledger = SqliteEventLedger(path) if path else InMemoryEventLedger()
        self.now = NOW
        self.committer = Committer(self.ledger, self.state, clock=lambda: self.now)
        self.commit = Commit(
            self.committer,
            self.state,
            PluginRegistry(self.state),
            calibrator=FixedCalibrator(),
            expiry=ExpiryPolicy(),
            clock=lambda: self.now,
            horizon=lambda: self.now,
        )

    async def save(self, *deltas: Delta) -> None:
        await self.committer.apply(
            "me",
            decision(new_ulid(), rationale="test evidence", basis=(), deltas=deltas),
            trigger=new_ulid(),
        )

    async def row(self) -> dict[str, Any]:
        row = await self.state.get("me", policy_key("calendar", "calendar.add"))
        assert row is not None
        return dict(row.value)

    async def seed(self) -> None:
        await self.committer.register_manifest(
            AppManifest(app="calendar", version="1.0.0", display_name="Calendar", tools=[tool()])
        )

    async def learn(
        self,
        cid: str,
        *,
        path: str = "asked",
        status: str = "executed",
        wrong: bool = False,
        decl: ToolDecl | None = None,
    ) -> Any:
        result = await learn(
            self.state,
            "me",
            app="calendar",
            tool=decl or tool(),
            command_id=cid,
            path=path,
            status=status,
            wrong_auto=wrong,
            now=self.now,
        )
        deltas = list(result.deltas)
        if result.update:
            deltas.append(
                Delta(
                    policy_key("calendar", "calendar.add"),
                    result.update.after.model_dump(mode="json"),
                )
            )
        if deltas:
            await self.save(*deltas)
        return result

    async def receive(
        self,
        type_: str,
        payload: dict[str, Any],
        *,
        cid: str | None = None,
        app: str = "calendar",
        event: Message | None = None,
    ) -> Any:
        event = event or Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=type_,
            space="me",
            source=Source(app=app, app_version="1.0.0"),
            occurred_at=self.now,
            causation_id=cid,
            payload=payload,
        )
        chosen = new_ulid()

        async def build(version: int) -> ActivationDecision:
            built = decision(
                chosen,
                rationale="process event",
                basis=(),
                deltas=(Delta("test/last", {"id": event.id}),),
                expected_version=version,
            )
            return await enrich(self.commit, "me", event, built)

        return await self.commit.apply("me", build, trigger=event.id, causation_id=event.id)

    async def command(self, cid: str) -> None:
        await self.save(Delta(f"commands/{cid}", {"target": "calendar", "type": "calendar.add"}))


@pytest.mark.anyio
async def test_tighten_once_per_auto_and_ask_after_two_distinct_wrong_autos() -> None:
    rig = Rig()
    for cid in ("a", "b"):
        await rig.learn(cid, path="auto")
    await rig.learn("a", path="auto", wrong=True)
    assert (await rig.row())["threshold"] == 0.9
    await rig.learn("a", path="auto", wrong=True)
    assert (await rig.row())["threshold"] == 0.9
    await rig.learn("b", path="auto", wrong=True)
    assert (await rig.row())["threshold"] == 0.95
    assert (await rig.row())["always_ask"] is True


@pytest.mark.anyio
async def test_successful_auto_breaks_wrong_streak_and_is_not_positive_evidence() -> None:
    rig = Rig()
    for cid in ("a", "b", "c"):
        await rig.learn(cid, path="auto")
    await rig.learn("a", path="auto", wrong=True)
    await rig.learn("c", path="auto", wrong=True)
    assert (await rig.row())["always_ask"] is False
    row = await rig.state.get("me", tool_key("calendar", "calendar.add"))
    assert row is not None
    assert row.value["asks"] == []


@pytest.mark.anyio
async def test_late_corrections_use_each_command_position_in_execution_order() -> None:
    rig = Rig()
    for cid in ("a", "b", "c"):
        await rig.learn(cid, path="auto")
    await rig.learn("a", path="auto", wrong=True)
    assert (await rig.row())["always_ask"] is False
    await rig.learn("b", path="auto", wrong=True)
    assert (await rig.row())["always_ask"] is True


@pytest.mark.anyio
async def test_policy_notice_is_not_sent_when_request_was_superseded() -> None:
    rig = Rig()
    await rig.seed()
    cid = new_ulid()
    await rig.command(cid)
    await rig.save(Delta(f"calibration/labels/{cid}", {"path": "auto", "status": "executed"}))
    correction = await rig.receive("user.correction", {"text": "Undo that"}, cid=cid, app="inbox")
    request = correction.applied.commands[0].message
    await rig.receive(
        "policy.changed",
        {"tool": "calendar.add", "threshold": 0.85, "always_ask": False, "pinned": False},
    )
    confirmed = await rig.receive(
        "command.outcome", {"status": "executed", "path": "auto"}, cid=request.id
    )
    assert all(command.message.type != "ui.ask" for command in confirmed.applied.commands)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "payload",
    [
        {"tool": "calendar.add", "threshold": 0.8, "always_ask": False},
        {"tool": "calendar.add", "threshold": "high", "always_ask": False, "pinned": False},
        {"tool": "calendar.add", "threshold": 0.8, "always_ask": "no", "pinned": False},
        {"tool": 42, "threshold": 0.8, "always_ask": False, "pinned": False},
    ],
)
async def test_malformed_policy_changed_is_recorded_without_poisoning_policy(
    payload: dict[str, Any],
) -> None:
    rig = Rig()
    await rig.seed()
    await rig.receive("policy.changed", payload)
    assert await rig.state.get("me", policy_key("calendar", "calendar.add")) is None


@pytest.mark.anyio
async def test_failed_intake_retry_rebuilds_tally_and_reads_current_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = Rig()
    await rig.seed()
    agent = FakeAgent({"ingest.intake": PermanentInferenceError("offline")}, clock=lambda: rig.now)
    wired = wire_core(
        rig.committer,
        rig.state,
        rig.ledger,
        agent,
        calibrator=FixedCalibrator(),
        clock=lambda: rig.now,
        ids=new_ulid,
    )
    cid, event_id = new_ulid(), new_ulid()
    await rig.command(cid)
    await rig.save(Delta(f"calibration/labels/{cid}", {"path": "auto", "status": "executed"}))
    await rig.save(Delta(f"{events_facade.REFUSALS_PREFIX}{event_id}", {"status": "queued"}))
    event = Message(
        id=event_id,
        kind=Kind.EVENT,
        type="user.correction",
        space="me",
        source=Source(app="inbox", app_version="1.0.0"),
        occurred_at=rig.now,
        causation_id=cid,
        payload={"text": "That automatic change was wrong"},
    )
    calls = 0

    async def racing_tally(state: Any, space: str, deltas: Any, **kwargs: Any) -> tuple[Delta, ...]:
        nonlocal calls
        calls += 1
        if calls == 2:
            await rig.save(
                Delta(f"{events_facade.REFUSALS_PREFIX}{event_id}", {"status": "superseded"})
            )
        return (Delta("test/rebuilt_tally", {"build": calls}),)

    monkeypatch.setattr(events_facade, "gate_tally", racing_tally)
    received = await wired.core.ingest(event)
    handled = await wired.core.handle(EventTrigger("me", received.entry.seq, event), BACKGROUND)
    tally = await rig.state.get("me", "test/rebuilt_tally")
    refusal = await rig.state.get("me", f"{events_facade.REFUSALS_PREFIX}{event_id}")
    assert tally is not None
    assert tally.value["build"] == 3
    assert refusal is not None
    assert refusal.value == {"status": "superseded"}
    assert handled.applied.commands[0].message.type == "policy.set_threshold"


@pytest.mark.anyio
async def test_nine_of_ten_asks_and_weekly_cooldown() -> None:
    rig = Rig()
    for i in range(9):
        assert (await rig.learn(str(i))).update is None
    await rig.learn("9", status="rejected")
    assert (await rig.row())["threshold"] == 0.75
    for i in range(10, 20):
        await rig.learn(str(i))
    assert (await rig.row())["threshold"] == 0.75
    rig.now += timedelta(days=7) - timedelta(microseconds=1)
    await rig.learn("20")
    assert (await rig.row())["threshold"] == 0.75
    rig.now += timedelta(microseconds=1)
    await rig.learn("21")
    assert (await rig.row())["threshold"] == 0.7


@pytest.mark.anyio
async def test_silence_and_eight_of_ten_do_not_relax() -> None:
    rig = Rig()
    for i in range(10):
        await rig.learn(str(i), status="executed" if i < 8 else "modified")
    for status in ("expired", "no_outcome"):
        assert (await rig.learn(status, status=status)).deltas == ()
    assert await rig.state.get("me", policy_key("calendar", "calendar.add")) is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("effect", "reversible", "expected"),
    [
        ("create", True, 0.5),
        ("update", True, 0.6),
        ("update", False, 0.75),
        ("delete", True, 0.75),
        ("external", True, 0.75),
    ],
)
async def test_effect_floors_and_never_clear_always_ask(
    effect: str, reversible: bool, expected: float
) -> None:
    rig = Rig()
    decl = tool(effect, threshold=expected + 0.02, reversible=reversible)
    entry = PolicyEntry.from_tool(decl).model_copy(update={"always_ask": True})
    await rig.save(Delta(policy_key("calendar", decl.name), entry.model_dump(mode="json")))
    for i in range(10):
        await rig.learn(str(i), decl=decl)
    assert floor(decl) == expected
    assert (await rig.row())["threshold"] == expected
    assert (await rig.row())["always_ask"] is True


@pytest.mark.anyio
async def test_pinned_row_is_never_changed_in_either_direction() -> None:
    rig = Rig()
    row = PolicyEntry.from_tool(tool()).model_copy(
        update={"pinned": True, "origin": PolicyOrigin.USER}
    )
    await rig.save(Delta(policy_key("calendar", "calendar.add"), row.model_dump(mode="json")))
    for i in range(10):
        assert (await rig.learn(str(i))).update is None
    assert (await rig.learn("auto", path="auto", wrong=True)).update is None
    assert await rig.row() == row.model_dump(mode="json")


@pytest.mark.anyio
@pytest.mark.parametrize("effect", ["send", "none"])
async def test_read_and_send_tools_never_learn(effect: str) -> None:
    rig = Rig()
    assert (await rig.learn("a", decl=tool(effect), path="auto", wrong=True)).deltas == ()


@pytest.mark.anyio
async def test_app_acknowledgement_creates_feed_question_and_undo_uses_policy_command() -> None:
    rig = Rig()
    await rig.seed()
    for _i in range(10):
        cid = new_ulid()
        await rig.command(cid)
        handled = await rig.receive(
            "command.outcome", {"status": "executed", "path": "asked"}, cid=cid
        )
    assert len(handled.applied.commands) == 1
    request = handled.applied.commands[0].message
    assert request.type == "policy.set_threshold"
    assert request.payload["threshold"] == 0.75
    confirmed = await rig.receive(
        "command.outcome", {"status": "executed", "path": "auto"}, cid=request.id
    )
    question = confirmed.applied.commands[0].message
    assert question.target == "inbox"
    assert question.type == "ui.ask"
    assert question.payload["options"] == ["Undo", "Keep asking", "Keep change"]
    from ppma.core.feed import feed_items

    commands = await rig.state.list("me", prefix="commands/")
    feed = feed_items([(r.value, r.updated_at) for r in commands], {}, {}, rig.now)
    assert any(item["id"] == question.id and item["kind"] == "question" for item in feed)
    undone = await rig.receive(
        "command.outcome",
        {"status": "executed", "path": "asked", "result": {"answer": "Undo", "option_index": 0}},
        cid=question.id,
        app="inbox",
    )
    assert undone.applied.commands[0].message.payload["threshold"] == 0.8
    assert (await rig.row())["origin"] == "learned"


@pytest.mark.anyio
async def test_failed_application_restores_row_without_announcing_success() -> None:
    rig = Rig()
    await rig.seed()
    cid = new_ulid()
    await rig.command(cid)
    await rig.save(Delta(f"calibration/labels/{cid}", {"path": "auto", "status": "executed"}))
    handled = await rig.receive("user.correction", {"text": "Undo that"}, cid=cid, app="inbox")
    request = handled.applied.commands[0].message
    failed = await rig.receive(
        "command.outcome", {"status": "rejected", "path": "auto"}, cid=request.id
    )
    assert failed.applied.commands == ()
    assert (await rig.row())["threshold"] == 0.8


@pytest.mark.anyio
async def test_wrong_auto_dedupe_survives_sqlite_reopen(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    rig = Rig(path)
    await rig.learn("auto", path="auto")
    await rig.learn("auto", path="auto", wrong=True)
    assert isinstance(rig.state, SqliteStateStore)
    assert isinstance(rig.ledger, SqliteEventLedger)
    await rig.state.close()
    await rig.ledger.close()
    restarted = Rig(path)
    assert (await restarted.learn("auto", path="auto", wrong=True)).deltas == ()
    assert (await restarted.row())["threshold"] == 0.9
    assert isinstance(restarted.state, SqliteStateStore)
    assert isinstance(restarted.ledger, SqliteEventLedger)
    await restarted.state.close()
    await restarted.ledger.close()


@pytest.mark.anyio
@pytest.mark.parametrize("pinned", [False, True])
async def test_old_question_cannot_override_a_new_app_edit(pinned: bool) -> None:
    rig = Rig()
    await rig.seed()
    cid = new_ulid()
    await rig.command(cid)
    await rig.save(Delta(f"calibration/labels/{cid}", {"path": "auto", "status": "executed"}))
    handled = await rig.receive("calendar.reverted", {}, cid=cid)
    request = handled.applied.commands[0].message
    confirmed = await rig.receive(
        "command.outcome", {"status": "executed", "path": "auto"}, cid=request.id
    )
    question = confirmed.applied.commands[0].message
    await rig.receive(
        "policy.changed",
        {"tool": "calendar.add", "threshold": 0.9, "always_ask": False, "pinned": pinned},
    )
    pin = await rig.row()
    answer = await rig.receive(
        "command.outcome",
        {"status": "executed", "path": "asked", "result": {"answer": "Undo", "option_index": 0}},
        cid=question.id,
        app="inbox",
    )
    assert answer.applied.commands == ()
    assert await rig.row() == pin


@pytest.mark.anyio
async def test_duplicate_old_asked_outcome_is_not_a_new_judgement() -> None:
    rig = Rig()
    for i in range(12):
        await rig.learn(str(i))
    rig.now += timedelta(days=7)
    assert (await rig.learn("0")).deltas == ()
    assert (await rig.row())["threshold"] == 0.75


@pytest.mark.anyio
async def test_rejecting_a_later_command_never_corrects_an_earlier_auto() -> None:
    rig = Rig()
    await rig.seed()
    auto, later = new_ulid(), new_ulid()
    await rig.command(auto)
    await rig.command(later)
    await rig.receive("command.outcome", {"status": "executed", "path": "auto"}, cid=auto)
    result = await rig.receive(
        "command.outcome", {"status": "rejected", "path": "asked"}, cid=later
    )
    assert result.applied.commands == ()
    assert await rig.state.get("me", f"{PREFIX}wrong/{auto}") is None


@pytest.mark.anyio
async def test_a_different_app_cannot_confirm_or_correct_a_command() -> None:
    rig = Rig()
    await rig.seed()
    cid = new_ulid()
    await rig.command(cid)
    await rig.save(Delta(f"calibration/labels/{cid}", {"path": "auto", "status": "executed"}))
    result = await rig.receive("calendar.reverted", {}, cid=cid, app="other")
    assert result.applied.commands == ()
    result = await rig.receive(
        "command.outcome", {"path": "asked", "status": "executed"}, cid=cid, app="other"
    )
    assert result.applied.commands == ()


@pytest.mark.anyio
async def test_learning_feedback_is_committed_when_the_real_intake_model_fails() -> None:
    rig = Rig()
    await rig.seed()
    agent = FakeAgent({"ingest.intake": PermanentInferenceError("offline")}, clock=lambda: rig.now)
    wired = wire_core(
        rig.committer,
        rig.state,
        rig.ledger,
        agent,
        calibrator=FixedCalibrator(),
        clock=lambda: rig.now,
        ids=new_ulid,
    )
    cid = new_ulid()
    await rig.command(cid)
    await rig.save(Delta(f"calibration/labels/{cid}", {"path": "auto", "status": "executed"}))
    event = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="user.correction",
        space="me",
        source=Source(app="inbox", app_version="1.0.0"),
        occurred_at=rig.now,
        causation_id=cid,
        payload={"text": "That automatic change was wrong"},
    )
    received = await wired.core.ingest(event)
    handled = await wired.core.handle(EventTrigger("me", received.entry.seq, event), BACKGROUND)
    assert handled.applied.commands[0].message.type == "policy.set_threshold"
    assert handled.applied.commands[0].message.payload["threshold"] == 0.9
    assert any(ref.kind == "failure" for ref in handled.decision.basis)
    assert any(e.message.type == "ppma.trigger_failed" for e in handled.applied.events)


def test_a_normal_edit_caused_by_execution_is_not_a_negative_signal() -> None:
    event = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="calendar.edited",
        space="me",
        source=Source(app="calendar", app_version="1.0.0"),
        occurred_at=NOW,
        causation_id="auto-command",
        payload={},
    )
    assert not is_signal(event)
    assert is_signal(event.model_copy(update={"payload": {"corrects_command_id": "auto-command"}}))
    assert not is_signal(event.model_copy(update={"payload": {"corrects_command_id": "other"}}))


@pytest.mark.anyio
async def test_concurrent_outcomes_for_the_tenth_ask_lower_only_once() -> None:
    import asyncio

    rig = Rig()
    await rig.seed()
    for i in range(9):
        await rig.learn(str(i))
    cid = new_ulid()
    await rig.command(cid)
    results = await asyncio.gather(
        *(
            rig.receive("command.outcome", {"status": "executed", "path": "asked"}, cid=cid)
            for _ in range(2)
        )
    )
    assert sum(len(result.applied.commands) for result in results) == 1
    assert (await rig.row())["threshold"] == 0.75
