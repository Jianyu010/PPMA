"""Shared primitives for every contract model: base config and constrained field types.

All wire models subclass ``ContractModel``. Its config encodes two contract rules:
- tolerant reader (docs/contract.md §3): unknown fields are ignored, never rejected;
- messages are facts: models are immutable once validated.
"""

import logging
import re
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any

from pydantic import AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field


class ContractModel(BaseModel):
    """Base class of every north-contract model."""

    model_config = ConfigDict(extra="ignore", frozen=True)


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
"""Timezone-aware datetime, normalized to UTC. Naive datetimes are rejected."""


def _not_bool(value: Any) -> Any:
    """Reject ``bool`` (JSON ``true``/``false``) before it is coerced to 0.0/1.0."""
    if isinstance(value, bool):
        raise ValueError("probability must be a number, not a boolean")
    return value


Probability = Annotated[float, Field(ge=0.0, le=1.0), BeforeValidator(_not_bool)]
"""A probability or threshold in [0, 1]. Booleans are rejected, not coerced."""

NonEmptyStr = Annotated[str, Field(min_length=1)]

ENUM_VALUE_PATTERN = r"^[a-z][a-z0-9_]*$"
"""A well-formed enum value (docs/contract.md §3): a lowercase letter, then lowercase letters,
digits or ``_``. Only such a value an older reader does not know falls back (ADR-0024)."""
_ENUM_VALUE = re.compile(ENUM_VALUE_PATTERN)

_WARNED: set[tuple[str, str]] = set()
_WARNED_MAX = 1024


def enum_fallback[E: Enum](
    value: object, fallback: E, logger: logging.Logger, note: str = ""
) -> E | None:
    """ADR-0024: read a well-formed unknown ``value`` as ``fallback``; ``None`` rejects it.

    Called from an enum's ``_missing_``. A wrong-case, empty or non-string value is a producer
    mistake and returns ``None``, so validation fails. Each distinct value is logged at WARNING
    once per process (later reads at DEBUG), so a repeatedly polled view does not flood the log
    (#1497); the remembered set is bounded.
    """
    if not isinstance(value, str) or _ENUM_VALUE.fullmatch(value) is None:
        return None
    key = (type(fallback).__name__, value)
    level = logging.DEBUG
    if key not in _WARNED and len(_WARNED) < _WARNED_MAX:
        _WARNED.add(key)
        level = logging.WARNING
    logger.log(
        level, "unknown %s %r read as %r%s", type(fallback).__name__, value, fallback.value, note
    )
    return fallback


# No underscore: an app id is also its resource URI scheme (``notes://``), and ``_`` is illegal
# in URI schemes (RFC 3986). Message-type segments after the namespace still allow ``_``.
APP_ID_PATTERN = r"^[a-z][a-z0-9]*$"
AppId = Annotated[str, Field(pattern=APP_ID_PATTERN)]
"""App id; doubles as the namespace of the app's message types and tools (``notes``)."""

MESSAGE_TYPE_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
MessageType = Annotated[str, Field(pattern=MESSAGE_TYPE_PATTERN)]
"""Dotted, namespaced message type or tool name: ``notes.page_saved``, ``ui.notify``."""

RESERVED_NAMESPACES: frozenset[str] = frozenset(
    {"ppma", "command", "user", "policy", "ui", "resources", "converse", "import", "app"}
)
"""Namespaces owned by the contract itself (docs/contract.md §4); apps may not declare them."""
