"""Command deadlines: every command gets an ``expires_at`` before it is committed (ADR-0011).

PPMA always sets a deadline on a command (docs/contract.md §3); after it the app must not execute
and reports ``expired``. ``ExpiryPolicy`` turns a ``CommandDraft`` into a concrete deadline using a
per-type override or a default, so a handler can leave ``expires_at`` unset and the Core fills
it in just before commit.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from ppma.core.decisions import CommandDraft

_DEFAULT_PER_TYPE: Mapping[str, timedelta] = {
    "ui.notify": timedelta(hours=1),
    "ui.ask": timedelta(hours=24),
}


@dataclass(frozen=True, slots=True)
class ExpiryPolicy:
    """Maps each command type to its deadline, falling back to a 24-hour default.

    ``per_type=None`` uses the contract defaults (``ui.notify`` 1 h, ``ui.ask`` 24 h).
    """

    default: timedelta = timedelta(hours=24)
    per_type: Mapping[str, timedelta] | None = None
    grace: timedelta = timedelta(seconds=60)
    """How long after ``expires_at`` app silence is called (ADR-0011): an outcome may still
    arrive in this window, so the expiry timer is due at ``expires_at + grace``."""

    def lifetime(self, type_: str) -> timedelta:
        """The lifetime a command of ``type_`` gets when nothing set one: its per-type ttl, or
        the default. A handler may set a shorter ``expires_at`` of its own, never a longer one
        than this (#1043 caps a Commander-set ``ui.ask`` deadline at it)."""
        per_type = _DEFAULT_PER_TYPE if self.per_type is None else self.per_type
        return per_type.get(type_, self.default)

    def deadline(self, draft: CommandDraft, now: datetime) -> datetime:
        """The deadline for ``draft``: ``now`` plus its type's ttl, or the default."""
        return now + self.lifetime(draft.type)
