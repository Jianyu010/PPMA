"""A publication that waits for the owner is announced, within the owner's budget (#2232).

The release timer used to see commands only, so a delivery that waits for a person — a withheld
publication, a refused activation — could never be announced. The Core now takes a source of
"items that ask the owner for something"; these tests drive that seam and the route that wires it,
with a fake clock and no network.
"""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.api.app import create_app
from ppma.api.auth import DevTokenAuth
from ppma.api.inbox import Inbox
from ppma.api.interruptions import interruptions_router
from ppma.api.local import LOCAL_SPACE
from ppma.common.delivery import PromotionReceipt, PromotionRequest
from ppma.core.delivery import PromotionState
from ppma.core.interruptions import Needs, OwnerSetting
from ppma.runtime.outbound import OutboundDelivery
from ppma.storage.adapters.memory import InMemoryFileStore
from tests.api import helpers
from tests.api.delivery_kit import Committer, DraftTarget, delivered, seed
from tests.runtime.helpers import build_runtime

SPACE = "me"
WAITING = "delivery.01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"


@dataclass
class Clock:
    """A test-owned UTC clock; no sleeps and no live providers."""

    now: datetime = datetime(2026, 11, 1, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def waiting_item(**fields: Any) -> dict[str, Any]:
    """The item ``InboxDelivery`` reports for a publication that waits for the owner."""
    item: dict[str, Any] = {
        "id": WAITING,
        "kind": "notification",
        "app": "inbox",
        "tool": "inbox.deliver_mission",
        "created_at": "2026-11-01T11:00:00+00:00",
        "status": "pending",
        "severity": "warning",
        "title": "Publication waiting for you",
        "body": "https://github.com/owner/repo/pull/7",
        "promotion": "pending",
    }
    return item | fields


def source(*items: Any) -> Needs:
    """A needs-source answering with ``items`` (anything, so a malformed one can be tested)."""

    async def needs(_space: str) -> list[dict[str, Any]]:
        return list(items)

    return needs


@pytest.mark.anyio
async def test_a_waiting_publication_is_released_within_the_budget(tmp_path: Path) -> None:
    built = build_runtime(tmp_path, clock=Clock())
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE, OwnerSetting(pinned_quiet_hours={"start": "00:00", "end": "00:00"})
    )

    released = await built.core.release_interruptions(SPACE, needs=source(waiting_item()))

    assert released["ready"] == [WAITING]
    assert [item["id"] for item in released["items"]] == [WAITING]
    # One reservation for the item, taken once: a poll that repeats it never takes another slot.
    again = await built.core.release_interruptions(SPACE, needs=source(waiting_item()))
    assert again["ready"] == [WAITING]
    assert (await built.core.interruption_budget(SPACE))["used"] == 1


@pytest.mark.anyio
async def test_the_daily_cap_holds_the_second_one(tmp_path: Path) -> None:
    built = build_runtime(tmp_path, clock=Clock())
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE,
        OwnerSetting(pinned_cap=1, pinned_quiet_hours={"start": "00:00", "end": "00:00"}),
    )
    second = WAITING[:-1] + "5"

    released = await built.core.release_interruptions(
        SPACE, needs=source(waiting_item(), waiting_item(id=second))
    )

    assert released["ready"] == [WAITING]
    assert list(released["held"]) == [second]
    assert (await built.core.interruption_budget(SPACE))["used"] == 1


@pytest.mark.anyio
async def test_yesterdays_slot_is_not_replayed_today(tmp_path: Path) -> None:
    # A publication is news once: the reservation outlives the local day, and unlike a question,
    # *Ask me later* is not a thing an announcement source can ask for (#2232).
    clock = Clock()
    built = build_runtime(tmp_path, clock=clock)
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE, OwnerSetting(pinned_quiet_hours={"start": "00:00", "end": "00:00"})
    )
    assert (await built.core.release_interruptions(SPACE, needs=source(waiting_item())))[
        "ready"
    ] == [WAITING]

    clock.now += timedelta(days=1)

    again = await built.core.release_interruptions(SPACE, needs=source(waiting_item()))
    assert again["ready"] == []
    assert again["held"] == {}
    assert (await built.core.interruption_budget(SPACE))["used"] == 0


@pytest.mark.anyio
async def test_quiet_hours_hold_it_without_spending_a_slot(tmp_path: Path) -> None:
    built = build_runtime(tmp_path, clock=Clock(datetime(2026, 11, 1, 23, tzinfo=UTC)))
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE, OwnerSetting(pinned_quiet_hours={"start": "22:00", "end": "07:00"})
    )

    released = await built.core.release_interruptions(SPACE, needs=source(waiting_item()))

    assert released["ready"] == []
    assert WAITING in released["held"]
    assert (await built.core.interruption_budget(SPACE))["used"] == 0


