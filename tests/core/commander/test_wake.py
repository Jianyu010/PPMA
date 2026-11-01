"""``Commander.wake``: one scripted ask becomes a proposal that follows the fixed rules."""

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from ppma.core.commander.assemble import (
    ACKNOWLEDGEMENT,
    NOT_ACTED,
    RULE_2_RATIONALE,
    RULE_2_TITLE,
)
from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.wakes import APP_REF_PREFIX
from ppma.core.decisions import Delta
from ppma.core.records import INBOX_APP, OWNER_SPACE
from ppma.core.skeleton.nodes import NodeKind
from ppma.core.surface.entry import EventSource, Unplaced
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import AnswerShapeError, TransientInferenceError
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from ppma_contracts.standard import RESOURCES_READ, UI_ASK
from tests.core.commander.helpers import (
    HEALTH,
    NOW,
    RECORD_ECG,
    SHELL,
    SPACE,
    at,
    cleared,
    clock,
    command,
    commander,
    decide,
    entry,
    entry_delta,
    health_manifest,
    seed,
    seed_system,
    shell_manifest,
    woke,
    work_delta,
)


async def _wake(
    answer: Any,
    *,
    kinds: tuple[str, ...] = ("surface_change",),
    refs: tuple[str, ...] = ("s1",),
    clear_shell: bool = False,
    agent_version: str | None = None,
) -> tuple[CommandProposal, FakeAgent]:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(), shell_manifest()), usage={HEALTH: "Health app."})
    clearances = cleared(SHELL) if clear_shell else []
    entries = [entry_delta(entry("s1")), entry_delta(entry("s2", "Sleeps badly"))]
    await seed(state, SPACE, [*entries, *clearances])
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    reporting: Agent = agent if agent_version is None else _Versioned(agent, agent_version)
    proposal = await commander(state, reporting).wake(SPACE, woke(kinds, refs))
    return proposal, agent


def _unmet_refs(proposal: CommandProposal) -> list[tuple[str, str | None]]:
    return [(ref.ref, ref.note) for ref in proposal.basis if ref.kind == "unmet"]


def test_unknown_tool_is_unmet_and_the_valid_command_still_issues() -> None:
    answer = decide(commands=[command(), command(HEALTH, "health.fly_to_moon", {}, about=("s1",))])
    proposal, agent = asyncio.run(_wake(answer))
    assert len(agent.requests) == 1
    assert agent.requests[0].task == "command.decide"
    assert [draft.type for draft in proposal.commands] == [RECORD_ECG]
    draft = proposal.commands[0]
    assert draft.target == HEALTH
    assert draft.calibrated is False
    assert draft.confidence == 0.8
    assert draft.about == ("s1",)
    assert draft.expires_at is None
    assert len(proposal.unmet) == 1
    assert "health.fly_to_moon" in proposal.unmet[0]
    unmet = _unmet_refs(proposal)
    assert unmet == [
        ("health.health.fly_to_moon", "app 'health' does not declare tool 'health.fly_to_moon'")
    ]
    assert proposal.skipped is None
    assert proposal.silence is None


def test_unknown_app_is_unmet() -> None:
    proposal, _ = asyncio.run(_wake(decide(commands=[command("diet", "diet.plan_meal", {})])))
    assert proposal.commands == ()
    assert _unmet_refs(proposal) == [("diet.diet.plan_meal", "no app 'diet' is registered")]


def test_standard_command_with_bad_args_is_unmet() -> None:
    bad = command(HEALTH, "ui.ask", {"options": ["a", "b"]})  # no question
    good = command(HEALTH, "ui.ask", {"question": "Record an ECG now?", "options": ["yes", "no"]})
    proposal, _ = asyncio.run(_wake(decide(commands=[bad, good])))
    assert len(proposal.commands) == 1
    assert proposal.commands[0].args["question"] == "Record an ECG now?"
    (ref,) = _unmet_refs(proposal)
    assert ref[0] == "health.ui.ask"
    assert ref[1] is not None
    assert "question" in ref[1]


async def _wake_with_asked(
    answer: Any, asked_work: Delta | None = None, *more: Delta
) -> CommandProposal:
    """A decide over a space where the user answered "me" to a similar question yesterday
    (#1045); ``asked_work`` replaces that seeded record."""
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(), shell_manifest()), usage={HEALTH: "Health app."})
    record = asked_work or work_delta(
        "a1",
        about=("s1",),
        status="settled",
        answer={"status": "executed", "result": {"answer": "me"}},
        target=HEALTH,
        type_=UI_ASK,
        title="Assign",
        question="Who should I assign to review issue 685?",
    )
    await seed(state, SPACE, [entry_delta(entry("s1")), record, *more])
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke())


def test_a_similar_ask_without_options_gains_the_users_past_answers() -> None:
    """#1045: the second similar question offers the first one's answer as a quick choice."""
    ask = command(HEALTH, UI_ASK, {"question": "Who should I assign to review issue 701?"})
    proposal = asyncio.run(_wake_with_asked(decide(commands=[ask])))
    (draft,) = proposal.commands
    assert draft.args["options"] == ["me"]
    assert draft.args["allow_free_text"] is True


