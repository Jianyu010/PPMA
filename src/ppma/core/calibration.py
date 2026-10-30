"""Confidence calibration: map a raw source confidence to a calibrated probability (ADR-0006).

Applied to every outgoing command before it is emitted; a raw (``calibrated=False``) number never
reaches an app (AGENTS.md invariant 10, docs/contract.md §6).

The ``phase`` says what the command was decided on (#405 §4): ``normal`` for a wake over the
space as it stands, ``fast`` for an early wake that ran on a gate verdict before the event's
content was read. A calibrator may give each phase its own prior, because the two are not the
same evidence — that is a property of the sample, not of the command, which is why it is a
parameter of the call and never something a source may set for itself.

Two steps (#821, #156). ``calibrate`` gives a draft its configured *prior*: a fixed value per
command type, or the phase's explicit prior. For a normal model-origin command, ``learn`` forms a
conservative effective prior by shrinking the model's raw 0-1 self-rating toward that configured
prior: ``prior + raw_weight * (raw - prior)``, with ``raw_weight <= 0.5``. That self-rating is the
centre of the existing beta-binomial update per (phase, origin, target app, command type), then
within the model's raw-confidence band (centred on the tool's other bands, so each label counts
once). The shrinkage is gated on the answering engine version (ADR-0006): it is applied only
after that version has ``min_labels`` judged normal-phase labels of its own, so a swapped model
starts from the configured prior instead of inheriting what another version's labels said. A
draft that names no version fails closed. Fast phase and plan-step priors never use the raw
adjustment.

A label is *judged* when a person saw the command (``path: asked``) and answered it:
``executed`` is correct as issued; ``rejected``, ``modified``, ``dismissed`` and ``failed`` are
not. ``expired`` and ``no_outcome`` (silence, ADR-0011) and every ``auto`` outcome are not
judgements and are left out: an auto-executed command was executed *because* its confidence
cleared the app's threshold, so counting it as correct would feed the calibrator its own output.

``learn`` writes one ``calibration/issued/<command_id>`` record per learned command (the bucket,
raw confidence, configured prior, effective raw-informed prior when used, and emitted value): the
fit joins these with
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
TALLIES_VERSION = 3
"""Which kinds the backfill marker covers: 1 is tool and band, 2 adds the engine version (#156),
3 counts a version only from normal-phase judgements — the only phase whose raw rating the check
gates — and re-backfills a space whose version-2 tallies mixed both phases (#1802 review F3)."""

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
    """How raw model confidence and judged labels may move a configured prior.

    ``raw_weight`` is the fraction of the distance from the configured prior to a normal
    model-origin command's raw self-rating; it is capped at 0.5 so the uncalibrated model score can
    never outweigh the configured prior. ``min_labels`` judged labels in a bucket are required
    before empirical calibration moves that effective prior; ``strength`` is its weight in
    pseudo-labels once learning starts. ``enabled=False`` keeps every configured prior.
    """

    min_labels: int = 10
    strength: float = 10.0
    enabled: bool = True
    raw_weight: float = 0.5

    def __post_init__(self) -> None:
        if self.min_labels < 1:
            raise ValueError(f"calibration min_labels must be at least 1: {self.min_labels}")
        if not math.isfinite(self.strength) or self.strength <= 0:
            raise ValueError(f"calibration strength must be positive and finite: {self.strength}")
        if not isinstance(self.enabled, bool):
            raise ValueError(f"calibration enabled must be a bool: {self.enabled!r}")
        if isinstance(self.raw_weight, bool) or not math.isfinite(self.raw_weight):
            raise ValueError(
                f"calibration raw_weight must be finite and in [0, 0.5]: {self.raw_weight}"
            )
        if not 0.0 <= self.raw_weight <= 0.5:
            raise ValueError(
                f"calibration raw_weight must be finite and in [0, 0.5]: {self.raw_weight}"
            )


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


def raw_informed_prior(prior: float, raw: float, learning: Learning) -> float:
    """A conservative seed from an LLM's uncalibrated self-rating, once its version has earned it.

    The configured prior remains the anchor: ``raw_weight <= 0.5`` means the uncalibrated
    self-rating can never contribute more than the configured prior. Out-of-range raw values are
    clipped before taking the convex combination. Callers gate this on ``Fit.recalibrated``.
    """
    if not learning.enabled or learning.raw_weight == 0.0 or not math.isfinite(raw):
        return prior
    bounded_raw = min(1.0, max(0.0, raw))
    return prior + learning.raw_weight * (bounded_raw - prior)


@dataclass(frozen=True, slots=True)
class Fit:
    """The judged labels of a space, per coarse and fine bucket, and per engine version."""

    tools: Mapping[str, Tally] = field(default_factory=dict)
    bands: Mapping[str, Tally] = field(default_factory=dict)
    versions: Mapping[str, Tally] = field(default_factory=dict)

    def recalibrated(self, version: str | None, learning: Learning) -> bool:
        """Whether an engine version has passed its own recalibration check (#156, ADR-0006).

        A version's raw self-rating moves an emitted confidence only once the version itself has
        ``min_labels`` judged labels: a model swap is a config change, and the new version starts
        from the configured prior instead of reusing what the old version's labels said about its
        self-rating. A model-origin draft that names no version still carries a raw rating, so it
        fails closed here: no version means no evidence that the rating is trustworthy, and the
        configured prior is used instead (#1802 review F2).
        """
        if version is None:
            return False
        tally = self.versions.get(version)
        return tally is not None and tally.total >= learning.min_labels

    def confidence(self, prior: float, tool: str, fine: str | None, learning: Learning) -> float:
        """The prior moved by the tool's labels; once the band has ``min_labels`` of its own, by
        the band's labels around the tool's *other* labels, so no label is counted twice."""
        whole = self.tools.get(tool)
        band = self.bands.get(fine) if fine is not None else None
        if band is None or band.total < learning.min_labels:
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
    versions: dict[str, Tally] = {}
    for record, ok in pairs:
        tool = record.get("tool")
        if not isinstance(tool, str):
            continue
        tools.setdefault(tool, Tally()).add(ok)
        fine = record.get("band")
        if isinstance(fine, str):
            bands.setdefault(fine, Tally()).add(ok)
        name = record.get("model_version")
        # Only a normal-phase judgement says anything about a version's raw self-rating: the fast
        # phase never applies that adjustment, so its labels must not qualify a version for it
        # (#1802 review F3). A record written before the phase was stored is normal by default.
        if isinstance(name, str) and record.get("phase", NORMAL) == NORMAL:
            versions.setdefault(name, Tally()).add(ok)
    return Fit(tools=tools, bands=bands, versions=versions)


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

    The backfill cannot invent an engine version for records written before #156
    stored one, so those labels count only by tool and band: the model that is
    running when the marker upgrades restarts its own version count once. That
    one-time reset is accepted rather than attributed to the configured version,
    which would credit an engine with evidence it never produced (#1802 F4).
    """
    labels = {item.key: item.value for item in changes if item.key.startswith(LABELS_PREFIX)}
    if not labels:
        return ()
    ready = await state.get(space, TALLIES_READY)
    # A space backfilled before the version tallies existed is backfilled once more (#156): the
    # marker names the kinds it covers, and only a backfill that covered them all may read the
    # tallies alone afterwards.
    current = int(ready.value.get("version", 1)) if ready is not None and ready.value else 0
    if current < TALLIES_VERSION:
        historical = fit(await judged_pairs(state, space))
        tools = {key: Tally(value.correct, value.total) for key, value in historical.tools.items()}
        bands = {key: Tally(value.correct, value.total) for key, value in historical.bands.items()}
        versions = {
            key: Tally(value.correct, value.total) for key, value in historical.versions.items()
        }
        # ``fit`` leaves out a version whose judged labels are all fast-phase, so a row the v2
        # backfill wrote for one is absent from the recomputed mapping. Writing only the buckets
        # that mapping names would leave that mixed count readable, and the next ``adjust`` would
        # lazily load it onto a normal-phase label. Zero every persisted version row the new fit
        # does not produce, so the materialized tallies equal ``fit`` again (#1802 review F3).
        version_prefix = f"{TALLIES_PREFIX}version/"
        for row in await state.list(space, prefix=version_prefix):
            if row.value is not None:
                versions.setdefault(unquote(row.key.removeprefix(version_prefix)), Tally())
    else:
        tools = {}
        bands = {}
        versions = {}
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
            ("version", record.get("model_version"), versions),
        ):
            if not isinstance(bucket, str):
                continue
            # The version tally counts normal-phase judgements only, matching ``fit``: a
            # fast-phase label says nothing about the raw rating the check gates (#1802 F3).
            if kind == "version" and record.get("phase", NORMAL) != NORMAL:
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
        for kind, mapping in (("tool", tools), ("band", bands), ("version", versions))
        for bucket, tally in mapping.items()
    ]
    if current < TALLIES_VERSION:
        result.append(Delta(TALLIES_READY, {"version": TALLIES_VERSION}))
    return tuple(result)


async def tallied_fit(state: StateReader, space: str) -> Fit:
    """Read O(number of buckets) once a space has been backfilled."""
    ready = await state.get(space, TALLIES_READY)
    if ready is None or ready.value is None or int(ready.value.get("version", 1)) < TALLIES_VERSION:
        # Not backfilled, or backfilled before the version tallies existed: read the pairs, which
        # always carry every kind (#156).
        return fit(await judged_pairs(state, space))
    mappings: list[dict[str, Tally]] = []
    for kind in ("tool", "band", "version"):
        prefix = f"{TALLIES_PREFIX}{kind}/"
        data: dict[str, Tally] = {}
        for row in await state.list(space, prefix=prefix):
            if row.value is None:
                continue
            bucket = unquote(row.key.removeprefix(prefix))
            tally = Tally(int(row.value["correct"]), int(row.value["total"]))
            # An emptied bucket is not evidence of anything: keep it out of the fit so the
            # materialized mapping stays equal to the one ``fit`` derives from the pairs.
            if tally.total > 0:
                data[bucket] = tally
        mappings.append(data)
    return Fit(tools=mappings[0], bands=mappings[1], versions=mappings[2])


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

    A draft that already is calibrated (an intake read) keeps its prior and writes no record.
    The fast phase learns from fast-phase labels only, so it keeps its explicit prior until it
    has ``min_labels`` of its own (#405); a plan's effect step learns from plan-step labels.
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
            raw_informed = (
                phase == NORMAL
                and draft.origin == MODEL_ORIGIN
                and self.learning.enabled
                and fitted.recalibrated(draft.model_version, self.learning)
            )
            effective_prior = (
                raw_informed_prior(prior, draft.confidence, self.learning)
                if raw_informed
                else prior
            )
            emitted = fitted.confidence(effective_prior, tool, fine, self.learning)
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
                        "effective_prior": effective_prior if raw_informed else None,
                        "confidence": emitted,
                        # The engine version the raw rating came from (#156): a version's own
                        # labels are what let its self-rating count, so the record must name it.
                        "model_version": draft.model_version,
                    },
                )
            )
        return Learned(confidences=tuple(confidences), records=tuple(records))
