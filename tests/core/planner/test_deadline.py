"""The deadline planner (#1946): what a notice asks for, and which block answers it.

Pure functions only: one notice becomes either a "waiting on the date" state or a settled
deadline, one settled deadline yields one bounded read window, and one read's free windows yield
one block that ends before the deadline. Nothing here asks a model or touches a calendar.
"""

from datetime import UTC, datetime, timedelta

from ppma.core.planner import deadline as planner

NOW = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)


def _payload(**fields: object) -> dict[str, object]:
    return {
        "thread_id": "t1",
        "task": "essay",
        "course": "CS 101",
        "work": "gmail://t/t1",
        **fields,
    }


def _due(at: datetime | None, **fields: object) -> dict[str, object]:
    return {"at": at.isoformat() if at is not None else None, **fields}


def test_a_payload_that_is_not_an_assignment_is_left_alone() -> None:
    assert planner.plan_of({}) is None
    assert planner.plan_of({"thread_id": "t1"}) is None


def test_an_unresolved_deadline_waits_on_the_date_with_its_reason() -> None:
    planned = planner.plan_of(_payload(due=_due(None), ambiguous={"reason": "conflicting"}))
    assert isinstance(planned, planner.Waiting)
    assert planned.reason == "conflicting"
    assert planned.task == "essay"


def test_an_unresolved_deadline_without_a_reason_still_waits() -> None:
    planned = planner.plan_of(_payload(due=None, ambiguous=None))
    assert isinstance(planned, planner.Waiting)
    assert planned.reason == "no_settled_date"


def test_a_time_without_a_zone_is_not_a_deadline() -> None:
    planned = planner.plan_of(_payload(due={"at": "2026-11-05T12:00:00", "text": "Nov 5"}))
    assert isinstance(planned, planner.Waiting)


def test_a_settled_deadline_names_the_one_it_replaced() -> None:
    due = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    earlier = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
    planned = planner.plan_of(
        _payload(due=_due(due), previous_due=earlier.isoformat(), change="changed")
    )
    assert isinstance(planned, planner.Deadline)
    assert (planned.due, planned.previous_due, planned.course) == (due, earlier, "CS 101")
    assert planned.moved


def test_a_first_report_and_a_repeat_are_not_moves() -> None:
    due = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    first = planner.plan_of(_payload(due=_due(due)))
    repeat = planner.plan_of(_payload(due=_due(due), previous_due=due.isoformat()))
    assert isinstance(first, planner.Deadline)
    assert isinstance(repeat, planner.Deadline)
    assert not first.moved
    assert not repeat.moved


def test_one_assignment_keeps_one_key_across_restatements() -> None:
    first = planner.key_of(_payload(task="Essay"))
    assert first == planner.key_of(_payload(task=" essay "))
    assert first != planner.key_of({**_payload(task="Essay"), "thread_id": "t2"})


def test_the_window_ends_at_the_deadline_and_starts_after_the_lead() -> None:
    due = NOW + timedelta(days=2)
    deadline = planner.Deadline("k", "essay", None, "", due, None)
    span = planner.window(deadline, NOW)
    assert span is not None
    assert span == (NOW + planner.LEAD, due)


def test_the_window_never_starts_before_the_horizon() -> None:
    due = NOW + timedelta(days=30)
    deadline = planner.Deadline("k", "essay", None, "", due, None)
    span = planner.window(deadline, NOW)
    assert span is not None
    start, end = span
    assert (start, end) == (due - planner.HORIZON, due)
    assert end - start <= planner.MAX_WINDOW
    assert end - start >= planner.BLOCK


def test_a_deadline_too_close_or_past_has_no_window() -> None:
    for due in (NOW + timedelta(minutes=20), NOW - timedelta(days=1)):
        assert planner.window(planner.Deadline("k", "essay", None, "", due, None), NOW) is None


def test_the_first_free_window_that_fits_is_chosen() -> None:
    deadline = NOW + timedelta(days=2)
    free = [
        {
            "start": (NOW + timedelta(hours=12)).isoformat(),
            "end": (NOW + timedelta(hours=15)).isoformat(),
        },
    ]
    slot = planner.choose(free, not_before=NOW + planner.LEAD, deadline=deadline)
    assert slot is not None
    assert slot.start == NOW + timedelta(hours=12)
    assert slot.end - slot.start == planner.BLOCK


def test_a_window_shorter_than_one_block_is_skipped() -> None:
    deadline = NOW + timedelta(days=2)
    free = [
        {
            "start": (NOW + timedelta(hours=1)).isoformat(),
            "end": (NOW + timedelta(hours=1, minutes=30)).isoformat(),
        },
        {
            "start": (NOW + timedelta(hours=3)).isoformat(),
            "end": (NOW + timedelta(hours=4)).isoformat(),
        },
    ]
    slot = planner.choose(free, not_before=NOW + planner.LEAD, deadline=deadline)
    assert slot is not None
    assert slot.start == NOW + timedelta(hours=3)


def test_a_free_window_is_clipped_to_the_lead_and_never_past_the_deadline() -> None:
    deadline = NOW + timedelta(hours=2, minutes=10)
    free = [{"start": NOW.isoformat(), "end": (NOW + timedelta(hours=3)).isoformat()}]
    slot = planner.choose(free, not_before=NOW + planner.LEAD, deadline=deadline)
    assert slot is not None
    assert slot.start == NOW + planner.LEAD
    assert slot.end <= deadline


def test_no_free_window_is_used_when_none_ends_by_the_deadline() -> None:
    deadline = NOW + timedelta(minutes=50)
    free = [
        {
            "start": (NOW + timedelta(hours=2)).isoformat(),
            "end": (NOW + timedelta(hours=4)).isoformat(),
        }
    ]
    assert planner.choose(free, not_before=NOW + planner.LEAD, deadline=deadline) is None
    assert planner.choose(None, not_before=NOW, deadline=deadline) is None


def test_the_title_names_the_assignment_and_the_new_deadline() -> None:
    due = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    assert planner.title(planner.Deadline("k", "essay", "CS 101", "", due, None)) == (
        "Study CS 101: essay (due 2026-11-05)"
    )
    assert planner.title(planner.Deadline("k", "essay", None, "", due, None)) == (
        "Study essay (due 2026-11-05)"
    )


def test_the_rationale_names_the_previous_deadline_and_the_conflicts_avoided() -> None:
    earlier = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
    due = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    deadline = planner.Deadline("k", "essay", "CS 101", "", due, earlier)
    slot = planner.Slot(start=NOW + timedelta(hours=1), end=NOW + timedelta(hours=2))
    detail = planner.rationale(deadline, slot, 2)
    assert "2026-11-05T12:00:00+00:00" in detail
    assert "moved from 2026-11-12T12:00:00+00:00" in detail
    assert "2 busy windows avoided" in detail
    assert "1 busy window avoided" in planner.rationale(deadline, slot, 1)
    assert "avoided" not in planner.rationale(deadline, slot, 0)
