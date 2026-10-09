"""Converse request and streamed frames (docs/contract.md §8).

The converse endpoint streams reply frames over SSE; each frame is discriminated by its
``type`` field. Commands issued during a reply are delivered on ``/stream``, never inline.
"""

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from ppma_contracts.base import AppId, ContractModel, NonEmptyStr
from ppma_contracts.envelope import ResourceRef
from ppma_contracts.ids import Ulid


class ConverseRequest(ContractModel):
    """A user turn in a converse thread (docs/contract.md §8)."""

    app: AppId = Field(description="The app hosting the chat.")
    text: NonEmptyStr = Field(description="The user's message.")
    resources: list[ResourceRef] = Field(default_factory=list)
    correlation_id: str | None = Field(default=None, description="Continue an existing thread.")


class ConverseDelta(ContractModel):
    """A streamed chunk of the reply text."""

    type: Literal["converse.delta"] = "converse.delta"
    text: str


class ConverseDone(ContractModel):
    """Terminal frame: the reply is complete."""

    type: Literal["converse.done"] = "converse.done"
    decision_id: Ulid
    correlation_id: str | None = None


class ConverseError(ContractModel):
    """The converse failed."""

    type: Literal["converse.error"] = "converse.error"
    detail: str


ConverseFrame = Annotated[ConverseDelta | ConverseDone | ConverseError, Field(discriminator="type")]
"""A single SSE ``data:`` payload, discriminated on ``type``."""

CONVERSE_FRAME_ADAPTER = TypeAdapter(ConverseFrame)
