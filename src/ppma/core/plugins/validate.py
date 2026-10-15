"""Validation of a plug-in registration: extension only, and a body the M2 models accept.

``problems`` returns every reason a registration must be refused (an empty list means accept).
The rules (spec §12, plan §5): a category or verb is named ``<app>.<name>`` with ``<app>`` the
registering app; a built-in name, another app's namespace or another app's existing record is
never overwritten; usage is one record per app; the guide is one record. A body must parse as
the M2 model of its kind (``Category``, ``Verb``, ``{"text": ...}``) with the same name and
namespace, and a verb may call only the nine primitives with the binding language
``core.surface.bindings`` resolves (``$arg``, ``$new``, ``$record.<field>``,
``$<entry-arg>.<field>``, ``$application.reason``, ``a|b|literal``, ``Effect.when``).
"""

import re
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from ppma.core.plugins.records import GUIDE_NAME, PluginKind, PluginRecord, namespace_of
from ppma.core.surface.categories import BUILTIN_CATEGORIES, Category
from ppma.core.surface.verb_types import ExtractRecord, Verb
from ppma.core.surface.verbs import BUILTIN_VERBS, PRIMITIVES
from ppma_contracts.base import APP_ID_PATTERN

CONFIG = "config"
"""The ``registered_by`` of a guide loaded by bootstrap (plan §5); it is itself a valid app id."""

_LOCAL_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_APP_ID = re.compile(APP_ID_PATTERN)

ENTRY_FIELDS: frozenset[str] = frozenset(
    {"category", "text", "data", "tier", "until", "confidence"}
)
"""The fields ``$<entry-arg>.<field>`` and ``$new.<field>`` may read (``bindings.Scope``)."""

RECORD_FIELDS: frozenset[str] = frozenset(ExtractRecord.model_fields)
"""The fields ``$record.<field>`` may read."""

PRIMITIVE_ARGS: Mapping[str, frozenset[str]] = {
    "create_entry": frozenset({"category", "text", "confidence"}),
    "set_claim": frozenset({"entry_id", "text"}),
    "set_confidence": frozenset({"entry_id", "value"}),
    "set_tier": frozenset({"entry_id", "tier"}),
    "set_until": frozenset({"entry_id"}),
    "add_evidence": frozenset({"entry_id", "summary"}),
    "add_link": frozenset({"entry_id", "kind", "to"}),
    "remove_link": frozenset({"entry_id", "kind", "to"}),
    "retire": frozenset({"entry_id", "reason"}),
}
"""The arguments each primitive requires (``verbs._run`` refuses a call without them)."""

PRECONDITIONS: frozenset[str] = frozenset({"active", "exists", "situation"})
"""The precondition names ``apply_verb`` understands."""


