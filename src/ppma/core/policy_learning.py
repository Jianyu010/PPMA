"""Deterministic execution-policy learning (ADR-0045 point 2).

Calibration estimates correctness; this learner controls how much risk a tool may take.
Only explicit judgements relax it. Auto execution alone is never positive evidence.
Records and requests are returned as deltas; the facade commits them atomically.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from ppma.core.decisions import Delta
from ppma.core.records import policy_key
from ppma.storage.ports.read import StateReader
from ppma_contracts.manifest import PolicyEntry, PolicyOrigin, ToolDecl, ToolEffect

PREFIX = "policy_learning/"
OPTIONS = ("Undo", "Keep asking", "Keep change")


def tool_key(app: str, tool: str) -> str:
    return f"{PREFIX}tools/{quote(app, safe='')}/{quote(tool, safe='')}"


def floor(tool: ToolDecl) -> float:
    if tool.effect == ToolEffect.CREATE:
        return 0.5
    if tool.effect == ToolEffect.UPDATE and tool.reversible:
        return 0.6
    return 0.75


@dataclass(frozen=True)
class Update:
    app: str
    before: PolicyEntry
    after: PolicyEntry
    reason: str


@dataclass(frozen=True)
class Learned:
    deltas: tuple[Delta, ...] = ()
    update: Update | None = None


async def learn(
    state: StateReader,
    space: str,
    *,
    app: str,
    tool: ToolDecl,
    command_id: str,
    path: str,
    status: str,
    wrong_auto: bool,
    now: datetime,
    issued_at: str = "",
) -> Learned:
    """One judgement, or a correction explicitly linked to an auto command.

    Wrong-auto markers are permanent per command, so several correction/undo events
    and restart replay cannot tighten a tool twice. The last ten asked judgements are
    bounded; auto history records execution order, not correction arrival order.
    """
    if tool.effect in (ToolEffect.NONE, ToolEffect.SEND) or tool.requires_confirmation:
        return Learned()
    key = tool_key(app, tool.name)
    record = await state.get(space, key)
    data: dict[str, Any] = dict(record.value) if record is not None else {}
    mirror = await state.get(space, policy_key(app, tool.name))
    policy = PolicyEntry.model_validate(mirror.value) if mirror else PolicyEntry.from_tool(tool)
    autos = [dict(item) for item in data.get("autos", [])]
    asks = [dict(item) for item in data.get("asks", [])]
    marker = f"{PREFIX}wrong/{command_id}"
    deltas: list[Delta] = []
    threshold, always_ask = policy.threshold, policy.always_ask
    reason = ""
    if wrong_auto:
        if path != "auto" or await state.get(space, marker) is not None:
            return Learned()
        deltas.append(Delta(marker, {"app": app, "tool": tool.name}))
        position = next(
            (index for index, item in enumerate(autos) if item["id"] == command_id), None
        )
        if position is not None:
            autos[position]["wrong"] = True
        if not policy.pinned:
            threshold = max(policy.threshold, min(0.95, round(policy.threshold + 0.1, 10)))
            always_ask = always_ask or (
                position is not None
                and (
                    (position > 0 and autos[position - 1]["wrong"])
                    or (position + 1 < len(autos) and autos[position + 1]["wrong"])
                )
            )
            reason = "a correction or undo of an automatically executed command"
    elif path == "auto" and status == "executed":
        if any(item["id"] == command_id for item in autos):
            return Learned()
        autos.append({"id": command_id, "wrong": False, "issued_at": issued_at})
        autos.sort(key=lambda item: (item.get("issued_at", ""), item["id"]))
    elif path == "asked" and status in {"executed", "modified", "rejected", "dismissed", "failed"}:
        judged_key = f"{PREFIX}judged/{command_id}"
        if await state.get(space, judged_key) is not None:
            return Learned()
        deltas.append(Delta(judged_key, {"app": app, "tool": tool.name}))
        asks.append({"id": command_id, "ok": status == "executed"})
        asks = asks[-10:]
        last = data.get("lowered_at")
        cooled = last is None or now - datetime.fromisoformat(last) >= timedelta(days=7)
        if (
            not policy.pinned
            and (mirror is None or not mirror.value.get("request_id"))
            and len(asks) == 10
            and sum(item["ok"] for item in asks) >= 9
            and cooled
        ):
            threshold = min(policy.threshold, max(floor(tool), round(policy.threshold - 0.05, 10)))
            reason = "at least nine of the last ten judged asks were executed as issued"
            if threshold < policy.threshold:
                data["lowered_at"] = now.isoformat()
    else:
        return Learned()
    data.update(autos=autos[-20:], asks=asks)
    deltas.append(Delta(key, data))
    if threshold == policy.threshold and always_ask == policy.always_ask:
        return Learned(tuple(deltas))
    after = policy.model_copy(
        update={"threshold": threshold, "always_ask": always_ask, "origin": PolicyOrigin.LEARNED}
    )
    return Learned(tuple(deltas), Update(app, policy, after, reason))
