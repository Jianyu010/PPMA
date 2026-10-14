"""Bounded, relevant context per model question (PPMA#112).

The context compiler (``Pipeline._context``) assembles a space's whole living state — memory,
hubs, state records, manifests, the guide — and every model question used to receive all of it.
That grows with history, raises latency and buries the facts that matter (PPMA#112). This module
selects a deterministic, relevant subset per task under an explicit character budget, and reports
a compact summary the caller records in the decision basis (invariant 9).

The rule: keep the trigger, the hubs the question touches, the memory items those hubs attach,
state records a focus hub owns or still-open commands, the manifests, the stable identity items,
a bounded tail of recent event-derived items, and the top of the guide; the rest of the state
records fall behind identity items (PPMA#222). Then, while over budget, drop the lowest-priority
element. Fixed fields are always kept, so when they alone exceed the budget the selector
deterministically truncates their longest strings with a visible marker instead of returning an
oversized selection. A caller may reserve room for a payload it will merge after selection (the
action question's standard-command vocabulary). It is pure and deterministic, so the same space and
trigger always send the same JSON.
"""

import copy
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

# Character budgets of the JSON sent to the model, per task. One place to change (docs/specs/
# core-epistemic.md). They cap a single question's context well below a typical model window.
BUDGETS: dict[str, int] = {
    "memory.interpret": 32_000,
    "surface.action": 48_000,
    "surface.action_plan": 8_000,
    "dispatch.review": 8_000,
}
DEFAULT_BUDGET = 16_000
GUIDE_CHARS = 24_000
"""Cap on the suite guide sent with a bounded question. The guide is the model's playbook
(ADR-0022 §3), so it is sent whole, outside the task budget, up to this cap (PPMA#191)."""

REPLICA_KEEP = 3
"""Newest replicas kept per memory item in a bounded question (PPMA#209).

A pattern item can carry every observation it ever accumulated (18-20 KB), crowding out this
week's relevant memory. The sent copy keeps the newest ``REPLICA_KEEP`` replicas and summarises
the rest as a count and the oldest time; the stored item is never touched."""

IDENTITY_CATEGORIES = frozenset({"goal", "preference", "pattern", "relation", "procedure"})
"""Stable identity items kept regardless of hub: aims, rules and learned habits."""
FACT_CATEGORIES = frozenset({"episode", "fact"})
"""Event-derived items; only a bounded, recent tail is kept."""

# Element priorities; lower is more important, so the highest priorities survive the budget.
_HUB = 10
_ATTACHED = 15
_STATE = 20
_STATE_BACKGROUND = 45
"""State records not tied to the question's focus hubs — settled commands of other hubs, other
timers, calibration and dispatch records — so they rank after identity items (40), before recent
event-derived items (50) (PPMA#222)."""
_MANIFEST = 30
_IDENTITY = 40
_INTAKE_MANIFEST = 12
"""Intake (``memory.interpret``): the incoming event's own app manifest, kept even when tight."""
_INTAKE_RELATED = 17
"""Intake: memory about the incoming event's app(s), newest first (PPMA#197)."""
_RECENT = 50

_FALLBACK_AT = datetime(1970, 1, 1, tzinfo=UTC)

_MIN_SHRINK = 32
"""Strings shorter than this are not worth truncating; the marker would not save characters."""
_MARKER_RESERVE = 40
"""Conservative room for a ``…[truncated N chars]`` marker when choosing how much to keep."""


@dataclass(frozen=True, slots=True)
class Selected:
    """A model context after selection, with a compact summary for the decision basis."""

    context: dict[str, Any]
    task: str
    items: int
    chars: int
    truncated: bool
    full: bool = False

    def note(self) -> str:
        """A one-line record of what the model saw, e.g. ``memory.interpret:8 items/6210 chars``."""
        qualifier = "full" if self.full else ("truncated" if self.truncated else "bounded")
        return f"{self.task}:{self.items} items/{self.chars} chars {qualifier}"

    def sized(self, chars: int) -> "Selected":
        """A copy reporting the size actually sent, e.g. the context plus a reserved candidate."""
        return replace(self, chars=chars)


