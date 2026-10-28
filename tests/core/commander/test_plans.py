"""``plans`` and ``plan_ops``: durations, occurrences, install/amend/stop/fire, validation."""

import asyncio
from datetime import timedelta
from typing import Any, cast

import pytest

from ppma.core.commander.answers import PlanOpAnswer
from ppma.core.commander.plan_ops import apply_ops, load_plans, pending_timers, validate_op
from ppma.core.commander.plan_timers import end_timer_id, step_timer_id, timer_key
from ppma.core.commander.plans import (
    Plan,
    PlanOp,
    Step,
    StepCommand,
    amend,
    fire,
    install,
    next_occurrence,
    parse_duration,
    stop,
)
from ppma.core.decisions import Delta
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import AppManifest
from tests.core.commander.helpers import (
    DECISION,
    HEALTH,
    NOW,
    RECORD_ECG,
    SHELL,
    SPACE,
    at,
    clock,
    commander,
    decide,
    entry,
    entry_delta,
    health_manifest,
    ids,
    seed,
    seed_system,
    shell_manifest,
    woke,
)

MANIFESTS = {HEALTH: health_manifest(), SHELL: shell_manifest()}
ECG = StepCommand(target=HEALTH, type=RECORD_ECG, args={"lead": "I"})


def _effect(step_id: str = "ecg", **timing: Any) -> Step:
    return Step(step_id=step_id, kind="effect", command=ECG, **timing)


def _review(step_id: str = "look", **timing: Any) -> Step:
    return Step(
        step_id=step_id, kind="review", question="Is the heart rate back to normal?", **timing
    )


def _plan(*steps: Step, ends: Any = None, version: int = 1) -> Plan:
    return Plan(
        plan_id="p1",
        version=version,
        about=("s1",),
        ends=ends,
        steps=steps,
        installed_by=DECISION,
        installed_at=NOW,
        updated_at=NOW,
    )


def test_copied_args_stay_in_the_record_but_not_in_open_work() -> None:
    """#446 F1: the fire reads which arguments copied surface content at install (a ``limited``
    clearance drops them); the model-facing OPEN_WORK does not need them."""
    plan = _plan(_effect("ecg", copied_args=("lead",)))

    assert plan.stored()["steps"][0]["copied_args"] == ["lead"]
    shown = plan.rendered()["steps"]
    assert isinstance(shown, list)
    (step,) = shown
    assert "copied_args" not in cast(dict[str, Any], step)


def _timers(deltas: tuple[Delta, ...]) -> dict[str, dict[str, Any]]:
    return {
        d.key.removeprefix("scheduler/timers/"): dict(d.value or {})
        for d in deltas
        if d.key.startswith("scheduler/timers/")
    }


def test_parse_duration_subset() -> None:
    assert parse_duration("PT8H") == timedelta(hours=8)
    assert parse_duration("P1DT12H30M") == timedelta(days=1, hours=12, minutes=30)
    assert parse_duration("P2W") == timedelta(weeks=2)
    assert parse_duration("PT90S") == timedelta(seconds=90)
    for bad in ("", "P", "PT", "8h", "PT0S", "P1Y"):
        with pytest.raises(ValueError, match="duration"):
            parse_duration(bad)


def test_next_occurrence_one_shot_and_recurring() -> None:
    one_shot = _effect(at=at(3))
    assert next_occurrence(one_shot, after=NOW) == at(3)
    assert next_occurrence(one_shot, after=at(3)) is None
    recurring = _effect(every="PT8H", from_=at(1), until=at(20))
    assert next_occurrence(recurring, after=NOW) == at(1)
    assert next_occurrence(recurring, after=at(1)) == at(9)
    assert next_occurrence(recurring, after=at(10)) == at(17)
    assert next_occurrence(recurring, after=at(17)) is None  # 25 h > until
    no_from = _effect(every="PT6H")
    assert next_occurrence(no_from, after=NOW) == at(6)
    assert next_occurrence(_effect(every="soon"), after=NOW) is None


