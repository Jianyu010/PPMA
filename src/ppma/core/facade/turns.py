"""The conversation's own turns, read once for the language the user is written to (#931, #1024).

Two paths write to the user in the conversation's language: the converse reply follows its turn
(#931) and the Commander's ``ui.*`` texts follow the conversation (#1024). Both read the same
bounded window of the space's ledger through :func:`recent_turns`, so they never disagree about
which language the user reads.

A turn is the user's own words: a ``user.request`` from the request box, or a converse turn's
user message. Only this space's ledger is read, so nothing leaks across users, and a read that
fails leaves the list empty — the caller falls back to English — rather than failing a reply or
a wake.
"""

import logging

from ppma.core.commit import CONVERSE_TURN
from ppma.storage.ports.read import EventLedgerReader
from ppma_contracts.standard import USER_REQUEST

logger = logging.getLogger(__name__)

RECENT_TURN_WINDOW = 500
"""How many of the space's newest ledger entries one read looks back into for the language of
the conversation (#931): the last clear turn decides the language when the turn itself (an
"OK") shows none."""

RECENT_TURNS_KEPT = 6
"""How many of those turns reach the selection: the newest clear one is the one that counts."""


async def recent_turns(
    ledger: EventLedgerReader,
    space: str,
    *,
    exclude: str = "",
) -> list[tuple[str, str]]:
    """The space's user turns, oldest first: ``(message id, text)``.

    One bounded read of the newest window, ``RECENT_TURNS_KEPT`` turns at most. ``exclude``
    leaves out the message the caller is answering (a converse turn is not its own precedent),
    and a text that repeats the turn just before it is kept once: the request box records the
    request and starts a converse turn with the same words.
    """
    try:
        head = await ledger.head(space)
        page = await ledger.read(
            space, after=max(0, head - RECENT_TURN_WINDOW), limit=RECENT_TURN_WINDOW
        )
    except Exception:
        logger.warning("could not read the conversation's turns")
        return []
    turns: list[tuple[str, str]] = []
    for entry in page:
        message = entry.message
        text = message.payload.get("text")
        if message.id == exclude or not isinstance(text, str):
            continue
        if message.type == USER_REQUEST or (
            message.type == CONVERSE_TURN and message.payload.get("role") == "user"
        ):
            if turns and turns[-1][1] == text:
                continue
            turns.append((message.id, text))
    return turns[-RECENT_TURNS_KEPT:]
