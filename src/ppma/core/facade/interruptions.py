"""Owner pins and atomic, restart-safe banner allowances through the Committer (#1105)."""

import asyncio
from collections.abc import Callable
from datetime import datetime, tzinfo
from typing import Any

from ppma.core import interruptions as policy
from ppma.core import proactivity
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
                basis=(BasisRef("owner", "interruptions"),),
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
                basis=(BasisRef("event", event_id),),
                deltas=deltas,
                expected_version=version,
            )

        current = await self._commit.state.get(space, policy.SETTING)
        if current is None or current.value.get("detected_seq", -1) < seq:
            await self._commit.apply(space, build, trigger=f"interruptions:detect:{event_id}")

    async def release(self, space: str) -> dict[str, Any]:
        """Reserve ready items in feed order, atomically with the local day's count.

        Only stored commands are considered. No caller-supplied text, time, id or severity
        can bypass the policy. User-request answers are separate feed items, never candidates.
        Candidates are the ordinary feed window plus items already held or reserved, so an
        install's older history takes no slot and is never announced again.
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
            listed = {str(item["id"]) for item in items}
            reserved = {
                row.key.removeprefix(policy.RECEIPTS): row.value
                for row in await self._commit.state.list(space, prefix=policy.RECEIPTS)
            }
            pending = {
                row.key.removeprefix(PENDING): row.value
                for row in await self._commit.state.list(space, prefix=PENDING)
            }
            # Held and already-reserved items may be older than the feed window. Look only
            # those up, never every historical command: old news must not take today's slots.
            for id_ in set(pending) | set(reserved):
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
                raw = by_id[id_][0]
                expires = instant(raw.get("expires_at"))
                expired = expires is not None and expires <= now
                if expired or (item["kind"] == "question" and item["status"] != "pending"):
                    continue
                active.add(id_)
                if id_ in reserved:
                    # Existing allowance may be retried, but never wakes someone during quiet
                    # hours just because the original HTTP response was lost.
                    if (
                        not quiet
                        and setting["cap"] > 0
                        and _reserved_on(reserved[id_], zone, setting["day"])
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
            result = {"ready": ready, "held": held, "items": ready_items}
            return decision(
                self._ids(),
                rationale="release interruptions within the owner's budget",
                basis=(BasisRef("setting", policy.SETTING),),
                deltas=deltas,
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


def _reserved_on(value: Any, zone: tzinfo, day: str) -> bool:
    """Whether a receipt's instant falls on the owner's local ``day`` (tolerates bad records)."""
    at = instant(value.get("reserved_at"))
    return at is not None and at.astimezone(zone).date().isoformat() == day
