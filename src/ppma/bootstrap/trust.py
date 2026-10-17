"""Engine trust from the install's configuration (ADR-0033 decision 6, #159).

``--agent-trust`` names the engine's level and ``--agent-clear`` the sensitive labels it may see
(pinned config, never learned). Without them a built-in agent gets its kind's level: ``fake`` is
``local``; ``claude-code`` and ``openai`` are ``cloud``, except an OpenAI-compatible endpoint on
a loopback address, which is ``local``. Each level seeds its cleared labels
(``ports.trust.DEFAULT_CLEARED``).
"""

import ipaddress
import logging
from collections.abc import Iterable
from urllib.parse import urlparse

from ppma.hyper_agent.ports.trust import SENSITIVE, EngineTrust, TrustLevel

logger = logging.getLogger(__name__)

TRUST_LEVELS = tuple(level.value for level in TrustLevel)
"""The values ``--agent-trust`` accepts."""


def is_loopback(url: str) -> bool:
    """Whether ``url``'s host is this machine (``localhost``, ``127.0.0.0/8``, ``::1``)."""
    host = urlparse(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def default_level(kind: str, base_url: str | None = None) -> TrustLevel:
    """The trust level of a built-in agent kind nobody configured."""
    if kind == "fake":
        return TrustLevel.LOCAL
    if kind == "openai" and base_url is not None and is_loopback(base_url):
        return TrustLevel.LOCAL
    return TrustLevel.CLOUD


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
    base_url: str | None = None,
) -> EngineTrust:
    """The configured trust of the engine behind ``kind``; logs what it may see."""
    chosen = TrustLevel(level) if level is not None else default_level(kind, base_url)
    trust = EngineTrust.of(chosen, cleared)
    logger.info(
        "engine trust: agent=%s level=%s cleared=%s",
        kind,
        trust.level.value,
        ", ".join(sorted(trust.cleared)) or "general only",
    )
    return trust
