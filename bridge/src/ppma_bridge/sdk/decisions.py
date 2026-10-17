"""How an app UI answers a pending command: accept, modify, reject or dismiss.

``AppRuntime.confirm`` takes one of these. ``accept``, ``reject`` and ``dismiss`` are ready-made
constants; ``modify(args)`` builds a decision carrying the user's edited arguments. The shapes
mirror ``OutcomeStatus`` (docs/contract.md §4, §6).
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class DecisionAction(StrEnum):
    """The four ways a user can answer an asked command."""

    ACCEPT = "accept"
    MODIFY = "modify"
    REJECT = "reject"
    DISMISS = "dismiss"


@dataclass(frozen=True)
class Decision:
    """A user's answer to a pending confirmation (the ask path)."""

    action: DecisionAction
    args: dict[str, Any] | None = field(default=None)


accept: Decision = Decision(DecisionAction.ACCEPT)
"""Execute the command exactly as PPMA issued it (``status: executed``)."""

reject: Decision = Decision(DecisionAction.REJECT)
"""Explicitly say no (``status: rejected``, ``path: asked``)."""

dismiss: Decision = Decision(DecisionAction.DISMISS)
"""Close the ask without accepting or rejecting (``status: dismissed``, ``path: asked``)."""


def modify(args: dict[str, Any]) -> Decision:
    """Execute the command with ``args`` instead of the issued ones (``status: modified``)."""
    return Decision(DecisionAction.MODIFY, args=dict(args))
