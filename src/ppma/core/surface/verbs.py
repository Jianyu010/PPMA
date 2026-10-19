"""Verbs over the primitives: rendering for the model and ``apply_verb`` (spec §7.2, plan §4.3).

``apply_verb`` is atomic per application: it works on a copy of the entries and writes back only
when every effect applied, so a ``Dropped`` application leaves the entries untouched. The shapes
(``Verb``, ``VerbApplication``, ``Applied``, ``Dropped``, ``ExtractRecord``, ...) and the built-in
nine are re-exported here; the Ingestor imports them from this module.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Protocol

from ppma.core.surface import primitives as prim
from ppma.core.surface.bindings import (
    BindingError,
    Scope,
    as_data,
    as_kind,
    as_links,
    as_number,
    as_optional_str,
    as_str,
    as_tier,
    as_time,
    bind_args,
)
from ppma.core.surface.builtin_verbs import BUILTIN_VERBS
from ppma.core.surface.categories import Category
from ppma.core.surface.entry import Claim, Entries, Entry, JsonValue, Link, Origin, Tier
from ppma.core.surface.primitives import Actor, InvalidValue, SurfaceError, derive_origin
from ppma.core.surface.verb_types import (
    Applied,
    ArgSpec,
    Dropped,
    Effect,
    ExtractRecord,
    Verb,
    VerbApplication,
)

__all__ = [
    "BUILTIN_VERBS",
    "PRIMITIVES",
    "Applied",
    "ArgSpec",
    "Derive",
    "Dropped",
    "Effect",
    "ExtractRecord",
    "Verb",
    "VerbApplication",
    "apply_verb",
    "render_verbs",
]

PRIMITIVES: frozenset[str] = frozenset(
    {
        "create_entry",
        "set_claim",
        "set_confidence",
        "set_tier",
        "set_until",
        "add_evidence",
        "add_link",
        "remove_link",
        "retire",
    }
)
"""The names an effect may call (spec §7.1); a plug-in verb may name no other."""


class Derive(Protocol):
    """``derive_origin``'s shape, injectable for tests."""

    def __call__(
        self, actor: Actor, *, from_record: bool, asserted: bool
    ) -> tuple[Origin, str | None]: ...


def _render_arg(spec: ArgSpec) -> JsonValue:
    return {
        "name": spec.name,
        "type": spec.type,
        "required": spec.required,
        "description": spec.description,
    }


def render_verbs(verbs: Iterable[Verb]) -> list[dict[str, JsonValue]]:
    """The VERBS block: name, description, arguments and preconditions (never the effects)."""
    rendered: list[dict[str, JsonValue]] = []
    for verb in verbs:
        rendered.append(
            {
                "name": verb.name,
                "description": verb.description,
                "args": [_render_arg(spec) for spec in verb.args],
                "preconditions": list(verb.preconditions),
            }
        )
    return rendered


def _precondition(condition: str, scope: Scope) -> str | None:
    """``active:$x``, ``exists:$x`` or ``situation:$x``; the problem, or None when it holds."""
    name, _, ref = condition.partition(":")
    if name not in ("active", "exists", "situation"):
        return f"unknown precondition {name!r}"
    try:
        target = scope.resolve(ref)
    except BindingError as exc:
        return f"precondition {condition!r}: {exc}"
    if not isinstance(target, str):
        return f"precondition {condition!r}: no entry id"
    entry = scope.entries.get(target)
    if entry is None:
        return f"precondition {condition!r}: unknown entry {target!r}"
    if name == "active" and not entry.active:
        return f"precondition {condition!r}: entry {target!r} is retired"
    if name == "situation" and entry.tier is not Tier.SITUATION:
        return f"precondition {condition!r}: entry {target!r} is a profile entry"
    return None


def _need(kwargs: Mapping[str, Any], key: str) -> Any:
    value = kwargs.get(key)
    if value is None:
        raise InvalidValue(f"{key} is required")
    return value


def _default_tier(category: str, categories: Mapping[str, Category] | None) -> Tier:
    if categories is not None and category in categories:
        return categories[category].default_tier or Tier.SITUATION
    return Tier.SITUATION


def _links_of(
    links: tuple[Link, ...], entries: Entries
) -> tuple[tuple[Link, ...], tuple[str, ...]]:
    """The links whose target exists, and the unknown targets ignored (#764).

    A model's link hint must never sink the entry it supports: a link to an entry that is not
    there is left out, the entry is still created, and the ignored target is named in the
    rationale. The rule that a stored link's target exists still holds.
    """
    kept: list[Link] = []
    ignored: list[str] = []
    for link in links:
        if link.to in entries:
            kept.append(link)
        elif link.to not in ignored:
            ignored.append(link.to)
    return tuple(kept), tuple(ignored)


def _ignored_links_note(targets: tuple[str, ...]) -> str:
    """``ignored link to unknown entry 'x'`` (or the plural), for the applied application."""
    link = "link" if len(targets) == 1 else "links"
    entry = "entry" if len(targets) == 1 else "entries"
    return f"ignored {link} to unknown {entry} {', '.join(repr(target) for target in targets)}"


