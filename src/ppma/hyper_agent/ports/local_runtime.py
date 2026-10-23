"""What a local model runtime must offer to be installable and usable (#773 §8.3, §8.4).

A local model does not arrive as one file: a runtime owns a model store, resolves a tag to a
manifest digest, pulls blobs and answers inference on loopback. This port is the management side of
that — version, list, pull with progress, remove — so the install flow can prepare a runtime,
download, verify what actually landed and clean up, without knowing which runtime it is.

Two rules follow from what a local runtime *is*, and both are the adapter's job to keep:

* It is reachable on loopback only. Inference, health and management calls never go through an
  environment proxy (§12), because a proxy would sit between the owner and their own machine.
* A tag is not a digest. What was pulled has to be compared with the digest the owner's choice
  pinned, so "the pull said success" is never mistaken for "the bytes are the reviewed ones".

The numbers in a pull are the runtime's own account of its progress, not a promise that a 100%
figure means the model can answer: only a synthetic call afterwards proves that (§8.4).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from pydantic import BaseModel, Field


class PulledModel(BaseModel):
    """A model the runtime holds, with the manifest digest it actually resolved the tag to."""

    model: str = Field(min_length=1)
    digest: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)


class PullProgress(BaseModel):
    """One step of a pull, as the runtime reports it; bytes are ``None`` when it does not say."""

    status: str = ""
    completed_bytes: int | None = Field(default=None, ge=0)
    total_bytes: int | None = Field(default=None, ge=0)


class LocalRuntimeError(RuntimeError):
    """The runtime could not do what was asked: gone, refused, or answered something unusable.

    ``transient`` says whether trying again could help — a dropped connection can, a malformed
    answer cannot — so the install record can tell a retryable download failure from a broken one.
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


class LocalRuntime(Protocol):
    """The management side of a local runtime, all of it on loopback."""

    def version(self) -> str:
        """The runtime's own version, so a minimum can be enforced before a pull is attempted."""
        ...

    def models(self) -> tuple[PulledModel, ...]:
        """What the runtime already holds; the source of truth for "is this model here"."""
        ...

    def pull(
        self, model: str, *, on_progress: Callable[[PullProgress], None] = lambda _: None
    ) -> PulledModel:
        """Download a tag and answer what it resolved to, reporting progress as it goes.

        The answer's ``digest`` is the manifest digest, which the caller compares with the pinned
        one: a pull that reported success but resolved a different manifest is a verification
        failure, not an install.
        """
        ...

    def remove(self, model: str) -> None:
        """Delete a model this PPMA installed; the caller has already checked it owns it."""
        ...
