"""Engine trust from the install's configuration (ADR-0033 decision 6, #159).

``--agent-trust`` names the engine's level and ``--agent-clear`` the sensitive labels it may see
(pinned config, never learned). Without them a built-in agent gets its kind's level: ``fake`` is
``local``; everything else is ``cloud``, a model on this machine included until the owner says
``--agent-trust local`` (an address on this machine may be a tunnel to a vendor). Each level
seeds its cleared labels (``ports.trust.DEFAULT_CLEARED``).
"""

import logging
from collections.abc import Iterable

from ppma.hyper_agent.ports.trust import SENSITIVE, EngineTrust, TrustLevel

logger = logging.getLogger(__name__)

TRUST_LEVELS = tuple(level.value for level in TrustLevel)
"""The values ``--agent-trust`` accepts."""


def default_level(kind: str) -> TrustLevel:
    """The trust level of a built-in agent kind nobody configured: only the fake agent is local.

    An endpoint on this machine's address is not proof the engine is here (a tunnel or a proxy to
    a vendor listens on 127.0.0.1 too), so a local model is ``local`` only when the owner says so.
    """
    return TrustLevel.LOCAL if kind == "fake" else TrustLevel.CLOUD


def parse_cleared(value: str | None) -> tuple[str, ...] | None:
    """``--agent-clear``: comma-separated labels, ``none`` for none; ``None`` when not given."""
    if value is None:
        return None
    labels = tuple(label.strip() for label in value.split(",") if label.strip())
    if labels == ("none",):
        return ()
    unknown = set(labels) - SENSITIVE - {"general"}
    if unknown:
        raise ValueError(
            f"--agent-clear: unknown labels {', '.join(sorted(unknown))}; "
            f"known: {', '.join(sorted(SENSITIVE))} (or none)"
        )
    return labels


def engine_trust(
    kind: str,
    *,
    level: str | None = None,
    cleared: Iterable[str] | None = None,
) -> EngineTrust:
    """The configured trust of the engine behind ``kind``; logs what it may see."""
    chosen = TrustLevel(level) if level is not None else default_level(kind)
    trust = EngineTrust.of(chosen, cleared)
    logger.info(
        "engine trust: agent=%s level=%s cleared=%s",
        kind,
        trust.level.value,
        ", ".join(sorted(trust.cleared)) or "general only",
    )
    return trust
