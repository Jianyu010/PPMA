"""Router: which lane a recorded message is queued on, or none (plan 2026-10-16 §9.2).

There is no model call here: whether an app event matters is the Core's question (the
Ingestor's gate, spec §16). ``user.*`` events go straight to the interactive lane: a user is
waiting, so they outrank app facts and are never triaged away. Standard types (``command.outcome``,
``import.*``, …) go to the background lane; an app event or an ``import.item`` recorded while the
space has an open import session goes to **no lane** (record only: batch intake reads it from the
ledger when the session closes); every other app event goes to the background lane.
"""

from typing import Protocol

from ppma.core.liveness import STREAM_STATUS
from ppma.core.triggers import BACKGROUND as BACKGROUND_PROFILE
from ppma.core.triggers import INTERACTIVE as INTERACTIVE_PROFILE
from ppma_contracts.envelope import Message
from ppma_contracts.standard import IMPORT_FINISHED, IMPORT_ITEM, IMPORT_STARTED, STANDARD_TYPES

_USER_NAMESPACE = "user."
_IMPORT_NAMESPACE = "import."


class Routing(Protocol):
    """Maps a recorded inbound message to a lane name, or ``None`` for record-only."""

    async def route(self, message: Message) -> str | None: ...


class ImportSessions(Protocol):
    """What the router asks the Core: the space's open import session, if any."""

    def import_open(self, space: str) -> bool: ...

    def open_import_id(self, space: str) -> str | None: ...


class Router:
    """Lane routing by message kind; holds an open import session's members for batch intake.

    ``user.*`` events go to the interactive lane; standard types (``command.outcome``,
    ``import.*``, …) to the background lane; an app event recorded while the space has an open
    import session goes to **no lane** (record only: batch intake reads it from the ledger when
    the session closes, plan §9.1); every other app event to the background lane.

    The doorbell routes a whole batch before it records any of it, so the Core's flag lags the
    batch: the router follows the session markers it routes (an ``import.started`` opens, the
    matching ``import.finished`` closes) until the Core's recorded state has caught up with them.
    """

    def __init__(self, core: ImportSessions) -> None:
        self._core = core
        self._opening: dict[str, str] = {}
        self._closing: dict[str, str] = {}

    async def route(self, message: Message) -> str | None:
        space = message.space
        if message.type.startswith(_USER_NAMESPACE):
            return INTERACTIVE_PROFILE.name
        if message.type == IMPORT_STARTED:
            self._opening[space] = str(message.payload.get("import_id", ""))
            self._closing.pop(space, None)
            return BACKGROUND_PROFILE.name
        if message.type == IMPORT_FINISHED:
            import_id = str(message.payload.get("import_id", ""))
            if self._opening.get(space) == import_id:
                self._opening.pop(space, None)
            elif self._core.open_import_id(space) == import_id:
                self._closing[space] = import_id
            return BACKGROUND_PROFILE.name
        if message.type == STREAM_STATUS or (
            message.type in STANDARD_TYPES and message.type != IMPORT_ITEM
        ):
            return BACKGROUND_PROFILE.name
        if self._open_session(space) is not None:
            return None
        return BACKGROUND_PROFILE.name

    def _open_session(self, space: str) -> str | None:
        """The session a message routed now belongs to: the markers routed ahead of it in the
        batch, else the Core's recorded state; a marker is forgotten once the Core has it."""
        recorded = self._core.open_import_id(space)
        opening = self._opening.get(space)
        if opening is not None:
            if recorded != opening:
                return opening
            self._opening.pop(space, None)
        closing = self._closing.get(space)
        if closing is not None:
            if recorded == closing:
                return None
            self._closing.pop(space, None)
        return recorded
