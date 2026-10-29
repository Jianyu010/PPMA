"""The mailbox of one running dispatch: Missions writes, the engine's ask reads (#279).

ADR-0029 decision 5 asks the harness edge for a mailbox that reaches a mission while it runs;
this is the harness side of it. The harness opens one for a run whose engine can stream input,
hands it to the ask (``AskRequest.live``), and takes it away when the ask returns. A message is
accepted only while a ``take`` is actually waiting for one, so a harness that declared the
capability but ran an engine that ignored the mailbox — or an engine that has just read its last
message — refuses the input rather than swallowing it: the caller then keeps it for the mission's
next authorized turn (ADR-0044 §6.2). The window between a read and the next one is a yield point
where the runner finishes, and the runner closes the mailbox the moment the session's answer is
decided, so a message accepted in that window is one nothing would ever have run. What the mailbox
did hand out is remembered: a session that fails is asked again as a new one, and that session
replays the input the failed one had already taken (#279).
"""

from __future__ import annotations

import asyncio
from collections import deque


class LiveChannel:
    """The messages of one running dispatch, in the order the Core authorized them."""

    def __init__(self) -> None:
        self._messages: deque[str] = deque()
        self._taken: list[str] = []
        self._arrived = asyncio.Event()
        self._waiting = False
        self._closed = False

    def deliver(self, text: str) -> bool:
        """Queue a message for the running session; ``False`` when no read is waiting for it."""
        if self._closed or not self._waiting:
            return False
        self._messages.append(text)
        self._arrived.set()
        return True

    async def take(self) -> str | None:
        """The next message, or ``None`` once the ask is over (the run closed the mailbox)."""
        while True:
            if self._messages:
                text = self._messages.popleft()
                self._taken.append(text)
                return text
            if self._closed:
                return None
            self._arrived.clear()
            self._waiting = True
            try:
                await self._arrived.wait()
            finally:
                self._waiting = False

    def taken(self) -> tuple[str, ...]:
        """What this mailbox has handed out, oldest first: a new session replays it."""
        return tuple(self._taken)

    @property
    def closed(self) -> bool:
        """Whether the mailbox has ended: ``deliver`` accepts nothing more."""
        return self._closed

    def close(self) -> None:
        """End the mailbox: nothing more is accepted and a waiting reader wakes to ``None``."""
        self._closed = True
        self._arrived.set()
