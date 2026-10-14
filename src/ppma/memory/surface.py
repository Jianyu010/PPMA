"""The surface reducer: hubs, attention and the proposed surface diff (ADR-0018, ADR-0019 §4).

``maintain_surface`` reads memory *changes* (never memory itself) and the current hubs, and returns
new hubs, the applied surface operations and timer intents. It is pure: no Runtime, no I/O, no
memory mutation. Attention decay can retire attention (status) but never resolves a memory item.
"""

from collections.abc import Sequence
from datetime import datetime

from ppma.memory.categories import DEFAULT_REGISTRY, CategoryRegistry
from ppma.memory.hub import (
    Band,
    Hub,
    HubItemRole,
    HubStatus,
    SurfacePolicies,
    TimerIntent,
    TimerKind,
)
from ppma.memory.support import IdFactory, ViewDelta
from ppma.memory.surface_types import (
    Attach,
    AttentionSignal,
    Bump,
    CloseCommand,
    CommandOpened,
    CommandSettled,
    Detach,
    DispatchOpened,
    DispatchSettledChange,
    ItemDeltaChange,
    LinkDispatch,
    OpenCommand,
    ResolveHub,
    SetStatus,
    Spawn,
    SurfaceChange,
    SurfaceOperation,
    SurfaceReduction,
)
from ppma.memory.types import Provenance
from ppma_contracts.ids import new_ulid

DEFAULT_SURFACE_POLICIES = SurfacePolicies()
"""The default surface policy set; bootstrap injects its own."""


def _provenance(at: datetime) -> Provenance:
    return Provenance(at=at, actor="ppma.memory.surface")


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _find_hub(hubs: dict[str, Hub], delta: ViewDelta) -> Hub | None:
    for hub in hubs.values():
        for entry in hub.items:
            if entry.identity_key is not None and entry.identity_key == delta.identity_key:
                return hub
            if entry.item_id in delta.links:
                return hub
    return None


def _find_by_command(hubs: dict[str, Hub], command_id: str) -> Hub | None:
    return next((h for h in hubs.values() if command_id in h.open_command_ids), None)


def _find_by_dispatch(hubs: dict[str, Hub], dispatch_id: str) -> Hub | None:
    return next((h for h in hubs.values() if dispatch_id in h.dispatch_ids), None)


def _spawn_i0(delta: ViewDelta, spec_salience: float, policies: SurfacePolicies) -> float:
    bonus = policies.spawn.goal_bonus if delta.goal_linked else 0.0
    return _clamp(spec_salience * delta.confidence + bonus)


def _should_spawn(delta: ViewDelta, salience: float, policies: SurfacePolicies) -> bool:
    if delta.contested or delta.always_surface:
        return True
    return _spawn_i0(delta, salience, policies) >= policies.spawn.min_priority


def maintain_surface(
    hubs: Sequence[Hub],
    changes: Sequence[SurfaceChange],
    *,
    at: datetime,
    policies: SurfacePolicies = DEFAULT_SURFACE_POLICIES,
    categories: CategoryRegistry = DEFAULT_REGISTRY,
    ids: IdFactory = new_ulid,
    command_hub: str | None = None,
) -> SurfaceReduction:
    """Apply memory changes and bookkeeping to the surface; return hubs, diff and timer intents.

    ``command_hub`` is the hub recorded on the command that ``at`` settles an outcome for. An
    ``always_surface`` item carried by that outcome (the user's answer to an ask, PPMA#250) attaches
    to that hub instead of spawning a new one; a hub the command no longer names is ignored.
    """
    original: dict[str, Hub] = {hub.hub_id: hub for hub in hubs}
    work = dict(original)
    ops: list[SurfaceOperation] = []

    for change in changes:
        if isinstance(change, ItemDeltaChange):
            _apply_item_delta(work, change.delta, ops, at, policies, categories, ids, command_hub)
        elif isinstance(change, CommandOpened):
            work[change.hub_id] = work[change.hub_id].with_command(change.command_id)
            ops.append(OpenCommand(hub_id=change.hub_id, command_id=change.command_id))
        elif isinstance(change, CommandSettled):
            hub = _find_by_command(work, change.command_id)
            if hub is not None:
                updated = hub.without_command(change.command_id)
                work[hub.hub_id] = _maybe_resolve(updated, ops, change.status)
                ops.append(
                    CloseCommand(
                        hub_id=hub.hub_id, command_id=change.command_id, status=change.status
                    )
                )
        elif isinstance(change, DispatchOpened):
            work[change.hub_id] = work[change.hub_id].with_dispatch(change.dispatch_id)
            ops.append(LinkDispatch(hub_id=change.hub_id, dispatch_id=change.dispatch_id))
        elif isinstance(change, DispatchSettledChange):
            hub = _find_by_dispatch(work, change.dispatch_id)
            if hub is not None:
                updated = hub.without_dispatch(change.dispatch_id)
                work[hub.hub_id] = _maybe_resolve(updated, ops, "dispatch_settled")
        elif isinstance(change, AttentionSignal):
            hub = _find_by_command(work, change.command_id) or (
                work.get(change.hub_id) if change.hub_id else None
            )
            if hub is not None and change.effect in ("ignored", "dismissed"):
                work[hub.hub_id] = hub.with_bump(
                    policies.attention.bump_ignored_ask, at, policies.attention
                )
                ops.append(
                    Bump(hub_id=hub.hub_id, delta=policies.attention.bump_ignored_ask, at=at)
                )
        else:
            _tick(work, ops, at, policies)

    intents: list[TimerIntent] = []
    tick = any(change.kind == "attention_tick" for change in changes)
    for hub_id, hub in list(work.items()):
        if not tick and original.get(hub_id) == hub:
            continue
        recomputed = hub.with_crossings(at, policies.attention)
        work[hub_id] = recomputed
        crossing = recomputed.next_crossing_at
        if crossing is not None:
            kind = recomputed.crossing_kind(at, policies.attention) or TimerKind.BAND_DOWN
            intents.append(
                TimerIntent(
                    hub_id=hub_id,
                    kind=kind,
                    crossing_at=crossing,
                    generation=recomputed.crossing_generation,
                )
            )
        if recomputed.hold_until is not None and recomputed.hold_until > at:
            intents.append(
                TimerIntent(
                    hub_id=hub_id,
                    kind=TimerKind.HOLD_UNTIL,
                    crossing_at=recomputed.hold_until,
                    generation=recomputed.crossing_generation,
                )
            )

    return SurfaceReduction(
        hubs=tuple(work.values()), operations=tuple(ops), timer_intents=tuple(intents)
    )


