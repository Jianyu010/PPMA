"""Answers owed to PPMA: commands a listening app has not answered yet (PPMA#224, #113).

An app that holds a stream answers a command on receipt. A command PPMA issued and no outcome of
which has been admitted yet is therefore work in flight, and the settle barrier
(``POST /_local/settle``) waits for it instead of guessing.

``ui.ask`` is not owed (it waits for a person until its deadline); neither is a command past its
own ``expires_at`` (expiry has its own timer) or aimed at an app with no open stream, whose
silence is legitimate. An answer counts once it is *admitted*, not recorded, before the lane that
handles it has run.
"""

from collections.abc import Callable, Collection
from datetime import datetime

from ppma.core.observations import LedgerObserved, Observation
from ppma_contracts.envelope import Kind
from ppma_contracts.standard import UI_ASK

OWED_LIMIT = 10_000
"""Commands kept at most; past it the oldest go (a long-running server must not grow forever)."""


class OwedAnswers:
    """Commands issued and not yet answered, by id, with their target and deadline.

    Pruned on every new command as well as on every read: an expired command is no longer owed,
    and at most ``OWED_LIMIT`` are kept, so a server nobody settles does not grow without end.
    """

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
            self._prune(self._now())
            self._owed[message.id] = (message.space, message.target, message.expires_at)
            while len(self._owed) > OWED_LIMIT:
                del self._owed[next(iter(self._owed))]

    def _prune(self, now: datetime) -> None:
        for command_id, (_, _, expires) in list(self._owed.items()):
            if expires is not None and expires <= now:
                del self._owed[command_id]  # expiry records the silence; nothing is owed

    def restore(
        self, space: str, commands: list[tuple[str, dict[str, object]]], settled: set[str]
    ) -> None:
        """After a restart: commands issued before it and not yet answered are owed again."""
        for command_id, value in commands:
            if command_id in settled or value.get("type") == UI_ASK:
                continue
            raw = value.get("expires_at")
            expires = datetime.fromisoformat(raw) if isinstance(raw, str) else None
            target = value.get("target")
            self._owed[command_id] = (space, target if isinstance(target, str) else None, expires)

    def answered(self, command_id: str | None) -> None:
        """An outcome for ``command_id`` was admitted."""
        self._owed.pop(command_id or "", None)

    def count(self) -> int:
        """How many commands a listening app still owes an outcome for, within their deadlines."""
        now, listening = self._now(), self._listening()
        self._prune(now)
        return sum(
            1
            for space, target, expires in self._owed.values()
            if (space, target) in listening and (expires is None or expires > now)
        )