def test_install_writes_the_plan_and_the_first_timers() -> None:
    plan = _plan(_effect(at=at(2)), _review(every="PT12H"), ends=at(72))
    deltas = install(plan, now=NOW)
    assert deltas[0].key == "surface/plans/p1"
    stored = deltas[0].value
    assert stored is not None
    assert stored["version"] == 1
    assert stored["status"] == "active"
    assert stored["steps"][1]["from"] is None  # ``from_`` is stored under its alias
    assert Plan.model_validate(stored) == plan
    timers = _timers(deltas)
    assert set(timers) == {
        step_timer_id("p1", "ecg", at(2)),
        step_timer_id("p1", "look", at(12)),
        end_timer_id("p1", 1),
    }
    ecg = timers["plan:p1:ecg:20261016T110000Z"]
    assert ecg["status"] == "pending"
    assert ecg["due_at"] == at(2).isoformat()
    assert ecg["payload"] == {
        "kind": "plan_step",
        "plan_id": "p1",
        "plan_version": 1,
        "step_id": "ecg",
        "at": at(2).isoformat(),
    }
    assert timers["plan:p1:end:v1"]["payload"] == {
        "kind": "plan_end",
        "plan_id": "p1",
        "plan_version": 1,
    }


def test_fire_effect_step_yields_the_command_and_the_next_timer() -> None:
    step = _effect(every="PT8H", from_=at(1), until=at(20))
    plan = _plan(step)
    fired = fire(plan, step, at(1), now=at(1.01), version=1)
    assert fired.stale is None
    assert fired.command == ECG
    assert fired.question is None
    assert fired.next_at == at(9)
    timers = _timers(fired.deltas)
    done = timers[step_timer_id("p1", "ecg", at(1))]
    assert done["status"] == "completed"
    assert done["fired_at"] == at(1.01).isoformat()
    assert timers[step_timer_id("p1", "ecg", at(9))]["status"] == "pending"


def test_fire_review_step_yields_the_question_and_a_one_shot_ends() -> None:
    step = _review(at=at(2))
    fired = fire(_plan(step), step, at(2), now=at(2))
    assert fired.command is None
    assert fired.question == "Is the heart rate back to normal?"
    assert fired.next_at is None
    assert list(_timers(fired.deltas)) == [step_timer_id("p1", "look", at(2))]


def test_stale_fire_discards_and_issues_nothing() -> None:
    step = _effect(at=at(2))
    old_version = fire(_plan(step, version=2), step, at(2), now=at(2), version=1)
    assert old_version.stale is not None
    assert old_version.command is None
    (record,) = old_version.deltas
    assert record.value is not None
    assert record.value["status"] == "discarded"
    assert record.value["payload"]["plan_version"] == 1
    stopped = _plan(step).model_copy(update={"status": "stopped"})
    assert fire(stopped, step, at(2), now=at(2)).stale == "plan p1 is stopped"
    assert fire(_plan(_effect("other", at=at(2))), step, at(2), now=at(2)).stale is not None


def test_amend_bumps_the_version_and_discards_the_old_pending_timers() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        plan = _plan(_effect(at=at(2)), ends=at(72))
        await seed(state, SPACE, install(plan, now=NOW))
        pending = await pending_timers(state, SPACE)
        assert len(pending) == 2
        op = PlanOp(op="amend", plan_id="p1", steps=(_effect("ecg2", at=at(5)),))
        amended, deltas = amend(plan, op, now=at(1), pending=pending)
        assert amended.version == 2
        assert amended.steps[0].step_id == "ecg2"
        assert amended.about == ("s1",)
        assert amended.ends == at(72)
        timers = _timers(deltas)
        assert timers[step_timer_id("p1", "ecg", at(2))]["status"] == "discarded"
        assert timers[end_timer_id("p1", 1)]["status"] == "discarded"
        assert timers[step_timer_id("p1", "ecg2", at(5))]["payload"]["plan_version"] == 2
        assert timers[end_timer_id("p1", 2)]["status"] == "pending"

    asyncio.run(scenario())


