"""Flow holds: how often core rule 13 withheld something, per space (ADR-0033, #437).

ADR-0033 expects the flow policy to over-block at first and says how often it blocks is
measurable. A commit observer, like the ledger tap: every committed decision's basis names each
held label as a ``flow_hold`` ref (``<label>/<target>``, note ``ask``, ``deny`` or ``limited``),
and this counts them since the server started. ``GET /_local/status`` serves the counts beside
the agent tally's engine refusals; the soak reports both. Diagnostic only: it reads the commit
stream and writes nothing.
"""

from typing import Any

from ppma.core.flow.check import HOLD_KIND
from ppma.core.observations import Observation, StateObserved

_DECISIONS = "decisions/"
_LEVELS = ("ask", "deny", "limited")
"""The owner's answers a ``flow_hold`` can carry. ``limited`` counts a command a ``limited``
clearance could not reduce (a required value, or a tool with no argument schema): the reduction
itself is a ``flow_reduced`` ref, not a hold."""

SEEN_LIMIT = 10_000
"""Hold-bearing decision ids remembered so a rewritten decision record is not counted twice."""


def _hold(item: Any) -> tuple[str, str, str] | None:
    """``(label, target, level)`` of a well-formed ``flow_hold`` basis item, else ``None``."""
    if not isinstance(item, dict) or item.get("kind") != HOLD_KIND:
        return None
    label, slash, target = str(item.get("ref", "")).partition("/")
    level = item.get("note")
    if not (slash and label and target) or level not in _LEVELS:
        return None
    return label, target, str(level)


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
            basis = change.value.get("basis")
            found = [
                hold
                for item in (basis if isinstance(basis, list) else ())
                if (hold := _hold(item)) is not None
            ]
            if not found or seen in self._seen:
                continue
            # Only decisions that held something are remembered, so the window is not filled
            # by the many that held nothing.
            self._seen[seen] = None
            while len(self._seen) > SEEN_LIMIT:
                del self._seen[next(iter(self._seen))]
            pairs = self._counts.setdefault(observation.space, {})
            for label, target, level in found:
                counts = pairs.setdefault((label, target), dict.fromkeys(_LEVELS, 0))
                counts[level] += 1

    def snapshot(self, space: str) -> dict[str, Any]:
        """``total``, ``ask``, ``deny``, ``limited`` and ``pairs`` (one row per held pair)."""
        pairs = sorted(self._counts.get(space, {}).items())
        rows = [{"label": label, "target": target, **counts} for (label, target), counts in pairs]
        ask = sum(counts["ask"] for _, counts in pairs)
        deny = sum(counts["deny"] for _, counts in pairs)
        limited = sum(counts["limited"] for _, counts in pairs)
        return {
            "total": ask + deny + limited,
            "ask": ask,
            "deny": deny,
            "limited": limited,
            "pairs": rows,
        }
