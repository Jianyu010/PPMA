"""Filter operations: installing and lifting intake filters (ADR-0042, #952).

The Commander reads two small blocks: ``FILTERS`` (what is held back now, why, and what the gate
said about the probes since) and, when there are any, ``NOISE_PATTERNS`` (patterns the gate keeps
calling noise that no filter holds yet). It answers ``filters[]`` beside ``plans[]``:

- ``install``: hold back events of ``match`` (a pattern from ``NOISE_PATTERNS``), minus the finer
  ``except`` patterns, for a ``reason`` bound to the entries in ``about``. The Core installs it
  only on a root: ``ROOT_NOISE`` noise verdicts at ``ROOT_SHARE`` or more (``core.filters``,
  ``root_of``). No root, no filter: PPMA never holds back what it has not seen.
- ``lift``: stop holding, with the reason (the knowledge that changed), and optionally read the
  newest ``reread`` held events again (at most ``core.filters.MAX_REREAD``).

Narrowing is a lift and an install in one answer. Validation reads only the view; ``apply`` turns
the valid ops into deltas, read at the commit's version.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from ppma.core import filters as intake
from ppma.core.commander.answers import FilterOpAnswer
from ppma.core.commander.plan_ops import KEY_RULE, KEY_SAFE
from ppma.core.decisions import BasisRef, Delta
from ppma.core.surface.entry import EventSource
from ppma.storage.ports.read import StateReader


@dataclass(frozen=True, slots=True)
class FilterView:
    """What the Commander reads of a space's intake filters."""

    filters: Mapping[str, intake.IntakeFilter] = field(default_factory=dict)
    patterns: Mapping[str, intake.PatternTally] = field(default_factory=dict)
    held: Mapping[str, intake.HeldTally] = field(default_factory=dict)
    _active: tuple[intake.IntakeFilter, ...] = field(init=False, repr=False, compare=False)
    _candidates: tuple[intake.PatternTally, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Computed once per view: a wake reads them for the blocks, the labels and the framing.
        active = sorted(
            (item for item in self.filters.values() if item.active),
            key=lambda item: item.filter_id,
        )
        object.__setattr__(self, "_active", tuple(active))
        object.__setattr__(
            self, "_candidates", tuple(intake.candidates(self.patterns, self.filters.values()))
        )

    def active(self) -> list[intake.IntakeFilter]:
        return list(self._active)

    def candidates(self) -> list[intake.PatternTally]:
        return list(self._candidates)

    @property
    def shown(self) -> bool:
        """Whether the decide ask gets the blocks (and the framing's filter line) at all."""
        return bool(self.active() or self.candidates())

    def sources(self) -> tuple[EventSource, ...]:
        """The app and type of every pattern shown: the blocks carry those apps' facts."""
        patterns = [item.match for item in self.active()]
        patterns.extend(tally.pattern for tally in self.candidates())
        return tuple(dict.fromkeys(intake.source_of(pattern) for pattern in patterns))


async def load(state: StateReader, space: str) -> FilterView:
    """The space's filters and patterns; the held tallies only when it has a filter."""
    found = await intake.load_filters(state, space)
    return FilterView(
        filters=found,
        patterns=await intake.load_patterns(state, space),
        held=await intake.load_held(state, space) if found else {},
    )


def render_filters(view: FilterView) -> list[dict[str, Any]]:
    """The ``FILTERS`` block: each active filter, its root, and the gate's verdicts on its
    pattern since it was installed (the probes, and anything a lift let through)."""
    rows: list[dict[str, Any]] = []
    for item in view.active():
        tally = view.held.get(item.filter_id)
        now = view.patterns.get(item.match)
        rows.append(
            {
                "filter_id": item.filter_id,
                "holds": item.match,
                **({"except": list(item.exceptions)} if item.exceptions else {}),
                "reason": item.reason,
                "about": list(item.about),
                "installed_at": item.installed_at.isoformat(),
                "held": tally.held if tally is not None else 0,
                "probes": tally.probes if tally is not None else 0,
                "since_install": {
                    "noise": max((now.noise if now else 0) - item.root.noise, 0),
                    "digest": max((now.digest if now else 0) - item.root.digest, 0),
                },
            }
        )
    return rows


def render_patterns(view: FilterView) -> list[dict[str, Any]]:
    """The ``NOISE_PATTERNS`` block: rooted patterns no filter holds, with the finer patterns of
    each the gate digested (what an ``except`` could keep)."""
    rows: list[dict[str, Any]] = []
    for tally in view.candidates():
        row: dict[str, Any] = {
            "pattern": tally.pattern,
            "noise": tally.noise,
            "digest": tally.digest,
        }
        kept = intake.digested_within(tally.pattern, view.patterns)
        if kept:
            row["digested_within"] = [
                {"pattern": item.pattern, "digest": item.digest, "noise": item.noise}
                for item in kept
            ]
        rows.append(row)
    return rows


FRAMING_LINE = (
    "- Intake filters keep events PPMA keeps calling noise from being read at all. Install one "
    "(`filters[]`, op `install`) only on a pattern in `NOISE_PATTERNS`, and only when nothing on "
    "the surface makes those events matter; use `except` for finer patterns that should still "
    "come in. Lift a filter in `FILTERS` (op `lift`) as soon as the surface shows those events "
    "may matter now (a new plan, interest or task), and set `reread` to read the newest held "
    "ones again. A filter whose probes the gate digests should be lifted or narrowed.\n"
)


@dataclass(frozen=True, slots=True)
class FilterOp:
    """One valid filter operation."""

    op: Literal["install", "lift"]
    filter_id: str
    reason: str
    match: str = ""
    exceptions: tuple[str, ...] = ()
    about: tuple[str, ...] = ()
    root: intake.Root | None = None
    reread: int = 0


def validate(
    answered: Sequence[FilterOpAnswer], view: FilterView, *, ids: Callable[[], str]
) -> tuple[tuple[FilterOp, ...], tuple[BasisRef, ...]]:
    """The valid ops, in order, and an unmet ref naming each one dropped and why."""
    ops: list[FilterOp] = []
    unmet: list[BasisRef] = []
    # Only lifts that will be accepted free their pattern for an install in the same answer.
    lifting = {
        item.filter_id.strip()
        for item in answered
        if item.op == "lift"
        and item.reason.strip()
        and (found := view.filters.get(item.filter_id.strip())) is not None
        and found.active
    }
    # The installs accepted so far in this answer, by id: one id, and one pattern, once.
    installing: dict[str, str] = {}
    lifted: set[str] = set()
    for item in answered:
        reason = item.reason.strip()
        if not reason:
            unmet.append(BasisRef("unmet", f"filter.{item.op}", "a filter op needs a `reason`"))
            continue
        if item.op == "lift":
            found = view.filters.get(item.filter_id.strip())
            if found is None or not found.active:
                unmet.append(
                    BasisRef("unmet", "filter.lift", f"no active filter {item.filter_id!r}")
                )
                continue
            if found.filter_id in lifted:
                unmet.append(
                    BasisRef(
                        "unmet",
                        "filter.lift",
                        f"filter {found.filter_id!r} is lifted twice in this answer",
                    )
                )
                continue
            lifted.add(found.filter_id)
            ops.append(
                FilterOp(
                    "lift",
                    found.filter_id,
                    reason,
                    reread=max(0, min(item.reread, intake.MAX_REREAD)),
                )
            )
            continue
        filter_id = item.filter_id.strip() or ids()
        problem = _install_problem(item, filter_id, view, lifting)
        if problem is None and filter_id in installing:
            problem = f"filter_id {filter_id!r} is installed twice in this answer"
        if problem is None and item.match in installing.values():
            problem = f"{item.match!r} is installed twice in this answer"
        exceptions = tuple(dict.fromkeys(item.except_))
        root = intake.root_of(item.match, exceptions, view.patterns)
        if problem is None and root is None:
            problem = (
                f"no root for {item.match!r}: PPMA has not called enough events of it noise "
                f"({intake.ROOT_NOISE} at {intake.ROOT_SHARE:.0%} or more)"
            )
        if problem is not None:
            unmet.append(BasisRef("unmet", f"filter.install.{filter_id}", problem))
            continue
        installing[filter_id] = item.match
        ops.append(
            FilterOp(
                "install",
                filter_id,
                reason,
                match=item.match,
                exceptions=exceptions,
                about=tuple(dict.fromkeys(item.about)),
                root=root,
            )
        )
    return tuple(ops), tuple(unmet)


def _install_problem(
    item: FilterOpAnswer, filter_id: str, view: FilterView, lifting: set[str]
) -> str | None:
    if not KEY_SAFE.fullmatch(filter_id):
        return f"filter_id {filter_id!r} {KEY_RULE}"
    if filter_id in view.filters:
        return f"filter_id {filter_id!r} is taken"
    if item.match not in view.patterns:
        return f"{item.match!r} is not a pattern PPMA has seen"
    prefix = f"{intake.base_of(item.match)}|"
    for exception in item.except_:
        # A pattern carries one grouping field at most: only an ``app:type`` match has finer
        # patterns, and an exception elsewhere would take off verdicts that were never its own.
        if "|" in item.match or not exception.startswith(prefix):
            return f"exception {exception!r} is not a finer pattern of {item.match!r}"
    for other in view.active():
        if other.filter_id not in lifting and other.match == item.match:
            return f"filter {other.filter_id} already holds {item.match!r}"
    return None


@dataclass(frozen=True, slots=True)
class FilterResult:
    deltas: tuple[Delta, ...] = ()
    notes: tuple[str, ...] = ()
    released: tuple[str, ...] = ()
    """The held event ids a lift reads again, oldest first."""


async def apply(
    state: StateReader,
    space: str,
    ops: Sequence[FilterOp],
    *,
    decision_id: str,
    now: datetime,
) -> FilterResult:
    """The deltas of ``ops``, read now (the facade calls it inside the commit's build)."""
    deltas: list[Delta] = []
    notes: list[str] = []
    released: list[str] = []
    for op in ops:
        if op.op == "install":
            assert op.root is not None, "an install is validated with its root"
            record = intake.IntakeFilter(
                filter_id=op.filter_id,
                match=op.match,
                exceptions=op.exceptions,
                reason=op.reason,
                about=op.about,
                installed_at=now,
                installed_by=decision_id,
                root=op.root,
            )
            deltas.append(intake.delta(intake.active_key(op.filter_id), record))
            notes.append(f"installed filter {op.filter_id} on {op.match}")
            continue
        stored = await state.get(space, intake.active_key(op.filter_id))
        found = intake.parse_filter(stored.value) if stored is not None else None
        if found is None or not found.active:
            notes.append(f"filter {op.filter_id} was already gone")
            continue
        held = await state.get(space, intake.held_key(op.filter_id))
        tally = intake.parse_held(held.value) if held is not None else None
        again = (
            [item.event_id for item in tally.recent[-op.reread :]] if op.reread and tally else []
        )
        lifted = found.model_copy(
            update={
                "status": "lifted",
                "lifted_at": now,
                "lifted_by": decision_id,
                "lifted_reason": op.reason,
                "released": tuple(again),
            }
        )
        deltas.append(intake.delta(intake.active_key(op.filter_id), lifted))
        released.extend(again)
        notes.append(
            f"lifted filter {op.filter_id}"
            + (f", reading {len(again)} held event(s) again" if again else "")
        )
    return FilterResult(
        deltas=tuple(deltas), notes=tuple(notes), released=tuple(dict.fromkeys(released))
    )
