"""Shared helpers for the contract test suite (not part of the published package)."""

from collections.abc import Callable
from typing import Any

import pytest

from ppma_contracts.envelope import Message

_VALID_EVENT: dict[str, Any] = {
    "id": "01J9Q0GRYV4F8E6PXZB6H0X9M0",
    "kind": "event",
    "type": "notes.page_saved",
    "space": "user-1",
    "source": {"app": "notes", "app_version": "1.0.0"},
    "occurred_at": "2026-10-09T00:00:00Z",
}


def build_message(**overrides: Any) -> Message:
    """Build a valid event ``Message``, overriding any field by keyword."""
    data = dict(_VALID_EVENT)
    data.update(overrides)
    return Message.model_validate(data)


@pytest.fixture
def make_message() -> Callable[..., Message]:
    """Factory for valid messages, overridable per field."""
    return build_message