@pytest.mark.anyio
async def test_an_item_past_its_own_deadline_is_not_announced(tmp_path: Path) -> None:
    built = build_runtime(tmp_path, clock=Clock())
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE, OwnerSetting(pinned_quiet_hours={"start": "00:00", "end": "00:00"})
    )

    released = await built.core.release_interruptions(
        SPACE, needs=source(waiting_item(expires_at="2026-11-01T11:30:00+00:00"))
    )

    assert released["ready"] == []
    assert WAITING not in released["held"]


@pytest.mark.anyio
async def test_a_source_that_fails_changes_nothing(tmp_path: Path) -> None:
    built = build_runtime(tmp_path, clock=Clock())
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE, OwnerSetting(pinned_quiet_hours={"start": "00:00", "end": "00:00"})
    )

    async def broken(_space: str) -> list[dict[str, Any]]:
        raise RuntimeError("the delivery store is unreadable")

    assert await built.core.release_interruptions(SPACE, needs=broken) == {
        "ready": [],
        "held": {},
        "items": [],
        "waiting": [],
    }
    assert (await built.core.interruption_budget(SPACE))["used"] == 0


@pytest.mark.anyio
async def test_a_malformed_item_does_not_silence_the_others(tmp_path: Path) -> None:
    # Review F2: the port is open to sources that do not build a whole Feed item, so what a source
    # reports is checked before the budget reads it; one bad item must not fail every poll.
    built = build_runtime(tmp_path, clock=Clock())
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE, OwnerSetting(pinned_quiet_hours={"start": "00:00", "end": "00:00"})
    )
    broken = {"id": "delivery.note", "title": "no kind, no status"}  # what a lax source returns

    released = await built.core.release_interruptions(
        SPACE, needs=source(broken, waiting_item(), "not a mapping")
    )

    assert released["ready"] == [WAITING]
    assert [item["id"] for item in released["items"]] == [WAITING]


@pytest.mark.anyio
async def test_a_source_that_answers_nothing_usable_changes_nothing(tmp_path: Path) -> None:
    # Review F4: the guard covers materialising the answer — a source returning ``None``, or one
    # whose items raise while they are drained, costs its items and nothing else — and what the
    # loop sorts and compares has to be the text the Feed writes, not whatever a source sent.
    built = build_runtime(tmp_path, clock=Clock())
    await built.core.pin_timezone(SPACE, "UTC")
    await built.core.pin_interruptions(
        SPACE, OwnerSetting(pinned_quiet_hours={"start": "00:00", "end": "00:00"})
    )

    async def nothing(_space: str) -> Any:
        return None

    async def raising(_space: str) -> Any:
        async def items() -> Any:
            yield waiting_item()
            raise RuntimeError("the store closed mid-read")

        return items()

    assert (await built.core.release_interruptions(SPACE, needs=nothing))["ready"] == []
    assert (await built.core.release_interruptions(SPACE, needs=raising))["ready"] == []

    released = await built.core.release_interruptions(
        SPACE, needs=source(waiting_item(created_at=20261101), waiting_item(id=7), waiting_item())
    )

    assert released["ready"] == [WAITING]
    assert (await built.core.interruption_budget(SPACE))["used"] == 1


@pytest.mark.anyio
async def test_a_publication_being_activated_is_not_announced(tmp_path: Path) -> None:
    # Review F3: under ``auto`` the record is committed ``pending`` before the target is called,
    # so for the length of that call a publication nobody waits on reads like one that waits for
    # the owner. The lock the promotion takes is what tells them apart.
    started, finish = asyncio.Event(), asyncio.Event()

    class Slow(DraftTarget):
        async def promote(self, request: PromotionRequest) -> PromotionReceipt:
            started.set()
            await finish.wait()
            return await super().promote(request)

    built = build_runtime(tmp_path, clock=Clock())
    outbound = OutboundDelivery(
        built.state, InMemoryFileStore(), Committer(built.state), {"github": Slow()}, clock=Clock()
    )
    built.runtime.outbound = outbound
    delivery = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
    await seed(built.state, delivered(delivery, promotion=PromotionState.PENDING))
    waiting = Inbox(built.core, built.runtime, built.views).deliveries.waiting

    assert [item["id"] for item in await waiting(LOCAL_SPACE)] == [f"delivery.{delivery}"]
    activating = asyncio.create_task(outbound.promote(LOCAL_SPACE, delivery))
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert await waiting(LOCAL_SPACE) == [], "PPMA is activating it; nobody is waiting"
    finally:
        finish.set()
        assert (await activating).promotion is PromotionState.PROMOTED
    assert await waiting(LOCAL_SPACE) == [], "settled publications ask for nothing"


