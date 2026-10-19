"""Confidence calibration: map a raw source confidence to a calibrated probability (ADR-0006).

Applied to every outgoing command before it is emitted; a raw (``calibrated=False``) number never
reaches an app (AGENTS.md invariant 10, docs/contract.md §6).

The ``phase`` says what the command was decided on (#405 §4): ``normal`` for a wake over the
space as it stands, ``fast`` for an early wake that ran on a gate verdict before the event's
content was read. A calibrator may give each phase its own prior, because the two are not the
same evidence — that is a property of the sample, not of the command, which is why it is a
parameter of the call and never something a source may set for itself.

Two steps (#821). ``calibrate`` gives a draft its *configured prior*: a fixed value per command
type, or the phase's explicit prior. ``learn`` then moves that prior toward what the space's
outcome labels say, per bucket — (phase, origin, target app, command type), then within it the
band of the model's raw confidence (centred on the tool's other bands, so each label counts once).
Before a normal model-origin bucket has enough judged labels, the raw score may move the configured
prior only partway (``Learning.raw_weight``); fast and plan commands keep their explicit priors.
Once a bucket reaches ``Learning.min_labels``, the existing beta-binomial learned calibration is
used unchanged.

A label is *judged* when a person saw the command (``path: asked``) and answered it:
``executed`` is correct as issued; ``rejected``, ``modified``, ``dismissed`` and ``failed`` are
not. ``expired`` and ``no_outcome`` (silence, ADR-0011) and every ``auto`` outcome are not
judgements and are left out: an auto-executed command was executed *because* its confidence
cleared the app's threshold, so counting it as correct would feed the calibrator its own output.

``learn`` writes one ``calibration/issued/<command_id>`` record per learned command (the bucket,
the raw confidence, configured prior, effective cold-start prior and emitted value): the fit joins
these with
``calibration/labels/<command_id>``. It reads only through ``StateReader`` (invariant 3);
the facade commits the records with the decision. Everything here is deterministic and offline.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, unquote

from ppma.core.decisions import MODEL_ORIGIN, CommandDraft, Delta
from ppma.storage.ports.read import StateReader

NORMAL = "normal"
"""A command decided on the space as it stands: anything read, anything bound, anything issued."""

FAST = "fast"
"""A command decided on a gate verdict alone, before extract and jurisdiction ran (#405)."""

PHASES = (NORMAL, FAST)

LABELS_PREFIX = "calibration/labels/"
ISSUED_PREFIX = "calibration/issued/"
TALLIES_PREFIX = "calibration/tallies/"
TALLIES_READY = "calibration/tallies_ready"

CORRECT = frozenset({"executed"})
"""Outcome statuses that mean the command was correct as issued."""
WRONG = frozenset({"rejected", "modified", "dismissed", "failed"})
"""Outcome statuses that mean it was not: refused, changed, closed unaccepted, or failed."""
JUDGED_PATH = "asked"
"""Only a person's answer is a label; ``auto`` outcomes and silence are not (module doc)."""

RAW_BANDS = (0.5, 0.8)
"""Upper-exclusive edges of the raw-confidence bands: ``low`` < 0.5 ≤ ``mid`` < 0.8 ≤ ``high``."""
_BAND_NAMES = ("low", "mid", "high")


def issued_key(command_id: str) -> str:
    """``calibration/issued/<command_id>``: how a command's emitted confidence was reached."""
    return f"{ISSUED_PREFIX}{command_id}"


def band(raw: float) -> str:
    """The raw-confidence band of a model's own confidence."""
    for edge, name in zip(RAW_BANDS, _BAND_NAMES, strict=False):
        if raw < edge:
            return name
    return _BAND_NAMES[-1]


def tool_bucket(phase: str, origin: str, target: str, type_: str) -> str:
    """The coarse bucket: one command type to one app, by phase and origin."""
    return f"{phase}|{origin}|{target}|{type_}"


def band_bucket(tool: str, origin: str, raw: float) -> str | None:
    """The fine bucket inside ``tool``: the raw-confidence band of a model's command. A plan's
    pre-approved step carries no confidence of its own, so it has none."""
    return f"{tool}|{band(raw)}" if origin == MODEL_ORIGIN else None


def judged(label: Mapping[str, Any]) -> bool | None:
    """``True``/``False`` for a judged label, ``None`` for one that says nothing (module doc)."""
    if label.get("path") != JUDGED_PATH:
        return None
    status = label.get("status")
    if status in CORRECT:
        return True
    if status in WRONG:
        return False
    return None


@dataclass(frozen=True, slots=True)
class Learning:
    """How raw confidence and judged labels may move a configured prior.

    ``raw_weight`` is the cold-start fraction of a normal model command's raw distance from the
    configured prior. It is capped at 0.5 so the configured prior always has at least equal weight
    (0 restores the pre-#865 fixed cold start). ``min_labels`` judged labels in a bucket are
    required before outcome learning
    starts; ``strength`` is the configured prior's weight in pseudo-labels once it does.
    ``enabled=False`` keeps every configured prior (the fixed calibrator of before #821).
    """

    min_labels: int = 10
    strength: float = 10.0
    raw_weight: float = 0.5
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.min_labels < 1:
            raise ValueError(f"calibration min_labels must be at least 1: {self.min_labels}")
        if not math.isfinite(self.strength) or self.strength <= 0:
            raise ValueError(f"calibration strength must be positive and finite: {self.strength}")
        if not math.isfinite(self.raw_weight) or not 0.0 <= self.raw_weight <= 0.5:
            raise ValueError(f"calibration raw_weight must be in [0, 0.5]: {self.raw_weight}")


@dataclass(slots=True)
class Tally:
    """Judged labels of one bucket."""

    correct: int = 0
    total: int = 0

    def add(self, ok: bool) -> None:
        self.total += 1
        self.correct += int(ok)


def shrink(prior: float, tally: Tally | None, learning: Learning) -> float:
    """The beta-binomial posterior mean of a bucket around ``prior``; ``prior`` itself below
    ``min_labels`` judged labels."""
    if not learning.enabled or tally is None or tally.total < learning.min_labels:
        return prior
    return (learning.strength * prior + tally.correct) / (learning.strength + tally.total)


def cold_start_prior(
    prior: float, raw: float, *, phase: str, origin: str, learning: Learning
) -> float:
    """A conservative cold-start prior for a raw Route-A model score (#865).

    Only normal model-origin commands use the raw score. Fast commands have an explicit prior
    because they saw less evidence (#405); plan steps have no model score. Disabling learning
    restores the configured fixed prior exactly.
    """
    if (
        not learning.enabled
        or phase != NORMAL
        or origin != MODEL_ORIGIN
        or learning.raw_weight == 0.0
    ):
        return prior
    return prior + learning.raw_weight * (raw - prior)


@dataclass(frozen=True, slots=True)
class Fit:
    """The judged labels of a space, per coarse and fine bucket."""

    tools: Mapping[str, Tally] = field(default_factory=dict)
    bands: Mapping[str, Tally] = field(default_factory=dict)

    def confidence(
        self,
        prior: float,
        tool: str,
        fine: str | None,
        learning: Learning,
        *,
        cold_start: float | None = None,
    ) -> float:
        """The configured prior moved by labels, with an optional cold-start fallback.

        Before the coarse tool bucket reaches ``min_labels``, ``cold_start`` is emitted. Once
        there is enough judged evidence, the existing outcome-learning math is unchanged. A fine
        raw-confidence band takes over only once that band itself has enough labels, as before.
        """
        whole = self.tools.get(tool)
        band = self.bands.get(fine) if fine is not None else None
        if band is None or band.total < learning.min_labels:
            if whole is None or whole.total < learning.min_labels:
                return prior if cold_start is None else cold_start
            return shrink(prior, whole, learning)
        rest = Tally()
        if whole is not None:
            rest = Tally(correct=whole.correct - band.correct, total=whole.total - band.total)
        return shrink(shrink(prior, rest, learning), band, learning)


def joined(
    issued: Iterable[tuple[str, Mapping[str, Any]]], labels: Mapping[str, Mapping[str, Any]]
) -> list[tuple[Mapping[str, Any], bool]]:
    """Every issued record whose command has a judged label, with that judgement."""
    pairs: list[tuple[Mapping[str, Any], bool]] = []
    for command_id, record in issued:
        label = labels.get(command_id)
        verdict = judged(label) if label is not None else None
        if verdict is not None:
            pairs.append((record, verdict))
    return pairs


def fit(pairs: Iterable[tuple[Mapping[str, Any], bool]]) -> Fit:
    """Tally judged pairs by bucket (records written by ``learn``; malformed ones skipped)."""
    tools: dict[str, Tally] = {}
    bands: dict[str, Tally] = {}
    for record, ok in pairs:
        tool = record.get("tool")
        if not isinstance(tool, str):
            continue
        tools.setdefault(tool, Tally()).add(ok)
        fine = record.get("band")
        if isinstance(fine, str):
            bands.setdefault(fine, Tally()).add(ok)
    return Fit(tools=tools, bands=bands)


async def judged_pairs(state: StateReader, space: str) -> list[tuple[Mapping[str, Any], bool]]:
    """The space's issued records joined with their judged labels (read side only)."""
    labels = {
        record.key.removeprefix(LABELS_PREFIX): record.value
        for record in await state.list(space, prefix=LABELS_PREFIX)
        if record.value is not None
    }
    issued = [
        (record.key.removeprefix(ISSUED_PREFIX), record.value)
        for record in await state.list(space, prefix=ISSUED_PREFIX)
        if record.value is not None
    ]
    return joined(issued, labels)


def tally_key(kind: str, bucket: str) -> str:
    """Opaque state key: escape bucket separators without losing identity."""
    return f"{TALLIES_PREFIX}{kind}/{quote(bucket, safe='')}"


async def tally_deltas(
    state: StateReader, space: str, changes: Sequence[Delta]
) -> tuple[Delta, ...]:
    """Update materialized judged-label counts atomically with their source labels.

    On the first labelled commit in an existing space, backfill the historical
    pairs once. Replacing a label subtracts its previous judgement first; replaying
    an identical label changes nothing. The caller must append these deltas to
    the very same version-checked state transaction as `changes`.
    """
    labels = {item.key: item.value for item in changes if item.key.startswith(LABELS_PREFIX)}
    if not labels:
        return ()
    ready = await state.get(space, TALLIES_READY)
    if ready is None:
        historical = fit(await judged_pairs(state, space))
        tools = {key: Tally(value.correct, value.total) for key, value in historical.tools.items()}
        bands = {key: Tally(value.correct, value.total) for key, value in historical.bands.items()}
    else:
        tools = {}
        bands = {}
    issued_in_commit = {
        item.key: item.value for item in changes if item.key.startswith(ISSUED_PREFIX)
    }

    async def adjust(command_id: str, label: Mapping[str, Any] | None, sign: int) -> None:
        verdict = judged(label) if label is not None else None
        if verdict is None:
            return
        key = issued_key(command_id)
        record = issued_in_commit.get(key)
        if record is None:
            stored = await state.get(space, key)
            record = stored.value if stored is not None else None
        if not isinstance(record, Mapping):
            return
        for kind, bucket, tally_map in (
            ("tool", record.get("tool"), tools),
            ("band", record.get("band"), bands),
        ):
            if not isinstance(bucket, str):
                continue
            if bucket not in tally_map:
                old = await state.get(space, tally_key(kind, bucket)) if ready is not None else None
                value = old.value if old is not None else None
                tally_map[bucket] = (
                    Tally(int(value["correct"]), int(value["total"]))
                    if isinstance(value, Mapping)
                    else Tally()
                )
            tally = tally_map[bucket]
            tally.total += sign
            tally.correct += sign * int(verdict)
            if tally.total < 0 or tally.correct < 0 or tally.correct > tally.total:
                raise ValueError(f"invalid calibration tally for {bucket}")

    for key, value in labels.items():
        previous = await state.get(space, key)
        old = previous.value if previous is not None else None
        if old == value:
            continue
        command_id = key.removeprefix(LABELS_PREFIX)
        await adjust(command_id, old, -1)
        await adjust(command_id, value, 1)

    result = [
        Delta(tally_key(kind, bucket), {"correct": tally.correct, "total": tally.total})
        for kind, mapping in (("tool", tools), ("band", bands))
        for bucket, tally in mapping.items()
    ]
    if ready is None:
        result.append(Delta(TALLIES_READY, {"version": 1}))
    return tuple(result)


async def tallied_fit(state: StateReader, space: str) -> Fit:
    """Read O(number of buckets) once a space has been backfilled."""
    if await state.get(space, TALLIES_READY) is None:
        return fit(await judged_pairs(state, space))
    mappings: list[dict[str, Tally]] = []
    for kind in ("tool", "band"):
        prefix = f"{TALLIES_PREFIX}{kind}/"
        data: dict[str, Tally] = {}
        for row in await state.list(space, prefix=prefix):
            if row.value is None:
                continue
            bucket = unquote(row.key.removeprefix(prefix))
            data[bucket] = Tally(int(row.value["correct"]), int(row.value["total"]))
        mappings.append(data)
    return Fit(tools=mappings[0], bands=mappings[1])


@dataclass(frozen=True, slots=True)
class Learned:
    """``learn``'s result: the emitted confidences and the records to commit with them."""

    confidences: tuple[float, ...]
    records: tuple[Delta, ...] = ()


class Calibrator(Protocol):
    """Turns a ``CommandDraft``'s confidence into the emitted, calibrated probability."""

    def calibrate(self, draft: CommandDraft, *, phase: str = NORMAL) -> float:
        """The draft's prior, from configuration alone."""
        ...

    async def learn(
        self,
        state: StateReader,
        space: str,
        drafts: Sequence[CommandDraft],
        priors: Sequence[float],
        command_ids: Sequence[str],
        *,
        phase: str = NORMAL,
    ) -> Learned:
        """The emitted confidences of ``drafts`` given their ``priors`` and the space's labels."""
        ...


class FixedCalibrator:
    """Return a fixed value per command type, else a single default; per phase where set.

    An already-calibrated draft passes through unchanged; an uncalibrated draft gets a fixed
    value so its raw self-reported number is never emitted. Every configured value must lie in
    [0, 1] (docs/contract.md §6). Early wakes always use the explicit ``fast`` prior (default
    0.25), even if a draft claims calibration. ``learn`` keeps every prior: nothing is fitted.
    """

    def __init__(
        self,
        default: float = 0.5,
        per_type: Mapping[str, float] | None = None,
        *,
        fast: float = 0.25,
    ) -> None:
        for value in (default, fast, *(per_type or {}).values()):
            if value is not None and not 0.0 <= value <= 1.0:
                raise ValueError(f"calibration value must be in [0, 1]: {value}")
        self._default = default
        self._per_type = dict(per_type or {})
        self._fast = fast

    def calibrate(self, draft: CommandDraft, *, phase: str = NORMAL) -> float:
        if phase not in PHASES:
            raise ValueError(f"unknown calibration phase: {phase}")
        if phase == FAST:
            return self._fast
        if draft.calibrated:
            return draft.confidence
        return self._per_type.get(draft.type, self._default)

    async def learn(
        self,
        state: StateReader,
        space: str,
        drafts: Sequence[CommandDraft],
        priors: Sequence[float],
        command_ids: Sequence[str],
        *,
        phase: str = NORMAL,
    ) -> Learned:
        return Learned(confidences=tuple(priors))


class LearnedCalibrator:
    """A prior calibrator whose uncalibrated drafts are then learned from the space's labels.

    A draft that already is calibrated (a System-1/JEV result) keeps its prior and writes no
    record. Normal model-origin commands use a conservative raw-informed cold start until their
    tool bucket has enough judged labels. The fast phase keeps its explicit prior until it has
    ``min_labels`` of its own (#405); a plan's effect step learns from plan-step labels.
    """

    def __init__(self, prior: Calibrator, learning: Learning | None = None) -> None:
        self._prior: Calibrator = prior
        self.learning = learning or Learning()
        self._fits: dict[str, tuple[int, Fit]] = {}
        """Per space, the fit at a state version: a rebuild or a second decision at the same
        version reuses it rather than rescanning the labels."""

    async def _fit(self, state: StateReader, space: str) -> Fit:
        version = await state.version(space)
        cached = self._fits.get(space)
        if cached is not None and cached[0] == version:
            return cached[1]
        fitted = await tallied_fit(state, space)
        self._fits[space] = (version, fitted)
        return fitted

    def calibrate(self, draft: CommandDraft, *, phase: str = NORMAL) -> float:
        return self._prior.calibrate(draft, phase=phase)

    async def learn(
        self,
        state: StateReader,
        space: str,
        drafts: Sequence[CommandDraft],
        priors: Sequence[float],
        command_ids: Sequence[str],
        *,
        phase: str = NORMAL,
    ) -> Learned:
        if phase not in PHASES:
            raise ValueError(f"unknown calibration phase: {phase}")
        if len(drafts) != len(priors) or len(drafts) != len(command_ids):
            raise ValueError("learn needs one prior and one command id per draft")
        if not any(not draft.calibrated for draft in drafts):
            return Learned(confidences=tuple(priors))
        fitted = await self._fit(state, space) if self.learning.enabled else Fit()
        confidences: list[float] = []
        records: list[Delta] = []
        for draft, prior, issued_id in zip(drafts, priors, command_ids, strict=True):
            if draft.calibrated:
                confidences.append(prior)
                continue
            tool = tool_bucket(phase, draft.origin, draft.target, draft.type)
            fine = band_bucket(tool, draft.origin, draft.confidence)
            effective_prior = cold_start_prior(
                prior,
                draft.confidence,
                phase=phase,
                origin=draft.origin,
                learning=self.learning,
            )
            emitted = fitted.confidence(
                prior, tool, fine, self.learning, cold_start=effective_prior
            )
            confidences.append(emitted)
            records.append(
                Delta(
                    key=issued_key(issued_id),
                    value={
                        "tool": tool,
                        "band": fine,
                        "phase": phase,
                        "origin": draft.origin,
                        "target": draft.target,
                        "type": draft.type,
                        "raw": draft.confidence,
                        "prior": prior,
                        "effective_prior": effective_prior,
                        "confidence": emitted,
                    },
                )
            )
        return Learned(confidences=tuple(confidences), records=tuple(records))
