"""Deterministic removal of stale activity from the rendered surface."""

from datetime import datetime, timedelta

from ppma.core.ingestor.shrink import shrink
from ppma.core.ingestor.surfaces import Surfaces, Thresholds
from ppma.core.surface import primitives as prim
from ppma.core.surface.entry import (
    Entry,
    Hold,
    Lifecycle,
    Link,
    LinkKind,
    Origin,
    Tier,
    Times,
)
from ppma.core.surface.render import OpenWorkItem
from tests.core.ingestor.helpers import EVENT, at, entry


def _last_seen(item: Entry, when: datetime) -> Entry:
    times = Times(first_seen=at(-24 * 50), last_seen=when, last_changed=when)
    return item.model_copy(update={"times": times})


def test_only_unlinked_unheld_old_episodes_leave_the_surface() -> None:
    now = at(0)
    stale = _last_seen(entry("stale", category="episode"), now - timedelta(days=40))
    recent = _last_seen(entry("recent", category="episode"), now - timedelta(days=10))
    referenced = _last_seen(entry("referenced", category="episode"), now - timedelta(days=40))
    in_time = _last_seen(
        entry("in-time", category="episode", until=now + timedelta(days=10)),
        now - timedelta(days=40),
    )
    outgoing = _last_seen(entry("outgoing", category="episode"), now - timedelta(days=40))
    outgoing = outgoing.model_copy(update={"links": (Link(kind=LinkKind.ABOUT, to="recent"),)})
    inbound = entry("inbound", tier=Tier.PROFILE).model_copy(
        update={"links": (Link(kind=LinkKind.ABOUT, to="referenced"),)}
    )
    work = "code://github/o/r/issues/held"
    held = _last_seen(
        entry("held", category="episode", origin=Origin.APP, source_app="code"),
        now - timedelta(days=40),
    ).model_copy(
        update={
            "hold": Hold(
                work=work,
                holder="other",
                who="someone",
                event_id=EVENT,
                held_since=now - timedelta(days=40),
            )
        }
    )
    app_owned = _last_seen(
        entry("app-owned", category="episode", origin=Origin.APP, source_app="code"),
        now - timedelta(days=40),
    )
    open_work_entry = _last_seen(entry("open-work", category="episode"), now - timedelta(days=40))
    open_work_item = OpenWorkItem(
        kind="dispatch",
        id="dispatch-1",
        title="Review the issue",
        status="open",
        since=now,
    )
    surfaces = Surfaces(
        {
            item.entry_id: item
            for item in (
                stale,
                recent,
                referenced,
                in_time,
                outgoing,
                inbound,
                held,
                app_owned,
                open_work_entry,
            )
        },
        {"open-work": [open_work_item]},
        Thresholds({}, 0.5),
    )
    actor = prim.Actor(event_id=EVENT, at=now, source_app=None, user=False, core=True)

    rationale = shrink(surfaces, actor, now=now)

    assert rationale
    assert "1 stale episode" in rationale[0]
    assert not surfaces.entries["stale"].active
    assert all(
        surfaces.entries[entry_id].active
        for entry_id in (
            "recent",
            "referenced",
            "in-time",
            "outgoing",
            "inbound",
            "held",
            "app-owned",
            "open-work",
        )
    )


def test_a_link_to_an_entry_that_already_left_does_not_pin_an_episode() -> None:
    """#1279 review F1: history is not a live relationship."""
    now = at(0)
    gone = _last_seen(entry("gone", category="episode"), now - timedelta(days=60))
    gone = gone.model_copy(
        update={"lifecycle": Lifecycle(state="retired", reason="an earlier trim")}
    )
    stale = _last_seen(entry("stale", category="episode"), now - timedelta(days=40))
    stale = stale.model_copy(update={"links": (Link(kind=LinkKind.ABOUT, to="gone"),)})
    surfaces = Surfaces({"gone": gone, "stale": stale}, {}, Thresholds({}, 0.5))
    actor = prim.Actor(event_id=EVENT, at=now, source_app=None, user=False, core=True)

    rationale = shrink(surfaces, actor, now=now)

    assert "1 stale episode" in rationale[0]
    assert not surfaces.entries["stale"].active


def test_an_episode_kept_by_an_overdue_situation_leaves_in_the_same_pass() -> None:
    """#1279 review F3: the reference set is taken after the overdue situations left."""
    now = at(0)
    released = _last_seen(entry("released", category="episode"), now - timedelta(days=40))
    overdue = _last_seen(
        entry("overdue", category="episode", until=now - timedelta(days=1)),
        now - timedelta(days=40),
    ).model_copy(update={"links": (Link(kind=LinkKind.ABOUT, to="released"),)})
    surfaces = Surfaces({"released": released, "overdue": overdue}, {}, Thresholds({}, 0.5))
    actor = prim.Actor(event_id=EVENT, at=now, source_app=None, user=False, core=True)

    rationale = shrink(surfaces, actor, now=now)

    assert "1 overdue situation and 1 stale episode" in rationale[0]
    assert not surfaces.entries["overdue"].active
    assert not surfaces.entries["released"].active
