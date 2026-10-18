"""Ephemeral correlation token for per-request diagnostics (#688).

The Runtime sets this to a hashed trigger ID while running Core.handle; model asks can
read it without depending on Runtime. It is never stored in domain state or an event.
"""

from contextvars import ContextVar

TRACE_TOKEN: ContextVar[str | None] = ContextVar("ppma_trace_token", default=None)
"""The non-secret, fixed-length hex digest for the current trigger, or None."""
