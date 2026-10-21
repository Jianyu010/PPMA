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
from hashlib import sha256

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

    @property
    def generation(self) -> int:
        """A stable fingerprint of the pinned trust, recomputed from it, never persisted.

        It changes exactly when the level or the cleared labels do, so a Worker can reset when
        its engine's trust generation changed (ADR-0041 point 7): the same pin always yields the
        same number, across restarts and processes.
        """
        pin = f"{self.level.value}:{','.join(sorted(self.cleared))}"
        return int.from_bytes(sha256(pin.encode()).digest()[:4], "big")


def _labels(stamped: frozenset[str] | None) -> frozenset[str]:
    return SENSITIVE if stamped is None else stamped


def request_labels(request: AskRequest) -> frozenset[str]:
    """Union all stamps; an unstamped constituent is unknown and fails closed.

    The Core stamps every context block, attachment and history message it derives from a
    labelled ask before handing it across the agent boundary. Independently
    constructed requests must carry explicit constituent labels too: a bare
    outer "general" stamp cannot silently downgrade an unstamped attachment.
    """
    if request.sensitivity is None and not (
        request.context or request.attachments or request.history
    ):
        return SENSITIVE
    found: set[str] = set(request.sensitivity or ())
    for block in request.context:
        found.update(_labels(block.sensitivity))
    for attachment in request.attachments:
        found.update(_labels(attachment.sensitivity))
    for message in request.history:
        found.update(_labels(message.sensitivity))
    return frozenset(found)
