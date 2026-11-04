"""Owner pins and atomic, restart-safe banner allowances through the Committer (#1105)."""

import asyncio
from collections.abc import Callable
from datetime import datetime, tzinfo
from typing import Any

from ppma.core import interruptions as policy
from ppma.core import proactivity
from ppma.core.asking import Cost
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.facade.zones import Zones
from ppma.core.feed import feed_items, instant

PENDING = "interruptions/pending/"


class Interruptions:
    """Reserve each command once; held items remain visible and answerable in the feed.

    The desktop's five-second poll is the release timer. Pending records carry the next due
    instant, and each poll re-evaluates policy and deadlines, so restart/zone/pin changes never
    depend on an in-memory wait. Allowances are conservative: a failed OS display still consumes
    its reservation, and polling retries never consume a second slot for the same command.
    """

    def __init__(self, commit: Commit, zones: Zones, *, ids: Callable[[], str]) -> None:
        self._commit, self._zones, self._ids = commit, zones, ids
        self._locks: dict[str, asyncio.Lock] = {}

    async def get(self, space: str, *, at: datetime | None = None) -> dict[str, Any]:
        """The resolved setting and today's reserved count in the owner's zone."""
        state = self._commit.state
        record = await state.get(space, policy.SETTING)
        level = await proactivity.load(state, space)
        setting = policy.resolve(record.value if record else None, level.name)
        zone = await self._zones.get(space)
        today = (at or self._commit.clock()).astimezone(zone.info()).date().isoformat()
        used = sum(
            _reserved_on(row.value, zone.info(), today)
            for row in await state.list(space, prefix=policy.RECEIPTS)
        )
        return {**setting, "zone": zone.zone, "used": used, "day": today}

    async def pin(self, space: str, setting: policy.OwnerSetting) -> dict[str, Any]:
        """An owner action changes pins; detected hours are retained."""

        async def build(version: int) -> ActivationDecision:
            old = await self._commit.state.get(space, policy.SETTING)
            value = {**(old.value if old else {}), **setting.model_dump(mode="json")}
            value["set_at"] = self._commit.clock().isoformat()
            return decision(
                self._ids(),
                rationale="the owner pinned the interruption budget",
                basis=(BasisRef("owner", "interruptions"), Cost().basis()),
                deltas=(Delta(key=policy.SETTING, value=value),),
                expected_version=version,
            )

        await self._commit.apply(space, build, trigger="interruptions:owner")
        return await self.get(space)

    async def detect(self, space: str, hours: policy.QuietHours, event_id: str, seq: int) -> None:
        """Record an app-reported sleep/wake interval, never touching either owner pin."""

        async def build(version: int) -> ActivationDecision:
            old = await self._commit.state.get(space, policy.SETTING)
            value = dict(old.value if old else {})
            deltas = (
                ()
                if value.get("detected_seq", -1) >= seq
                else (
                    Delta(
                        key=policy.SETTING,
                        value={
                            **value,
                            "detected_quiet_hours": hours.model_dump(),
                            "detected_from": event_id,
                            "detected_seq": seq,
                        },
                    ),
                )
            )

            return decision(
                self._ids(),
                rationale="an app reported its sleep/wake pattern",
                basis=(BasisRef("event", event_id), Cost().basis()),
                deltas=deltas,
                expected_version=version,
            )

        current = await self._commit.state.get(space, policy.SETTING)
        if current is None or current.value.get("detected_seq", -1) < seq:
            await self._commit.apply(space, build, trigger=f"interruptions:detect:{event_id}")

    async def release(self, space: str, *, needs: policy.Needs | None = None) -> dict[str, Any]:
        """Reserve ready items in feed order, atomically with the local day's count.

        Only stored commands are considered, plus whatever ``needs`` reports (#2232). No
        caller-supplied text, time, id or severity can bypass the policy. User-request answers
        are separate feed items, never candidates. Candidates are the ordinary feed window plus
        items already held or reserved, so an install's older history takes no slot and is never
        announced again. ``items`` are the display candidates; ``waiting`` the still-open
        questions the desktop must keep in view even while they are held (quiet hours, or a
        reservation from an earlier local day).
        """
        result: dict[str, Any] = {}

        async def build(version: int) -> ActivationDecision:
            nonlocal result
            now = self._commit.clock()
            setting = await self.get(space, at=now)
            zone = (await self._zones.get(space)).info()
            quiet = policy.is_quiet(now, zone, setting["quiet_hours"])
            commands = await self._commit.state.list(space, prefix="commands/")
            by_id = {
                str(row.value.get("command_id")): (row.value, row.updated_at) for row in commands
            }
            labels = {
                row.key.removeprefix("calibration/labels/"): row.value
                for row in await self._commit.state.list(space, prefix="calibration/labels/")
            }
            items = feed_items([(row.value, row.updated_at) for row in commands], labels, {}, now)
            items.extend(await _asked(needs, space))
            listed = {str(item["id"]) for item in items}
            reserved = {
                row.key.removeprefix(policy.RECEIPTS): row.value
                for row in await self._commit.state.list(space, prefix=policy.RECEIPTS)
            }
            pending = {
                row.key.removeprefix(PENDING): row.value
                for row in await self._commit.state.list(space, prefix=PENDING)
            }
            today = {
                id_: value
                for id_, value in reserved.items()
                if _reserved_on(value, zone, setting["day"])
            }
            # A prior-day receipt is never replayed, and once its command has left the feed
            # window it can neither be retried nor offered again: drop it instead of rebuilding
            # it on every poll, so the store stays bounded by the window and today's budget.
            pruned = [
                Delta(key=f"{policy.RECEIPTS}{id_}", value=None)
                for id_ in reserved
                if id_ not in today and id_ not in listed and id_ not in pending
            ]
            # Held and already-reserved items may be older than the feed window. Look only
            # those up, never every historical command: old news must not take today's slots.
            for id_ in set(pending) | set(today):
                if id_ in listed or id_ not in by_id:
                    continue
                value, updated_at = by_id[id_]
                items.extend(feed_items([(value, updated_at)], labels, {}, now, limit=None))
                listed.add(id_)
            items.sort(key=lambda item: (item["created_at"], item["id"]))
            used = setting["used"]
            ready: list[str] = []
            ready_items: list[dict[str, Any]] = []
            held: dict[str, str] = {}
            deltas: list[Delta] = []
            active: set[str] = set()
            due_at: dict[bool, datetime] = {}
            for item in items:
                id_ = str(item["id"])
                command = by_id.get(id_)
                # A command carries its deadline in its record; a foreign item carries its own,
                # if it has one at all (a publication waiting for the owner does not expire).
                expires = instant(
                    command[0].get("expires_at") if command is not None else item.get("expires_at")
                )
                expired = expires is not None and expires <= now
                if expired or (item["kind"] == "question" and item["status"] != "pending"):
                    continue
                active.add(id_)
                if id_ in reserved:
                    # An allowance is taken once and a retry never takes another slot. A question
                    # still open from an earlier local day is offered again, so *Ask me later* and
                    # a window left open survive midnight; a notice never is.
                    if (
                        not quiet
                        and setting["cap"] > 0
                        and (id_ in today or item["kind"] == "question")
                    ):
                        ready.append(id_)
                        ready_items.append(item)
                    continue
                capped = used >= setting["cap"]
                if quiet or capped:
                    if capped not in due_at:
                        due_at[capped] = policy.next_allowed(
                            now, zone, setting["quiet_hours"], capped=capped
                        )
                    value = {"not_before": due_at[capped].isoformat()}
                    held[id_] = value["not_before"]
                    if pending.get(id_) != value:
                        deltas.append(Delta(key=f"{PENDING}{id_}", value=value))
                    continue
                ready.append(id_)
                ready_items.append(item)
                used += 1
                deltas.append(
                    Delta(
                        key=f"{policy.RECEIPTS}{id_}",
                        value={
                            "day": setting["day"],
                            "reserved_at": now.isoformat(),
                        },
                    )
                )
            for id_ in pending:
                if id_ not in active or id_ in ready:
                    deltas.append(Delta(key=f"{PENDING}{id_}", value=None))
            ready_ids = set(ready)
            # A still-open question is returned even while the budget holds it: the desktop
            # keeps its window (and *Ask me later*) instead of reading the gap as an answer.
            waiting = [
                item
                for item in items
                if item["kind"] == "question"
                and item["status"] == "pending"
                and str(item["id"]) not in ready_ids
            ]
            result = {
                "ready": ready,
                "held": held,
                "items": ready_items,
                "waiting": waiting,
            }
            return decision(
                self._ids(),
                rationale="release interruptions within the owner's budget",
                basis=(BasisRef("setting", policy.SETTING), Cost().basis()),
                deltas=(*pruned, *deltas),
                expected_version=version,
            )

        async with self._locks.setdefault(space, asyncio.Lock()):
            # Idle polls write no decisions. Commit.apply rebuilds under contention, so
            # concurrent processes cannot both take the last slot; an unchanged version reuses
            # this build instead of reading every record a second time.
            initial = await build(await self._commit.state.version(space))
            if initial.deltas:
                await self._commit.apply(
                    space, build, trigger="interruptions:release", initial=initial
                )
        return result


