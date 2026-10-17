"""Flow holds: how often core rule 13 withheld something, per space (ADR-0033, #437).

ADR-0033 expects the flow policy to over-block at first and says how often it blocks is
measurable. A commit observer, like the ledger tap: every committed decision's basis names each
held label as a ``flow_hold`` ref (``<label>/<target>``, note ``ask`` or ``deny``), and this
counts them since the server started. ``GET /_local/status`` serves the counts beside the agent
tally's engine refusals; the soak reports both. Diagnostic only: it reads the commit stream and
writes nothing.
"""

from typing import Any

from ppma.core.flow.check import HOLD_KIND
from ppma.core.observations import Observation, StateObserved

_DECISIONS = "decisions/"
_LEVELS = ("ask", "deny")

SEEN_LIMIT = 10_000
"""Decision ids remembered so a rewritten decision record is not counted twice."""


class FlowHolds:
    """Rule-13 holds counted per space, by ``(label, target)`` and by the owner's answer."""

    def __init__(self) -> None:
        self._counts: dict[str, dict[tuple[str, str], dict[str, int]]] = {}
        self._seen: dict[str, None] = {}

    def observe(self, observation: Observation) -> None:
        """Count the ``flow_hold`` refs of each newly committed decision record."""
        if not isinstance(observation, StateObserved):
            return
        for change in observation.changes:
            if not change.key.startswith(_DECISIONS) or change.value is None:
                continue
            seen = f"{observation.space}/{change.key}"
            if seen in self._seen:
                continue
            self._seen[seen] = None
            while len(self._seen) > SEEN_LIMIT:
                del self._seen[next(iter(self._seen))]
            basis = change.value.get("basis")
            for item in basis if isinstance(basis, list) else ():
                self._count(observation.space, item)

    def _count(self, space: str, item: Any) -> None:
        if not isinstance(item, dict) or item.get("kind") != HOLD_KIND:
            return
        label, slash, target = str(item.get("ref", "")).partition("/")
        level = item.get("note")
        if not (slash and label and target) or level not in _LEVELS:
            return
        pairs = self._counts.setdefault(space, {})
        counts = pairs.setdefault((label, target), dict.fromkeys(_LEVELS, 0))
        counts[str(level)] += 1

    def snapshot(self, space: str) -> dict[str, Any]:
        """``total``, ``ask``, ``deny`` and ``pairs`` (one row per held pair, sorted)."""
        pairs = sorted(self._counts.get(space, {}).items())
        rows = [{"label": label, "target": target, **counts} for (label, target), counts in pairs]
        ask = sum(counts["ask"] for _, counts in pairs)
        deny = sum(counts["deny"] for _, counts in pairs)
        return {"total": ask + deny, "ask": ask, "deny": deny, "pairs": rows}