def test_an_ask_without_a_similar_answered_one_stays_free_text() -> None:
    unrelated = work_delta(
        "a1",
        about=("s1",),
        status="settled",
        answer={"status": "executed", "result": {"answer": "92 bpm"}},
        target=HEALTH,
        type_=UI_ASK,
        title="Heart",
        question="What heart rate is too high?",
    )
    ask = command(HEALTH, UI_ASK, {"question": "Who should I assign to review issue 701?"})
    proposal = asyncio.run(_wake_with_asked(decide(commands=[ask]), unrelated))
    (draft,) = proposal.commands
    assert "options" not in draft.args


def test_model_given_options_are_left_alone() -> None:
    ask = command(
        HEALTH,
        UI_ASK,
        {"question": "Who should I assign to review issue 701?", "options": ["Alice", "Bob"]},
    )
    proposal = asyncio.run(_wake_with_asked(decide(commands=[ask])))
    (draft,) = proposal.commands
    assert draft.args == {
        "question": "Who should I assign to review issue 701?",
        "options": ["Alice", "Bob"],
    }


def test_a_suggested_answer_passes_the_copied_content_record() -> None:
    """#1066 review F1: the fill comes before the checks, so a past answer that copies an
    entry's content is recorded as a dependency of the decision (provenance, revocation)."""
    copying = work_delta(
        "a1",
        about=("s1",),
        status="settled",
        answer={
            "status": "executed",
            "result": {"answer": "Blood pressure 150/95 mmHg"},
        },
        target=HEALTH,
        type_=UI_ASK,
        title="Assign",
        question="Who should I assign to review issue 685?",
    )
    ask = command(HEALTH, UI_ASK, {"question": "Who should I assign to review issue 701?"})
    other = entry_delta(entry("s2", "Blood pressure 150/95 mmHg"))
    proposal = asyncio.run(_wake_with_asked(decide(commands=[ask]), copying, other))
    (draft,) = proposal.commands
    assert draft.args["options"] == ["Blood pressure 150/95 mmHg"]
    assert any(key.endswith("s2") for key in proposal.relied_on)


class _Versioned:
    """The fake agent's answers, carrying the engine version a real adapter reports (#156)."""

    def __init__(self, inner: FakeAgent, version: str | None) -> None:
        self._inner = inner
        self._version = version

    @property
    def name(self) -> str:
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await self._inner.ask(request)
        return replace(answer, provenance=replace(answer.provenance, model_version=self._version))


def test_the_decide_answers_engine_version_is_stamped_on_the_drafts() -> None:
    """#156, ADR-0006: a draft's self-rating is the answering version's, so a new S1 model
    version can be told apart from the labels the old one earned."""

    async def run(version: str | None) -> list[str | None]:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(),), usage={HEALTH: "Health app."})
        await seed(state, SPACE, [entry_delta(entry("s1"))])
        fake = FakeAgent({"command.decide": decide(commands=[command()])}, clock=clock)
        proposal = await commander(state, _Versioned(fake, version)).wake(
            SPACE, woke(("surface_change",), ("s1",))
        )
        return [draft.model_version for draft in proposal.commands]

    assert asyncio.run(run("claude-sonnet-5-5-20261001")) == ["claude-sonnet-5-5-20261001"]
    assert asyncio.run(run(None)) == [None], "a source that names no engine stamps nothing"


def test_a_core_composed_notice_is_not_stamped_with_the_decide_engines_version() -> None:
    """#1802 review F1: the Core sets a notice's confidence itself, so the version that answered
    the wake is not the source of that number and must not be credited with its outcome."""

    refs = ("s1", f"{APP_REF_PREFIX}{SHELL}")
    proposal, _ = asyncio.run(
        _wake(
            decide(review="Noted.", silence="nothing to do"),
            kinds=("user_request",),
            refs=refs,
            clear_shell=True,
            agent_version="claude-sonnet-5-5-20261001",
        )
    )
    (draft,) = proposal.commands
    assert draft.args["title"] == RULE_2_TITLE
    assert draft.model_version is None


def test_about_binding_gives_memory_refs_and_drops_unknown_ids() -> None:
    answer = decide(commands=[command(about=("s1", "s2", "ghost"))])
    proposal, _ = asyncio.run(_wake(answer))
    assert proposal.commands[0].about == ("s1", "s2")
    memory = [ref.ref for ref in proposal.basis if ref.kind == "memory"]
    assert memory == ["s1", "s2"]
    assert "ghost" in proposal.review
    assert "surface/entries/s1" in proposal.relied_on
    assert "surface/entries/s2" in proposal.relied_on


def test_model_times_and_confidence_are_kept_in_range() -> None:
    answer = decide(
        commands=[command(expires_at=at(2).isoformat(), confidence=7.0)],
    )
    proposal, _ = asyncio.run(_wake(answer))
    assert proposal.commands[0].expires_at == at(2)
    assert proposal.commands[0].confidence == 1.0


def _ask(expires_at: str | None) -> dict[str, Any]:
    return command(
        target=SHELL,
        type_=UI_ASK,
        args={"question": "Run on Saturday?", "options": ["yes", "no"]},
        expires_at=expires_at,
    )


