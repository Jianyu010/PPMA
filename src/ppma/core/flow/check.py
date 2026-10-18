"""The egress check: may a command's flow reach its target app? (ADR-0033 decision 5).

A flow is a set of ``(source app, label)`` pairs. A pair is allowed when its app is the target
(the target's own information), its label is ``general``, or the owner pinned ``(label,
target)`` to ``full``. Every other pair holds the command: ``deny`` because the owner said never,
``ask`` because the owner has not decided yet. A ``ui.*`` command to the PPMA app's own inbox
in the owner's space is not checked (``to_owner``, ADR-0033 Amendment 2). Pure.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from ppma.core.decisions import BasisRef
from ppma.core.flow.labels import GENERAL, Pair
from ppma.core.flow.state import ASK, FULL, FlowState
from ppma.core.records import INBOX_APP, OWNER_SPACE

RULE = "withheld by flow policy (core rule 13)"
"""How every flow hold's reason starts, so a reader can find them in the basis."""

HOLD_KIND = "flow_hold"
"""Basis kind of one held label: ref ``<label>/<target>``, note the owner's answer (``ask`` or
``deny``). One per label of each held command, so over-blocking is counted without reading the
reason's prose (#437)."""


def to_owner(target: str, type_: str, space: str) -> bool:
    """A ``ui.*`` to the PPMA app's own inbox in the space it follows: shown only to the owner,
    inside PPMA, so rule 13 does not apply (ADR-0033 Amendment 2, #609). A command or a plan
    step, at install and fire. In any other space nothing shows it, so it is checked as usual."""
    return space == OWNER_SPACE and target == INBOX_APP and type_.startswith("ui.")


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
        answer = (
            "the owner has not decided (pending)" if hold.level == ASK else "the owner denied it"
        )
        parts.append(f"{hold.label} from {sources} is not cleared for {hold.target}: {answer}")
    return f"{RULE}: {'; '.join(parts)}"


def pending(found: Iterable[Hold], example: str) -> tuple[tuple[str, str, str], ...]:
    """The ``(label, target, example type)`` triples of the undecided holds."""
    return tuple((hold.label, hold.target, example) for hold in found if hold.level == ASK)


def hold_refs(found: Iterable[Hold]) -> tuple[BasisRef, ...]:
    """One ``flow_hold`` basis ref per held label: ``<label>/<target>``, the owner's answer."""
    return tuple(BasisRef(HOLD_KIND, f"{hold.label}/{hold.target}", hold.level) for hold in found)
