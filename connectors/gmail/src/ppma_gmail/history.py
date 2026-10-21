"""Parse one Gmail history page into new messages, label changes and deletions (pure, no I/O).

The connector asks the history endpoint for ``messageAdded``, ``labelAdded``, ``labelRemoved``
and ``messageDeleted`` (ADR-0041 point 8). This module turns the provider's shape into the small
records the connector applies, refusing a malformed page rather than guessing at it.
"""

from dataclasses import dataclass
from typing import Any

from ppma_bridge.google.http import ProviderError


@dataclass(frozen=True)
class Changed:
    """One label change: the message, its thread, the labels and whether they were added."""

    message_id: str
    thread_id: str
    labels: tuple[str, ...]
    added: bool


@dataclass(frozen=True)
class History:
    """A history page: message ids to read, label changes to apply, and deletions."""

    added: tuple[str, ...] = ()
    changed: tuple[Changed, ...] = ()
    deleted: tuple[str, ...] = ()


def parse(history: Any) -> History:
    """The page's added messages, label changes and deletions, or a ``ProviderError``."""
    if not isinstance(history, list):
        raise ProviderError(502, "Gmail returned invalid history.")
    added: list[str] = []
    changed: list[Changed] = []
    deleted: list[str] = []
    for record in history:
        if not isinstance(record, dict):
            raise ProviderError(502, "Gmail returned invalid history records.")
        for entry in _entries(record, "messagesAdded"):
            added.append(_message(entry, "added")["id"])
        for entry in _entries(record, "messagesDeleted"):
            deleted.append(_message(entry, "deleted")["id"])
        for key, is_added in (("labelsAdded", True), ("labelsRemoved", False)):
            for entry in _entries(record, key):
                message = _message(entry, key)
                labels = entry.get("labelIds", [])
                if not isinstance(labels, list) or not all(isinstance(x, str) for x in labels):
                    raise ProviderError(502, f"Gmail returned invalid {key} labels.")
                thread_id = message.get("threadId")
                changed.append(
                    Changed(
                        message_id=message["id"],
                        thread_id=thread_id if isinstance(thread_id, str) else "",
                        labels=tuple(labels),
                        added=is_added,
                    )
                )
    return History(tuple(added), tuple(changed), tuple(deleted))


def _entries(record: dict[str, Any], key: str) -> list[Any]:
    entries = record.get(key, [])
    if not isinstance(entries, list):
        raise ProviderError(502, "Gmail returned invalid history records.")
    return entries


def _message(entry: Any, kind: str) -> dict[str, Any]:
    message = entry.get("message") if isinstance(entry, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get("id"), str):
        raise ProviderError(502, f"Gmail returned an invalid {kind} message.")
    return message


__all__ = ["Changed", "History", "parse"]
