"""Model adapters for the ``ppma.gateway`` capability ports (Anthropic, OpenAI, JEV, fake, ...)."""

from ppma.adapters.models.fake import (
    FakeDecider,
    FakeEmbedder,
    FakeExtractor,
    FakeGenerator,
    FakePerceiver,
)

__all__ = [
    "FakeDecider",
    "FakeEmbedder",
    "FakeExtractor",
    "FakeGenerator",
    "FakePerceiver",
]