@pytest.mark.anyio
async def test_a_snapshot_read_before_the_activation_is_rechecked(tmp_path: Path) -> None:
    # Review F5: `recent()` hands back a snapshot taken before a promotion committed — its cache
    # is popped only by the service's own commits — so `waiting()` confirms each candidate
    # against the stored record before calling it a request for the owner.
    built = build_runtime(tmp_path, clock=Clock())
    outbound = OutboundDelivery(
        built.state,
        InMemoryFileStore(),
        Committer(built.state),
        {"github": DraftTarget()},
        clock=Clock(),
    )
    built.runtime.outbound = outbound
    delivery = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
    await seed(built.state, delivered(delivery, promotion=PromotionState.PENDING))
    waiting = Inbox(built.core, built.runtime, built.views).deliveries.waiting

    (original,) = await outbound.recent(LOCAL_SPACE)
    assert original.promotion is PromotionState.PENDING, "the snapshot a poll would still hold"
    await seed(built.state, delivered(delivery, promotion=PromotionState.PROMOTED))

    assert await waiting(LOCAL_SPACE) == [], "settled between the snapshot and the answer"


@pytest.mark.anyio
async def test_a_held_publication_older_than_the_feed_window_is_still_reported(
    tmp_path: Path,
) -> None:
    # Review F6: the Feed's newest twenty is a display window, not the set of things asking for
    # the owner. A proposal held through quiet hours or a full day's budget must keep being
    # reported, or the release timer prunes its hold and it is never announced at all.
    built = build_runtime(tmp_path, clock=Clock())
    outbound = OutboundDelivery(
        built.state,
        InMemoryFileStore(),
        Committer(built.state),
        {"github": DraftTarget()},
        clock=Clock(),
    )
    built.runtime.outbound = outbound
    held = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
    await seed(
        built.state,
        delivered(held, promotion=PromotionState.PENDING),
        *(
            delivered(held[:-2] + f"{minute:02d}", promotion=PromotionState.PROMOTED, minute=minute)
            for minute in range(1, 21)
        ),
    )

    assert held not in {record.delivery_id for record in await outbound.recent(LOCAL_SPACE)}
    reported = await Inbox(built.core, built.runtime, built.views).deliveries.waiting(LOCAL_SPACE)
    assert [item["id"] for item in reported] == [f"delivery.{held}"]


@pytest.mark.anyio
async def test_the_poll_announces_it_until_the_owner_acts(tmp_path: Path) -> None:
    # End to end through the route with a real delivery record: the surface that holds deliveries
    # reports the one that waits, and the Core's own budget decides whether it is announced.
    clock = Clock()
    built = build_runtime(tmp_path, clock=clock)
    outbound = OutboundDelivery(
        built.state,
        InMemoryFileStore(),
        Committer(built.state),
        {"github": DraftTarget()},
        clock=clock,
    )
    built.runtime.outbound = outbound
    await built.core.pin_timezone(LOCAL_SPACE, "UTC")
    await built.core.pin_interruptions(
        LOCAL_SPACE, OwnerSetting(pinned_quiet_hours={"start": "00:00", "end": "00:00"})
    )
    delivery = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
    await seed(built.state, delivered(delivery, promotion=PromotionState.PENDING))
    inbox = Inbox(built.core, built.runtime, built.views)
    app = create_app(built.runtime, built.views, built.core, auth=DevTokenAuth())
    app.include_router(interruptions_router([], inbox=inbox))

    async def poll() -> list[tuple[object, object, object]]:
        response = await helpers.request(app, "POST", "/_local/interruptions/poll")
        return [(item["id"], item["status"], item["interruption"]) for item in response.json()]

    assert await poll() == [(f"delivery.{delivery}", "pending", "ready")]
    assert (await built.core.interruption_budget(LOCAL_SPACE))["used"] == 1
    # The owner activates it: a settled publication stops asking, and takes no new slot.
    assert (await outbound.promote(LOCAL_SPACE, delivery)).promotion is PromotionState.PROMOTED
    assert await poll() == []
    assert (await built.core.interruption_budget(LOCAL_SPACE))["used"] == 1