def _asking(answer: dict[str, Any]) -> CommandProposal:
    proposal, _ = asyncio.run(_wake(answer, clear_shell=True))
    return proposal


def test_a_ui_ask_deadline_past_the_default_lifetime_is_capped() -> None:
    """#1043: the desktop window closes a question at its ``expires_at`` even while the feed
    cannot be read, so a Commander-set deadline may not outlive the expiry policy's own."""
    proposal = _asking(decide(commands=[_ask(at(48).isoformat())]))
    assert proposal.commands[0].expires_at == at(24)
    assert "capped" in proposal.review


def test_a_ui_ask_deadline_within_the_lifetime_and_a_shorter_one_are_kept() -> None:
    proposal = _asking(decide(commands=[_ask(at(2).isoformat())]))
    assert proposal.commands[0].expires_at == at(2)
    assert "capped" not in proposal.review
    proposal = _asking(decide(commands=[_ask(at(0.5).isoformat())]))
    assert proposal.commands[0].expires_at == at(0.5)


def test_only_a_ui_ask_deadline_is_capped() -> None:
    """A tool command may carry a longer life: only a question's window waits on its expiry."""
    proposal, _ = asyncio.run(_wake(decide(commands=[command(expires_at=at(48).isoformat())])))
    assert proposal.commands[0].expires_at == at(48)


def test_dispatch_budget_derives_from_the_deadline() -> None:
    answer = decide(
        dispatch={
            "goal": "Investigate the elevated resting heart rate",
            "context": "HR 92 vs usual 60",
            "tools": [RECORD_ECG, RECORD_ECG],
            "about": ["s1"],
            "deadline": at(0.05).isoformat(),
            "difficulty": "hard",
        }
    )
    proposal, _ = asyncio.run(_wake(answer))
    assert proposal.dispatch is not None
    assert proposal.dispatch.budget.max_wall_seconds == 180
    assert proposal.dispatch.deadline == at(0.05)
    assert proposal.dispatch.tool_scope == (RECORD_ECG,)
    assert proposal.dispatch.sources == ("s1",)
    assert proposal.dispatch.title == "Investigate the elevated resting heart rate"
    assert proposal.dispatch.context[0].content == "HR 92 vs usual 60"
    assert proposal.dispatch.difficulty == "hard"
    assert [ref.ref for ref in proposal.basis if ref.kind == "memory"] == ["s1"]


def test_dispatch_carries_completion_and_stop_criteria_from_the_decision() -> None:
    """#763: a non-empty criterion survives the decision; blanks and repeats are dropped."""
    proposal, _ = asyncio.run(
        _wake(
            decide(
                dispatch={
                    "goal": "Investigate the elevated resting heart rate",
                    "completion_criteria": [" ECG recorded ", "", "ECG recorded"],
                    "stop_conditions": ["the sensor is unreachable"],
                }
            )
        )
    )
    assert proposal.dispatch is not None
    assert proposal.dispatch.completion_criteria == ("ECG recorded",)
    assert proposal.dispatch.stop_conditions == ("the sensor is unreachable",)
    empty, _ = asyncio.run(_wake(decide(dispatch={"goal": "Look"})))
    assert empty.dispatch is not None
    assert empty.dispatch.completion_criteria == ()
    assert empty.dispatch.stop_conditions == ()


def test_a_dispatch_criterion_that_copies_an_entry_is_recorded_as_a_dependency() -> None:
    """#763 F1: criteria and stop text are scanned like the goal, so their entry is bound and
    labelled (flow, sensitivity, revocation) instead of travelling unrecorded."""
    proposal, _ = asyncio.run(
        _wake(
            decide(
                dispatch={
                    "goal": "Look into the sleep pattern",
                    "completion_criteria": ["Sleeps badly is explained"],
                    "stop_conditions": ["Sleeps badly turns out to be out of scope"],
                }
            )
        )
    )
    assert proposal.dispatch is not None
    assert any(key.endswith("s2") for key in proposal.relied_on)


def test_dispatch_difficulty_defaults_to_medium_and_reads_unreadable_values_as_medium() -> None:
    """#855: the Core judges how hard the work is; a value it cannot read is ``medium``."""
    proposal, _ = asyncio.run(_wake(decide(dispatch={"goal": "Look"})))
    assert proposal.dispatch is not None
    assert proposal.dispatch.difficulty == "medium"
    proposal, _ = asyncio.run(_wake(decide(dispatch={"goal": "Look", "difficulty": "brutal"})))
    assert proposal.dispatch is not None
    assert proposal.dispatch.difficulty == "medium"
    proposal, _ = asyncio.run(_wake(decide(dispatch={"goal": "Look", "difficulty": "easy"})))
    assert proposal.dispatch is not None
    assert proposal.dispatch.difficulty == "easy"


