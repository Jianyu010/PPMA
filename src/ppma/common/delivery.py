"""The outbound delivery port: hand an accepted mission result to an external target.

A target is addressed by a URI (``github://owner/name``) and receives one self-contained
request: the patch, the revision it applies to, and the branch, title and body the owner
confirmed. It returns a receipt. It never decides whether delivery is allowed, never reads
PPMA state and never touches the mission workspace.

The Runtime's ``ppma.runtime.outbound`` owns authorization, idempotency and the committed
record; the concrete targets live beside the composition root and are wired in
``ppma.bootstrap`` (AGENTS.md invariant 6). This module imports no component, so a target
adapter can depend on it without pulling in the Core or the Runtime.

The request carries the mission's code-change payload today (a patch and the revision it
applies to). A future delivery kind grows the request — another payload field, another target
scheme — without changing this port, the authorization rule, or the committed record.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

__all__ = ["DeliveryReceipt", "DeliveryRequest", "DeliveryTarget"]


@dataclass(frozen=True, slots=True)
class DeliveryRequest:
    """One confirmed delivery: everything a target needs, and nothing it may decide."""

    delivery_id: str
    """The committed record this attempt belongs to; a retry reuses it."""
    space: str
    dispatch_id: str
    target: str
    """The owner's target URI, exactly as it was confirmed (``github://owner/name``)."""
    repository: str | None
    """The normalized ``owner/name`` the dispatch's work named, or ``None`` when the work named
    no repository. A repo-bound target must never receive another repository's patch."""
    base: str
    """The commit the patch applies to, as collected by the mission checkout."""
    branch: str
    """The branch the target must create; deterministic for one dispatch."""
    title: str
    body: str
    patch: bytes
    created_at: datetime
    """When the delivery was first requested; a retry keeps it, so the commit is stable."""
    update_url: str | None = None
    """An existing PPMA PR to advance, never a model-selected arbitrary branch."""
    expected_head: str | None = None


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    """What one target established. A failure is a value, not an exception, by design."""

    ok: bool
    message: str = ""
    url: str | None = None
    commit: str | None = None
    retryable: bool = False


class DeliveryTarget(Protocol):
    """One way out: a target scheme and the deterministic write it performs."""

    @property
    def name(self) -> str:
        """The URI scheme this target serves (``github``, later ``webhook`` and so on)."""
        ...

    def repository(self, target: str) -> str | None:
        """The normalized repository ``target`` names, or ``None`` when it is not repo-bound.

        The Runtime compares it with the repository the dispatch's work named, so a patch can
        never be delivered to a repository the mission did not work in.
        """
        ...

    async def deliver(self, request: DeliveryRequest) -> DeliveryReceipt:
        """Perform the delivery; never raise for an expected refusal (return ``ok=False``)."""
        ...
