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

Publication and activation are two acts. A target may publish something without making it
active — a draft pull request that starts no CI, a document shared with no one, a message saved
unsent — and report it as :class:`Withheld`. The Runtime then applies the owner's
:class:`PromotionPolicy` for that scheme and, when it is activated, calls
:meth:`PromotableDelivery.promote`. Nothing here names pull requests: a second scenario only
reports its own ``kind`` and implements the one extra method.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

__all__ = [
    "DeliveryReceipt",
    "DeliveryRequest",
    "DeliveryTarget",
    "PromotableDelivery",
    "PromotionPolicy",
    "PromotionReceipt",
    "PromotionRequest",
    "Withheld",
]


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
class Withheld:
    """How a target published an artifact without activating it (a draft pull request, say).

    Activation is a second, outward-facing act — CI starts, reviewers are notified, a recipient
    sees the file — so the target reports it instead of performing it, and the Runtime decides it
    from the owner's policy for that scheme.
    """

    kind: str
    """The target's word for the inactive state (``draft``), echoed to the promotion."""
    url: str | None = None
    """Where the withheld publication lives, when the receipt's URL is not enough to name it."""
    expected_head: str | None = None
    """The revision the publication was made at; a promotion never activates another one."""


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    """What one target established. A failure is a value, not an exception, by design."""

    ok: bool
    message: str = ""
    url: str | None = None
    commit: str | None = None
    retryable: bool = False
    withheld: Withheld | None = None
    """Set when the target published the artifact without activating it."""


class PromotionPolicy(StrEnum):
    """What PPMA does when a target withholds what it just published.

    The owner sets this per target scheme; it is never chosen by a model. ``ask`` is the default
    because activation is outward-facing: the owner confirms it, exactly as they confirm a
    delivery (ADR-0049), and the Runtime records it for the owner route to execute.
    """

    AUTO = "auto"
    """Activate at once, as the delivery completes."""
    ASK = "ask"
    """Record the publication as pending; the owner activates it explicitly."""
    NEVER = "never"
    """Leave the publication withheld; PPMA never activates it, not even on an owner request."""


@dataclass(frozen=True, slots=True)
class PromotionRequest:
    """One activation of a withheld publication the Runtime recorded."""

    delivery_id: str
    space: str
    dispatch_id: str
    target: str
    kind: str
    """The withdrawal the target reported (``draft``), so it can check it is the one it knows."""
    url: str
    expected_head: str | None
    """The published revision; the target must verify it still names the publication."""


@dataclass(frozen=True, slots=True)
class PromotionReceipt:
    """What one promotion established. A failure is a value, not an exception, by design."""

    ok: bool
    message: str = ""
    url: str | None = None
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


@runtime_checkable
class PromotableDelivery(Protocol):
    """A target that can activate a publication it withheld.

    Separate from :class:`DeliveryTarget` so a target that publishes active artifacts (a
    webhook, a message board) stays one protocol: the Runtime promotes only a target that
    reports ``withheld`` *and* implements this, and refuses the rest with a typed error.
    """

    async def promote(self, request: PromotionRequest) -> PromotionReceipt:
        """Activate the publication, verifying it is still the recorded one."""
        ...