def test_dispatch_budget_is_capped_by_mission_seconds() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(),))
        await seed(state, SPACE, [entry_delta(entry("s1"))])
        answer = decide(dispatch={"goal": "Look", "deadline": at(5).isoformat(), "about": ["s1"]})
        agent = FakeAgent({"command.decide": answer}, clock=clock)
        proposal = await commander(state, agent, mission_seconds=120).wake(SPACE, woke())
        assert proposal.dispatch is not None
        assert proposal.dispatch.budget.max_wall_seconds == 120
        # No deadline: the expiry policy's default (24 h) bounds it, the cap still wins.
        agent = FakeAgent({"command.decide": decide(dispatch={"goal": "Look"})}, clock=clock)
        proposal = await commander(state, agent, mission_seconds=120).wake(SPACE, woke())
        assert proposal.dispatch is not None
        assert proposal.dispatch.deadline == at(24)
        assert proposal.dispatch.budget.max_wall_seconds == 120

    asyncio.run(scenario())


def test_a_hard_dispatch_gets_twice_the_mission_budget() -> None:
    """#2239: difficulty sizes the budget; ``hard`` doubles the configured base."""

    async def scenario() -> None:
        for difficulty, expected in (("easy", 600), ("medium", 600), ("hard", 1200)):
            answer = decide(dispatch={"goal": "Look", "difficulty": difficulty})
            proposal, _ = await _wake(answer)
            assert proposal.dispatch is not None
            assert proposal.dispatch.budget.max_wall_seconds == expected, difficulty
        # The base is the setting, so a configured 120 s doubles to 240 s for hard work.
        for difficulty, expected in (("easy", 120), ("medium", 120), ("hard", 240)):
            state = InMemoryStateStore(clock=clock)
            await seed_system(state, (health_manifest(),))
            answer = decide(dispatch={"goal": "Look", "difficulty": difficulty})
            agent = FakeAgent({"command.decide": answer}, clock=clock)
            proposal = await commander(state, agent, mission_seconds=120).wake(SPACE, woke())
            assert proposal.dispatch is not None
            assert proposal.dispatch.budget.max_wall_seconds == expected, difficulty

    asyncio.run(scenario())


def test_a_near_deadline_bounds_a_hard_dispatch_too() -> None:
    """The doubled budget is still the smaller of it and the deadline's own window."""

    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(),))
        await seed(state, SPACE, [entry_delta(entry("s1"))])
        answer = decide(
            dispatch={
                "goal": "Look",
                "difficulty": "hard",
                "deadline": at(5 / 60).isoformat(),
                "about": ["s1"],
            }
        )
        agent = FakeAgent({"command.decide": answer}, clock=clock)
        proposal = await commander(state, agent, mission_seconds=600).wake(SPACE, woke())
        assert proposal.dispatch is not None
        assert proposal.dispatch.budget.max_wall_seconds == 300

    asyncio.run(scenario())


def test_dispatch_past_its_deadline_is_unmet() -> None:
    answer = decide(dispatch={"goal": "Too late", "deadline": at(-1).isoformat()})
    proposal, _ = asyncio.run(_wake(answer))
    assert proposal.dispatch is None
    assert _unmet_refs(proposal)[0][0] == "dispatch"


def _with_query_tool() -> AppManifest:
    manifest = health_manifest()
    query = ToolDecl(
        name="health.project_weight",
        description="Project the weight trend; answers in the outcome.",
        input_schema={"type": "object"},
        effect=ToolEffect.NONE,
        reversible=True,
    )
    return manifest.model_copy(update={"tools": (*manifest.tools, query)})


async def _wake_with_query(
    answer: Any, kinds: tuple[str, ...] = ("surface_change",), refs: tuple[str, ...] = ("s1",)
) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (_with_query_tool(), shell_manifest()))
    await seed(state, SPACE, [entry_delta(entry("s1")), *cleared(SHELL)])
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(kinds, refs))


MISSION = {"goal": "Using the projection, plan recovery runs", "about": ["s1"]}


def test_a_mission_waits_for_the_queries_of_its_decision() -> None:
    # #252: a query and a dispatch in one answer would start the mission before the answer.
    answer = decide(commands=[command(type_="health.project_weight", args={})], dispatch=MISSION)
    proposal = asyncio.run(_wake_with_query(answer))
    assert [d.type for d in proposal.commands] == ["health.project_weight"]
    assert proposal.dispatch is None
    ref, reason = _unmet_refs(proposal)[0]
    assert ref == "dispatch"
    assert "health.project_weight" in (reason or "")


def test_a_mission_waits_for_an_ask_of_its_decision() -> None:
    ask = command(target=SHELL, type_=UI_ASK, args={"question": "Run on Saturday?"})
    proposal = asyncio.run(_wake_with_query(decide(commands=[ask], dispatch=MISSION)))
    assert proposal.dispatch is None
    assert UI_ASK in (_unmet_refs(proposal)[0][1] or "")


def test_a_held_mission_names_its_goal_and_the_commands_it_waits_on() -> None:
    # #839: the proposal carries what the held record needs, in the open drafts' own positions.
    answer = decide(commands=[command(type_="health.project_weight", args={})], dispatch=MISSION)
    proposal = asyncio.run(_wake_with_query(answer))
    assert proposal.held_dispatch is not None
    assert proposal.held_dispatch.goal == MISSION["goal"]
    assert proposal.held_dispatch.title == MISSION["goal"][:60]
    assert proposal.held_dispatch.about
    assert proposal.held_dispatch.waiting == (0,)


