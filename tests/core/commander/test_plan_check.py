"""``plan_check``: the gaps between plans and what they are about, and their markers (#909)."""

from datetime import UTC, datetime, timedelta

from ppma.core.commander.plan_check import (
    MAX_GAPS,
    Gap,
    addressed,
    due,
    find_gaps,
    marker_key,
)
from ppma.core.commander.plans import Plan, Step, StepCommand
from ppma.core.commander.work import WorkRecord
from ppma.core.decisions import CommandDraft, Delta
from ppma.core.surface.entry import (
    Claim,
    Entry,
    Lifecycle,
    Origin,
    Tier,
    Times,
)
from tests.core.commander.helpers import DECISION, NOW, work_delta

FRIDAY = datetime(2026, 10, 23, 18, 0, tzinfo=UTC)
TUESDAY = datetime(2026, 10, 20, 18, 0, tzinfo=UTC)
REMIND = StepCommand(target="notes", type="notes.add_block", args={})


def commitment(
    entry_id: str,
    text: str = "Call mum on Tuesday evening",
    *,
    origin: Origin = Origin.USER,
    until: datetime | None = TUESDAY,
    defaulted: bool = False,
    changed: datetime | None = None,
    retired: bool = False,
    replaced_by: str | None = None,
) -> Entry:
    """A user-stated commitment due Tuesday, last changed when the plan was set."""
    changed = changed if changed is not None else NOW
    return Entry(
        entry_id=entry_id,
        category="commitment",
        claim=Claim(text=text),
        origin=origin,
        confidence=1.0 if origin is Origin.USER else 0.8,
        tier=Tier.SITUATION,
        until=until,
        until_default=defaulted,
        lifecycle=Lifecycle(
            state="retired" if retired else "active",
            replaced_by=replaced_by,
            reason="replaced" if retired else None,
        ),
        times=Times(first_seen=NOW, last_seen=NOW, last_changed=changed),
    )


def reminder(
    plan_id: str = "r1",
    *,
    about: tuple[str, ...] = ("e1",),
    updated_at: datetime | None = None,
    at: datetime = TUESDAY,
    version: int = 1,
    status: str = "active",
) -> Plan:
    """An active one-step plan about ``about``, updated when it was set."""
    return Plan(
        plan_id=plan_id,
        version=version,
        about=about,
        steps=(Step(step_id="s1", kind="effect", at=at, command=REMIND),),
        status=status,
        installed_by=DECISION,
        installed_at=NOW,
        updated_at=updated_at if updated_at is not None else NOW,
    )


def _work(*records: WorkRecord) -> dict[str, WorkRecord]:
    return {record.id: record for record in records}


def _record(delta: Delta) -> WorkRecord:
    """A work record from a helper delta's value."""
    assert delta.value is not None
    return WorkRecord.model_validate(delta.value)


def test_a_retired_entry_behind_an_active_plan_is_stale() -> None:
    entries = {
        "e1": commitment("e1", retired=True, replaced_by="e2"),
        "e2": commitment("e2", "Call mum on Friday evening instead", until=FRIDAY),
    }
    gaps = find_gaps(entries, {"r1": reminder()}, {}, scope=("e1",), now=NOW)
    (gap,) = gaps
    assert gap.kind == "stale"
    assert (gap.entry_id, gap.plan_id) == ("e1", "r1")
    assert gap.key == "stale:r1:e1"
    assert gap.stamp == f"{NOW.isoformat()}|v1"
    assert "replaced by e2" in gap.line
    assert "r1" in gap.line
    assert "e1" in gap.line


def test_an_entry_that_changed_after_the_plan_was_set_is_stale() -> None:
    later = NOW + timedelta(hours=1)
    entries = {
        "e1": commitment("e1", "Call mum on Friday evening instead", until=FRIDAY, changed=later)
    }
    gaps = find_gaps(entries, {"r1": reminder()}, {}, scope=("e1",), now=NOW)
    (gap,) = gaps
    assert gap.kind == "stale"
    assert "changed after the plan was set" in gap.line


def test_a_reinforcement_that_only_moved_last_seen_is_no_gap() -> None:
    seen = NOW + timedelta(hours=1)
    entries = {
        "e1": commitment("e1", changed=NOW).model_copy(
            update={"times": Times(first_seen=NOW, last_seen=seen, last_changed=NOW)}
        )
    }
    assert find_gaps(entries, {"r1": reminder()}, {}, scope=("e1",), now=NOW) == ()


def test_a_plan_step_after_the_entrys_until_is_stale() -> None:
    entries = {"e1": commitment("e1", until=TUESDAY)}
    plan = reminder(at=FRIDAY)  # fires after the commitment ends
    gaps = find_gaps(entries, {"r1": plan}, {}, scope=("e1",), now=NOW)
    (gap,) = gaps
    assert gap.kind == "stale"
    assert "before the plan's next step" in gap.line
    assert gap.stamp == f"{NOW.isoformat()}|v1"


def test_an_until_the_core_defaulted_is_never_a_deadline_the_user_stated() -> None:
    """#1279 review F1, F2: the Core's default is attention, not a date — so it neither uncovers
    a commitment nor makes a plan about it stale for ending too soon."""
    entries = {"e1": commitment("e1", until=TUESDAY, defaulted=True)}
    assert find_gaps(entries, {}, {}, scope=("e1",), now=NOW) == ()
    late = reminder(at=FRIDAY)  # fires after the Core's default
    assert find_gaps(entries, {"r1": late}, {}, scope=("e1",), now=NOW) == ()
    stated = {"e1": commitment("e1", until=TUESDAY)}
    assert find_gaps(stated, {"r1": late}, {}, scope=("e1",), now=NOW), "a stated end still counts"


