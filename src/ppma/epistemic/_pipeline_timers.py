"""Propose committed timer completion, attention crossings and silence bookkeeping."""

from collections.abc import Callable
from datetime import timedelta

from ppma.epistemic._pipeline_pending import appended, pending_entries
from ppma.epistemic.decisions import ActivationDecision, BasisRef, DecisionKind, Delta
from ppma.epistemic.records import label_delta
from ppma.epistemic.triggers import TimerTrigger
from ppma.memory.hub import Hub
from ppma.memory.surface import maintain_surface
from ppma.memory.surface_types import AttentionTick, CommandSettled
from ppma.persistence.read import StateReader


async def scheduled(
    state: StateReader, trigger: TimerTrigger, ids: Callable[[], str]
) -> ActivationDecision:
    decision_id = ids()
    version = await state.version(trigger.space)
    key = str(trigger.payload["timer_key"])
    record = await state.get(trigger.space, key)
    if (
        record is None
        or record.version != trigger.payload.get("timer_version")
        or record.value.get("status") != "pending"
    ):
        return ActivationDecision(decision_id, DecisionKind.NOOP, "Stale scheduled timer")
    deltas = [
        Delta(
            key,
            {**record.value, "status": "completed", "fired_at": trigger.fired_at.isoformat()},
        )
    ]
    hub_id = trigger.payload.get("hub_id")
    if hub_id:
        hub = await state.get(trigger.space, f"surface/hubs/{hub_id}")
        if hub and (
            trigger.payload.get("kind") == "hub_action"
            or hub.value.get("crossing_generation") == trigger.payload.get("generation")
        ):
            reduced = maintain_surface(
                (Hub.model_validate(hub.value),),
                (AttentionTick(),),
                at=trigger.fired_at,
            )
            deltas.append(Delta(hub.key, reduced.hubs[0].model_dump(mode="json")))
            for intent in reduced.timer_intents:
                timer_id = f"surface:{intent.hub_id}:{intent.kind}"
                deltas.append(
                    Delta(
                        f"scheduler/timers/{timer_id}",
                        {
                            "timer_id": timer_id,
                            "due_at": (intent.crossing_at + timedelta(microseconds=1)).isoformat(),
                            "status": "pending",
                            "payload": {
                                "kind": "surface_crossing",
                                "hub_id": intent.hub_id,
                                "generation": intent.generation,
                                "crossing": intent.kind.value,
                            },
                        },
                    )
                )
    surfaced = [delta.key for delta in deltas if delta.key.startswith("surface/hubs/")]
    if trigger.payload.get("kind") == "hub_action":
        surfaced.insert(0, key)
    if surfaced:
        cause = {"kind": "timer", "timer_id": trigger.timer_id, "hub_id": hub_id}
        entries = await pending_entries(state, trigger.space)
        deltas.append(appended(entries, f"timer:{trigger.timer_id}", cause, surfaced))
    return ActivationDecision(
        decision_id,
        DecisionKind.UPDATE_STATE,
        "Scheduled surface review is due",
        basis=(BasisRef("timer", trigger.timer_id),),
        deltas=tuple({delta.key: delta for delta in deltas}.values()),
        expected_version=version,
    )


async def expiry(
    state: StateReader, trigger: TimerTrigger, ids: Callable[[], str]
) -> ActivationDecision:
    decision_id = ids()
    version = await state.version(trigger.space)
    command_id = str(trigger.payload["command_id"])
    if await state.get(trigger.space, f"calibration/labels/{command_id}") is not None:
        return ActivationDecision(decision_id, DecisionKind.NOOP, "Outcome already recorded")
    deltas = [label_delta(command_id, status="no_outcome", path="none", outcome_id="")]
    command = await state.get(trigger.space, f"commands/{command_id}")
    if command is not None and command.value.get("hub_id"):
        hub_record = await state.get(trigger.space, f"surface/hubs/{command.value['hub_id']}")
        if hub_record is not None:
            hub = Hub.model_validate(hub_record.value)
            reduction = maintain_surface(
                (hub,),
                (CommandSettled(command_id=command_id, status="no_outcome"),),
                at=trigger.fired_at,
            )
            deltas.append(Delta(hub_record.key, reduction.hubs[0].model_dump(mode="json")))
    return ActivationDecision(
        decision_id,
        DecisionKind.UPDATE_STATE,
        "App silence: no outcome by the command's deadline",
        basis=(BasisRef("timer", trigger.timer_id),),
        deltas=tuple(deltas),
        expected_version=version,
    )