_SHAPE = frozenset({"id", "created_at", "kind", "status"})
"""The keys the release loop reads from any item, command or foreign one (review F2)."""


async def _asked(needs: policy.Needs | None, space: str) -> list[dict[str, Any]]:
    """The items a source reports as asking the owner for something (#2232).

    A source is a convenience, never a dependency of the release timer: an install with none, or
    a source that cannot answer, releases exactly the commands it released before. What it answers
    is checked before the budget reads it (reviews F2, F4): the loop below indexes ``created_at``,
    ``kind`` and ``status`` and sorts on the first two as strings, so an item without them, one
    whose ``id`` or ``created_at`` is not text, and anything that is not a mapping are dropped
    here. Materialising the answer inside the guard also covers a source that returns ``None`` or
    an iterator that raises while it is drained — either would otherwise leave ``release()``, and
    ``/poll`` with it, instead of costing only the items that source could not vouch for.
    """
    if needs is None:
        return []
    try:
        reported = list(await needs(space))
    except Exception:  # an announcement must never stop the budget
        return []
    return [
        item
        for item in reported
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and item["id"]
        and isinstance(item.get("created_at"), str)
        and item.keys() >= _SHAPE
    ]


def _reserved_on(value: Any, zone: tzinfo, day: str) -> bool:
    """Whether a receipt's instant falls on the owner's local ``day`` (tolerates bad records)."""
    at = instant(value.get("reserved_at"))
    return at is not None and at.astimezone(zone).date().isoformat() == day
