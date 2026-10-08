"""Shared primitives for every contract model: base config and constrained field types.

All wire models subclass ``ContractModel``. Its config encodes two contract rules:
- tolerant reader (docs/contract.md §3): unknown fields are ignored, never rejected;
- messages are facts: models are immutable once validated.
"""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field


class ContractModel(BaseModel):
    """Base class of every north-contract model."""

    model_config = ConfigDict(extra="ignore", frozen=True)


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
"""Timezone-aware datetime, normalized to UTC. Naive datetimes are rejected."""

Probability = Annotated[float, Field(ge=0.0, le=1.0)]
"""A probability or threshold in [0, 1]."""

NonEmptyStr = Annotated[str, Field(min_length=1)]

APP_ID_PATTERN = r"^[a-z][a-z0-9_]*$"
AppId = Annotated[str, Field(pattern=APP_ID_PATTERN)]
"""App id; doubles as the namespace of the app's message types and tools (``notes``)."""

MESSAGE_TYPE_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
MessageType = Annotated[str, Field(pattern=MESSAGE_TYPE_PATTERN)]
"""Dotted, namespaced message type or tool name: ``notes.page_saved``, ``ui.notify``."""

RESERVED_NAMESPACES: frozenset[str] = frozenset(
    {"ppma", "command", "user", "policy", "ui", "resources", "converse"}
)
"""Namespaces owned by the contract itself (docs/contract.md §4); apps may not declare them."""