def test_a_dispatched_mission_is_not_held() -> None:
    proposal = asyncio.run(_wake_with_query(decide(dispatch=MISSION)))
    assert proposal.dispatch is not None
    assert proposal.held_dispatch is None


def test_a_mission_waits_for_a_resource_read() -> None:
    read = command(target=HEALTH, type_=RESOURCES_READ, args={"uri": "health://weight/trend"})
    proposal = asyncio.run(_wake_with_query(decide(commands=[read], dispatch=MISSION)))
    assert proposal.dispatch is None
    assert RESOURCES_READ in (_unmet_refs(proposal)[0][1] or "")


def test_an_expired_query_does_not_hold_the_mission() -> None:
    # The Core withholds a command past its deadline, so no answer would ever wake the Commander.
    late = command(type_="health.project_weight", args={}, expires_at=at(-1).isoformat())
    proposal = asyncio.run(_wake_with_query(decide(commands=[late], dispatch=MISSION)))
    assert proposal.dispatch is not None
    assert proposal.held_dispatch is None


def test_a_mission_with_effect_commands_still_dispatches() -> None:
    proposal = asyncio.run(_wake_with_query(decide(commands=[command()], dispatch=MISSION)))
    assert [d.type for d in proposal.commands] == [RECORD_ECG]
    assert proposal.dispatch is not None


def test_silence_issues_nothing_with_the_reason() -> None:
    proposal, _ = asyncio.run(
        _wake(decide(review="All quiet.", silence="nothing changed that matters"))
    )
    assert proposal.commands == ()
    assert proposal.dispatch is None
    assert proposal.plans == ()
    assert proposal.silence == "nothing changed that matters"
    assert proposal.rationale == "silence: nothing changed that matters"
    assert proposal.acts is False
    cost = [ref for ref in proposal.basis if ref.kind == "cost"]
    assert len(cost) == 1
    assert cost[0].ref.startswith("calls=1 ")


def test_models_own_unmet_is_cited() -> None:
    proposal, _ = asyncio.run(_wake(decide(unmet=["book a cardiologist"], silence="no tool")))
    assert proposal.unmet == ("wanted: book a cardiologist",)
    assert ("wanted", "book a cardiologist") in _unmet_refs(proposal)


def test_rule_2_fallback_notifies_the_requesting_app() -> None:
    refs = ("s1", f"{APP_REF_PREFIX}{SHELL}")
    proposal, _ = asyncio.run(
        _wake(
            decide(review="Noted.", silence="nothing to do"),
            kinds=("user_request",),
            refs=refs,
            clear_shell=True,
        )
    )
    assert len(proposal.commands) == 1
    draft = proposal.commands[0]
    assert (draft.target, draft.type) == (SHELL, "ui.notify")
    assert draft.args["title"] == RULE_2_TITLE
    assert draft.args["body"] == NOT_ACTED
    assert draft.rationale == RULE_2_RATIONALE
    assert draft.calibrated is False
    assert proposal.silence is None


def test_rule_2_never_shows_the_model_review_to_the_user() -> None:
    """#1008: the notice's body was the review, the model's own reasoning ("Nothing else is open,
    so no dispatch or plan is needed"), even where rule 13 let it reach the app."""
    review = "One step answers it. Nothing else is open, so no dispatch or plan is needed."
    proposal, _ = asyncio.run(
        _wake(
            decide(review=review, silence="no input"),
            kinds=("user_request",),
            refs=("s1", f"{APP_REF_PREFIX}{SHELL}"),
            clear_shell=True,
        )
    )
    (draft,) = proposal.commands
    assert draft.args["title"] != "Request received"
    assert "dispatch" not in draft.args["body"]
    assert review in proposal.review  # kept on PPMA's own record


def test_rule_2_says_work_started_when_the_decision_moved_something() -> None:
    mission = {"goal": "Look into it", "about": ["s1"], "deadline": at(1).isoformat()}
    proposal, _ = asyncio.run(
        _wake(
            decide(review="Dispatching.", dispatch=mission),
            kinds=("user_request",),
            refs=("s1", f"{APP_REF_PREFIX}{SHELL}"),
            clear_shell=True,
        )
    )
    assert proposal.dispatch is not None
    (draft,) = proposal.commands
    assert (draft.target, draft.type) == (SHELL, "ui.notify")
    assert draft.args["body"] == ACKNOWLEDGEMENT


def test_rule_2_the_requesting_apps_own_tool_answers_the_request() -> None:
    """#1008: a request made in an app is answered by that app's tool (``diet.suggest_meal`` in
    diet); the Core adds no notice beside it."""
    proposal, _ = asyncio.run(
        _wake(
            decide(commands=[command()]),
            kinds=("user_request",),
            refs=("s1", f"{APP_REF_PREFIX}{HEALTH}"),
        )
    )
    assert [(d.target, d.type) for d in proposal.commands] == [(HEALTH, RECORD_ECG)]


