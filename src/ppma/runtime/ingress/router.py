"""System-1 router: fast triage of an inbound event into a lane (ARCHITECTURE.md §2, 01).

For every recorded app event the router returns the lane it should be queued on, or ``None`` when
the event only needs recording. ``user.*`` events go straight to the interactive lane: a user is
waiting, so they outrank app facts and are never triaged away. Other reserved standard types skip
the ``decide`` port and go straight to the background lane; app-specific types are triaged by the
System-1 ``decide`` port so most drops land outside the pond without any model reasoning.
"""

import logging
from typing import Protocol

from ppma.core.triggers import BACKGROUND as BACKGROUND_PROFILE
from ppma.core.triggers import INTERACTIVE as INTERACTIVE_PROFILE
from ppma.hyper_agent.ports.models import Decider, DecideRequest
from ppma_contracts.envelope import Message
from ppma_contracts.standard import IMPORT_FINISHED, IMPORT_STARTED, STANDARD_TYPES

logger = logging.getLogger(__name__)

_USER_NAMESPACE = "user."
_IMPORT_NAMESPACE = "import."


class Routing(Protocol):
    """Maps a recorded inbound message to a lane name, or ``None`` for record-only."""

    async def route(self, message: Message) -> str | None: ...


class ImportSessions(Protocol):
    """What the v0 router asks the Core: the space's open import session, if any."""

    def import_open(self, space: str) -> bool: ...

    def open_import_id(self, space: str) -> str | None: ...


class Router:
    """Maps an inbound message to a lane name, or ``None`` for record-only."""

    def __init__(self, decider: Decider) -> None:
        self._decider = decider

    async def route(self, message: Message) -> str | None:
        if message.type.startswith(_USER_NAMESPACE):
            return INTERACTIVE_PROFILE.name
        if message.type.startswith(_IMPORT_NAMESPACE):
            # An import session is a v0 feature (spec §6.6); the legacy pipeline records the
            # session messages and runs no intake on them.
            return None
        if message.type in STANDARD_TYPES:
            return BACKGROUND_PROFILE.name
        request = DecideRequest(
            state=message.model_dump_json(),
            question="Does this event need attention now?",
            options=("ignore", "attend"),
            task="runtime.triage",
        )
        try:
            decision = await self._decider.decide(request)
        except Exception:
            # Fail open: a recorded event must never lose its routing. A retried event would be
            # deduped and skipped, so routing it to the background lane is the only safe fallback.
            logger.exception("decider failed during triage; routing to the background lane")
            return BACKGROUND_PROFILE.name
        return BACKGROUND_PROFILE.name if decision.value == "attend" else None


class V0Router:
    """Lane routing for ``--core v0``: no System-1 triage, the gate is in the Ingestor (spec §16).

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
        if message.type in STANDARD_TYPES:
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
