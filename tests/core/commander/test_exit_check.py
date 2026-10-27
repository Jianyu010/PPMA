"""``Commander.exit_check``: the three verdicts and a contained failure."""

import asyncio
import json
from typing import Any

import pytest

from ppma.core.commander.exit_check import RECHECK, ExitVerdict
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.errors import AnswerShapeError, TransientInferenceError
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import EventTypeDecl
from tests.core.commander.helpers import (
    NOW,
    SPACE,
    at,
    clock,
    commander,
    entry,
    entry_delta,
    health_manifest,
    seed,
    seed_system,
    work_delta,
)


async def _check(answer: Any, entry_id: str = "s1") -> tuple[ExitVerdict, FakeAgent]:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(),))
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry("s1", until=at(-1))),
            entry_delta(entry("s2", "Sleeps badly")),
            work_delta("c1", about=("s1",), status="answered", answer={"status": "executed"}),
        ],
    )
    agent = FakeAgent({"command.exit_check": answer}, clock=clock)
    verdict = await commander(state, agent).exit_check(SPACE, entry_id)
    return verdict, agent


def test_the_ask_names_the_entry_it_is_about() -> None:
    """A shadow run of the exit check joins the outcome that settles its entry (#160, #1770 F11)."""
    answer = {"verdict": "keep", "until": at(12).isoformat(), "reason": "ECG still pending"}
    _, agent = asyncio.run(_check(answer))
    assert agent.requests[0].correlation == "s1", "the entry id is the work id an outcome names"


def test_keep_with_a_new_until() -> None:
    answer = {"verdict": "keep", "until": at(12).isoformat(), "reason": "ECG still pending"}
    verdict, agent = asyncio.run(_check(answer))
    assert verdict.verdict == "keep"
    assert verdict.until == at(12)
    assert verdict.reason == "ECG still pending"
    assert verdict.skipped is None
    request = agent.requests[0]
    assert request.task == "command.exit_check"
    labels = [block.label for block in request.context]
    assert labels == ["SURFACE_EXTERNAL", "ENTRY", "NOW"]
    shown = json.loads(request.context[1].content)
    assert shown["id"] == "s1"
    assert shown["open_work"][0]["answer"] == {"status": "executed"}
    assert "evidence" not in shown
    assert [(ref.kind, ref.ref) for ref in verdict.basis][1:] == [
        ("cost", "calls=1 in=0 out=0"),
        ("model", "fake"),
    ]
    assert verdict.basis[0].kind == "memory"
    assert verdict.cost.calls == 1


def test_keep_without_a_usable_until_is_rechecked_later() -> None:
    verdict, _ = asyncio.run(_check({"verdict": "keep", "until": at(-3).isoformat()}))
    assert verdict.until == NOW + RECHECK
    assert "no usable until" in verdict.reason


def test_act_and_let_go() -> None:
    act, _ = asyncio.run(_check({"verdict": "act", "reason": "do something"}))
    assert act.verdict == "act"
    assert act.until is None
    let_go, _ = asyncio.run(_check({"verdict": "let_go", "until": at(5).isoformat()}))
    assert let_go.verdict == "let_go"
    assert let_go.until is None
    assert let_go.reason == "let_go"


def test_failed_check_keeps_the_entry_with_skipped_set() -> None:
    verdict, _ = asyncio.run(_check(AnswerShapeError("bad shape twice")))
    assert verdict.verdict == "keep"
    assert verdict.until == NOW + RECHECK
    assert verdict.skipped is not None
    assert "bad shape twice" in verdict.skipped
    assert verdict.cost.calls == 0
    with pytest.raises(TransientInferenceError):
        asyncio.run(_check(TransientInferenceError("timeout")))


def test_unknown_entry_is_an_error_before_any_ask() -> None:
    with pytest.raises(ValueError, match="no entry"):
        asyncio.run(_check({"verdict": "act"}, entry_id="ghost"))


def test_the_exit_check_is_stamped_with_the_answers_its_open_work_shows() -> None:
    """Review of #398: the entries are general, but ``c1``'s answer came from the health app
    (unlabelled ``command.outcome``, so sensitive) and the ENTRY block shows it."""

    async def run(answered: bool) -> frozenset[str] | None:
        state = InMemoryStateStore(clock=clock)
        reading = EventTypeDecl(
            type="health.reading", description="r", payload_schema={}, sensitivity="general"
        )
        await seed_system(state, (health_manifest().model_copy(update={"emits": (reading,)}),))
        work = (
            work_delta("c1", about=("s1",), status="answered", answer={"bp": 150})
            if answered
            else work_delta("c1", about=("s1",))
        )
        await seed(state, SPACE, [entry_delta(entry("s1", until=at(-1))), work])
        agent = FakeAgent({"command.exit_check": {"verdict": "let_go", "reason": "x"}}, clock=clock)
        await commander(state, agent).exit_check(SPACE, "s1")
        return agent.requests[0].sensitivity

    assert asyncio.run(run(answered=False)) == frozenset({"general"})
    stamped = asyncio.run(run(answered=True))
    assert stamped is not None
    assert stamped >= {"health", "financial", "personal"}


def test_a_whole_surface_exit_check_counts_departed_entries_the_layout_carries() -> None:
    """#1387: the whole-surface exit check renders through the stable layout, whose base may
    keep a departed health entry's old line behind a removal marker; the ask counts it."""
    from ppma.core.commander import prompts
    from ppma.core.commander.commander import Commander
    from ppma.core.expiry import ExpiryPolicy
    from ppma.core.plugins.registry import PluginRegistry
    from ppma.core.surface.entry import EventSource, Lifecycle
    from ppma.core.surface.layout import SURFACE_EXTERNAL, SurfaceLayouts
    from ppma_contracts.flow import Sensitivity
    from tests.core.commander.helpers import ids

    def owned(label: Sensitivity) -> tuple[EventSource, ...]:
        return (EventSource(app="app", type="app.thing", owner_label=label),)

    async def run(carried: bool) -> frozenset[str] | None:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(),))
        general = [
            entry(f"g{n}", f"Walked the dog, day {n}").model_copy(
                update={"shaped_by": owned(Sensitivity.GENERAL)}
            )
            for n in range(12)
        ]
        target = general[0].model_copy(update={"entry_id": "s1", "until": at(-1)})
        secret = entry("h1").model_copy(update={"shaped_by": owned(Sensitivity.HEALTH)})
        layouts = SurfaceLayouts()
        if carried:
            layouts.render(
                SPACE,
                SURFACE_EXTERNAL,
                (secret, target, *general[1:]),
                {},
                clock(),
                task=prompts.EXIT_TASK,
            )
        gone = secret.model_copy(update={"lifecycle": Lifecycle(state="retired", reason="old")})
        await seed(state, SPACE, [entry_delta(item) for item in (gone, target, *general[1:])])
        agent = FakeAgent({"command.exit_check": {"verdict": "let_go", "reason": "x"}}, clock=clock)
        checker = Commander(
            state,
            agent,
            PluginRegistry(state),
            clock=clock,
            ids=ids("plan"),
            expiry=ExpiryPolicy(),
            layouts=layouts,
        )
        await checker.exit_check(SPACE, "s1")
        return agent.requests[0].sensitivity

    assert asyncio.run(run(carried=False)) == frozenset({"general"})
    stamped = asyncio.run(run(carried=True))
    assert stamped is not None
    assert "health" in stamped
