"""Batch ingestion of app events and its result (docs/contract.md §8).

``POST /v0/spaces/{space}/messages`` always takes a batch body — even for a single message —
so there is one schema and no union. ``IngestResult`` reports which ids were newly recorded
and which were already seen; duplicates are still a success (at-least-once delivery).
"""

from pydantic import Field

from ppma_contracts.base import ContractModel
from ppma_contracts.envelope import Message


class MessageBatch(ContractModel):
    """Body of ``POST /v0/spaces/{space}/messages`` (docs/contract.md §8)."""

    messages: list[Message] = Field(
        min_length=1, max_length=100, description="The messages to ingest."
    )


class IngestResult(ContractModel):
    """Result of ``POST /messages`` (docs/contract.md §8)."""

    accepted: list[str] = Field(default_factory=list, description="Ids newly recorded.")
    duplicates: list[str] = Field(
        default_factory=list,
        description="Ids already seen; still a success (at-least-once delivery).",
    )
