"""Intake filters: the records PPMA keeps to hold events back before the gate (ADR-0042, #952).

Three record families live under ``filters/``, which is inert like ``ingest/``: no
``SURFACE_TRIGGER_PREFIXES`` match, no memory view.

- ``filters/patterns/<pattern>``: a :class:`PatternTally`, how often the gate called events of
  one pattern noise and how often it digested them. The facade counts every gate verdict here, in
  the commit that records it, so a filter can only rest on what PPMA actually saw.
- ``filters/active/<filter_id>``: an :class:`IntakeFilter` the Commander installed (or lifted:
  the record stays, ``status: lifted``, so a held event's decision keeps a readable reason).
- ``filters/held/<filter_id>``: a :class:`HeldTally`, what the filter held back, written by the
  model-free hold the Runtime asks for.

A pattern is a string derived from an event without a model (:func:`patterns_of`): the app and
type alone (``gmail:gmail.message_received``), or with one grouping field
(``gmail:gmail.message_received|sender_domain=shop.example``). A filter matches an event when its
``match`` is one of the event's patterns and none of its ``exceptions`` is. Nothing here is a
preset: the vocabulary says how events are grouped, never which groups are noise.

A filter the user asked for (ADR-0042 Amendment 1, #1116) is ``set_by: user``: it rests on the
user's request instead of a root, may name every type of an app (``code:*``, or
``code:*|label=nightly-failure`` as an exception), has no probe, and is pinned: learning never
lifts it (invariant 11), only the user's own word does.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote, unquote

from pydantic import BaseModel, ConfigDict, ValidationError

from ppma.core.decisions import Delta
from ppma.core.flow.labels import ANY_TYPE
from ppma.core.records import INBOX_APP, NO_USER_APPS
from ppma.core.surface.entry import AwareUtc, EventSource
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message
from ppma_contracts.standard import STANDARD_TYPES

FILTERS_PREFIX = "filters/"
PATTERNS_PREFIX = "filters/patterns/"
ACTIVE_PREFIX = "filters/active/"
HELD_PREFIX = "filters/held/"
NOISE_WAKE_KEY = "filters/noise_wake"
"""When PPMA last woke the Commander over a noise pattern (one wake a day at most)."""

ROOT_NOISE = 20
"""Noise verdicts a pattern needs before a filter may rest on it."""
ROOT_SHARE = 0.9
"""The least share of noise among a pattern's gate verdicts for a filter to rest on it."""
PROBE_EVERY = 25
"""One matching event in this many still reaches the gate, so a filter keeps being tested."""
RECENT_HELD = 50
"""How many held events a filter's tally names, newest last: what a lift may read again."""
MAX_REREAD = RECENT_HELD
CANDIDATES = 5
"""How many noise patterns the Commander is shown at most."""
LIFTED_SHOWN_DAYS = 7
"""How long a lifted filter stays in the gate's ``FILTERS`` block."""

type HoldResult = Literal["held", "probe", "gone"]
"""What a hold did: held the event back, let it through as the filter's probe, or found the filter
lifted or gone (the event may still match another filter)."""

NOISE_PATTERN = "noise_pattern"
"""The wake kind of a pattern that has just earned a filter's root."""
FILTER_PROBE = "filter_probe"
"""The wake kind of a held kind of event the gate digested (a probe): it may matter now."""
FILTER_REF_PREFIX = "filter:"
PATTERN_REF_PREFIX = "pattern:"

GROUPING_FIELDS = frozenset({"sender", "sender_domain", "list", "label", "repo", "kind"})
"""The fields a pattern may group by (:func:`patterns_of`)."""

_PPMA_APP = "ppma"
_VALUE_CAP = 200
_LABEL_CAP = 10


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()[:_VALUE_CAP]
    return None


def _address(value: str) -> str | None:
    """The bare address of a ``From``-like header (``Name <a@b>`` or ``a@b``), lowercased."""
    text = value.rsplit("<", 1)[-1].rstrip(">").strip().lower()
    return text if "@" in text and " " not in text else None


