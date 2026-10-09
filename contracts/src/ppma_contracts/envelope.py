"""Message envelope for both directions (docs/contract.md §3).

One envelope carries both facts (``kind="event"``) and intents (``kind="command"``).
The validators encode the receiver's differing obligations: commands carry the
command-only fields, events forbid them.
"""

from enum import StrEnum
from typing import Any, Self

from pydantic import Field, model_validator

from ppma_contracts.base import (
    AppId,
    ContractModel,
    MessageType,
    NonEmptyStr,
    Probability,
    UtcDatetime,
)
from ppma_contracts.ids import Ulid


class Kind(StrEnum):
    """Whether a message is a fact or an intent (docs/contract.md §3)."""

    EVENT = "event"
    COMMAND = "command"


class ResourceRef(ContractModel):
    """A reference to app-owned content instead of the bytes themselves."""

    uri: NonEmptyStr = Field(description="URI of the content, e.g. ``notes://page/123``.")
    mime_type: str | None = Field(default=None, description="Media type of the content.")
    title: str | None = Field(default=None, description="Human-readable title.")


class Source(ContractModel):
    """Who produced the message."""

    app: AppId = Field(description='App id; PPMA-originated messages use ``app: "ppma"``.')
    app_version: NonEmptyStr = Field(description="Version of the producing app.")
    device: str | None = Field(default=None, description="Device the app runs on.")


class Message(ContractModel):
    """The single envelope for both directions (docs/contract.md §3)."""

    id: Ulid = Field(description="Producer-generated ULID. Idempotency key.")
    kind: Kind = Field(
        description="Event = fact, past tense, may be ignored. Command = intent, "
        "must get an outcome."
    )
    type: MessageType = Field(
        description="Dotted, namespaced: ``notes.page_saved``, ``calendar.add_block``, "
        "``command.outcome``."
    )
    space: NonEmptyStr = Field(description="Scope of every message; v0: one space per user.")
    source: Source = Field(description="The app that produced this message.")
    target: AppId | None = Field(
        default=None,
        description="App id. Required for commands. Events without target go to all "
        "subscribed apps.",
    )
    occurred_at: UtcDatetime = Field(description="When it happened at the source (UTC).")
    causation_id: str | None = Field(
        default=None,
        description="The message that directly caused this one (outcome → its command).",
    )
    correlation_id: str | None = Field(
        default=None, description="Groups a chain (one converse turn, one dispatch)."
    )
    payload: dict[str, Any] = Field(
        default_factory=dict,
        description="Validated against the schema declared for ``type`` (manifest or "
        "standard type).",
    )
    resources: list[ResourceRef] = Field(
        default_factory=list,
        description="References to app-owned content (``notes://page/123``) instead of bytes.",
    )
    confidence: Probability | None = Field(
        default=None,
        description="Command only, required. Calibrated P(command is correct as issued).",
    )
    rationale: NonEmptyStr | None = Field(
        default=None,
        description="Command only, required. One human-readable line: why.",
    )
    decision_id: Ulid | None = Field(
        default=None,
        description="Command only, required. Handle for ``explain``.",
    )
    expires_at: UtcDatetime | None = Field(
        default=None,
        description="Command only, required. PPMA always sets a deadline; after it the app "
        "must not execute and reports ``expired``.",
    )

    @model_validator(mode="after")
    def _check_kind_consistency(self) -> Self:
        if self.kind is Kind.COMMAND:
            missing = [
                name
                for name in ("target", "confidence", "rationale", "decision_id", "expires_at")
                if getattr(self, name) is None
            ]
            if missing:
                raise ValueError(f"command messages require: {', '.join(missing)}")
        else:
            forbidden = [
                name
                for name in ("confidence", "rationale", "decision_id", "expires_at")
                if getattr(self, name) is not None
            ]
            if forbidden:
                raise ValueError(f"event messages must not set: {', '.join(forbidden)}")
        if self.expires_at is not None and self.expires_at <= self.occurred_at:
            raise ValueError("expires_at must be after occurred_at")
        return self

    @property
    def is_command(self) -> bool:
        """True for ``kind="command"`` (an intent that must get an outcome)."""
        return self.kind is Kind.COMMAND

    @property
    def is_event(self) -> bool:
        """True for ``kind="event"`` (a past-tense fact)."""
        return self.kind is Kind.EVENT
