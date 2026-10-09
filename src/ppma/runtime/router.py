"""System-1 router: fast triage of an inbound event into a lane (docs/architecture.md §2, 01).

For every recorded app event the router returns the lane it should be queued on, or ``None`` when
the event only needs recording. Reserved standard types skip the ``decide`` port and go straight
to the background lane; app-specific types are triaged by the System-1 ``decide`` port so most
drops land outside the pond without any model reasoning.
"""

import logging

from ppma.epistemic.triggers import BACKGROUND as BACKGROUND_PROFILE
from ppma.gateway.models import Decider, DecideRequest
from ppma_contracts.envelope import Message
from ppma_contracts.standard import STANDARD_TYPES

logger = logging.getLogger(__name__)


class Router:
    """Maps an inbound message to a lane name, or ``None`` for record-only."""

    def __init__(self, decider: Decider) -> None:
        self._decider = decider

    async def route(self, message: Message) -> str | None:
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
