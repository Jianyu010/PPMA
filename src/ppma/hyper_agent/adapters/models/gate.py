"""A domain-free System-1 stand-in: attend every event, with no model (PPMA#167).

Until a System-1 model exists (JEV, PPMA#91) the demo's LLM inference modes route triage through
this gate instead of the model: the built-in triage already attends every app event and the Router
fails open, so a model call per inbound event buys nothing. It is deliberately domain-free — it
reads neither the event nor the question — and never emits a router decision (``calibrated=False``);
command scoring still goes to the model. The owner decided this on 2026-10-13 (PPMA#167), part of
the real Route A take (#82).
"""

from collections.abc import Callable
from datetime import UTC, datetime

from ppma.hyper_agent.ports import DecideRequest, Decision, ModelProvenance

ATTEND = "attend"
"""The one value this gate treats specially; every other request falls back to the first option."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AttendGate:
    """``Decider`` that attends every request: no model, no transport, no calibration."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock if clock is not None else _utcnow

    async def decide(self, request: DecideRequest) -> Decision:
        """Return ``attend`` when offered (else the first option), probability 1.0, uncalibrated."""
        chosen = ATTEND if ATTEND in request.options else request.options[0]
        return Decision(
            value=chosen,
            probabilities={
                option: (1.0 if option == chosen else 0.0) for option in request.options
            },
            calibrated=False,
            provenance=ModelProvenance(adapter="gate:attend-all", model="none", at=self._clock()),
        )