async def _inbox_wake(review: str) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    inbox = AppManifest(app=INBOX_APP, version="1", display_name="PPMA")
    await seed_system(state, (health_manifest(), inbox))
    await seed(state, OWNER_SPACE, [entry_delta(entry("s1"))])
    answer = decide(review=review, silence="nothing to do")
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    refs = ("s1", f"{APP_REF_PREFIX}{INBOX_APP}")
    return await commander(state, agent).wake(OWNER_SPACE, woke(("user_request",), refs))


@pytest.mark.parametrize("review", ["Heart rate is high; nothing to do yet.", "  "])
def test_rule_2_in_the_inbox_adds_nothing(review: str) -> None:
    """#695, ADR-0040: the inbox showed the request when it came and answered it from memory
    beside its intake, so the Core sends no acknowledgement and no copy of the review."""
    proposal = asyncio.run(_inbox_wake(review))
    assert proposal.commands == ()
    assert "the PPMA inbox answered the request" in proposal.review


def test_rule_2_fallback_is_not_added_when_a_ui_command_answers() -> None:
    refs = ("s1", f"{APP_REF_PREFIX}{SHELL}")
    ask = command(SHELL, "ui.ask", {"question": "Which day?"})
    proposal, _ = asyncio.run(
        _wake(decide(commands=[ask]), kinds=("user_request",), refs=refs, clear_shell=True)
    )
    assert [draft.type for draft in proposal.commands] == ["ui.ask"]


def test_rule_2_holds_when_the_surface_may_not_reach_the_app() -> None:
    """Rule 13 holds the model's own answer to the shell, which carries the health app's data; the
    rule 2 acknowledgement still goes out, with the Core's own words instead of the review."""
    refs = ("s1", f"{APP_REF_PREFIX}{SHELL}")
    ask = command(SHELL, "ui.ask", {"question": "Your heart rate is 92, rest today?"})
    proposal, _ = asyncio.run(
        _wake(decide(review="HR 92 bpm.", commands=[ask]), kinds=("user_request",), refs=refs)
    )
    (draft,) = proposal.commands
    assert (draft.target, draft.type) == (SHELL, "ui.notify")
    assert draft.args["body"] == NOT_ACTED
    ((ref, note),) = _unmet_refs(proposal)
    assert ref == f"{SHELL}.ui.ask"
    assert note is not None
    assert note.startswith("withheld by flow policy (core rule 13)")
    assert "health from health is not cleared for megaentrance" in note
    assert proposal.flow_pending == (
        ("financial", SHELL, "ui.ask"),
        ("health", SHELL, "ui.ask"),
        ("personal", SHELL, "ui.ask"),
    )


def test_rule_2_fallback_without_a_requesting_app_is_unmet() -> None:
    proposal, _ = asyncio.run(_wake(decide(silence="n/a"), kinds=("user_request",), refs=("s1",)))
    assert proposal.commands == ()
    assert _unmet_refs(proposal)[0][0] == "ui.notify"


def test_rule_2_fallback_to_an_unregistered_app_is_unmet() -> None:
    refs = (f"{APP_REF_PREFIX}diet",)
    proposal, _ = asyncio.run(_wake(decide(silence="n/a"), kinds=("user_request",), refs=refs))
    assert proposal.commands == ()
    assert _unmet_refs(proposal) == [("diet.ui.notify", "no app 'diet' is registered")]


def test_malformed_answer_is_contained_as_skipped() -> None:
    proposal, agent = asyncio.run(_wake(AnswerShapeError("still not JSON after the re-ask")))
    assert proposal.skipped is not None
    assert "could not decide on surface_change" in proposal.skipped
    assert proposal.commands == ()
    assert proposal.dispatch is None
    assert proposal.plans == ()
    assert proposal.rationale == proposal.skipped
    assert [ref.kind for ref in proposal.basis] == ["plugin", "cost"]
    assert len(agent.requests) == 1


def test_wrong_shape_from_the_script_is_skipped_too() -> None:
    proposal, _ = asyncio.run(_wake({"review": 42, "commands": "none"}))
    assert proposal.skipped is not None


def test_transient_failure_propagates() -> None:
    with pytest.raises(TransientInferenceError):
        asyncio.run(_wake(TransientInferenceError("timeout")))


def test_relied_on_covers_about_review_mentions_and_open_work() -> None:
    async def scenario() -> None:
        from tests.core.commander.helpers import work_delta

        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(),))
        await seed(
            state,
            SPACE,
            [
                entry_delta(entry("s1")),
                entry_delta(entry("s2", "Sleeps badly")),
                work_delta("c1", about=("s1",)),
                work_delta("c2", about=("s2",), status="settled"),
            ],
        )
        answer = decide(review="Still watching s2 while the ECG is out.", silence="waiting")
        agent = FakeAgent({"command.decide": answer}, clock=clock)
        proposal = await commander(state, agent).wake(SPACE, woke())
        assert proposal.relied_on == ("surface/entries/s2", "surface/work/c1")

    asyncio.run(scenario())


def test_plugin_versions_are_cited() -> None:
    proposal, _ = asyncio.run(_wake(decide(silence="quiet")))
    plugins = [ref.ref for ref in proposal.basis if ref.kind == "plugin"]
    assert plugins == ["plugin:usage/health@1"]
    assert proposal.plugin_refs == ("plugin:usage/health@1",)