def test_amending_a_plan_can_join_the_mission_that_caused_the_amendment() -> None:
    """#774 review F3: an install over an active plan is an amendment, and it still names the
    mission whose report this decision answered; a plain amend keeps the plan's own."""

    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        plan = _plan(_effect(at=at(2)), ends=at(72))
        await seed(state, SPACE, install(plan, now=NOW))
        pending = await pending_timers(state, SPACE)
        op = PlanOp(op="install", plan_id="p1", steps=(_effect("ecg2", at=at(5)),))
        amended, _ = amend(plan, op, now=at(1), pending=pending, proposed_by=("d1",))
        assert amended.proposed_by == ("d1",)
        kept, _ = amend(
            plan, PlanOp(op="amend", plan_id="p1", steps=op.steps), now=at(1), pending=pending
        )
        assert kept.proposed_by == plan.proposed_by
        joined, _ = amend(amended, op, now=at(1), pending=pending, proposed_by=("d1", "d2"))
        assert joined.proposed_by == ("d1", "d2")

    asyncio.run(scenario())


def test_stop_ends_the_plan_and_discards_pending_timers() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        plan = _plan(_effect(at=at(2)))
        await seed(state, SPACE, install(plan, now=NOW))
        stopped, deltas = stop(plan, now=at(1), pending=await pending_timers(state, SPACE))
        assert stopped.status == "stopped"
        assert stopped.active is False
        assert deltas[0].value is not None
        assert deltas[0].value["status"] == "stopped"
        assert _timers(deltas)[step_timer_id("p1", "ecg", at(2))]["status"] == "discarded"

    asyncio.run(scenario())


def test_validate_op_drops_invalid_steps_with_unmet_refs() -> None:
    answered = PlanOpAnswer.model_validate(
        {
            "op": "install",
            "plan_id": "p1",
            "about": ["s1"],
            "steps": [
                {
                    "step_id": "ecg",
                    "kind": "effect",
                    "at": at(2).isoformat(),
                    "command": ECG.model_dump(),
                },
                {
                    "step_id": "fly",
                    "kind": "effect",
                    "at": at(2).isoformat(),
                    "command": {"target": HEALTH, "type": "health.fly", "args": {}},
                },
                {
                    "step_id": "late",
                    "kind": "effect",
                    "at": at(-2).isoformat(),
                    "command": ECG.model_dump(),
                },
                {"step_id": "nowhen", "kind": "review", "question": "?"},
                {"step_id": "mute", "kind": "review", "every": "PT1H"},
                {"step_id": "ecg", "kind": "effect", "every": "PT1H", "command": ECG.model_dump()},
            ],
        }
    )
    op, unmet = validate_op(answered, MANIFESTS, now=NOW, ids=ids(), space=None)
    assert op is not None
    assert [step.step_id for step in op.steps] == ["ecg"]
    assert [(ref.ref, ref.note) for ref in unmet] == [
        ("plan.p1.fly", "app 'health' does not declare tool 'health.fly'"),
        ("plan.p1.late", f"`at` {at(-2).isoformat()} is in the past"),
        ("plan.p1.nowhen", "a step needs `at` or `every`"),
        ("plan.p1.mute", "a review step needs `question`"),
        ("plan.p1.ecg", "duplicate step_id"),
    ]


def test_validate_op_drops_an_op_with_no_valid_step() -> None:
    answered = PlanOpAnswer.model_validate(
        {
            "op": "install",
            "plan_id": "",
            "steps": [
                {
                    "step_id": "x",
                    "kind": "effect",
                    "at": at(1).isoformat(),
                    "command": {"target": "diet", "type": "diet.x"},
                }
            ],
        }
    )
    op, unmet = validate_op(answered, MANIFESTS, now=NOW, ids=ids("plan"), space=None)
    assert op is None
    assert [ref.note for ref in unmet] == [
        "no app 'diet' is registered",
        "install dropped: no valid step",
    ]
    assert unmet[1].ref == "plan.plan0001"
    stop_op, unmet = validate_op(
        PlanOpAnswer(op="stop", plan_id="p9"), MANIFESTS, now=NOW, ids=ids(), space=None
    )
    assert stop_op is not None
    assert stop_op.op == "stop"
    assert unmet == ()
    none_op, unmet = validate_op(
        PlanOpAnswer(op="amend"), MANIFESTS, now=NOW, ids=ids(), space=None
    )
    assert none_op is None
    assert unmet[0].note == "no plan_id"


