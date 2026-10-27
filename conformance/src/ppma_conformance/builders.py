"""Helpers to construct valid spaces, events, commands and the conformance manifest.

The suite builds every input through these helpers so that a backend is exercised over HTTP with
well-formed contract messages (docs/contract.md §3, §5). They are unit-tested in
``conformance/tests``.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect

CONFORMANCE_APP = "conformance"
CONFORMANCE_VERSION = "0.1.0"
TOUCH_TOOL = "conformance.touch"


def new_space() -> str:
    """Return a fresh, unique space id for one test."""
    return f"conf-{new_ulid().lower()}"


def utcnow() -> datetime:
    """Return the current time, timezone-aware UTC."""
    return datetime.now(UTC)


def conformance_source() -> Source:
    """The ``Source`` of every message the suite emits."""
    return Source(app=CONFORMANCE_APP, app_version=CONFORMANCE_VERSION)


def make_event(
    space: str,
    type: str,
    *,
    source: Source | None = None,
    occurred_at: datetime | None = None,
    payload: dict[str, Any] | None = None,
    causation_id: str | None = None,
    correlation_id: str | None = None,
) -> Message:
    """Build a valid ``kind="event"`` message from the conformance app."""
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type,
        space=space,
        source=source or conformance_source(),
        occurred_at=occurred_at or utcnow(),
        causation_id=causation_id,
        correlation_id=correlation_id,
        payload=payload or {},
    )


def make_command(
    space: str,
    type: str,
    target: str,
    *,
    source: Source | None = None,
    occurred_at: datetime | None = None,
    expires_at: datetime | None = None,
    payload: dict[str, Any] | None = None,
    confidence: float = 0.8,
    rationale: str = "test command",
    decision_id: str | None = None,
) -> Message:
    """Build a valid ``kind="command"`` message (used to prove commands are rejected)."""
    occurred = occurred_at or utcnow()
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type,
        space=space,
        source=source or conformance_source(),
        target=target,
        occurred_at=occurred,
        expires_at=expires_at or occurred + timedelta(hours=1),
        payload=payload or {},
        confidence=confidence,
        rationale=rationale,
        decision_id=decision_id or new_ulid(),
    )


def manifest_for(app: str) -> AppManifest:
    """A minimal valid manifest for ``app`` with a single ``<app>.touch`` tool.

    The tool omits ``default_threshold`` on purpose: it exercises the effect default (a
    reversible update seeds 0.7, ADR-0045).
    """
    return AppManifest(
        app=app,
        version="1.0.0",
        display_name=app.title(),
        tools=[
            ToolDecl(
                name=f"{app}.touch",
                description="Touch a resource.",
                input_schema={"type": "object"},
                effect=ToolEffect.UPDATE,
                reversible=True,
            )
        ],
    )


def conformance_manifest() -> AppManifest:
    """The test manifest for app ``conformance`` (one tool, effect default 0.7)."""
    return manifest_for(CONFORMANCE_APP)
