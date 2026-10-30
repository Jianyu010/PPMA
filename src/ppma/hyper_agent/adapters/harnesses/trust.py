"""Fail-closed trust admission for the ``Harness.run`` boundary (Issue #807).

``ClearedAgent`` protects ``Agent.ask``, not a third-party harness's outbound
transport. Keep the two ports independent; the caller must wrap each externally
connected Harness at bootstrap before any ``DispatchEnvelope`` is disclosed.
"""

from ppma.hyper_agent.ports import NotClearedError, Task
from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult, Harness
from ppma.hyper_agent.ports.trust import SENSITIVE, EngineTrust


def envelope_labels(envelope: DispatchEnvelope) -> frozenset[str]:
    """Union the dispatch, context and transcript stamps; unknown always means all sensitive.

    An outer ``general`` label cannot downgrade an unstamped context item. Unknown
    future labels remain in the set and will fail ``EngineTrust.missing`` by default.
    """
    labels = set(SENSITIVE if envelope.sensitivity is None else envelope.sensitivity)
    for item in envelope.context:
        labels.update(SENSITIVE if item.sensitivity is None else item.sensitivity)
    for message in envelope.transcript:
        labels.update(SENSITIVE if message.sensitivity is None else message.sensitivity)
    return frozenset(labels)


class ClearedHarness:
    """Refuse an uncleared dispatch before invoking an outbound ``Harness``.

    This is a reusable guard, not proof that a remote agent cannot execute tools,
    enforce budgets or accept ambiguous retries. Those are separate admission gates.
    """

    def __init__(self, inner: Harness, trust: EngineTrust) -> None:
        self._inner = inner
        self._trust = trust

    @property
    def name(self) -> str:
        """Retain the underlying harness's stable identifier."""
        return self._inner.name

    @property
    def trust(self) -> EngineTrust:
        """Return the owner-pinned clearance used on every dispatch."""
        return self._trust

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Call the harness only when every label is cleared; never log context."""
        task = Task.MISSION_RUN.value
        missing = self._trust.missing(envelope_labels(envelope))
        if missing:
            # ``task`` is a constant of this boundary, not a guess: a dispatch is always
            # ``mission.run`` (#2123). The agent boundary's ``ClearedAgent`` refuses with the same
            # field, and a consumer that groups refusals by task (#530) silently lost the ones
            # that arrived from a harness while this one said ``None``.
            raise NotClearedError(
                f"task={task}: {self.name} ({self._trust.level.value}) "
                "is not cleared for this dispatch; nothing was sent",
                engine=self.name,
                level=self._trust.level.value,
                missing=missing,
                task=task,
            )
        return await self._inner.run(envelope)
