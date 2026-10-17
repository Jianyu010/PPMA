"""Typed historical events and the durable import session the App SDK queues atomically."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ppma_contracts.envelope import Message, ResourceRef


@dataclass(frozen=True, kw_only=True)
class ImportItem:
    """One declared app event or import.item, preserving its original observation time."""

    type: str
    payload: dict[str, Any]
    occurred_at: datetime
    resources: Sequence[str | ResourceRef] = ()
    causation_id: str | None = None


@dataclass(frozen=True)
class ImportSession:
    """A queued start, its ordered items and finish; these exact envelopes survive retries."""

    import_id: str
    messages: tuple[Message, ...]