def full_context(context: dict[str, Any], task: str) -> Selected:
    """Wrap an unbounded context for a hand-written inference that scans the whole history."""
    return Selected(
        context=context,
        task=task,
        items=len(context.get("memory", ())),
        chars=_size(context),
        truncated=False,
        full=True,
    )


def select_context(context: dict[str, Any], task: str, *, reserve: int = 0) -> Selected:
    """Return a bounded, relevant subset of ``context`` for ``task``.

    Selection is deterministic and pure: fixed fields (trigger, clock, and the intake event or the
    surface diff) are always kept; the rest is added in priority order until adding the next
    element would exceed the task's budget. ``reserve`` shrinks the effective budget by the size of
    a payload the caller will merge after selection (the action question's standard-command
    vocabulary, PPMA#220), so the merged question still fits. When the fixed fields alone overflow
    the budget they are truncated longest-string-first with a visible marker rather than returned
    oversized (PPMA#143).
    """
    budget = max(BUDGETS.get(task, DEFAULT_BUDGET) - reserve, 0)
    focus = _focus_hubs(context, task)
    attached = {entry["item_id"] for hub in focus.values() for entry in hub.get("items", ())}

    elements: list[tuple[int, str, str, Any]] = [
        (_HUB, hub_id, "hubs", hub) for hub_id, hub in sorted(focus.items())
    ]
    elements += [
        (_state_priority(record, focus), _state_key(record), "state_records", dict(record))
        for record in context.get("state_records", ())
    ]
    intake = task == "memory.interpret"
    # Intake proposes memory operations, not commands: it needs the memory about the incoming
    # event(s) and their own app's schema, not every app's tools (PPMA#197).
    sources = _source_apps(context) if intake else frozenset()
    for manifest in sorted(context.get("manifests", ()), key=lambda item: str(item.get("app", ""))):
        app = str(manifest.get("app", ""))
        if not intake:
            elements.append((_MANIFEST, app, "manifests", manifest))
        elif app in sources:
            elements.append((_INTAKE_MANIFEST, app, "manifests", manifest))
    # Rank on the original items, but place trimmed copies in the question (PPMA#209): a replica's
    # source can matter for ranking even when that replica is dropped from the sent copy.
    memory = [(item, _trim_replicas(item)) for item in context.get("memory", ())]
    for original, item in sorted(memory, key=lambda pair: str(pair[0].get("item_id", ""))):
        item_id = str(item.get("item_id", ""))
        if item_id in attached:
            elements.append((_ATTACHED, item_id, "memory", item))
        elif intake and _item_apps(original) & sources:
            elements.append((_INTAKE_RELATED, _recency_key(original) + item_id, "memory", item))
        elif item.get("category") in IDENTITY_CATEGORIES:
            elements.append((_IDENTITY, item_id, "memory", item))
        elif item.get("category") in FACT_CATEGORIES:
            elements.append((_RECENT, _recency_key(original), "memory", item))

    selected: dict[str, Any] = {
        key: copy.deepcopy(context[key]) for key in ("trigger", "clock") if key in context
    }
    for key in ("event", "diff"):
        if key in context:
            selected[key] = copy.deepcopy(context[key])
    for section in ("memory", "hubs", "state_records", "manifests"):
        selected[section] = []
    selected["guide"] = ""

    truncated = _size(selected) > budget
    for _priority, _key, section, value in sorted(elements, key=lambda element: element[:2]):
        selected[section].append(value)
        if _size(selected) > budget:
            selected[section].pop()
            truncated = True
    truncated = _bound_fixed(selected, budget) or truncated
    bounded_chars = _size(selected)
    # The playbook is never competed away: it is added whole (up to the cap) after the budget has
    # bounded memory, hubs, state and manifests, so ``chars`` reports the budgeted part (PPMA#191).
    selected["guide"] = str(context.get("guide", ""))[:GUIDE_CHARS]
    return Selected(
        context=selected,
        task=task,
        items=len(selected["memory"]),
        chars=bounded_chars,
        truncated=truncated,
    )


