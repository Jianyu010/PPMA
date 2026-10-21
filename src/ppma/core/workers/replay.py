"""A Worker's transcript as the messages a mission replays (ADR-0041 points 2 and 9).

Each stored message becomes one ``HistoryMessage``, verbatim and in order, with its own labels,
so engine clearance covers the whole transcript per ask (ADR-0033). A mission's report is the
agent's own words (``assistant``); everything else is said to it (``user``).
"""

from ppma.core.surface.entry import EventSource
from ppma.core.workers.model import MessageKind, TranscriptMessage
from ppma.hyper_agent.ports.ask import HistoryMessage


def source_ref(source: EventSource) -> str:
    """``app:type`` for a source; an unknown part is ``?``."""
    return f"{source.app or '?'}:{source.type or '?'}"


def history(message: TranscriptMessage) -> HistoryMessage:
    """One transcript message as a replayed history message."""
    return HistoryMessage(
        role="assistant" if message.kind is MessageKind.REPORT else "user",
        text=message.text,
        sensitivity=frozenset(label.value for label in message.labels),
        sources=tuple(source_ref(source) for source in message.sources),
    )
