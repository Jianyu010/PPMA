"""Ephemeral per-request diagnostics: the hashed trigger token (#688) and the span context (#1530).

``TRACE_TOKEN`` is the original task-local, hashed trigger id the Runtime sets while it runs the
Core; model asks read it without depending on the Runtime. It stays, unchanged, so old log lines
still line up with new profile records.

``PROFILE_CONTEXT`` is the newer, immutable diagnostic identity of the span the current task is
inside. It carries ids and the hashed token only: never a prompt, a path, a work URI or a user's
text. A profiler sets it on entering a span and resets it on leaving, so unrelated tasks that
start afterwards inherit nothing.
"""

from contextvars import ContextVar
from dataclasses import dataclass

TRACE_TOKEN: ContextVar[str | None] = ContextVar("ppma_trace_token", default=None)
"""The non-secret, fixed-length hex digest for the current trigger, or None."""


@dataclass(frozen=True, slots=True)
class ActiveProfile:
    """The immutable diagnostic identity of one span of one trace (never business state).

    ``parent_span_id`` is the span this one hangs from, ``None`` for a root span.
    ``trigger_token`` is the same hashed digest ``TRACE_TOKEN`` carries, when the trace has one.
    """

    trace_id: str
    span_id: str | None = None
    parent_span_id: str | None = None
    trigger_token: str | None = None


PROFILE_CONTEXT: ContextVar[ActiveProfile | None] = ContextVar("ppma_profile_context", default=None)
"""The task-local diagnostic span, or ``None`` outside any collected trace."""