def test_validate_op_drops_a_step_to_the_inbox_outside_the_space_it_reads() -> None:
    """#646: a plan step to the inbox is valid only in the space the inbox follows; elsewhere
    it is dropped like any step no app of the space can execute."""
    inbox = AppManifest(app="inbox", version="1", display_name="PPMA")
    manifests = {**MANIFESTS, "inbox": inbox}
    notice = StepCommand(
        target="inbox", type="ui.notify", args={"title": "Hi", "body": "", "severity": "info"}
    )
    answered = PlanOpAnswer.model_validate(
        {
            "op": "install",
            "plan_id": "p1",
            "steps": [
                {
                    "step_id": "tell",
                    "kind": "effect",
                    "at": at(1).isoformat(),
                    "command": notice.model_dump(),
                },
                {
                    "step_id": "ecg",
                    "kind": "effect",
                    "at": at(1).isoformat(),
                    "command": ECG.model_dump(),
                },
            ],
        }
    )
    op, unmet = validate_op(answered, manifests, now=NOW, ids=ids(), space=SPACE)
    assert op is not None
    assert [step.step_id for step in op.steps] == ["ecg"]
    assert "reads only space `me`" in (unmet[0].note or "")
    assert unmet[0].ref == "plan.p1.tell"
    op, unmet = validate_op(answered, manifests, now=NOW, ids=ids(), space="me")
    assert op is not None
    assert [step.step_id for step in op.steps] == ["tell", "ecg"]
    assert unmet == ()


def test_apply_ops_installs_amends_and_stops_against_state() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        install_op = PlanOp(op="install", plan_id="p1", about=("s1",), steps=(_effect(at=at(2)),))
        result = await apply_ops(state, SPACE, [install_op], decision_id=DECISION, now=NOW)
        assert [plan.version for plan in result.plans] == [1]
        assert result.plans[0].installed_by == DECISION
        await seed(state, SPACE, result.deltas)
        # An install of an existing plan amends it; a stop ends it.
        again = PlanOp(op="install", plan_id="p1", steps=(_effect("ecg2", at=at(3)),))
        result = await apply_ops(state, SPACE, [again], decision_id="d2", now=at(1))
        assert result.plans[0].version == 2
        assert result.notes
        await seed(state, SPACE, result.deltas)
        result = await apply_ops(
            state, SPACE, [PlanOp(op="stop", plan_id="p1")], decision_id="d3", now=at(2)
        )
        assert result.plans[0].status == "stopped"
        await seed(state, SPACE, result.deltas)
        assert (await load_plans(state, SPACE))["p1"].status == "stopped"
        assert await pending_timers(state, SPACE) == []
        # Unknown plans are unmet.
        result = await apply_ops(
            state,
            SPACE,
            [
                PlanOp(op="amend", plan_id="p1", steps=(_effect(at=at(5)),)),
                PlanOp(op="stop", plan_id="zz"),
            ],
            decision_id="d4",
            now=at(3),
        )
        assert result.deltas == ()
        assert [ref.note for ref in result.unmet] == [
            "amend: no active plan",
            "stop: no active plan",
        ]

    asyncio.run(scenario())


