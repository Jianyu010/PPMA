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
:class:`PromotionRules` for that target and, when it is activated, calls
:meth:`PromotableDelivery.promote`. Nothing here names pull requests: a second scenario only
reports its own ``kind`` and implements the one extra method.
"""

import re
from collections.abc import Mapping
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
    "PromotionRules",
    "Withheld",
    "canonical_target",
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

    The owner sets this per target; it is never chosen by a model. ``ask`` is the default
    because activation is outward-facing: the owner confirms it, exactly as they confirm a
    delivery (ADR-0049), and the Runtime records it for the owner route to execute.
    """

    AUTO = "auto"
    """Activate at once, as the delivery completes."""
    ASK = "ask"
    """Record the publication as pending; the owner activates it explicitly."""
    NEVER = "never"
    """Leave the publication withheld; PPMA never activates it, not even on an owner request."""


_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*")
"""An RFC 3986 scheme: the selector that names one target's whole scheme."""

_QUERY_PAIR = re.compile(r"[^=&\s]+=[^=&\s]+")
"""One ``name=value`` pair of a target's query: a bare name names nothing a record can hold."""

_SPACE = re.compile(r"\s")
"""A target is a URI, so no part of it carries a space; one would name nothing a record can."""


def canonical_target(target: str) -> str:
    """The one spelling the owner's rules and the Runtime's lock compare a target by.

    A scheme is case-insensitive for every target (RFC 3986), so ``Mail://me`` and ``mail://me``
    name one publication, exactly as the adapter lookup and the owner's policy already read it.
    Below the scheme, case is folded only where the scheme says it carries no meaning: GitHub
    repository names ignore case (#2211 review F8); a base query never is.
    """
    location, separator, query = target.partition("?")
    scheme, mark, rest = location.partition("://")
    if not mark:
        return target
    folded = scheme.casefold()
    if folded == "github":
        return f"github://{rest.casefold()}{separator}{query}"
    if scheme != folded:
        return f"{folded}://{rest}{separator}{query}"
    return target


@dataclass(frozen=True, slots=True)
class PromotionRules:
    """The owner's activation policy, by whole target and by scheme (ADR-0053 §2).

    A selector is either a scheme (``github``) or a whole target (``github://owner/repo``), and
    the most specific one wins: a target's own rule decides it, otherwise its scheme's rule, and
    a scheme nobody named asks. Selectors fold exactly like the committed record's target
    (:func:`canonical_target`), so a rule written in another case still names the same
    publication, and a rule can never quietly address a different one.
    """

    schemes: Mapping[str, PromotionPolicy]
    targets: Mapping[str, PromotionPolicy]
    """Keyed by canonical target, base query included: ``github://owner/repo?base=main``."""

    @classmethod
    def of(cls, entries: Mapping[str, PromotionPolicy | str]) -> "PromotionRules":
        """Rules from ``selector -> policy`` pairs, refusing a selector that names nothing.

        A policy is read in any case, so the same setting does not behave differently for being
        written in a file or in a variable. Two selectors that fold into one are refused as well:
        the owner wrote two rules for one publication, and letting the later one win would decide
        their activation by file order.
        """
        schemes: dict[str, PromotionPolicy] = {}
        targets: dict[str, PromotionPolicy] = {}
        for selector, raw in entries.items():
            key = selector.strip()
            if isinstance(raw, PromotionPolicy):
                policy = raw
            else:
                try:
                    policy = PromotionPolicy(raw.strip().lower())
                except ValueError as exc:
                    raise ValueError(
                        f"a promotion policy must be auto, ask or never: {raw!r}"
                    ) from exc
            scheme, mark, location = key.partition("://")
            if mark:
                if not _SCHEME.fullmatch(scheme.casefold()):
                    raise ValueError(
                        f"a promotion selector must be a scheme or a target: {selector!r}"
                    )
                path, has_query, query = location.partition("?")
                if not path.strip():
                    raise ValueError(f"a promotion target selector names no target: {selector!r}")
                if _SPACE.search(key):
                    raise ValueError(f"a promotion target selector holds no space: {selector!r}")
                if has_query and not all(_QUERY_PAIR.fullmatch(part) for part in query.split("&")):
                    raise ValueError(
                        f"a promotion target selector's query is name=value: {selector!r}"
                    )
                canonical = canonical_target(key)
                if canonical in targets:
                    raise ValueError(f"two promotion rules name one selector: {selector!r}")
                targets[canonical] = policy
            elif _SCHEME.fullmatch(scheme.casefold()):
                folded = scheme.casefold()
                if folded in schemes:
                    raise ValueError(f"two promotion rules name one selector: {selector!r}")
                schemes[folded] = policy
            else:
                raise ValueError(f"a promotion selector must be a scheme or a target: {selector!r}")
        return cls(schemes=schemes, targets=targets)

    def for_target(self, target: str) -> PromotionPolicy:
        """The policy for one whole target: its own rule, else its scheme's, else ``ask``.

        A rule that names a GitHub repository also decides that repository's deliveries whatever
        base they name: a base query refines the revision, not the destination, exactly as the
        Runtime locks and adopts the two spellings as one publication. A rule that names the base
        itself is more specific, so it wins over the repository's.
        """
        canonical = canonical_target(target)
        own = self.targets.get(canonical)
        if own is None and canonical.startswith("github://"):
            own = self.targets.get(canonical.partition("?")[0])
        if own is not None:
            return own
        return self.schemes.get(canonical.partition("://")[0].casefold(), PromotionPolicy.ASK)

    def __bool__(self) -> bool:
        """Whether the owner named any rule at all."""
        return bool(self.schemes or self.targets)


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