def test_nodes_for_the_facade() -> None:
    answer = decide(
        commands=[command(), command(HEALTH, "nope.x", {})],
        dispatch={"goal": "Investigate", "about": ["s2"], "deadline": at(1).isoformat()},
    )
    proposal, _ = asyncio.run(_wake(answer))
    nodes = proposal.nodes(
        "d1", "issue_command", caused_by="ev9", at=NOW, command_ids=["c1"], dispatch_id="m1"
    )
    assert [node.kind for node in nodes] == [NodeKind.DECISION, NodeKind.COMMAND, NodeKind.MISSION]
    decision, cmd, mission = nodes
    assert {(link.kind, link.to) for link in decision.links} >= {
        ("caused", "ev9"),
        ("produced", "c1"),
        ("produced", "m1"),
        ("relied", "s1"),
        ("relied", "s2"),
        ("used", "plugin:usage/health@1"),
    }
    assert cmd.node_id == "c1"
    assert cmd.refs["type"] == RECORD_ECG
    assert [link.to for link in cmd.links] == ["s1"]
    assert mission.summary == "Investigate"
    assert [link.to for link in mission.links] == ["s2"]


def test_a_settled_answer_no_longer_flows() -> None:
    """Review of #396: a settled record is not shown any more, so its answer holds nothing."""

    async def run() -> CommandProposal:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(), shell_manifest()))
        general = entry("g1", "A calendar block").model_copy(
            update={"shaped_by": (EventSource(app=SHELL, type="megaentrance.block_added"),)}
        )
        settled = work_delta("w1", about=(), status="settled", answer={"bp": 150})
        await seed(state, SPACE, [entry_delta(general), settled])
        tell = command(SHELL, "ui.notify", {"title": "Block", "body": "added"}, about=("g1",))
        agent = FakeAgent({"command.decide": decide(commands=[tell])}, clock=clock)
        return await commander(state, agent).wake(SPACE, woke(("surface_change",), ("g1",)))

    proposal = asyncio.run(run())
    assert [(d.target, d.type) for d in proposal.commands] == [(SHELL, "ui.notify")]


def test_an_answer_the_commander_saw_flows_with_its_command() -> None:
    """Review of #396: a query answered by the health app is shown in ``WOKE_BY``; a command to
    the shell that binds nothing of it still carries the health app's information."""

    async def run() -> CommandProposal:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(), shell_manifest()))
        general = entry("g1", "A calendar block").model_copy(
            update={"shaped_by": (EventSource(app=SHELL, type="megaentrance.block_added"),)}
        )
        answered = work_delta(
            "w1", about=(), status="answered", answer={"status": "executed", "result": {"bp": 150}}
        )
        await seed(state, SPACE, [entry_delta(general), answered])
        tell = command(SHELL, "ui.notify", {"title": "BP", "body": "150"}, about=("g1",))
        agent = FakeAgent({"command.decide": decide(commands=[tell])}, clock=clock)
        return await commander(state, agent).wake(SPACE, woke(("answer",), ("w1",)))

    proposal = asyncio.run(run())
    assert proposal.commands == ()
    ((ref, note),) = _unmet_refs(proposal)
    assert ref == f"{SHELL}.ui.notify"
    assert note is not None
    assert "health from health is not cleared for megaentrance" in note


def test_rule_2_does_not_claim_an_unplaced_entry_rule_12_must_tell() -> None:
    """Review of #396: on one wake with a user request and a newly unplaced entry, the rule 2
    acknowledgement binds only placed entries, so rule 12's notice still goes out."""

    async def run() -> CommandProposal:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(), shell_manifest()))
        unplaced = entry("s1").model_copy(
            update={"unplaced": Unplaced(presupposes="an invitation PPMA sent", app=HEALTH)}
        )
        await seed(state, SPACE, [entry_delta(unplaced)])
        agent = FakeAgent({"command.decide": decide(silence="n/a")}, clock=clock)
        refs = ("s1", f"{APP_REF_PREFIX}{HEALTH}", "unplaced:s1")
        return await commander(state, agent).wake(SPACE, woke(("user_request", "unplaced"), refs))

    proposal = asyncio.run(run())
    bodies = [d.args["body"] for d in proposal.commands if d.type == "ui.notify"]
    assert len(bodies) == 2
    assert any("an invitation PPMA sent" in body for body in bodies)


def test_decide_sees_live_mission_capabilities_without_vendor_names() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(),))
        await seed(state, SPACE, [entry_delta(entry("s1"))])
        agent = FakeAgent({"command.decide": decide(silence="no action")}, clock=clock)
        seen: list[frozenset[str]] = []

        async def capabilities(labels: frozenset[str]) -> str:
            seen.append(labels)
            return "A checked-in mission agent can edit files in a private workspace."

        from ppma.core.commander.commander import Commander
        from ppma.core.expiry import ExpiryPolicy
        from ppma.core.plugins.registry import PluginRegistry

        actor = Commander(
            state,
            agent,
            PluginRegistry(state),
            clock=clock,
            ids=lambda: "id",
            expiry=ExpiryPolicy(),
            dispatch_capabilities=capabilities,
        )
        await actor.wake(SPACE, woke())
        assert len(seen) == 1
        assert isinstance(seen[0], frozenset)
        instructions = agent.requests[0].instructions
        assert "- Mission capabilities: A checked-in mission agent can edit files" in instructions
        assert "claude-code" not in instructions

        # Early wakes are not allowed to dispatch, so they must not query the roster.
        agent.requests.clear()
        await actor.wake(SPACE, woke(), fast=True)
        assert len(seen) == 1
        assert "Mission capabilities:" not in agent.requests[0].instructions

    asyncio.run(scenario())


