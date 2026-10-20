"""The context every handler receives: which command, which tool, and the arguments to apply.

The runtime hands a :class:`ToolCall` to every tool, local-tool and standard-command handler.
``command_id`` lets an external-effect handler use the command's id as its provider idempotency key
(ARCHITECTURE.md §2); ``tool`` is the command type; ``args`` are the arguments actually executed
(the user's edited arguments on the modify path). This module names no app.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToolCall:
    """The command a handler is running for: its id, tool name, args and issuing decision."""

    command_id: str
    """The command's id; an external handler uses it as its provider idempotency key."""
    tool: str
    """The command type (the tool name)."""
    args: dict[str, Any]
    """The arguments actually executed (the user's edited arguments on the modify path)."""
    decision_id: str | None = None
    """The ``decision_id`` of the issuing command, for a UI's "Why?" (``explain``)."""


class Refused(Exception):
    """Domain-level refusal: report ``rejected`` rather than a handler failure.

    A refusal is the handler's word that it applied no effect: raise it before starting any
    part of the effect, never after a write that may have landed — ``rejected`` asserts
    nothing was applied, and no reconcile hook runs to question it after the fact.
    """

    def __init__(self, reason: str) -> None:
        if not reason or not reason.strip():
            raise ValueError("a refusal requires a non-empty reason")
        self.reason = reason
        super().__init__(reason)


type Handler = Callable[[ToolCall], Awaitable[Any]]
"""An async handler for a manifest tool (any effect) or a standard command.

A ``create``/``update``/``delete`` effect is admitted only with a registered ``reconcile`` hook,
because the effect happens outside the SDK store and cannot commit with its outcome."""

type LocalHandler = Callable[[ToolCall, sqlite3.Connection], Any]
"""A sync handler for a local (``create``/``update``/``delete``) effect; runs in one transaction."""
