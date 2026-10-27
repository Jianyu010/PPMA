"""Service classes: which of HyperAgent's two kinds of work one request is (ADR-0028, #154).

PPMA asks two kinds of question. A **System-1** question is a fast, cheap, closed choice: the
answer is a probability per option, and the Core needs it in milliseconds to triage an event or
score a command. A **System-2** question is open work: a JSON document, a report, a mission, and
it may take as long as it takes.

The class is not a flag on the call. It follows from the request the Core already builds — the
closed-option answer shape, and the task with it — so a Core task that wants System-1 asks in the
closed-option shape and nothing else changes. The class decides what HyperAgent guarantees: a
System-1 ask gets engine capacity System-2 work cannot take, and a queued ask is never held past
its own deadline (``hyper_agent.adapters.agents.pool``). What deadline it must meet, and what the
Core does when it is missed, stay the Core's (ADR-0028 §7): HyperAgent reports what happened,
never escalates.
"""

from enum import StrEnum

from ppma.hyper_agent.ports.ask import AskRequest, OptionsShape


class ServiceClass(StrEnum):
    """The two kinds of work: a closed choice that must be fast, or open work that may be slow."""

    SYSTEM1 = "system1"
    SYSTEM2 = "system2"


def service_class(request: AskRequest) -> ServiceClass:
    """The class of ``request``: System 1 exactly when it asks for a closed option set.

    The closed-option shape (``OptionsShape``) is what makes an answer a System-1 answer: one
    probability per offered option, no free text. Every other shape — a JSON schema or text — is
    open work, however short the task looks, because nothing about it is a closed choice.
    """
    if isinstance(request.shape, OptionsShape):
        return ServiceClass.SYSTEM1
    return ServiceClass.SYSTEM2