def test_decide_capability_lookup_error_does_not_abort_the_wake() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(),))
        await seed(state, SPACE, [entry_delta(entry("s1"))])
        agent = FakeAgent({"command.decide": decide(silence="no action")}, clock=clock)

        async def broken(_: frozenset[str]) -> str:
            raise RuntimeError("roster unavailable")

        from ppma.core.commander.commander import Commander
        from ppma.core.expiry import ExpiryPolicy
        from ppma.core.plugins.registry import PluginRegistry

        actor = Commander(
            state,
            agent,
            PluginRegistry(state),
            clock=clock,
            ids=lambda: "id",
            expiry=ExpiryPolicy(),
            dispatch_capabilities=broken,
        )
        proposal = await actor.wake(SPACE, woke())
        assert proposal.skipped is None
        assert "do not assume file editing" in agent.requests[0].instructions

    asyncio.run(scenario())


def test_decide_label_failure_is_contained_as_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # F3: deriving decision sensitivity used to be within the ask's exception boundary.
    def broken(*args: object, **kwargs: object) -> frozenset[str]:
        raise ValueError("labels unavailable")

    monkeypatch.setattr("ppma.core.commander.call.decide_labels", broken)
    proposal, agent = asyncio.run(_wake(decide(silence="no action")))
    assert proposal.skipped is not None
    assert "labels unavailable" in proposal.skipped
    assert agent.requests == []


def test_a_bare_tool_name_is_read_as_the_target_apps_tool() -> None:
    """#1008: the live model wrote ``suggest_meal`` to ``diet`` for ``diet.suggest_meal``; it was
    unmet as an unknown tool and the user's request went unanswered."""
    bare = command(HEALTH, "record_ecg", {}, about=("s1",))
    proposal, _ = asyncio.run(
        _wake(
            decide(commands=[bare]),
            kinds=("user_request",),
            refs=("s1", f"{APP_REF_PREFIX}{HEALTH}"),
        )
    )
    assert [(d.target, d.type) for d in proposal.commands] == [(HEALTH, RECORD_ECG)]
    assert _unmet_refs(proposal) == []
    assert "'record_ecg' read as health.record_ecg" in proposal.review


def test_a_bare_name_the_app_does_not_declare_stays_unmet() -> None:
    proposal, _ = asyncio.run(_wake(decide(commands=[command(HEALTH, "fly_to_moon", {})])))
    assert proposal.commands == ()
    assert _unmet_refs(proposal) == [
        ("health.fly_to_moon", "app 'health' does not declare tool 'fly_to_moon'")
    ]


def test_rule_2_a_query_to_the_requesting_app_does_not_answer_the_request() -> None:
    """#1012 review F1: a query (``effect: none``) answers PPMA, not the user."""
    query = command(type_="health.project_weight", args={})
    proposal = asyncio.run(
        _wake_with_query(
            decide(commands=[query]), ("user_request",), ("s1", f"{APP_REF_PREFIX}{HEALTH}")
        )
    )
    assert [(d.target, d.type) for d in proposal.commands] == [
        (HEALTH, "health.project_weight"),
        (HEALTH, "ui.notify"),
    ]
    assert proposal.commands[1].args["body"] == ACKNOWLEDGEMENT


def test_rule_2_tells_every_requesting_app_the_same() -> None:
    """#1012 review F2: the first app's notice must not make the second one say "looking into
    it" when nothing moved."""
    refs = ("s1", f"{APP_REF_PREFIX}{HEALTH}", f"{APP_REF_PREFIX}{SHELL}")
    proposal, _ = asyncio.run(
        _wake(decide(silence="no input"), kinds=("user_request",), refs=refs, clear_shell=True)
    )
    assert sorted(d.target for d in proposal.commands) == [HEALTH, SHELL]
    assert {d.args["body"] for d in proposal.commands} == {NOT_ACTED}


@pytest.mark.parametrize(("requesting", "notice"), [(HEALTH, ()), (SHELL, ((SHELL, "ui.notify"),))])
def test_an_effectful_command_answers_only_the_app_that_asked(
    requesting: str, notice: tuple[tuple[str, str], ...]
) -> None:
    """#1008, A32: the same actionable request, the same effectful command; only the app the
    request came from decides whether the user hears back. Work moving in another app is no
    answer to the app that asked, and the app it was asked in is not told twice."""
    refs = ("s1", f"{APP_REF_PREFIX}{requesting}")
    proposal, _ = asyncio.run(
        _wake(decide(commands=[command()]), kinds=("user_request",), refs=refs, clear_shell=True)
    )
    assert [(d.target, d.type) for d in proposal.commands] == [(HEALTH, RECORD_ECG), *notice]