def _run(
    primitive: str,
    working: Entries,
    actor: Actor,
    kw: Mapping[str, Any],
    *,
    record: ExtractRecord | None,
    ids: Callable[[], str],
    derive: Derive,
    categories: Mapping[str, Category] | None,
) -> tuple[Entry, bool, tuple[str, ...]]:
    """Call one primitive with coerced arguments.

    True when it created an entry; the last element is the unknown link targets a ``create_entry``
    ignored (#764), empty otherwise.
    """
    if primitive not in PRIMITIVES:
        raise InvalidValue(f"unknown primitive {primitive!r}")
    if primitive == "create_entry":
        category = as_str(_need(kw, "category"))
        if categories is not None and category not in categories:
            raise InvalidValue(f"unknown category {category!r}")
        tier = as_tier(kw["tier"]) if kw.get("tier") is not None else None
        origin, source_app = derive(
            actor,
            from_record=record is not None,
            asserted=record.asserted if record is not None else False,
        )
        links, ignored = _links_of(as_links(kw.get("links")), working)
        entry = prim.create_entry(
            working,
            actor,
            entry_id=ids(),
            category=category,
            claim=Claim(text=as_str(_need(kw, "text")), data=as_data(kw.get("data"))),
            confidence=as_number(_need(kw, "confidence")),
            tier=tier or _default_tier(category, categories),
            until=as_time(kw.get("until")),
            origin=origin,
            source_app=source_app,
            links=links,
            tier_reason=as_optional_str(kw.get("tier_reason")),
        )
        return entry, True, ignored
    entry_id = as_str(_need(kw, "entry_id"))
    match primitive:
        case "set_claim":
            data = kw.get("data")
            if data is None and entry_id in working:
                data = dict(working[entry_id].claim.data)
            claim = Claim(text=as_str(_need(kw, "text")), data=as_data(data))
            return prim.set_claim(working, actor, entry_id, claim), False, ()
        case "set_confidence":
            value = as_number(_need(kw, "value"))
            return prim.set_confidence(working, actor, entry_id, value), False, ()
        case "set_tier":
            tier = as_tier(_need(kw, "tier"))
            reason = as_optional_str(kw.get("reason"))
            return prim.set_tier(working, actor, entry_id, tier, reason), False, ()
        case "set_until":
            return prim.set_until(working, actor, entry_id, as_time(kw.get("until"))), False, ()
        case "add_evidence":
            return (
                prim.add_evidence(working, actor, entry_id, as_str(_need(kw, "summary"))),
                False,
                (),
            )
        case "add_link":
            kind, to = as_kind(_need(kw, "kind")), as_str(_need(kw, "to"))
            return prim.add_link(working, actor, entry_id, kind, to), False, ()
        case "remove_link":
            kind, to = as_kind(_need(kw, "kind")), as_str(_need(kw, "to"))
            return prim.remove_link(working, actor, entry_id, kind, to), False, ()
        case "retire":
            reason = as_str(_need(kw, "reason"))
            replaced_by = as_optional_str(kw.get("replaced_by"))
            return prim.retire(working, actor, entry_id, reason, replaced_by), False, ()
    raise InvalidValue(f"unknown primitive {primitive!r}")


def apply_verb(
    entries: Entries,
    actor: Actor,
    verb: Verb,
    application: VerbApplication,
    *,
    records: Sequence[ExtractRecord],
    ids: Callable[[], str],
    derive: Derive = derive_origin,
    categories: Mapping[str, Category] | None = None,
) -> Applied | Dropped:
    """Apply one verb application to ``entries`` atomically.

    The application's arguments are checked against the verb, the preconditions against the
    entries as they stand, then the effects run in order on a copy; the first primitive that
    refuses drops the whole application. ``categories`` (when given) validates a category
    argument and supplies the default tier of a created entry; without it the tier defaults to
    situation. New entry ids come from ``ids``; origins from ``derive`` (rule 2). A link a
    ``create_entry`` names to an entry that is not there is ignored, not fatal (#764), and the
    ignored target is named in the applied application's reason.
    """
    if application.verb != verb.name:
        return Dropped(
            application.verb, f"application is for {application.verb!r}, not {verb.name!r}"
        )
    try:
        args = bind_args(verb, application, records)
    except BindingError as exc:
        return Dropped(verb.name, str(exc))
    working: Entries = dict(entries)
    scope = Scope(args=args, entries=working, reason=application.reason)
    record_arg = verb.record_arg
    record: ExtractRecord | None = args.get(record_arg.name) if record_arg is not None else None
    for condition in verb.preconditions:
        problem = _precondition(condition, scope)
        if problem is not None:
            return Dropped(verb.name, problem)
    created: list[str] = []
    changed: list[str] = []
    notes: list[str] = []
    for effect in verb.effects:
        try:
            if effect.when is not None and scope.resolve(effect.when) is None:
                continue
            kwargs = {name: scope.resolve(value) for name, value in effect.args.items()}
            entry, is_new, ignored = _run(
                effect.primitive,
                working,
                actor,
                kwargs,
                record=record,
                ids=ids,
                derive=derive,
                categories=categories,
            )
        except (SurfaceError, BindingError) as exc:
            return Dropped(verb.name, f"{effect.primitive}: {exc}")
        if ignored:
            notes.append(_ignored_links_note(ignored))
        if is_new:
            scope.new = entry.entry_id
            created.append(entry.entry_id)
        elif entry.entry_id not in created and entry.entry_id not in changed:
            changed.append(entry.entry_id)
    entries.update(working)
    reason = "; ".join(part for part in (application.reason, *notes) if part)
    return Applied(verb.name, tuple(created), tuple(changed), reason)
