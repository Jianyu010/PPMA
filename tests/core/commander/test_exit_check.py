"""``Commander.exit_check``: the closed choice's verdicts, the rule, and a contained failure.

The check asks a System-1 question (#154): one option out of ``prompts.EXIT_OPTIONS``, which
carries both the verdict and the horizon to look again at. An answer the Core cannot use — an
abstention, a missed deadline, a failed call — is answered by the deterministic rule, ``keep``
for ``RECHECK``.
"""

import asyncio
import json
from datetime import timedelta
from typing import Any

import pytest

from ppma.core.commander import prompts
from ppma.core.commander.exit_check import EXIT_SECONDS, KEEP_FOR, RECHECK, ExitVerdict
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import OptionsShape
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    BudgetExhaustedError,
    TransientInferenceError,
)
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


def test_the_check_asks_a_closed_choice_with_its_own_deadline() -> None:
    """The System-1 shape (#154) and the bound that makes a miss a rule answer, not a wait."""
    _, agent = asyncio.run(_check("keep_hour"))
    request = agent.requests[0]
    assert request.task == "command.exit_check"
    assert isinstance(request.shape, OptionsShape)
    assert request.shape.options == prompts.EXIT_OPTIONS
    assert request.shape.abstain == prompts.EXIT_ABSTAIN
    assert request.deadline == NOW + timedelta(seconds=EXIT_SECONDS)


def test_the_ask_names_the_entry_it_is_about() -> None:
    """A shadow run of the exit check joins the outcome that settles its entry (#160, #1770 F11)."""
    _, agent = asyncio.run(_check("keep_hour"))
    assert agent.requests[0].correlation == "s1", "the entry id is the work id an outcome names"


def test_keep_sets_the_horizon_the_option_names() -> None:
    verdict, agent = asyncio.run(_check("keep_day"))
    assert verdict.verdict == "keep"
    assert verdict.until == NOW + KEEP_FOR["keep_day"]
    assert verdict.reason == "still matters: keep_day"
    assert verdict.skipped is None
    labels = [block.label for block in agent.requests[0].context]
    assert labels == ["SURFACE_EXTERNAL", "ENTRY", "NOW"]
    shown = json.loads(agent.requests[0].context[1].content)
    assert shown["id"] == "s1"
    assert shown["open_work"][0]["answer"] == {"status": "executed"}
    assert "evidence" not in shown
    assert [(ref.kind, ref.ref) for ref in verdict.basis][1:] == [
        ("cost", "calls=1 in=0 out=0"),
        ("model", "fake"),
    ]
    assert verdict.basis[0].kind == "memory"
    assert verdict.cost.calls == 1


@pytest.mark.parametrize("stable", [False, True])
def test_the_exit_surface_keeps_neighbour_open_work_answers(stable: bool) -> None:
    async def scenario() -> None:
        from ppma.core.commander.commander import Commander
        from ppma.core.expiry import ExpiryPolicy
        from ppma.core.plugins.registry import PluginRegistry
        from ppma.core.surface.layout import SurfaceLayouts
        from tests.core.commander.helpers import ids

        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(),))
        await seed(
            state,
            SPACE,
            [
                entry_delta(entry("s1", until=at(-1))),
                entry_delta(entry("s2", "Sleeps badly")),
                work_delta(
                    "c2", about=("s2",), status="answered", answer={"detail": "neighbour reply"}
                ),
            ],
        )
        agent = FakeAgent({"command.exit_check": "keep_hour"}, clock=clock)
        layouts = SurfaceLayouts() if stable else None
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
        surface = json.loads(agent.requests[0].context[0].content)
        neighbour = next(item for item in surface if item["id"] == "s2")
        assert neighbour["open_work"][0]["answer"] == {"detail": "neighbour reply"}

    asyncio.run(scenario())


@pytest.mark.parametrize("option", sorted(KEEP_FOR))
def test_every_keep_horizon_is_one_of_the_offered_options(option: str) -> None:
    verdict, _ = asyncio.run(_check(option))
    assert verdict.until == NOW + KEEP_FOR[option]
    assert verdict.until is not None
    assert verdict.until > NOW


def test_act_and_let_go() -> None:
    act, _ = asyncio.run(_check("act"))
    assert act.verdict == "act"
    assert act.until is None
    let_go, _ = asyncio.run(_check("let_go"))
    assert let_go.verdict == "let_go"
    assert let_go.until is None
    assert let_go.reason == "no longer matters: let_go"


def test_an_abstention_is_kept_by_the_rule_and_is_not_a_failure() -> None:
    """#155: ``unsure`` is an honest answer, so the entry is kept and no failure is recorded."""
    verdict, _ = asyncio.run(_check(prompts.EXIT_ABSTAIN))
    assert verdict.verdict == "keep"
    assert verdict.until == NOW + RECHECK
    assert verdict.skipped is None
    assert prompts.EXIT_ABSTAIN in verdict.reason
    assert verdict.cost.calls == 1


@pytest.mark.parametrize(
    "failure",
    [
        BudgetExhaustedError("no system1 slot before the ask's deadline"),
        AnswerShapeError("bad shape twice"),
        TransientInferenceError("timeout"),
    ],
)
def test_a_check_that_could_not_answer_is_kept_by_the_rule(failure: Exception) -> None:
    """S1 never waits: every way the ask can fail ends in the same rule answer (#154)."""
    verdict, _ = asyncio.run(_check(failure))
    assert verdict.verdict == "keep"
    assert verdict.until == NOW + RECHECK
    assert verdict.skipped is not None
    assert verdict.cost.calls == 0


def test_unknown_entry_is_an_error_before_any_ask() -> None:
    with pytest.raises(ValueError, match="no entry"):
        asyncio.run(_check("act", entry_id="ghost"))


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
        agent = FakeAgent({"command.exit_check": "let_go"}, clock=clock)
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
        agent = FakeAgent({"command.exit_check": "let_go"}, clock=clock)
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
