"""Technical local-task admission and hard API-only egress policy (ADR-0052)."""

from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma.hyper_agent.ports.settings import RoutingView
from ppma.hyper_agent.ports.tasks import Task

LOCAL_TASKS = frozenset(
    {
        Task.CONVERSE_REPLY.value,
        Task.INGEST_GATE.value,
        Task.INGEST_EXTRACT.value,
        Task.INGEST_INTAKE.value,
        Task.COMMAND_DECIDE.value,
    }
)
BACKGROUND_TASKS = LOCAL_TASKS - {Task.CONVERSE_REPLY.value}
CORE_TASKS = frozenset(task.value for task in Task if task is not Task.MISSION_RUN)


def local_allowed(view: RoutingView) -> bool:
    """API-only is a send prohibition, independent of data clearances.

    One switch is the whole rule (handoff §8.3.1): off forbids every local send, including a
    fallback, a comparison leg and a background generation, so no second field can leave a local
    call alive after the owner turned it off.
    """
    return view.settings.enabled


def routed_task(task: str) -> bool:
    return task.partition("@")[0] in LOCAL_TASKS


class LocalRoutingDisabled(PermanentInferenceError):
    """A newer owner setting disabled a queued local send; no network egress."""

    calls = 0
