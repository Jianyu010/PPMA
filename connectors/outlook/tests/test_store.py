"""The store contract: window filtering, PPMA-space guards and command markers, on the fake."""

from datetime import UTC, datetime, timedelta

import pytest

from ppma_outlook.store import (
    FAKE_PPMA_CALENDAR_ID,
    FAKE_PPMA_LIST,
    Event,
    FakeStore,
    ListInfo,
    NotFound,
    NotPpmaItem,
    Store,
    Task,
    check_report,
    ppma_only,
)

H = timedelta(hours=1)


def fixed_clock() -> datetime:
    """The fixed instant the store stamps completions with in these tests."""
    return datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def user_event(item_id: str = "u1", start_in: timedelta = H, calendar: str = "Home") -> Event:
    return Event(
        item_id,
        "Dentist",
        datetime(2026, 10, 20, 10, 0, tzinfo=UTC) + start_in,
        datetime(2026, 10, 20, 10, 0, tzinfo=UTC) + start_in + H,
        False,
        calendar,
    )


def window() -> tuple[datetime, datetime]:
    return datetime(2026, 10, 20, 9, 0, tzinfo=UTC), datetime(2026, 10, 20, 18, 0, tzinfo=UTC)


@pytest.mark.anyio
async def test_events_return_only_what_overlaps_the_window() -> None:
    inside = user_event()
    before = Event(
        "past",
        "Gone",
        datetime(2026, 10, 19, 9, tzinfo=UTC),
        datetime(2026, 10, 19, 10, tzinfo=UTC),
        False,
        "Home",
    )
    store = FakeStore(events=[inside, before])
    start, end = window()
    assert [e.id for e in await store.events(start, end)] == [inside.id]


@pytest.mark.anyio
async def test_tasks_keep_open_ones_and_recently_completed_only() -> None:
    clock = fixed_clock
    store = FakeStore(
        tasks=[
            Task("open", "Call mum", "Home", list_id="l1"),
            Task(
                "freshly-done",
                "Call dad",
                "Home",
                completed=True,
                completed_at=datetime(2026, 10, 20, 8, tzinfo=UTC),
                list_id="l1",
            ),
            Task(
                "old-done",
                "Call them",
                "Home",
                completed=True,
                completed_at=datetime(2026, 9, 1, 8, tzinfo=UTC),
                list_id="l1",
            ),
        ],
        clock=clock,
    )
    since = datetime(2026, 10, 20, 6, 0, tzinfo=UTC)
    assert {t.id for t in await store.tasks(since)} == {"open", "freshly-done"}


@pytest.mark.anyio
async def test_a_task_is_addressed_by_its_list() -> None:
    store = FakeStore(tasks=[Task("t1", "Call mum", "Home", list_id="l1")])
    assert await store.task("t1", "l1") is not None
    assert await store.task("t1", "other") is None


def test_the_guard_admits_only_ppmas_own_items() -> None:
    mine = Event(
        "p1",
        "Focus",
        datetime(2026, 10, 20, 9, tzinfo=UTC),
        datetime(2026, 10, 20, 10, tzinfo=UTC),
        False,
        "PPMA",
        ppma=True,
    )
    assert ppma_only(mine) is mine
    with pytest.raises(NotPpmaItem):
        ppma_only(user_event())
    with pytest.raises(NotFound):
        ppma_only(None)


@pytest.mark.anyio
async def test_add_event_creates_in_the_ppma_calendar_and_stamps_its_command() -> None:
    store = FakeStore()
    start, end = window()
    created = await store.add_event("Focus", start, end, None, "CMD")
    assert (created.calendar, created.ppma, created.calendar_id) == (
        "PPMA",
        True,
        FAKE_PPMA_CALENDAR_ID,
    )
    assert await store.find_event_by_command("CMD") == created
    assert await store.find_event_by_command("OTHER") is None


@pytest.mark.anyio
async def test_move_event_touches_only_the_ppma_calendar() -> None:
    store = FakeStore(events=[user_event()])
    start, end = window()
    with pytest.raises(NotPpmaItem):
        await store.move_event("u1", start, end)
    with pytest.raises(NotFound):
        await store.move_event("gone", start, end)
    created = await store.add_event("Focus", start, end, None, "CMD")
    moved = await store.move_event(created.id, start + H, end + H)
    assert (moved.start, moved.end) == (start + H, end + H)


@pytest.mark.anyio
async def test_remove_event_touches_only_the_ppma_calendar() -> None:
    store = FakeStore(events=[user_event()])
    with pytest.raises(NotPpmaItem):
        await store.remove_event("u1")
    with pytest.raises(NotFound):
        await store.remove_event("gone")
    created = await store.add_event("Focus", *window(), None, "CMD")
    await store.remove_event(created.id)
    assert await store.event(created.id) is None


@pytest.mark.anyio
async def test_task_writes_stay_inside_the_ppma_list() -> None:
    clock = fixed_clock
    store = FakeStore(clock=clock, lists=[ListInfo("l1", "Home")])
    created = await store.add_task("Call mum", None, "CMD")
    assert (created.list, created.ppma, created.list_id) == ("PPMA", True, FAKE_PPMA_LIST.id)
    assert await store.find_task_by_command("CMD") == created
    theirs = Task("theirs", "Call dad", "Home", list_id="l1")
    store.task_items["theirs"] = theirs  # the user's side is edited directly
    with pytest.raises(NotFound):  # not PPMA's own list: not addressable
        await store.complete_task("theirs")
    done = await store.complete_task(created.id)
    assert (done.completed, done.completed_at) == (True, clock())
    with pytest.raises(NotFound):
        await store.remove_task("theirs")
    await store.remove_task(created.id)
    assert await store.task(created.id, FAKE_PPMA_LIST.id) is None


def test_check_report_counts_lists_and_tasks() -> None:
    lists = [ListInfo("l1", "Home"), FAKE_PPMA_LIST]
    tasks = [
        Task("open", "Call mum", "Home", list_id="l1"),
        Task("done", "Call dad", "PPMA", completed=True, ppma=True, list_id=FAKE_PPMA_LIST.id),
    ]
    report = check_report(
        access="fake",
        calendars=2,
        events=5,
        lists=lists,
        tasks=tasks,
        ppma_calendar=True,
        ppma_list=True,
    )
    assert report == {
        "access": "fake",
        "calendars": 2,
        "events_in_window": 5,
        "task_lists": 2,
        "open_tasks": 1,
        "completed_tasks_since_start": 1,
        "tasks_per_list": {
            "l1": {"title": "Home", "tasks": 1, "open": 1, "completed": 0},
            FAKE_PPMA_LIST.id: {"title": "PPMA", "tasks": 1, "open": 0, "completed": 1},
        },
        "ppma_calendar_exists": True,
        "ppma_list_exists": True,
    }


def test_check_report_admits_what_it_may_not_see() -> None:
    report = check_report(
        access="limited",
        calendars=None,
        events=None,
        lists=None,
        tasks=None,
        ppma_calendar=None,
        ppma_list=None,
    )
    assert report["access"] == "limited"
    assert report["tasks_per_list"] is None


def test_the_fake_satisfies_the_store_protocol() -> None:
    store: Store = FakeStore()
    assert store is not None
