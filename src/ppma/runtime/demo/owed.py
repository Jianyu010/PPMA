"""Answers owed to PPMA: the demo's wait for an app to reply to a command it has issued (PPMA#224).

An app that holds a stream answers a command on receipt. A command PPMA issued and no outcome of
which has been admitted yet is therefore work in flight: if the next held message were recorded
now, or a clock step moved on, the app's reply would land at a wall-clock-dependent place in the
ledger. The sequencer and the clock wait for these answers instead of guessing.

``ui.ask`` is not owed (it waits for a person until its deadline); neither is a command past its
own ``expires_at`` (expiry has its own timer) or aimed at an app with no open stream, whose
silence is legitimate. An answer counts once it is *admitted*, not recorded, so the wait cannot
deadlock on the sequencer that records it.
"""

from collections.abc import Callable, Collection
from datetime import datetime

from ppma.core.observations import LedgerObserved, Observation
from ppma_contracts.envelope import Kind
from ppma_contracts.standard import UI_ASK


class OwedAnswers:
    """Commands issued and not yet answered, by id, with their target and deadline."""

    def __init__(
        self,
        now: Callable[[], datetime],
        listening: Callable[[], Collection[tuple[str, str]]],
    ) -> None:
        self._now = now
        self._listening = listening
        self._owed: dict[str, tuple[str, str | None, datetime | None]] = {}

    def observe(self, observation: Observation) -> None:
        """Note a committed PPMA command (called with every commit observation)."""
        if not isinstance(observation, LedgerObserved):
            return
        message = observation.entry.message
        if message.kind is Kind.COMMAND and message.source.app == "ppma" and message.type != UI_ASK:
            self._owed[message.id] = (message.space, message.target, message.expires_at)

    def answered(self, command_id: str | None) -> None:
        """An outcome for ``command_id`` was admitted."""
        self._owed.pop(command_id or "", None)

    def count(self) -> int:
        """How many commands a listening app still owes an outcome for, within their deadlines."""
        now, listening = self._now(), self._listening()
        return sum(
            1
            for space, target, expires in self._owed.values()
            if (space, target) in listening and (expires is None or expires > now)
        )
