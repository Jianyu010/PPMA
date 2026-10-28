"""The mission review reads what the app said became of the mission's effects (#774, #1810).

A report's claim about the app is checked against the app's own event, attributed to the effect
the dispatch proposed. The app confirming does not change the verdict; silence inside the window
is noted and is not a failure; the app reporting the item gone holds the outcome for the
Commander. Nothing here asks a model.
"""

import asyncio
from datetime import timedelta

import pytest

from ppma.core import effects
from ppma.core.decisions import CommandDraft
from ppma.core.workers import MessageKind
from ppma.core.workers.review import EffectReport, Verdict, judge, reported
from ppma.hyper_agent.ports.harness import DispatchOutcome
from tests.core.workers import helpers as h


def _effect() -> effects.Effect:
    draft = CommandDraft(
        target="notes",
        type="notes.add_block",
        args={"text": "deadline?"},
        confidence=0.8,
        calibrated=True,
        rationale="the mission reported a gap",
    )
    return effects.issued("cmd-1", draft, proposed_by=("d1",), now=h.NOW)


def _answered(*, removal: bool = False, event_id: str = "e1") -> effects.Effect:
    made = effects.answered(_effect(), {"id": "blk-1"})
    got = effects.verdict(
        made,
        app="notes",
        item_id="blk-1",
        removal=removal,
        event_id=event_id,
        at=h.NOW + timedelta(hours=1),
    )
    assert got is not None
    return got


def _report(said: str | None, effect: effects.Effect | None = None) -> EffectReport:
    return EffectReport(effect or _effect(), said)  # type: ignore[arg-type]


def test_a_confirmed_effect_is_stated_and_the_report_is_still_accepted() -> None:
    review = judge(
        h.result("d1"),
        skipped=None,
        changed=("c1",),
        reports=(_report(effects.CONFIRMED, _answered()),),
    )
    assert review.verdict is Verdict.ACCEPTED
    assert review.own_failure is False
    assert "confirms" in review.why
    assert "blk-1" in review.why
    # What the app said is on the record beside the Core's own reading of the report.
    assert "committed changes to c1" in review.why


def test_a_contradicted_effect_holds_the_outcome_and_names_the_apps_record() -> None:
    review = judge(
        h.result("d1"),
        skipped=None,
        changed=("c1",),
        reports=(_report(effects.CONTRADICTED, _answered(removal=True)),),
    )
    assert review.verdict is Verdict.HELD
    # The Core did commit the change; the app's record is what is in doubt, so it is not the
    # mission's own failure and does not count for topic drift.
    assert review.own_failure is False
    assert "notes" in review.why
    assert "blk-1" in review.why
    assert "gone" in review.why
    assert "accepted" not in review.why


def test_silence_beyond_the_window_is_noted_and_is_not_a_failure() -> None:
    review = judge(
        h.result("d1"),
        skipped=None,
        changed=("c1",),
        reports=(_report(effects.UNCONFIRMED),),
    )
    assert review.verdict is Verdict.ACCEPTED
    assert review.own_failure is False
    assert "reported nothing" in review.why
    assert "not a failure" in review.why


def test_no_effect_verdict_leaves_the_review_exactly_as_it_was() -> None:
    result = h.result("d1")
    assert judge(result, skipped=None, changed=("c1",)).why == "committed changes to c1"
    # An effect whose window is still open is a question, not an answer: nothing is said.
    assert (
        judge(result, skipped=None, changed=("c1",), reports=(_report(None),)).why
        == "committed changes to c1"
    )


def test_a_rejected_report_stays_rejected_though_its_effect_was_confirmed() -> None:
    review = judge(
        h.result("d1", outcome=DispatchOutcome.FAILED),
        skipped=None,
        changed=(),
        reports=(_report(effects.CONFIRMED, _answered()),),
    )
    assert review.verdict is Verdict.REJECTED
    assert review.own_failure is True


def test_a_contradiction_holds_an_accepted_outcome_never_upgrades_a_rejection() -> None:
    # A failed mission whose item the app later reports gone is still the mission's failure: the
    # app's record is heard beside it, but holding it would read as "its change committed" and
    # would let the failed mission's handoff note through (#1849 F1).
    review = judge(
        h.result("d1", outcome=DispatchOutcome.FAILED),
        skipped=None,
        changed=(),
        reports=(_report(effects.CONTRADICTED, _answered(removal=True)),),
    )
    assert review.verdict is Verdict.REJECTED
    assert review.own_failure is True
    assert "gone" in review.why
    assert "ended failed" in review.why


def test_the_apps_answer_is_appended_to_the_mission_it_answers() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        assert await h.review(state, "d1") is not None
        before = await h.worker(state)
        after = reported(
            before,
            dispatch_id="d1",
            reports=(_report(effects.CONTRADICTED, _answered(removal=True)),),
        )
        assert after is not None
        assert after.transcript[: len(before.transcript)] == before.transcript, "append only"
        added = after.transcript[len(before.transcript) :]
        assert [message.kind for message in added] == [MessageKind.VERDICT]
        assert "held" in added[0].text
        assert "blk-1" in added[0].text
        # A mission still running nothing, and nothing new said, appends nothing.
        assert reported(before, dispatch_id="d1", reports=(_report(None),)) is None

    asyncio.run(scenario())


def test_a_report_for_another_dispatch_is_not_this_missions() -> None:
    """Only the effects of the mission being reviewed are read (#1810 scope)."""

    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        assert await h.review(state, "d1") is not None
        before = await h.worker(state)
        elsewhere = _effect().model_copy(update={"proposed_by": ("d9",)})
        assert (
            reported(
                before,
                dispatch_id="d1",
                reports=(_report(effects.CONFIRMED, elsewhere),),
            )
            is None
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("said", [effects.CONFIRMED, effects.UNCONFIRMED])
def test_only_a_contradiction_holds_the_outcome(said: str) -> None:
    review = judge(h.result("d1"), skipped=None, changed=("c1",), reports=(_report(said),))
    assert review.verdict is not Verdict.HELD
