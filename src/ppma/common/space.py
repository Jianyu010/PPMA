"""The space the current model question is asked for (#1199).

The Core sets this while it handles a trigger, so an engine adapter can keep per-space state
(a codex session) without depending on the Core. It is never stored in domain state or an event.
"""

from contextvars import ContextVar

ASK_SPACE: ContextVar[str | None] = ContextVar("ppma_ask_space", default=None)
"""The space of the trigger being handled, or ``None`` outside one."""
