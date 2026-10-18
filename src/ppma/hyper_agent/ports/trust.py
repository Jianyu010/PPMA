"""Engine trust levels: which sensitivity labels an engine may see (ADR-0033 decision 6, #159).

The Core stamps every ``AskRequest`` and ``DispatchEnvelope`` with the union of the labels of
everything that informed it (ADR-0028 decision 8). HyperAgent refuses a request whose labels the
answering engine is not cleared for, before anything is sent (``NotClearedError``). Unstamped
means unknown, and unknown counts as every sensitive label: a request the Core forgot to stamp
fails closed.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from ppma.hyper_agent.ports.ask import AskRequest

GENERAL = "general"
"""The label every engine may see."""

SENSITIVE = frozenset({"health", "financial", "personal"})
"""The labels that need an engine's clearance; also what an unstamped request counts as."""


class TrustLevel(StrEnum):
    """How far an engine is trusted with the user's data."""

    LOCAL = "local"
    """Runs on the user's machine; nothing leaves it."""
    APPROVED_CLOUD = "approved-cloud"
    """A vendor under a data-processing agreement with no retention."""
    CLOUD = "cloud"
    """Any other vendor."""


DEFAULT_CLEARED: dict[TrustLevel, frozenset[str]] = {
    TrustLevel.LOCAL: SENSITIVE,
    TrustLevel.APPROVED_CLOUD: frozenset({"personal"}),
    TrustLevel.CLOUD: frozenset(),
}
"""What each level is cleared for unless the owner says otherwise (``general`` always)."""


@dataclass(frozen=True, slots=True)
class EngineTrust:
    """One engine's trust level and the sensitive labels it is cleared for (pinned config)."""

    level: TrustLevel
    cleared: frozenset[str]

    @classmethod
    def of(cls, level: TrustLevel, cleared: Iterable[str] | None = None) -> "EngineTrust":
        """``level`` with the owner's ``cleared`` labels, or the level's defaults."""
        labels = DEFAULT_CLEARED[level] if cleared is None else frozenset(cleared)
        unknown = labels - SENSITIVE - {GENERAL}
        if unknown:
            raise ValueError(f"unknown sensitivity labels: {', '.join(sorted(unknown))}")
        return cls(level=level, cleared=labels - {GENERAL})

    def missing(self, labels: Iterable[str]) -> frozenset[str]:
        """The labels of ``labels`` this engine may not see."""
        return frozenset(labels) - {GENERAL} - self.cleared


def _labels(stamped: frozenset[str] | None) -> frozenset[str]:
    return SENSITIVE if stamped is None else stamped


def request_labels(request: AskRequest) -> frozenset[str]:
    """Return labels without allowing explicitly stamped constituents to be downgraded.

    The Core's request-level stamp represents the union of its inputs. Existing
    callers may omit per-block stamps after setting this aggregate label, so an
    unstamped *constituent* must not override a stamped request. However, any
    explicitly stamped block/attachment can only add restrictions, never remove
    those in the request-level stamp. Without an outer stamp, missing constituent
    labels remain unknown and fail closed.
    """
    if request.sensitivity is not None:
        found = set(request.sensitivity)
        for block in request.context:
            if block.sensitivity is not None:
                found.update(block.sensitivity)
        for attachment in request.attachments:
            if attachment.sensitivity is not None:
                found.update(attachment.sensitivity)
        return frozenset(found)

    found: set[str] = set()
    for block in request.context:
        found.update(_labels(block.sensitivity))
    for attachment in request.attachments:
        found.update(_labels(attachment.sensitivity))
    return frozenset(found) if request.context or request.attachments else SENSITIVE