def test_a_user_commitment_with_no_plan_and_no_command_is_uncovered() -> None:
    entries = {"e1": commitment("e1")}
    gaps = find_gaps(entries, {}, {}, scope=("e1",), now=NOW)
    (gap,) = gaps
    assert gap.kind == "uncovered"
    assert (gap.entry_id, gap.plan_id) == ("e1", None)
    assert gap.key == "uncovered:e1"
    assert gap.stamp == NOW.isoformat()
    assert "no plan and no command keeping it" in gap.line


def test_a_commitment_with_a_plan_about_it_is_covered() -> None:
    entries = {"e1": commitment("e1")}
    assert find_gaps(entries, {"r1": reminder()}, {}, scope=("e1",), now=NOW) == ()


def test_a_commitment_with_only_an_open_question_about_it_is_uncovered() -> None:
    entries = {"e1": commitment("e1")}
    ask = _record(work_delta("w1", about=("e1",), type_="ui.ask", title="When?"))
    gaps = find_gaps(entries, {}, _work(ask), scope=("e1",), now=NOW)
    (gap,) = gaps
    assert gap.kind == "uncovered"


def test_a_commitment_with_an_open_command_about_it_is_covered() -> None:
    entries = {"e1": commitment("e1")}
    command = _record(work_delta("w1", about=("e1",), type_="notes.add_block"))
    assert find_gaps(entries, {}, _work(command), scope=("e1",), now=NOW) == ()
    settled = command.model_copy(update={"status": "settled"})
    assert find_gaps(entries, {}, _work(settled), scope=("e1",), now=NOW)


def test_an_app_commitment_or_a_passed_one_or_out_of_scope_is_not_uncovered() -> None:
    entries = {
        "e1": commitment("e1", origin=Origin.APP),
        "e2": commitment("e2", until=NOW - timedelta(hours=1)),
        "e3": commitment("e3"),
    }
    assert find_gaps(entries, {}, {}, scope=("e1", "e2"), now=NOW) == ()
    (gap,) = find_gaps(entries, {}, {}, scope=("e3",), now=NOW)
    assert gap.key == "uncovered:e3"


def test_a_missing_entry_behind_an_active_plan_is_stale() -> None:
    gaps = find_gaps({}, {"r1": reminder()}, {}, scope=("e1",), now=NOW)
    (gap,) = gaps
    assert gap.kind == "stale"
    assert "is missing" in gap.line
    assert gap.stamp == "missing|v1"


def test_a_stopped_plan_or_one_with_no_next_step_is_never_stale() -> None:
    entries = {"e1": commitment("e1", retired=True)}
    stopped = reminder(status="stopped")
    fired = reminder(at=NOW - timedelta(hours=1))  # the one shot is past
    assert find_gaps(entries, {"r1": stopped, "r2": fired}, {}, scope=("e1",), now=NOW) == ()


def test_gaps_are_sorted_and_the_due_ones_capped_after_the_answered_are_left_out() -> None:
    """#971 review F1: the cap counts only the gaps still due, so the ones past it are shown once
    those before it are answered."""
    entries = {f"e{i}": commitment(f"e{i}", until=TUESDAY) for i in range(MAX_GAPS + 2)}
    plans = {f"r{i}": reminder(f"r{i}", about=(f"e{i}",), at=FRIDAY) for i in range(MAX_GAPS + 2)}
    gaps = find_gaps(entries, plans, {}, scope=tuple(entries), now=NOW + timedelta(hours=1))
    assert len(gaps) == MAX_GAPS + 2
    assert [gap.key for gap in gaps] == sorted(gap.key for gap in gaps)
    first = due(gaps, {})
    assert first == gaps[:MAX_GAPS]
    answered = {marker_key(gap): {"stamp": gap.stamp, "resolved": True} for gap in first}
    assert due(gaps, answered) == gaps[MAX_GAPS:]


def test_addressed_stale_by_touching_the_plan_or_its_entry() -> None:
    gap = Gap("stale", "e1", "r1", "stale:r1:e1", "s", "line")
    assert addressed(gap, (reminder("r1"),), ())
    assert addressed(gap, (reminder("other", about=("e1",)),), ())
    assert not addressed(gap, (reminder("other", about=("e9",)),), ())


def test_addressed_uncovered_by_a_plan_or_a_non_ui_command() -> None:
    gap = Gap("uncovered", "e1", None, "uncovered:e1", "s", "line")
    assert addressed(gap, (reminder("r1", about=("e1",)),), ())
    ask = CommandDraft(
        target="notes", type="ui.ask", args={}, confidence=0.5, calibrated=False, rationale=""
    )
    effect = CommandDraft(
        target="notes",
        type="notes.add_block",
        args={},
        confidence=0.5,
        calibrated=False,
        rationale="",
        about=("e1",),
    )
    assert not addressed(gap, (), (ask,))
    assert addressed(gap, (), (effect,))


def test_a_resolved_marker_with_the_same_stamp_ends_the_matter() -> None:
    gap = Gap("uncovered", "e1", None, "uncovered:e1", "s1", "line")
    markers = {marker_key(gap): {"stamp": "s1", "resolved": True, "at": NOW.isoformat()}}
    assert due((gap,), markers) == ()
    rewoken = {marker_key(gap): {"stamp": "s1", "rewoken": True, "at": NOW.isoformat()}}
    assert due((gap,), rewoken) == (gap,), "the plan_check wake still sees it once"


def test_a_changed_stamp_is_due_again() -> None:
    gap = Gap("uncovered", "e1", None, "uncovered:e1", "s2", "line")
    markers = {marker_key(gap): {"stamp": "s1", "resolved": True, "at": NOW.isoformat()}}
    assert due((gap,), markers) == (gap,)
    assert due((gap,), {}) == (gap,)
