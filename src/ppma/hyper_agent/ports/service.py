"""Service classes: which of HyperAgent's two kinds of work one request is (ADR-0028, #154).

PPMA asks two kinds of question. A **System-1** question is fast and cheap, and something waits on
the answer: usually a closed choice — a probability per option, which the Core needs in
milliseconds to triage an event or score a command — and in one case a short JSON document the
Ingestor cannot go on without. A **System-2** question is open work: a JSON document, a report, a
mission, and it may take as long as it takes.

The class is not a flag on the call. It follows from the request the Core already builds: the
closed-option answer shape, or a task :data:`SYSTEM1_TASKS` names because what makes it System 1
is what waits on its answer rather than the shape of the answer. So a Core task that wants
System-1 either asks in the closed-option shape or is listed there, and nothing else changes. The
class decides what HyperAgent guarantees: a System-1 ask gets engine capacity System-2 work cannot
take, and a queued ask is never held past its own deadline
(``hyper_agent.adapters.agents.pool``). What deadline it must meet, and what the Core does when it
is missed, stay the Core's (ADR-0028 §7): HyperAgent reports what happened, never escalates.
"""

from enum import StrEnum
from typing import Final

from ppma.hyper_agent.ports.ask import AskRequest, OptionsShape
from ppma.hyper_agent.ports.tasks import Task


class ServiceClass(StrEnum):
    """The two kinds of work: a closed choice that must be fast, or open work that may be slow."""

    SYSTEM1 = "system1"
    SYSTEM2 = "system2"


SYSTEM1_TASKS: Final[frozenset[str]] = frozenset({Task.INGEST_GATE.value})
"""Tasks that are System-1 work whatever shape they ask in (#154).

The Ingestor's gate is the one task here. An event waits on its verdict before anything is
digested, so a queued gate ask must not sit behind open work. Its answer is not a closed choice —
it names the categories the event touches, a reason, and whether the early wake applies, and the
work that follows is built from them — so the shape of the answer cannot be what makes the ask
quick. This is one of "the two System-1 questions the owner named" (``ppma.bootstrap.shadow``);
the other, the exit check, asks in the closed-option shape and needs no entry here.
"""


def service_class(request: AskRequest) -> ServiceClass:
    """The class of ``request``: System 1 when it is a closed choice or a named System-1 task.

    The closed-option shape (``OptionsShape``) is what makes an answer a System-1 answer: one
    probability per offered option, no free text. :data:`SYSTEM1_TASKS` names the tasks that are
    System 1 by what waits on them rather than by their shape — the Ingestor's gate, whose answer
    is a JSON document an event is held for. Every other request is open work, however short the
    task looks, because neither its shape nor its task is a question someone is waiting on.
    """
    if isinstance(request.shape, OptionsShape) or request.task in SYSTEM1_TASKS:
        return ServiceClass.SYSTEM1
    return ServiceClass.SYSTEM2