def _apply_item_delta(
    work: dict[str, Hub],
    delta: ViewDelta,
    ops: list[SurfaceOperation],
    at: datetime,
    policies: SurfacePolicies,
    categories: CategoryRegistry,
    ids: IdFactory,
    command_hub: str | None = None,
) -> None:
    hub = _find_hub(work, delta)
    if hub is None and command_hub is not None and delta.always_surface:
        hub = work.get(command_hub)
    if delta.op == "retired":
        if hub is not None:
            detached = hub.without_item(delta.item_id)
            work[hub.hub_id] = _maybe_resolve(detached, ops, "item_retired")
            ops.append(Detach(hub_id=hub.hub_id, item_id=delta.item_id))
        return

    if hub is not None:
        if any(entry.item_id == delta.item_id for entry in hub.items):
            # Repeat support never bumps, but the hub must follow the item's current claim.
            work[hub.hub_id] = _refresh_attached(hub, delta)
            return
        role = HubItemRole.CONTESTED if delta.contested else HubItemRole.SUBJECT
        attached = hub.with_item(delta.item_id, role, identity_key=delta.identity_key)
        ops.append(
            Attach(
                hub_id=hub.hub_id,
                item_id=delta.item_id,
                role=role,
                identity_key=delta.identity_key,
            )
        )
        if delta.op == "added" and not delta.contested:
            attached = attached.with_bump(
                policies.attention.bump_new_evidence, at, policies.attention
            )
            ops.append(Bump(hub_id=hub.hub_id, delta=policies.attention.bump_new_evidence, at=at))
        work[hub.hub_id] = attached
        return

    spec = categories.get(delta.category)
    if not _should_spawn(delta, spec.salience, policies):
        return
    hub_id = ids()
    i0 = _spawn_i0(delta, spec.salience, policies)
    role = HubItemRole.CONTESTED if delta.contested else HubItemRole.SUBJECT
    spawned = Hub(
        hub_id=hub_id, summary=delta.text, i0=i0, t0=at, provenance=_provenance(at)
    ).with_item(delta.item_id, role, identity_key=delta.identity_key)
    work[hub_id] = spawned
    ops.append(
        Spawn(
            hub_id=hub_id,
            item_id=delta.item_id,
            summary=delta.text,
            i0=i0,
            role=role,
            identity_key=delta.identity_key,
        )
    )


def _refresh_attached(hub: Hub, delta: ViewDelta) -> Hub:
    """Follow an attached item's update: its contested role, and the summary it spawned.

    A replaced claim keeps its item id, so the hub's summary (taken from its first item at spawn)
    follows that item's text; a subject that became contested (or settled) switches role. Other
    roles (supporting, goal) are the attacher's choice and are left alone.
    """
    entries = []
    for entry in hub.items:
        if entry.item_id == delta.item_id and entry.role in _CONTEST_ROLES:
            role = HubItemRole.CONTESTED if delta.contested else HubItemRole.SUBJECT
            entry = entry.model_copy(update={"role": role})
        entries.append(entry)
    update: dict[str, object] = {"items": tuple(entries)}
    if hub.items and hub.items[0].item_id == delta.item_id:
        update["summary"] = delta.text
    refreshed = hub.model_copy(update=update)
    return hub if refreshed == hub else refreshed


_CONTEST_ROLES = frozenset({HubItemRole.SUBJECT, HubItemRole.CONTESTED})


def _maybe_resolve(hub: Hub, ops: list[SurfaceOperation], reason: str) -> Hub:
    if hub.items or hub.pending or hub.status is HubStatus.RESOLVED:
        return hub
    ops.append(ResolveHub(hub_id=hub.hub_id, reason=reason))
    return hub.with_status(HubStatus.RESOLVED)


def _tick(
    work: dict[str, Hub], ops: list[SurfaceOperation], at: datetime, policies: SurfacePolicies
) -> None:
    for hub_id, hub in list(work.items()):
        if hub.band_at(at, policies.attention) is not Band.RESOLVED or hub.pending:
            continue
        if hub.items:
            if hub.status is not HubStatus.WATCHING:
                work[hub_id] = hub.with_status(HubStatus.WATCHING)
                ops.append(SetStatus(hub_id=hub_id, status=HubStatus.WATCHING))
        else:
            work[hub_id] = _maybe_resolve(hub, ops, "attention_floor")