def test_wake_proposes_validated_plan_ops_and_effect_step_drafts() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(), shell_manifest()))
        await seed(state, SPACE, [entry_delta(entry("s1"))])
        answer = decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "ecg-watch",
                    "about": ["s1"],
                    "ends": at(72).isoformat(),
                    "steps": [
                        {
                            "step_id": "ecg",
                            "kind": "effect",
                            "every": "PT8H",
                            "command": ECG.model_dump(),
                        },
                        {
                            "step_id": "fly",
                            "kind": "effect",
                            "at": at(1).isoformat(),
                            "command": {"target": HEALTH, "type": "health.fly"},
                        },
                        {
                            "step_id": "look",
                            "kind": "review",
                            "at": at(48).isoformat(),
                            "question": "Normal again?",
                        },
                    ],
                }
            ]
        )
        agent = FakeAgent({"command.decide": answer}, clock=clock)
        core = commander(state, agent)
        proposal = await core.wake(SPACE, woke())
        (op,) = proposal.plans
        assert op.op == "install"
        assert op.plan_id == "ecg-watch"
        assert op.about == ("s1",)
        assert [step.step_id for step in op.steps] == ["ecg", "look"]
        assert [ref.ref for ref in proposal.basis if ref.kind == "unmet"] == ["plan.ecg-watch.fly"]
        assert [ref.ref for ref in proposal.basis if ref.kind == "memory"] == ["s1"]
        assert proposal.acts
        result = await apply_ops(state, SPACE, proposal.plans, decision_id="d1", now=NOW)
        (plan,) = result.plans
        assert plan.ends == at(72)
        timers = _timers(result.deltas)
        assert step_timer_id("ecg-watch", "ecg", at(8)) in timers
        assert step_timer_id("ecg-watch", "look", at(48)) in timers
        draft = core.effect_step(plan, plan.steps[0], at(8))
        assert (draft.target, draft.type, draft.args) == (HEALTH, RECORD_ECG, {"lead": "I"})
        assert draft.calibrated is False
        assert draft.about == ("s1",)
        assert draft.expires_at == at(8) + timedelta(hours=24)
        with pytest.raises(ValueError, match="no command"):
            core.effect_step(plan, plan.steps[1], at(48))
        nodes = proposal.nodes("d1", "update_state", caused_by="ev1", at=NOW, plans=result.plans)
        assert nodes[-1].node_id == "ecg-watch"
        assert nodes[-1].refs["version"] == "1"
        assert timer_key("x") == "scheduler/timers/x"

    asyncio.run(scenario())


def test_validate_op_rejects_ids_that_would_collide_in_timer_keys() -> None:
    """Timer ids join ``plan_id`` and ``step_id`` with ``:``; an id carrying one is refused."""
    colliding = PlanOpAnswer.model_validate(
        {
            "op": "install",
            "plan_id": "a:b",
            "steps": [
                {
                    "step_id": "c",
                    "kind": "effect",
                    "at": at(2).isoformat(),
                    "command": ECG.model_dump(),
                }
            ],
        }
    )
    op, unmet = validate_op(colliding, MANIFESTS, now=NOW, ids=ids(), space=None)
    assert op is None
    assert unmet[0].ref == "plan.install"
    assert "plan_id 'a:b'" in (unmet[0].note or "")
    bad_step = PlanOpAnswer.model_validate(
        {
            "op": "install",
            "plan_id": "a",
            "steps": [
                {
                    "step_id": "b:c",
                    "kind": "effect",
                    "at": at(2).isoformat(),
                    "command": ECG.model_dump(),
                },
                {
                    "step_id": "ok",
                    "kind": "effect",
                    "at": at(2).isoformat(),
                    "command": ECG.model_dump(),
                },
            ],
        }
    )
    op, unmet = validate_op(bad_step, MANIFESTS, now=NOW, ids=ids(), space=None)
    assert op is not None
    assert [step.step_id for step in op.steps] == ["ok"]
    assert unmet[0].ref == "plan.a.b:c"
    assert "step_id 'b:c'" in (unmet[0].note or "")


def test_validate_op_requires_the_space_the_plan_runs_in() -> None:
    """A caller that forgets ``space`` fails loudly instead of silently skipping the inbox
    check and failing open (#646)."""
    with pytest.raises(TypeError):
        validate_op(
            PlanOpAnswer(op="stop", plan_id="p9"),
            MANIFESTS,
            now=NOW,
            ids=ids(),
        )  # type: ignore[call-arg]  # the missing space is exactly what this test asserts
