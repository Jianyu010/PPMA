"""The egress check: may a command's flow reach its target app? (ADR-0033 decision 5).

A flow is a set of ``(source app, label)`` pairs. A pair is allowed when its app is the target
(the target's own information), its label is ``general``, or the owner pinned ``(label,
target)`` to ``full``. Every other pair holds the command: ``deny`` because the owner said never,
``ask`` because the owner has not decided yet. A pin to ``limited`` lets the command through in a
reduced form instead (ADR-0033 decision 9): only the arguments the tool's ``input_schema`` marks
as ``time`` or ``title`` stay, and every other one is removed. A ``ui.*`` command to the PPMA
app's own inbox in the owner's space is not checked (``to_owner``, ADR-0033 Amendment 2). Pure.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ppma.core.decisions import BasisRef
from ppma.core.flow.labels import GENERAL, Pair
from ppma.core.flow.state import ASK, DENY, FULL, LIMITED, FlowState
from ppma.core.records import INBOX_APP, OWNER_SPACE
from ppma_contracts.manifest import AppManifest

CARRIES = "x-ppma-carries"
"""The manifest hint on one argument's schema: what it carries (``value``, ``time``, ``title``)."""

KEPT = ("time", "title")
"""The hints whose arguments a ``limited`` clearance lets through; every other one is removed."""

RULE = "withheld by flow policy (core rule 13)"
"""How every flow hold's reason starts, so a reader can find them in the basis."""

HOLD_KIND = "flow_hold"
"""Basis kind of one held label: ref ``<label>/<target>``, note the owner's answer (``ask`` or
``deny``). One per label of each held command, so over-blocking is counted without reading the
reason's prose (#437)."""

REDUCED_KIND = "flow_reduced"
"""Basis kind of one label whose command went out reduced: ref ``<label>/<target>``, note the
arguments the ``limited`` clearance removed (ADR-0033 decision 9)."""


def to_owner(target: str, type_: str, space: str) -> bool:
    """A ``ui.*`` to the PPMA app's own inbox in the space it follows: shown only to the owner,
    inside PPMA, so rule 13 does not apply (ADR-0033 Amendment 2, #609). Native mission
    discovery/publication previews also stay inside PPMA; only a later owner-authenticated
    confirmation can publish (ADR-0049, #1952). No other inbox tool is exempt. A command or a plan
    step, at install and fire. In any other space nothing shows it, so it is checked as usual."""
    return (
        space == OWNER_SPACE
        and target == INBOX_APP
        and (
            type_.startswith("ui.")
            or type_ in ("inbox.list_deliverable_missions", "inbox.deliver_mission")
        )
    )


@dataclass(frozen=True, slots=True)
class Hold:
    """One label that may not reach the target: from which app, and the owner's answer."""

    label: str
    target: str
    level: str
    apps: tuple[str | None, ...]


def holds(target: str, flow: Iterable[Pair], policy: FlowState) -> tuple[Hold, ...]:
    """The labels of ``flow`` the target is not cleared for, one ``Hold`` per label."""
    by_label: dict[str, list[str | None]] = {}
    for app, label in flow:
        if label == GENERAL or app == target or policy.level(label, target) == FULL:
            continue
        apps = by_label.setdefault(label, [])
        if app not in apps:
            apps.append(app)
    return tuple(
        Hold(
            label=label,
            target=target,
            level=policy.level(label, target),
            apps=tuple(sorted(apps, key=lambda app: app or "")),
        )
        for label, apps in sorted(by_label.items())
    )


def reason(found: Iterable[Hold]) -> str:
    """One readable reason for a held command: each label, where it came from, the answer."""
    parts = []
    for hold in found:
        sources = ", ".join(app or "an unknown source" for app in hold.apps)
        answer = {
            ASK: "the owner has not decided (pending)",
            DENY: "the owner denied it",
            LIMITED: (
                "the owner allows times and generic titles only, and this command's values "
                "cannot be taken out"
            ),
        }.get(hold.level, "the owner denied it")
        parts.append(f"{hold.label} from {sources} is not cleared for {hold.target}: {answer}")
    return f"{RULE}: {'; '.join(parts)}"


def pending(found: Iterable[Hold], example: str) -> tuple[tuple[str, str, str], ...]:
    """The ``(label, target, example type)`` triples of the undecided holds."""
    return tuple((hold.label, hold.target, example) for hold in found if hold.level == ASK)


def hold_refs(found: Iterable[Hold]) -> tuple[BasisRef, ...]:
    """One ``flow_hold`` basis ref per held label: ``<label>/<target>``, the owner's answer."""
    return tuple(BasisRef(HOLD_KIND, f"{hold.label}/{hold.target}", hold.level) for hold in found)


@dataclass(frozen=True, slots=True)
class Limited:
    """The reduced form a ``limited`` clearance lets through (ADR-0033 decision 9)."""

    args: dict[str, Any]
    """The command's arguments minus the ones that carry values."""
    removed: tuple[str, ...]
    """The arguments taken out, in the order the command wrote them."""


def reduce(
    found: Sequence[Hold],
    target: str,
    type_: str,
    args: Mapping[str, Any],
    manifests: Mapping[str, AppManifest],
    *,
    drop: Iterable[str] = (),
) -> Limited | None:
    """The reduced form ``found`` allows, or ``None`` when no safe reduction exists.

    Only a set of holds that are *all* ``limited`` reduces: a pair at ``ask`` or ``deny`` still
    holds the command whole. The tool's ``input_schema`` says what each argument carries
    (``x-ppma-carries``: ``value``, ``time`` or ``title``); only ``time`` and ``title`` stay, and
    every other argument — a value, or one the manifest does not describe — is removed. A
    *required* argument cannot be removed without making the command invalid, so that command is
    held instead of issued half-written.

    ``drop`` names arguments that must not reach the app even when their hint would keep them:
    a retained title or time that copies surface content carries a value like any other. A
    command with arguments but none left is held whole, never issued empty: an empty tool call
    loses the user's action or applies a default.
    """
    if not found or any(hold.level != LIMITED for hold in found):
        return None
    manifest = manifests.get(target)
    tool = manifest.tool(type_) if manifest is not None else None
    if tool is None:
        # No schema to read the arguments against (a standard ``ui.*``, say): nothing to reduce.
        return None
    schema = tool.input_schema
    properties = schema.get("properties")
    properties = properties if isinstance(properties, Mapping) else {}
    required = schema.get("required")
    needed = set(required) if isinstance(required, (list, tuple)) else set()
    forced = set(drop)
    kept: dict[str, Any] = {}
    removed: list[str] = []
    for arg, value in args.items():
        field = properties.get(arg)
        carries = field.get(CARRIES) if isinstance(field, Mapping) else None
        if carries in KEPT and arg not in forced:
            kept[arg] = value
        elif arg in needed:
            return None
        else:
            removed.append(arg)
    if args and not kept:
        return None
    return Limited(args=kept, removed=tuple(removed))


def reduced_refs(found: Iterable[Hold], removed: Iterable[str]) -> tuple[BasisRef, ...]:
    """One ``flow_reduced`` ref per limiting label: what the command lost on the way out."""
    gone = tuple(removed)
    if not gone:
        return ()
    note = f"removed {', '.join(gone)}"
    return tuple(BasisRef(REDUCED_KIND, f"{hold.label}/{hold.target}", note) for hold in found)