def _fields(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The grouping fields of a payload: who sent it, which list, its labels, its repo, its
    kind. Read generically, so any app that carries one of them is grouped by it."""
    found: list[tuple[str, str]] = []
    headers = payload.get("headers")
    headers = headers if isinstance(headers, Mapping) else {}
    for raw in (headers.get("from"), payload.get("sender"), payload.get("from")):
        sender = _address(raw) if isinstance(raw, str) else None
        if sender is not None:
            found.append(("sender", sender))
            found.append(("sender_domain", sender.partition("@")[2]))
            break
    for raw in (headers.get("list-id"), payload.get("list_id")):
        if (listed := _text(raw)) is not None:
            found.append(("list", listed))
            break
    labels = payload.get("labels")
    for label in (labels if isinstance(labels, list) else [payload.get("label")])[:_LABEL_CAP]:
        if (text := _text(label)) is not None:
            found.append(("label", text))
    for name in ("repo", "kind"):
        if (text := _text(payload.get(name))) is not None:
            found.append((name, text))
    return list(dict.fromkeys(found))


def base_of(pattern: str) -> str:
    """The ``app:type`` part of a pattern."""
    return pattern.partition("|")[0]


def hit(pattern: str, patterns: Iterable[str]) -> bool:
    """Whether ``pattern`` is among an event's ``patterns``; an ``app:*`` pattern stands for the
    same pattern with any of the app's types (``code:*|label=x`` for ``code:code.y|label=x``)."""
    app, _, rest = pattern.partition(":")
    type_, bar, field = rest.partition("|")
    found = set(patterns)
    if type_ != ANY_TYPE:
        return pattern in found
    for seen in found:
        seen_app, _, seen_rest = seen.partition(":")
        _, seen_bar, seen_field = seen_rest.partition("|")
        if seen_app == app and (seen_bar, seen_field) == (bar, field):
            return True
    return False


def describe(pattern: str) -> str:
    """A pattern in the user's words: ``code:*|label=x`` is "code events labelled x"."""
    app, _, rest = pattern.partition(":")
    type_, _, field = rest.partition("|")
    name, _, value = field.partition("=")
    what = f"{app} events" if type_ == ANY_TYPE else f"{type_} events"
    if not name:
        return what
    if name == "label":
        return f"{what} labelled {value}"
    if name in ("sender", "sender_domain"):
        return f"{what} from {value}"
    return f"{what} with {name} {value}"


def user_pattern_problem(pattern: str) -> str | None:
    """Why ``pattern`` cannot be held back on the user's request, or ``None``. The pattern need
    not have been seen (the user may name what has not come in yet), but it must be well formed
    and name an app's own facts (:func:`filterable`)."""
    app, colon, rest = pattern.partition(":")
    type_, bar, field = rest.partition("|")
    name, equals, value = field.partition("=")
    shape = f"{pattern!r} is not a pattern: write `app:type`, `app:*` or `app:type|field=value`"
    if not colon or not app or not type_ or any(char.isspace() for char in f"{app}{type_}{name}"):
        return shape
    if "|" in field:
        return f"{pattern!r} groups by more than one field: a pattern carries one at most"
    if bar and (not equals or name not in GROUPING_FIELDS or not value):
        return f"{pattern!r} groups by an unknown field: use one of {sorted(GROUPING_FIELDS)}"
    if value != value.strip():
        return f"{pattern!r} has spaces around its value: events never carry them"
    if app in (_PPMA_APP, INBOX_APP, *NO_USER_APPS):
        return f"events of {app!r} always reach PPMA"
    if type_ != ANY_TYPE and (type_ in STANDARD_TYPES or type_.partition(".")[0] == "user"):
        return f"{type_!r} events always reach PPMA"
    if type_ != ANY_TYPE and ("*" in type_ or not type_.startswith(f"{app}.")):
        # `patterns_of` yields the event's full type, namespaced by its app (`code.pr_updated`).
        return f"{pattern!r} names no event type: write the full type (`{app}.<name>`) or `*`"
    return None


def patterns_of(message: Message) -> tuple[str, ...]:
    """Every pattern ``message`` falls under, coarsest first; empty when it is never filtered."""
    if not filterable(message):
        return ()
    base = f"{message.source.app}:{message.type}"
    return (base, *(f"{base}|{name}={value}" for name, value in _fields(message.payload)))


def filterable(message: Message) -> bool:
    """Only an app's own facts may be held back. The user's words, outcomes, PPMA's and the
    inbox's events, every standard type and imports always reach the Core (spec §14 rule 1)."""
    return (
        not message.is_command
        and message.type not in STANDARD_TYPES
        and message.type.partition(".")[0] != "user"
        and message.source.app not in (_PPMA_APP, INBOX_APP, *NO_USER_APPS)
    )


def _key(prefix: str, name: str) -> str:
    return f"{prefix}{quote(name, safe='')}"


def pattern_key(pattern: str) -> str:
    return _key(PATTERNS_PREFIX, pattern)


def active_key(filter_id: str) -> str:
    return _key(ACTIVE_PREFIX, filter_id)


def held_key(filter_id: str) -> str:
    return _key(HELD_PREFIX, filter_id)


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class PatternTally(_Record):
    """The gate's verdicts on one pattern."""

    pattern: str
    noise: int = 0
    digest: int = 0
    first_at: AwareUtc | None = None
    last_at: AwareUtc | None = None
    last_events: tuple[str, ...] = ()
    """The newest few noise events of the pattern (the root a filter's decision names)."""

    def share(self) -> float:
        seen = self.noise + self.digest
        return self.noise / seen if seen else 0.0

    def rooted(self) -> bool:
        """Whether a filter may rest on this pattern alone."""
        return self.noise >= ROOT_NOISE and self.share() >= ROOT_SHARE


class Root(_Record):
    """The gate's verdicts a filter rested on when it was installed."""

    noise: int
    digest: int
    events: tuple[str, ...] = ()


class IntakeFilter(_Record):
    """One intake filter: what it holds back, why, and on what it rests (a root, or the user's
    request)."""

    filter_id: str
    match: str
    exceptions: tuple[str, ...] = ()
    reason: str
    about: tuple[str, ...] = ()
    """Entry ids the reason rests on (an absence of shopping, a focus on one repo)."""
    status: Literal["active", "lifted"] = "active"
    installed_at: AwareUtc
    installed_by: str
    root: Root | None = None
    """The gate's verdicts a learned filter rests on; ``None`` for a user's filter."""
    set_by: Literal["ppma", "user"] = "ppma"
    """``user``: the user asked for it (#1116). Pinned: only the user's word lifts it."""
    lifted_at: AwareUtc | None = None
    lifted_by: str | None = None
    lifted_reason: str = ""
    released: tuple[str, ...] = ()
    """The held events the lift reads again; recovery owes each one not yet read."""

    @property
    def active(self) -> bool:
        return self.status == "active"

    @property
    def pinned(self) -> bool:
        """The user set it: learning never lifts it and it has no probe (invariant 11)."""
        return self.set_by == "user"

    def matches(self, patterns: Iterable[str]) -> bool:
        found = set(patterns)
        return hit(self.match, found) and not any(hit(item, found) for item in self.exceptions)


class HeldEvent(_Record):
    event_id: str
    seq: int


class HeldTally(_Record):
    """What one filter held back: every match it saw, the ones it held, the probes it let by."""

    filter_id: str
    seen: int = 0
    held: int = 0
    probes: int = 0
    first_at: AwareUtc | None = None
    last_at: AwareUtc | None = None
    recent: tuple[HeldEvent, ...] = ()


def _parse[T: _Record](model: type[T], value: object) -> T | None:
    if not isinstance(value, Mapping):
        return None
    try:
        return model.model_validate(dict(value))
    except ValidationError:
        return None


def parse_pattern(value: object) -> PatternTally | None:
    return _parse(PatternTally, value)


def parse_filter(value: object) -> IntakeFilter | None:
    return _parse(IntakeFilter, value)


def parse_held(value: object) -> HeldTally | None:
    return _parse(HeldTally, value)


async def load_filters(state: StateReader, space: str) -> dict[str, IntakeFilter]:
    """Every filter record of ``space`` (active and lifted), by id."""
    found: dict[str, IntakeFilter] = {}
    for record in await state.list(space, prefix=ACTIVE_PREFIX):
        parsed = parse_filter(record.value)
        if parsed is not None:
            found[parsed.filter_id] = parsed
    return found


async def load_patterns(state: StateReader, space: str) -> dict[str, PatternTally]:
    found: dict[str, PatternTally] = {}
    for record in await state.list(space, prefix=PATTERNS_PREFIX):
        parsed = parse_pattern(record.value)
        if parsed is not None:
            found[parsed.pattern] = parsed
    return found


async def load_held(state: StateReader, space: str) -> dict[str, HeldTally]:
    found: dict[str, HeldTally] = {}
    for record in await state.list(space, prefix=HELD_PREFIX):
        parsed = parse_held(record.value)
        if parsed is not None:
            found[parsed.filter_id] = parsed
    return found


def root_of(
    match: str, exceptions: Sequence[str], patterns: Mapping[str, PatternTally]
) -> Root | None:
    """The root a filter on ``match`` minus ``exceptions`` rests on, or ``None`` without one.

    An exception's verdicts are taken off the match's. Two exceptions may share events, so the
    noise left is a lower bound: the check errs towards refusing a filter.
    """
    tally = patterns.get(match)
    if tally is None:
        return None
    noise, digest = tally.noise, tally.digest
    for exception in exceptions:
        taken = patterns.get(exception)
        if taken is not None:
            noise -= taken.noise
            digest -= taken.digest
    noise, digest = max(noise, 0), max(digest, 0)
    seen = noise + digest
    if noise < ROOT_NOISE or not seen or noise / seen < ROOT_SHARE:
        return None
    return Root(noise=noise, digest=digest, events=tally.last_events)


def holds_all(match: str, exceptions: Iterable[str], pattern: str) -> bool:
    """Whether a filter on ``match`` minus ``exceptions`` holds every event of ``pattern``: the
    pattern itself, or a finer one of what the filter holds (``app:type`` or ``app:*`` over
    ``app:type|field=value``, ``app:*|field=value`` over ``app:type|field=value``)."""
    if any(hit(exception, (pattern,)) for exception in exceptions):
        return False
    return hit(match, (pattern,)) or ("|" in pattern and hit(match, (base_of(pattern),)))


def holds_nothing(match: str, exceptions: Sequence[str], declared: Iterable[str]) -> bool:
    """Whether the ``exceptions`` together keep every event an ``app:*`` ``match`` could hold,
    given the app's ``declared`` event types (#1138, #1157). Decided per declared type: ``code:*``
    minus one exception per type holds nothing. If the app declares a manifest with only standard
    or ``user.*`` types, it emits no filterable types at all, so an ``app:*`` match holds nothing
    (#1157). Without declared types, or for a match naming one type (field values are open-ended),
    it is not decidable: ``False``."""
    app, _, rest = match.partition(":")
    type_, bar, field = rest.partition("|")
    if type_ != ANY_TYPE:
        return False
    dec_list = list(dict.fromkeys(declared))
    if not dec_list:
        return False
    held = [
        f"{app}:{name}{bar}{field}"
        for name in dec_list
        if name not in STANDARD_TYPES and name.partition(".")[0] != "user"
    ]
    if not held:
        return True
    return all(
        any(holds_all(exception, (), pattern) for exception in exceptions) for pattern in held
    )


def covered(pattern: str, filters: Iterable[IntakeFilter]) -> bool:
    """Whether an active filter already holds the events of ``pattern``."""
    return any(item.active and holds_all(item.match, item.exceptions, pattern) for item in filters)


def candidates(
    patterns: Mapping[str, PatternTally], filters: Iterable[IntakeFilter]
) -> list[PatternTally]:
    """The rooted patterns no active filter covers yet, most noise first, at most
    :data:`CANDIDATES`."""
    held = list(filters)
    found = [
        tally for tally in patterns.values() if tally.rooted() and not covered(tally.pattern, held)
    ]
    found.sort(key=lambda tally: (-tally.noise, tally.pattern))
    return found[:CANDIDATES]


def digested_within(pattern: str, patterns: Mapping[str, PatternTally]) -> list[PatternTally]:
    """The finer patterns of a coarse one the gate digested most (what an exception could keep),
    at most three."""
    if "|" in pattern:
        return []
    prefix = f"{pattern}|"
    found = [
        tally for tally in patterns.values() if tally.pattern.startswith(prefix) and tally.digest
    ]
    found.sort(key=lambda tally: (-tally.digest, tally.pattern))
    return found[:3]


def pattern_unquote(key: str) -> str:
    return unquote(key.removeprefix(PATTERNS_PREFIX))


def tally_update(
    tally: PatternTally | None, pattern: str, *, noise: bool, event_id: str, at: datetime
) -> PatternTally:
    """``tally`` with one more verdict on ``pattern``."""
    base = tally if tally is not None else PatternTally(pattern=pattern)
    events = (*base.last_events, event_id)[-3:] if noise else base.last_events
    return base.model_copy(
        update={
            "noise": base.noise + (1 if noise else 0),
            "digest": base.digest + (0 if noise else 1),
            "first_at": base.first_at or at,
            "last_at": at,
            "last_events": events,
        }
    )


def is_probe(tally: HeldTally | None) -> bool:
    """Whether the next match of a filter with ``tally`` is its probe (let through to the gate)."""
    return ((tally.seen if tally is not None else 0) + 1) % PROBE_EVERY == 0


def held_update(
    tally: HeldTally | None,
    filter_id: str,
    *,
    event_id: str,
    seq: int,
    at: datetime,
    probe: bool,
) -> HeldTally:
    """``tally`` after one more matching event: held, or let through as the filter's probe."""
    base = tally if tally is not None else HeldTally(filter_id=filter_id)
    if probe:
        return base.model_copy(update={"seen": base.seen + 1, "probes": base.probes + 1})
    recent = (*base.recent, HeldEvent(event_id=event_id, seq=seq))[-RECENT_HELD:]
    return base.model_copy(
        update={
            "seen": base.seen + 1,
            "held": base.held + 1,
            "first_at": base.first_at or at,
            "last_at": at,
            "recent": recent,
        }
    )


def delta(key: str, record: BaseModel | None) -> Delta:
    return Delta(key=key, value=record.model_dump(mode="json") if record is not None else None)


def gate_block_rows(
    filters: Iterable[IntakeFilter], held: Mapping[str, HeldTally], now: datetime
) -> list[dict[str, Any]]:
    """The gate's ``FILTERS`` rows: one small structured row per active filter, and per filter
    lifted in the last :data:`LIFTED_SHOWN_DAYS` days (its held events may be read again)."""
    rows: list[dict[str, Any]] = []
    for item in sorted(filters, key=lambda item: item.filter_id):
        if not item.active and (
            item.lifted_at is None or (now - item.lifted_at).days >= LIFTED_SHOWN_DAYS
        ):
            continue
        tally = held.get(item.filter_id)
        row: dict[str, Any] = {
            "filter": item.filter_id,
            "holds": item.match,
            "reason": item.reason,
            "held": tally.held if tally is not None else 0,
            "status": item.status,
        }
        if item.pinned:
            row["set_by"] = "user"
        if item.exceptions:
            row["except"] = list(item.exceptions)
        if not item.active:
            row["lifted_because"] = item.lifted_reason
        rows.append(row)
    return rows


def source_of(pattern: str) -> EventSource:
    """The app and type a pattern names: what flow policy labels a row about it with (``*`` for
    a user's filter on every type of an app)."""
    app, _, type_ = base_of(pattern).partition(":")
    return EventSource(app=app, type=type_)
