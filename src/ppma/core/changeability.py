"""The newest report of whether PPMA may change an app's item (#1092, #1094, #1123).

An app event that names an item (``id``) and says ``writable`` (the owner's switch) or ``ppma``
(PPMA's own container) is a *changeability report*. The Core keeps the newest report per item
in ``SYSTEM_SPACE`` the moment the event is recorded (``Committer.record_inbound``), before any
lane takes it in: intake and the Commander both read it, so the newest report wins however far
intake lags behind or in whatever order it reaches the events.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ppma_contracts.envelope import Message

PREFIX = "changeability/"
"""Key prefix of the newest-report records, ``changeability/<space>/<item id>``."""


@dataclass(frozen=True, slots=True)
class Report:
    """One changeability report: the item, whether PPMA may change it, where it lives, when."""

    item_id: str
    writable: bool
    at: datetime
    event_id: str
    container: str | None = None
    kind: str | None = None
    """``calendar`` or ``list`` when the event names the container."""


def report_of(message: Message) -> Report | None:
    """The event's changeability report, else ``None``.

    ``writable`` wins over ``ppma`` when it is a boolean; only a boolean counts, so a missing
    flag leaves the item's changeability unknown.
    """
    payload = message.payload
    item_id = payload.get("id")
    if not isinstance(item_id, str) or not item_id.strip():
        return None
    writable = payload.get("writable")
    if not isinstance(writable, bool):
        writable = payload.get("ppma")
    if not isinstance(writable, bool):
        return None
    container: str | None = None
    kind: str | None = None
    for field in ("calendar", "list"):
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            container, kind = value.strip(), field
            break
    return Report(
        item_id=item_id.strip(),
        writable=writable,
        at=message.occurred_at,
        event_id=message.id,
        container=container,
        kind=kind,
    )


def space_prefix(space: str) -> str:
    """The prefix of ``space``'s records in ``SYSTEM_SPACE``."""
    return f"{PREFIX}{space}/"


def record_key(space: str, item_id: str) -> str:
    """The key of the newest report of ``item_id`` in ``space``."""
    return f"{space_prefix(space)}{item_id}"


def record_value(report: Report) -> dict[str, Any]:
    """The stored form of a report."""
    return {
        "item_id": report.item_id,
        "writable": report.writable,
        "at": report.at.isoformat(),
        "event_id": report.event_id,
        "container": report.container,
        "kind": report.kind,
    }


def parse(value: Mapping[str, Any]) -> Report | None:
    """A stored report, or ``None`` for a record this version cannot read."""
    try:
        item_id, writable, at = value["item_id"], value["writable"], value["at"]
        if not isinstance(item_id, str) or not isinstance(writable, bool):
            return None
        container, kind = value.get("container"), value.get("kind")
        return Report(
            item_id=item_id,
            writable=writable,
            at=datetime.fromisoformat(str(at)),
            event_id=str(value.get("event_id", "")),
            container=container if isinstance(container, str) else None,
            kind=kind if isinstance(kind, str) else None,
        )
    except (KeyError, ValueError):
        return None


def newer(report: Report, than: Report | None) -> bool:
    """Whether ``report`` is no older than ``than``: a later-recorded tie wins."""
    return than is None or report.at >= than.at
