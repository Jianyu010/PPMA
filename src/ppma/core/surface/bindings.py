"""Binding and coercion of verb arguments: the ``$`` language effects are written in (plan §4.3).

``bind_args`` checks a model's arguments against the verb's specs and converts them (a record
index becomes the record, a time a datetime, ...). ``Scope`` resolves the bindings of an effect's
arguments against those values, the working entries, the entry created so far and the
application's reason. The ``as_*`` coercers accept both a bound (typed) value and a literal.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ppma.core.surface.entry import Entries, JsonValue, Link, LinkKind, Tier, ensure_utc
from ppma.core.surface.verb_types import ArgType, ExtractRecord, Verb, VerbApplication


class BindingError(ValueError):
    """An argument or binding that cannot be resolved; the application is dropped."""


def as_str(value: Any) -> str:
    """A non-empty string."""
    if not isinstance(value, str) or not value:
        raise BindingError(f"expected a non-empty string, not {value!r}")
    return value


def as_optional_str(value: Any) -> str | None:
    """A string or null."""
    return None if value is None else as_str(value)


def as_number(value: Any) -> float:
    """A finite number (never a boolean)."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise BindingError(f"expected a number, not {value!r}")
    return float(value)


def as_index(value: Any) -> int:
    """A non-negative integer index."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BindingError(f"expected a record index (0-based integer), not {value!r}")
    return value


def as_data(value: Any) -> dict[str, JsonValue]:
    """A JSON object; null means empty."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise BindingError(f"expected an object, not {value!r}")
    return dict(value)


def as_time(value: Any) -> datetime | None:
    """An aware datetime from a datetime or an ISO 8601 string with a timezone; null stays null."""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise BindingError(f"expected an ISO 8601 time, not {value!r}") from None
    else:
        raise BindingError(f"expected an ISO 8601 time, not {value!r}")
    try:
        return ensure_utc(parsed)
    except ValueError:
        raise BindingError(f"time {value!r} needs a timezone") from None


def as_tier(value: Any) -> Tier:
    """``profile`` or ``situation``."""
    if isinstance(value, Tier):
        return value
    try:
        return Tier(value)
    except ValueError:
        raise BindingError(f"expected profile or situation, not {value!r}") from None


def as_kind(value: Any) -> LinkKind:
    """One of the link kinds."""
    if isinstance(value, LinkKind):
        return value
    try:
        return LinkKind(value)
    except ValueError:
        raise BindingError(f"expected a link kind, not {value!r}") from None


def as_links(value: Any) -> tuple[Link, ...]:
    """A list of ``{"kind": ..., "to": entry id}``; null means none."""
    if value is None:
        return ()
    if isinstance(value, Link):
        return (value,)
    if not isinstance(value, list | tuple):
        raise BindingError(f"expected a list of links, not {value!r}")
    links: list[Link] = []
    for item in value:
        if isinstance(item, Link):
            links.append(item)
        elif isinstance(item, dict):
            links.append(Link(kind=as_kind(item.get("kind")), to=as_str(item.get("to"))))
        else:
            raise BindingError(f"expected a link object, not {item!r}")
    return tuple(links)


def coerce(arg_type: ArgType, value: JsonValue) -> Any:
    """Convert a model-supplied argument to the type its spec declares."""
    match arg_type:
        case "entry_id" | "string" | "category":
            return as_str(value)
        case "record":
            return as_index(value)
        case "number":
            return as_number(value)
        case "object":
            return as_data(value)
        case "time":
            return as_time(value)
        case "tier":
            return as_tier(value)
        case "links":
            return as_links(value)


def bind_args(
    verb: Verb, application: VerbApplication, records: Sequence[ExtractRecord]
) -> dict[str, Any]:
    """Check the application's arguments against the verb's specs and convert them.

    A missing required argument, an ill-typed one or a record index outside ``records`` raises
    ``BindingError``. Arguments the verb does not declare are ignored (tolerant reader): a model
    cannot smuggle an origin or an entry id through them.
    """
    bound: dict[str, Any] = {}
    for spec in verb.args:
        raw = application.args.get(spec.name)
        if raw is None:
            if spec.required:
                raise BindingError(f"missing required arg {spec.name!r}")
            continue
        try:
            value = coerce(spec.type, raw)
        except BindingError as exc:
            raise BindingError(f"arg {spec.name!r}: {exc}") from None
        if spec.type == "record":
            if not 0 <= value < len(records):
                raise BindingError(
                    f"arg {spec.name!r}: record {value} is not in RECORDS ({len(records)} records)"
                )
            value = records[value]
        bound[spec.name] = value
    return bound


@dataclass
class Scope:
    """What an effect's bindings resolve against while one verb applies."""

    args: Mapping[str, Any]
    entries: Entries
    reason: str
    new: str | None = None

    def resolve(self, expr: JsonValue) -> Any:
        """A literal as is; a ``$`` expression to its value (first non-null alternative)."""
        if not isinstance(expr, str) or not expr.startswith("$"):
            return expr
        for alternative in expr.split("|"):
            ref = alternative.strip()
            value = self._one(ref) if ref.startswith("$") else ref
            if value is not None:
                return value
        return None

    def _one(self, ref: str) -> Any:
        head, *fields = ref[1:].split(".")
        base: Any
        if head == "new":
            base = self.new
        elif head == "application":
            base = {"reason": self.reason or None}
        else:
            base = self.args.get(head)
        for name in fields:
            base = self._field(base, name)
        return base

    def _field(self, base: Any, name: str) -> Any:
        if base is None:
            return None
        if isinstance(base, ExtractRecord):
            if name not in ExtractRecord.model_fields:
                raise BindingError(f"a record has no field {name!r}")
            value = getattr(base, name)
            return dict(value) if isinstance(value, dict) else value
        if isinstance(base, dict):
            return base.get(name)
        if isinstance(base, str):
            entry = self.entries.get(base)
            if entry is None:
                return None
            match name:
                case "category":
                    return entry.category
                case "text":
                    return entry.claim.text
                case "data":
                    return dict(entry.claim.data)
                case "tier":
                    return entry.tier
                case "until":
                    return entry.until
                case "confidence":
                    return entry.confidence
            raise BindingError(f"an entry has no readable field {name!r}")
        raise BindingError(f"cannot read {name!r} of {base!r}")