def _trim_replicas(item: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``item`` keeping only its newest ``REPLICA_KEEP`` replicas (PPMA#209).

    Pure and deterministic: the stored item is never mutated. Replicas are ordered by
    ``observed_at`` descending, ties broken by ``replica_id`` ascending. When any replica was
    dropped the copy also gains ``replica_count`` (the original count) and ``first_observed_at``
    (the oldest replica's ``observed_at``), so the model can weigh the claim for the evidence it
    no longer sees. An item with ``REPLICA_KEEP`` or fewer replicas is returned unchanged.
    """
    replicas = item.get("replicas")
    if not isinstance(replicas, list) or len(replicas) <= REPLICA_KEEP:
        return item
    ordered = sorted(replicas, key=_replica_id)
    ordered.sort(key=lambda replica: _replica_observed_at(replica) or "", reverse=True)
    trimmed = copy.deepcopy(item)
    trimmed["replicas"] = ordered[:REPLICA_KEEP]
    trimmed["replica_count"] = len(replicas)
    stamps = [stamp for stamp in map(_replica_observed_at, replicas) if stamp is not None]
    trimmed["first_observed_at"] = min(stamps) if stamps else None
    return trimmed


def _replica_observed_at(replica: Any) -> str | None:
    """A replica's ``observed_at`` string, or ``None`` when it is missing or not a string."""
    if isinstance(replica, dict):
        value = replica.get("observed_at")
        if isinstance(value, str):
            return value
    return None


def _replica_id(replica: Any) -> str:
    """A replica's ``replica_id`` string (empty when absent), for deterministic tie-breaking."""
    return str(replica.get("replica_id", "")) if isinstance(replica, dict) else ""


def _size(context: dict[str, Any]) -> int:
    """Characters of the JSON the pipeline actually sends (default ``json.dumps`` spacing)."""
    return len(json.dumps(context, default=str))


def _bound_fixed(selected: dict[str, Any], budget: int) -> bool:
    """Shrink oversized fixed fields until the selection fits ``budget`` (PPMA#143).

    The trigger, the intake event and the action diff are always kept, so when they alone exceed
    the budget the selector cannot drop them. It instead truncates their longest string leaves —
    longest first, path order to break ties — with a visible ``…[truncated N chars]`` marker, and
    finally reduces the event to its identity and clears the diff if the structure itself still
    overflows. Deterministic; returns whether anything changed.
    """
    if _size(selected) <= budget:
        return False
    changed = False
    leaves: list[tuple[str, Any, Any, str]] = []
    for section in ("trigger", "event", "diff"):
        if section in selected:
            _leaves(selected[section], selected, section, section, leaves)
    leaves.sort(key=lambda leaf: (-len(leaf[3]), leaf[0]))
    for _path, container, key, value in leaves:
        if _size(selected) <= budget:
            break
        if len(value) <= _MIN_SHRINK:
            continue
        keep = len(value) - (_size(selected) - budget) - _MARKER_RESERVE
        keep = max(_MIN_SHRINK, keep)
        if keep >= len(value):
            continue
        removed = len(value) - keep
        container[key] = value[:keep] + f"…[truncated {removed} chars]"
        changed = True
    if _size(selected) > budget and isinstance(selected.get("event"), dict):
        source = selected["event"]
        identity = {
            key: source[key]
            for key in ("id", "type", "kind", "space", "source", "occurred_at", "causation_id")
            if key in source
        }
        if _size(identity) < _size(source):
            selected["event"] = identity
            changed = True
    if _size(selected) > budget and selected.get("diff"):
        selected["diff"] = []
        changed = True
    return changed


def _leaves(node: Any, container: Any, key: Any, path: str, out: list[Any]) -> None:
    """Collect mutable string leaves under ``node`` (dict keys sorted) with their path."""
    if isinstance(node, str):
        out.append((path, container, key, node))
    elif isinstance(node, dict):
        for name in sorted(node):
            _leaves(node[name], node, name, f"{path}/{name}", out)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _leaves(value, node, index, f"{path}/{index}", out)


def _focus_hubs(context: dict[str, Any], task: str) -> dict[str, dict[str, Any]]:
    """The hubs the question touches, keyed by id (all hubs while interpreting a new event)."""
    hubs = {str(hub.get("hub_id")): dict(hub) for hub in context.get("hubs", ())}
    focus = {
        key.rsplit("/", 1)[-1] for key in context.get("diff", ()) if key.startswith("surface/hubs/")
    }
    cause = context.get("trigger") or {}
    cause_event_id = str(cause.get("event_id", "")) if isinstance(cause, dict) else ""
    if cause_event_id:
        for item in context.get("memory", ()):
            data = dict(item.get("claim", {})).get("data", {})
            if isinstance(data, dict) and data.get("event_id") == cause_event_id:
                focus |= {
                    hub_id
                    for hub_id, hub in hubs.items()
                    if any(entry.get("item_id") == item.get("item_id") for entry in hub["items"])
                }
    if task == "memory.interpret":
        # The event is not in memory yet, so the hubs it will touch cannot be known: keep them all.
        focus |= set(hubs)
    return {hub_id: hubs[hub_id] for hub_id in focus if hub_id in hubs}


def _state_key(record: dict[str, Any]) -> str:
    """A fixed-width key ordering state records newest first under an ascending sort."""
    return f"{10**12 - int(record.get('version', 0)):020d}-{record.get('key', '')}"


def _state_priority(record: dict[str, Any], focus: dict[str, Any]) -> int:
    """The priority of one state record: ``_STATE`` when a focus hub owns it or it is still open.

    A state record stays near the hubs when its value's ``hub_id`` is one of the focus hubs — a
    timer carries it under ``value["payload"]["hub_id"]`` or ``value["hub_id"]`` — or when it is a
    ``commands/`` record with no ``outcome`` yet (still in flight). Every other record — settled
    commands of other hubs, other timers, ``calibration/`` and dispatch records — falls to
    ``_STATE_BACKGROUND`` so manifests and memory outrank it (PPMA#222).
    """
    value = record.get("value")
    value = value if isinstance(value, dict) else {}
    if str(record.get("key", "")).startswith("commands/") and "outcome" not in value:
        return _STATE
    payload = value.get("payload")
    hub_id = value.get("hub_id")
    if hub_id is None and isinstance(payload, dict):
        hub_id = payload.get("hub_id")
    if hub_id is not None and str(hub_id) in focus:
        return _STATE
    return _STATE_BACKGROUND


def _recency_key(item: dict[str, Any]) -> str:
    """A fixed-width key ordering event-derived items newest first under an ascending sort."""
    observed = _observed_at(item)
    return f"{10**12 - int(observed.timestamp()):020d}"


def _source_apps(context: dict[str, Any]) -> frozenset[str]:
    """The apps the incoming event(s) came from: ``event`` plus a batch's ``events``."""
    apps: set[str] = set()
    for event in (context.get("event"), *context.get("events", ())):
        source = event.get("source") if isinstance(event, dict) else None
        if isinstance(source, dict) and isinstance(source.get("app"), str):
            apps.add(source["app"])
    return frozenset(apps)


def _item_apps(item: dict[str, Any]) -> frozenset[str]:
    """The apps an item's evidence came from: replicas' sources and a claimed ``source``."""
    apps: set[str] = set()
    for replica in item.get("replicas", ()) or ():
        source = replica.get("source") if isinstance(replica, dict) else None
        if isinstance(source, dict) and isinstance(source.get("app"), str):
            apps.add(source["app"])
    claim = item.get("claim", {})
    data = claim.get("data", {}) if isinstance(claim, dict) else {}
    if isinstance(data, dict) and isinstance(data.get("source"), str):
        apps.add(data["source"])
    return frozenset(apps)


def _latest_replica(item: dict[str, Any]) -> str | None:
    """The newest replica's ``observed_at`` (the event's own time), if any."""
    stamps = [
        replica["observed_at"]
        for replica in item.get("replicas", ()) or ()
        if isinstance(replica, dict) and isinstance(replica.get("observed_at"), str)
    ]
    return max(stamps) if stamps else None


def _observed_at(item: dict[str, Any]) -> datetime:
    claim = item.get("claim", {})
    data = claim.get("data", {}) if isinstance(claim, dict) else {}
    # An item's evidence time is its newest replica (the event's own time); history items are all
    # created at the import instant, so ``created_at`` alone would not order them (PPMA#197).
    raw = _latest_replica(item)
    if raw is None:
        raw = data.get("occurred_at") if isinstance(data, dict) else None
    if not isinstance(raw, str):
        raw = item.get("created_at")
    if isinstance(raw, str):
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return _FALLBACK_AT
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return _FALLBACK_AT