class Text(BaseModel):
    """The body of a usage or guide plug-in: one text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str


def problems(
    kind: PluginKind,
    name: str,
    body: Mapping[str, Any],
    *,
    existing: PluginRecord | None,
    registered_by: str,
    builtin_categories: Iterable[Category] = BUILTIN_CATEGORIES,
    builtin_verbs: Iterable[Verb] = BUILTIN_VERBS,
) -> list[str]:
    """Every reason to refuse registering ``body`` as ``kind``/``name`` by ``registered_by``."""
    found: list[str] = []
    if not _APP_ID.match(registered_by):
        found.append(f"registered_by {registered_by!r} is not an app id")
    if existing is not None and existing.registered_by != registered_by:
        found.append(
            f"{kind.value} {name!r} is registered by {existing.registered_by!r}, "
            f"not {registered_by!r}"
        )
    match kind:
        case PluginKind.CATEGORY:
            found += _namespaced(kind, name, registered_by, {c.name for c in builtin_categories})
            found += _category_body(name, registered_by, body)
        case PluginKind.VERB:
            found += _namespaced(kind, name, registered_by, {v.name for v in builtin_verbs})
            found += _verb_body(name, registered_by, body)
        case PluginKind.USAGE:
            if name != registered_by:
                found.append(f"usage is per app: name must be {registered_by!r}, not {name!r}")
            found += _text_body(kind, body)
        case PluginKind.GUIDE:
            if name != GUIDE_NAME:
                found.append(f"the guide is one record named {GUIDE_NAME!r}, not {name!r}")
            found += _text_body(kind, body)
    return found


def _namespaced(kind: PluginKind, name: str, registered_by: str, builtins: set[str]) -> list[str]:
    if name in builtins:
        return [f"{name!r} is a built-in {kind.value}; built-ins are never overwritten"]
    app, dot, local = name.partition(".")
    if not dot or not _APP_ID.match(app) or not _LOCAL_NAME.match(local):
        return [f"a {kind.value} is named <app>.<name>, not {name!r}"]
    if app != registered_by:
        return [f"{name!r} is in the namespace of {app!r}, not of {registered_by!r}"]
    return []


def _parse[M: BaseModel](model: type[M], body: Mapping[str, Any]) -> M | str:
    try:
        return model.model_validate(dict(body))
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(loc) for loc in error['loc']) or 'body'}: {error['msg']}"
            for error in exc.errors()
        )
        return f"body is not a {model.__name__}: {details}"


def _same_identity(
    kind: PluginKind, name: str, registered_by: str, parsed: Category | Verb
) -> list[str]:
    found: list[str] = []
    if parsed.name != name:
        found.append(f"body.name {parsed.name!r} differs from the {kind.value} name {name!r}")
    namespace = namespace_of(kind, name, registered_by)
    if parsed.namespace != namespace:
        found.append(f"body.namespace {parsed.namespace!r} must be {namespace!r}")
    return found


def _category_body(name: str, registered_by: str, body: Mapping[str, Any]) -> list[str]:
    parsed = _parse(Category, body)
    if isinstance(parsed, str):
        return [parsed]
    found = _same_identity(PluginKind.CATEGORY, name, registered_by, parsed)
    if parsed.threshold is not None and not 0.0 <= parsed.threshold <= 1.0:
        found.append(f"body.threshold {parsed.threshold!r} is not between 0 and 1")
    return found


def _verb_body(name: str, registered_by: str, body: Mapping[str, Any]) -> list[str]:
    parsed = _parse(Verb, body)
    if isinstance(parsed, str):
        return [parsed]
    return _same_identity(PluginKind.VERB, name, registered_by, parsed) + verb_problems(parsed)


def _text_body(kind: PluginKind, body: Mapping[str, Any]) -> list[str]:
    parsed = _parse(Text, body)
    if isinstance(parsed, str):
        return [parsed]
    return [] if parsed.text.strip() else [f"{kind.value} text is empty"]


def verb_problems(verb: Verb) -> list[str]:
    """Why ``apply_verb`` could never run ``verb``: unknown primitives, bindings, preconditions.

    Checks what ``bindings`` and ``verbs._run`` accept statically: every effect names one of
    the nine primitives with the arguments it requires; every ``$`` reference names a declared
    argument, ``$new`` or ``$application.reason``; a field is read only off a record, an entry
    (``$new`` or an ``entry_id`` argument) or an object; a non-``$`` alternative is a literal.
    """
    found: list[str] = []
    args = {spec.name: spec.type for spec in verb.args}
    if not verb.effects:
        found.append("a verb needs at least one effect")
    for index, condition in enumerate(verb.preconditions):
        where = f"precondition {index} ({condition!r})"
        kind, _, ref = condition.partition(":")
        if kind not in PRECONDITIONS:
            found.append(f"{where}: unknown precondition {kind!r}")
        elif not ref.startswith("$"):
            found.append(f"{where}: must name a binding, not {ref!r}")
        else:
            found += _binding_problems(ref, args, where)
    for index, effect in enumerate(verb.effects):
        where = f"effect {index} ({effect.primitive})"
        if effect.primitive not in PRIMITIVES:
            found.append(f"{where}: unknown primitive {effect.primitive!r}")
        else:
            missing = PRIMITIVE_ARGS[effect.primitive] - set(effect.args)
            if missing:
                found.append(f"{where}: missing args {sorted(missing)}")
        for arg_name, value in effect.args.items():
            if isinstance(value, str) and value.startswith("$"):
                found += _binding_problems(value, args, f"{where} arg {arg_name!r}")
        if effect.when is not None:
            if not effect.when.startswith("$"):
                found.append(f"{where}: when must name a binding, not {effect.when!r}")
            else:
                found += _binding_problems(effect.when, args, f"{where} when")
    return found


def _binding_problems(expr: str, args: Mapping[str, str], where: str) -> list[str]:
    """The problems of one ``$a|$b.c|literal`` expression (``bindings.Scope.resolve``)."""
    found: list[str] = []
    for alternative in expr.split("|"):
        ref = alternative.strip()
        if not ref.startswith("$"):
            continue  # a literal alternative
        head, *fields = ref[1:].split(".")
        if head == "application":
            if fields != ["reason"]:
                found.append(f"{where}: {ref!r}; only $application.reason is readable")
            continue
        if head == "new":
            readable: frozenset[str] | None = ENTRY_FIELDS
        elif head not in args:
            found.append(f"{where}: {ref!r} names no argument of the verb")
            continue
        else:
            readable = {
                "record": RECORD_FIELDS,
                "entry_id": ENTRY_FIELDS,
                "object": None,
            }.get(args[head], frozenset())
        if not fields:
            continue
        if readable is None:  # an object: any key, any depth
            continue
        if fields[0] not in readable:
            found.append(f"{where}: {ref!r} reads a field {head!r} does not have")
        elif len(fields) > 1 and fields[0] != "data":
            found.append(f"{where}: {ref!r} reads below a field that is not an object")
    return found
