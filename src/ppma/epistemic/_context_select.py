"""Bounded, relevant context per model question (PPMA#112).

The context compiler (``Pipeline._context``) assembles a space's whole living state — memory,
hubs, state records, manifests, the guide — and every model question used to receive all of it.
That grows with history, raises latency and buries the facts that matter (PPMA#112). This module
selects a deterministic, relevant subset per task under an explicit character budget, and reports
a compact summary the caller records in the decision basis (invariant 9).

The rule: the whole surface — every hub and every memory item a hub attaches — goes into every
question, outside the budget, like the guide (PPMA#197: the surface is what PPMA attends to, so a
question never gets a query-matched slice of it). The budget bounds only what is off the surface:
state records, manifests, identity items and a tail of event-derived items; while over budget,
the lowest-priority element is dropped. Fixed fields are
always kept, so when they alone exceed the budget the selector deterministically truncates their
longest strings with a visible marker instead of returning an oversized selection. A caller may
reserve room for a payload it will merge after selection (the command candidate). It is pure and
deterministic, so the same space and trigger always send the same JSON.
"""

import copy
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

# Character budgets of the JSON sent to the model, per task. One place to change (docs/specs/
# core-epistemic.md). They cap a single question's context well below a typical model window.
BUDGETS: dict[str, int] = {
    "memory.interpret": 16_000,
    "surface.action": 24_000,
    "surface.command": 16_000,
    "surface.action_plan": 8_000,
    "dispatch.review": 8_000,
}
DEFAULT_BUDGET = 16_000
GUIDE_CHARS = 24_000
"""Cap on the suite guide sent with a bounded question. The guide is the model's playbook
(ADR-0022 §3), so it is sent whole, outside the task budget, up to this cap (PPMA#191)."""

IDENTITY_CATEGORIES = frozenset({"goal", "preference", "pattern", "relation", "procedure"})
"""Stable identity items kept regardless of hub: aims, rules and learned habits."""
FACT_CATEGORIES = frozenset({"episode", "fact"})
"""Event-derived items; only a bounded, recent tail is kept."""

# Off-surface element priorities; lower is more important, so the highest priorities survive the
# budget. The surface itself (hubs and their attached items) is never competed away.
_STATE = 20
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
    surface_hubs: int = 0
    surface_items: int = 0
    surface_chars: int = 0
    """The whole surface sent outside the budget: hubs, attached items and their JSON size."""

    def note(self) -> str:
        """A one-line record of what the model saw.

        E.g. ``memory.interpret:20 items/16210 chars bounded; surface 7 hubs/7 items/52400 chars``:
        ``items`` counts every memory item sent, ``chars`` is the size as reported (the budgeted
        part, or the whole question after ``sized``), and the surface part is measured on its own
        so its typical size shows in the decision basis (PPMA#197).
        """
        qualifier = "full" if self.full else ("truncated" if self.truncated else "bounded")
        line = f"{self.task}:{self.items} items/{self.chars} chars {qualifier}"
        if self.full:
            return line
        surface = f"{self.surface_hubs} hubs/{self.surface_items} items/{self.surface_chars} chars"
        return f"{line}; surface {surface}"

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
    """Return the whole surface plus a bounded, relevant subset of the rest of ``context``.

    Selection is deterministic and pure: fixed fields (trigger, clock, and the intake event or the
    surface diff) are always kept; the whole surface (every hub, every item a hub attaches) is
    added after the budget, like the guide; the rest is added in priority order until adding the
    next element would exceed the task's budget. ``reserve`` shrinks the effective budget by the
    size of a payload the caller will merge after selection (the command candidate, PPMA#143), so
    the merged question still fits. When the fixed fields alone overflow the budget they are
    truncated longest-string-first with a visible marker rather than returned oversized
    (PPMA#143).
    """
    budget = max(BUDGETS.get(task, DEFAULT_BUDGET) - reserve, 0)
    hubs = sorted(
        (dict(hub) for hub in context.get("hubs", ())), key=lambda hub: str(hub.get("hub_id", ""))
    )
    attached = {str(entry["item_id"]) for hub in hubs for entry in hub.get("items", ())}
    surface_items: list[dict[str, Any]] = []

    elements: list[tuple[int, str, str, Any]] = [
        (_STATE, _state_key(record), "state_records", dict(record))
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
    for item in sorted(context.get("memory", ()), key=lambda item: str(item.get("item_id", ""))):
        item_id = str(item.get("item_id", ""))
        if item_id in attached:
            surface_items.append(item)
        elif intake and _item_apps(item) & sources:
            elements.append((_INTAKE_RELATED, _recency_key(item) + item_id, "memory", item))
        elif item.get("category") in IDENTITY_CATEGORIES:
            elements.append((_IDENTITY, item_id, "memory", item))
        elif item.get("category") in FACT_CATEGORIES:
            elements.append((_RECENT, _recency_key(item), "memory", item))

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
    # The surface and the playbook are never competed away: they are added whole after the budget
    # has bounded the rest, so ``chars`` reports the budgeted part (PPMA#191, PPMA#197). Surface
    # items come first in ``memory``, in item-id order.
    selected["hubs"] = copy.deepcopy(hubs)
    selected["memory"] = copy.deepcopy(surface_items) + selected["memory"]
    selected["guide"] = str(context.get("guide", ""))[:GUIDE_CHARS]
    return Selected(
        context=selected,
        task=task,
        items=len(selected["memory"]),
        chars=bounded_chars,
        truncated=truncated,
        surface_hubs=len(hubs),
        surface_items=len(surface_items),
        surface_chars=_size(hubs) + _size(surface_items),
    )


def _size(context: Any) -> int:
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


def _state_key(record: dict[str, Any]) -> str:
    """A fixed-width key ordering state records newest first under an ascending sort."""
    return f"{10**12 - int(record.get('version', 0)):020d}-{record.get('key', '')}"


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
