"""A small stdlib JSON-Schema checker for the subset Pydantic's ``model_json_schema()`` emits.

``validate(schema, value)`` returns a list of human-readable problems (empty when the value
conforms); each names the JSON path it is about (``$.records[0].category``). Covered keywords:
``type`` (a name or a list), ``properties``, ``required``, ``additionalProperties``, ``items``,
``prefixItems``, ``minItems``/``maxItems``, ``enum``, ``const``,
``anyOf``/``oneOf``/``allOf``/``not``,
``$ref`` into ``$defs`` (or ``definitions``), ``minimum``/``maximum`` and their exclusive forms,
``minLength``/``maxLength``, ``pattern``, and ``format`` for the five values in :data:`_FORMATS`.
A nullable field is the ``anyOf [..., {"type": "null"}]`` Pydantic emits. A ``$ref`` with siblings
composes them as ``allOf`` (JSON Schema 2019-09+ scoping), so an assertional sibling such as
``additionalProperties`` does not see properties declared by the referenced schema; Pydantic emits
only annotations (title, description, default) beside a ``$ref``.

**What "no problems" is allowed to mean (#2117).** The entity that *owns* a schema — the Pydantic
model the harness calls ``model_validate`` on — enforces some keywords this file cannot check, and
``format``/``pattern`` are the two that matter: ``model_json_schema()`` writes ``format:
"date-time"`` for every ``datetime`` field and ``pattern`` for every ``Field(pattern=...)``, and
``model_validate`` rejects a value that fails either. A checker that ignored them answered "this
conforms" for an answer the owner would refuse, so the one component that could have re-asked
locally said the shape was fine and the failure surfaced later as the model failing the mission.
The keywords that are annotations only (``title``, ``description``, ...) are still ignored, and
that is sound: they have no effect on the owner's parse. :func:`verifiable` answers the other half
of the question — "is there anything in this schema the owner enforces and this file cannot
check?" — and the router uses it to keep such a schema off the local leg rather than accept an
answer nobody verified. Two spec-level conditionals (``if``/``then``/``else``, ``dependentSchemas``)
are also assertional in JSON Schema itself and are ignored here for the same reason Pydantic's own
parser ignores them: ``model_json_schema()`` never emits them, so the owner does not enforce them
either. A Core that hand-writes one would be outside what this file claims.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Callable, Iterator, Mapping
from datetime import date, datetime, time
from typing import Any

ASSERTED_BY_OWNER: frozenset[str] = frozenset(
    {
        "format",
        "pattern",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "propertyNames",
        "dependentRequired",
        "contains",
        "multipleOf",
    }
)
"""Keywords a schema's owner enforces on parse, whether or not this file checks them (#2117).

Membership is about the *owner*, not about JSON Schema's own optionality: a validator is free to
treat every one of these as an annotation, but Pydantic does not, and Pydantic's
``model_json_schema()`` is where the schemas PPMA itself emits come from. ``pattern`` and the five
formats below are implemented, so they leave :func:`verifiable` empty; the rest are reported.
"""

ANNOTATION_ONLY: frozenset[str] = frozenset(
    {
        "title",
        "description",
        "default",
        "examples",
        "$comment",
        "deprecated",
        "readOnly",
        "writeOnly",
    }
)
"""Keywords that cannot make a value invalid, so ignoring them is exact rather than a guess."""

_EMAIL = re.compile(
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}"
)
"""Deliberately narrower than RFC 5322, and that direction is the safe one.

A value this rejects but the owner would have accepted costs one cheap local re-ask; a value this
accepts and the owner rejects fails the mission, which is the whole defect in #2117.
"""


def _is_date_time(text: str) -> bool:
    """An ISO-8601 date or date-time, which is what the owner's ``datetime`` field parses."""
    try:
        datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
    except ValueError:
        return False
    return True


def _is_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _is_time(text: str) -> bool:
    try:
        time.fromisoformat(text)
    except ValueError:
        return False
    return True


def _is_uuid(text: str) -> bool:
    try:
        uuid.UUID(text)
    except ValueError:
        return False
    return True


def _is_email(text: str) -> bool:
    return _EMAIL.fullmatch(text) is not None and len(text) <= 320


_FORMATS: dict[str, Callable[[str], bool]] = {
    "date-time": _is_date_time,
    "date": _is_date,
    "time": _is_time,
    "uuid": _is_uuid,
    "email": _is_email,
}
"""The formats this file enforces. A ``format`` value outside this table is *not* verified, so
:func:`verifiable` reports the keyword and the local leg is not asked (#2117)."""

_MAX_WALK_DEPTH = 64
"""A bound on :func:`verifiable`'s walk, so a pathological or cyclic Core schema still answers."""


def validate(schema: Mapping[str, Any], value: Any) -> list[str]:
    """Return the problems ``value`` has against ``schema`` (empty when it conforms)."""
    problems: list[str] = []
    _check_finite(value, "$", problems, set())
    if not problems:
        _check(schema, value, "$", schema, problems)
    return list(dict.fromkeys(problems))


def _check_finite(value: Any, path: str, out: list[str], active: set[int]) -> None:
    """Reject non-finite values even in untyped nested or already-structured output."""
    if isinstance(value, float) and not math.isfinite(value):
        out.append(f"{path}: non-finite JSON number")
        return
    if not isinstance(value, Mapping | list | tuple):
        return
    identity = id(value)
    if identity in active:
        out.append(f"{path}: cyclic JSON value")
        return
    active.add(identity)
    if isinstance(value, Mapping):
        for key, item in value.items():
            _check_finite(item, f"{path}.{key}", out, active)
    else:
        for index, item in enumerate(value):
            _check_finite(item, f"{path}[{index}]", out, active)
    active.remove(identity)


def _resolve(schema: Mapping[str, Any], root: Mapping[str, Any]) -> Mapping[str, Any] | bool | None:
    """Follow local ``$ref`` references; missing or cyclic refs must fail closed."""
    seen = 0
    siblings_to_check: list[Mapping[str, Any]] = []
    resolved: Mapping[str, Any] | bool = schema
    while isinstance(resolved, Mapping) and "$ref" in resolved and seen < 32:
        seen += 1
        ref = resolved["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return None
        target: Any = root
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(target, Mapping) and part in target:
                target = target[part]
            else:
                return None
        if not isinstance(target, Mapping | bool):
            return None
        siblings = {key: item for key, item in resolved.items() if key != "$ref"}
        if siblings:
            siblings_to_check.append(siblings)
        resolved = target
    if isinstance(resolved, Mapping) and "$ref" in resolved:
        return None
    # Referenced and sibling constraints are conjunctive, not overwrites.
    # Resolve the chain first to keep direct cycles fail-closed.
    return {"allOf": [resolved, *siblings_to_check]} if siblings_to_check else resolved


def _is_type(value: Any, name: str) -> bool:
    if name == "null":
        return value is None
    if name == "boolean":
        return isinstance(value, bool)
    if name == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, float) and value.is_integer()
        )
    if name == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if name == "string":
        return isinstance(value, str)
    if name == "array":
        return isinstance(value, list | tuple)
    if name == "object":
        return isinstance(value, Mapping)
    return True


def _describe(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _alternative_name(schema: Mapping[str, Any]) -> str:
    if "$ref" in schema and isinstance(schema["$ref"], str):
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "type" in schema:
        kind = schema["type"]
        return "|".join(kind) if isinstance(kind, list) else str(kind)
    if "enum" in schema:
        return f"enum{list(schema['enum'])!r}"
    if "const" in schema:
        return f"const {schema['const']!r}"
    return "schema"


def _check(
    raw: Mapping[str, Any] | bool,
    value: Any,
    path: str,
    root: Mapping[str, Any],
    out: list[str],
    visiting: frozenset[tuple[int, str]] = frozenset(),
) -> None:
    if isinstance(raw, Mapping) and "$ref" in raw:
        # A ``$ref`` reached again at the same value path without descending into the value is a
        # cycle: direct ref chains are caught in ``_resolve``, this catches the ones that go
        # through ``allOf``/``anyOf``/``oneOf``, which would otherwise recurse forever (#155 F4).
        key = (id(raw), path)
        if key in visiting:
            out.append(f"{path}: cyclic JSON Schema $ref")
            return
        visiting |= {key}
    schema = _resolve(raw, root) if isinstance(raw, Mapping) else raw
    if schema is None:
        out.append(f"{path}: unresolved JSON Schema $ref")
        return
    if schema is False:
        out.append(f"{path}: rejected by false JSON Schema")
        return
    if schema is True:
        return
    if not schema:
        return
    if "const" in schema and not _in_enum(value, (schema["const"],)):
        out.append(f"{path}: {_describe(value)} is not the constant {schema['const']!r}")
        return
    if "enum" in schema and not _in_enum(value, schema["enum"]):
        out.append(f"{path}: {_describe(value)} is not one of {list(schema['enum'])!r}")
        return
    kind = schema.get("type")
    if kind is not None:
        names = [kind] if isinstance(kind, str) else [str(name) for name in kind]
        if not any(_is_type(value, name) for name in names):
            out.append(f"{path}: expected {'|'.join(names)}, got {_describe(value)}")
            return
    if "allOf" in schema:
        for branch in schema["allOf"]:
            _check(branch, value, path, root, out, visiting)
    if "not" in schema:
        rejected: list[str] = []
        _check(schema["not"], value, path, root, rejected, visiting)
        invalid = [
            error
            for error in rejected
            if error.endswith(("cyclic JSON Schema $ref", "unresolved JSON Schema $ref"))
        ]
        if invalid:
            out.extend(invalid)
            return
        if not rejected:
            out.append(f"{path}: rejected by negated JSON Schema")
            return
    if "anyOf" in schema and not _any_match(
        schema["anyOf"], value, path, root, out, exactly=False, visiting=visiting
    ):
        return
    if "oneOf" in schema and not _any_match(
        schema["oneOf"], value, path, root, out, exactly=True, visiting=visiting
    ):
        return
    if isinstance(value, Mapping):
        _check_object(schema, value, path, root, out, visiting)
    elif isinstance(value, list | tuple):
        _check_array(schema, value, path, root, out, visiting)
    elif isinstance(value, str):
        _check_string(schema, value, path, out)
    elif isinstance(value, int | float) and not isinstance(value, bool):
        _check_number(schema, value, path, out)


def _in_enum(value: Any, allowed: Any) -> bool:
    return any(_json_equal(value, candidate) for candidate in allowed)


def _json_equal(left: Any, right: Any) -> bool:
    """JSON value equality: boolean is not numeric, including inside arrays/objects."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, Mapping) or isinstance(right, Mapping):
        return (
            isinstance(left, Mapping)
            and isinstance(right, Mapping)
            and left.keys() == right.keys()
            and all(_json_equal(item, right[key]) for key, item in left.items())
        )
    if isinstance(left, list | tuple) or isinstance(right, list | tuple):
        return (
            isinstance(left, list | tuple)
            and isinstance(right, list | tuple)
            and len(left) == len(right)
            and all(_json_equal(a, b) for a, b in zip(left, right, strict=True))
        )
    return bool(left == right)


def _any_match(
    branches: Any,
    value: Any,
    path: str,
    root: Mapping[str, Any],
    out: list[str],
    *,
    exactly: bool,
    visiting: frozenset[tuple[int, str]],
) -> bool:
    matched = 0
    names: list[str] = []
    for branch in branches:
        errors: list[str] = []
        _check(branch, value, path, root, errors, visiting)
        if not errors:
            matched += 1
        names.append(_alternative_name(branch) if isinstance(branch, Mapping) else "schema")
    if matched == 0:
        out.append(f"{path}: {_describe(value)} matches none of {' | '.join(names)}")
        return False
    if exactly and matched > 1:
        out.append(f"{path}: {_describe(value)} matches more than one of {' | '.join(names)}")
        return False
    return True


def _check_object(
    schema: Mapping[str, Any],
    value: Mapping[str, Any],
    path: str,
    root: Mapping[str, Any],
    out: list[str],
    visiting: frozenset[tuple[int, str]],
) -> None:
    properties = schema.get("properties")
    properties = properties if isinstance(properties, Mapping) else {}
    for name in schema.get("required", ()):
        if name not in value:
            out.append(f"{path}: missing required property {name!r}")
    for name, item in value.items():
        child = f"{path}.{name}"
        if name in properties:
            _check(properties[name], item, child, root, out, visiting)
            continue
        extra = schema.get("additionalProperties", True)
        if extra is False:
            out.append(f"{path}: unexpected property {name!r}")
        elif isinstance(extra, Mapping):
            _check(extra, item, child, root, out, visiting)


def _check_array(
    schema: Mapping[str, Any],
    value: list[Any] | tuple[Any, ...],
    path: str,
    root: Mapping[str, Any],
    out: list[str],
    visiting: frozenset[tuple[int, str]],
) -> None:
    minimum = schema.get("minItems")
    if isinstance(minimum, int) and len(value) < minimum:
        out.append(f"{path}: expected at least {minimum} items, got {len(value)}")
    maximum = schema.get("maxItems")
    if isinstance(maximum, int) and len(value) > maximum:
        out.append(f"{path}: expected at most {maximum} items, got {len(value)}")
    prefix = schema.get("prefixItems")
    prefix = prefix if isinstance(prefix, list) else []
    items = schema.get("items")
    for index, item in enumerate(value):
        child = f"{path}[{index}]"
        if index < len(prefix):
            _check(prefix[index], item, child, root, out, visiting)
        elif isinstance(items, Mapping):
            _check(items, item, child, root, out, visiting)
        elif items is False:
            out.append(f"{child}: unexpected extra item")


def _class_end(pattern: str, start: int) -> int | None:
    """Where the character class opening at ``start`` closes, or ``None`` when it never does.

    A leading ``]`` (or ``]`` after a leading ``^``) is a member of the class, not its end, and a
    backslash escapes whatever follows it.
    """
    index = start + 1
    if index < len(pattern) and pattern[index] == "^":
        index += 1
    if index < len(pattern) and pattern[index] == "]":
        index += 1
    while index < len(pattern):
        if pattern[index] == "\\":
            index += 2
            continue
        if pattern[index] == "]":
            return index + 1
        index += 1
    return None


def _ecma_pattern(pattern: str) -> str:
    """``pattern`` with ``$`` read the way JSON Schema's owner reads it (#2117 review F1).

    ``pattern`` is ECMA-262, where ``$`` matches only at the very end of the string. Python's
    ``$`` also matches just before one trailing newline, so ``"abc\\n"`` passed a ``^[a-z]+$``
    check here and was then refused by the owning model — accept-then-fail, the direction this
    module exists to remove. ``^`` needs no translation: without ``MULTILINE`` Python already
    anchors it to the start alone. Escapes are copied verbatim and a ``$`` inside a character
    class is a literal there, so it is left alone too.
    """
    out: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            out.append(pattern[index : index + 2])
            index += 2
            continue
        if char == "[":
            end = _class_end(pattern, index)
            if end is None:
                out.append(pattern[index:])
                break
            out.append(pattern[index:end])
            index = end
            continue
        out.append(r"\Z" if char == "$" else char)
        index += 1
    return "".join(out)


def _check_string(schema: Mapping[str, Any], value: str, path: str, out: list[str]) -> None:
    minimum = schema.get("minLength")
    if isinstance(minimum, int) and len(value) < minimum:
        out.append(f"{path}: expected at least {minimum} characters")
    maximum = schema.get("maxLength")
    if isinstance(maximum, int) and len(value) > maximum:
        out.append(f"{path}: expected at most {maximum} characters")
    pattern = schema.get("pattern")
    if isinstance(pattern, str) and pattern:
        try:
            matches = re.compile(_ecma_pattern(pattern)).search(value) is not None
        except re.error:
            # A pattern that does not compile cannot be enforced and is not evidence against the
            # value; ``verifiable`` reports it, so a schema carrying one never reaches the local
            # leg and this leniency cannot accept an answer the owner would refuse (#2117).
            matches = True
        if not matches:
            out.append(f"{path}: {_describe(value)} does not match {pattern!r}")
    kind = schema.get("format")
    if isinstance(kind, str):
        check = _FORMATS.get(kind)
        # A format this file does not implement is an annotation here; ``verifiable`` is what
        # keeps that from being a claim about the owner (#2117).
        if check is not None and not check(value):
            out.append(f"{path}: {_describe(value)} is not a valid {kind}")


def _check_number(schema: Mapping[str, Any], value: int | float, path: str, out: list[str]) -> None:
    for key, label in (
        ("minimum", "below the minimum"),
        ("exclusiveMinimum", "at or below the exclusive minimum"),
        ("maximum", "above the maximum"),
        ("exclusiveMaximum", "at or above the exclusive maximum"),
    ):
        bound = schema.get(key)
        if not isinstance(bound, int | float) or isinstance(bound, bool):
            continue
        broken = (
            (key == "minimum" and value < bound)
            or (key == "exclusiveMinimum" and value <= bound)
            or (key == "maximum" and value > bound)
            or (key == "exclusiveMaximum" and value >= bound)
        )
        if broken:
            out.append(f"{path}: {value!r} is {label} {bound!r}")


def verifiable(schema: Mapping[str, Any]) -> tuple[str, ...]:
    """The keywords ``schema``'s owner enforces that :func:`validate` cannot check (#2117).

    Empty means "a value that passes :func:`validate` is one the owner will accept", which is the
    claim a caller may act on: the router keeps the local leg for such a schema because a local
    re-ask can repair a wrong shape, and takes the leg away for any other, because a wrong shape
    nobody checked would leave as a good answer and fail the mission later.

    Names come back sorted, so the tuple is a stable label for a log line or a counter. The walk
    covers the positions a subschema can appear in — ``properties``, ``items``, ``prefixItems``,
    ``additionalProperties``, the combinators, ``not``, ``$defs``/``definitions`` and local
    ``$ref`` targets — so a keyword nested two levels down is found where a top-level scan is not.
    ``format`` and ``pattern`` are reported only when their *value* is outside what this file
    checks: a format it does not implement is not evidence the owner ignores it, and a pattern
    that does not compile cannot be enforced at all.
    """
    found: set[str] = set()
    _walk_assertions(schema, schema, found, frozenset(), 0)
    return tuple(sorted(found))


def _walk_assertions(
    node: Any,
    root: Mapping[str, Any],
    found: set[str],
    visiting: frozenset[int],
    depth: int,
) -> None:
    if depth > _MAX_WALK_DEPTH:
        # A schema this deep (or a cycle that resolves through something other than a ``$ref``
        # chain) is not walked further. Reporting what was found so far is the safe direction:
        # every keyword already seen is still reported, and the bound is what keeps the walk
        # finite rather than what makes it complete.
        return
    if isinstance(node, list | tuple):
        for item in node:
            _walk_assertions(item, root, found, visiting, depth + 1)
        return
    if not isinstance(node, Mapping):
        return
    ref = node.get("$ref")
    if isinstance(ref, str):
        target = _deref(ref, root)
        if target is not None and id(target) not in visiting:
            _walk_assertions(target, root, found, visiting | {id(target)}, depth + 1)
    for name in ASSERTED_BY_OWNER:
        if name not in node:
            continue
        if name == "format":
            if not _format_is_checked(node["format"]):
                found.add(name)
        elif name == "pattern":
            if not _pattern_is_checked(node["pattern"]):
                found.add(name)
        else:
            found.add(name)
    for child in _subschemas(node):
        _walk_assertions(child, root, found, visiting, depth + 1)


def _subschemas(node: Mapping[str, Any]) -> Iterator[Any]:
    """The subschemas ``node`` holds, wherever a schema may nest one."""
    for key in ("properties", "$defs", "definitions"):
        held = node.get(key)
        if isinstance(held, Mapping):
            yield from held.values()
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        held = node.get(key)
        if isinstance(held, list):
            yield from held
    for key in ("items", "additionalProperties", "not"):
        held = node.get(key)
        if isinstance(held, Mapping):
            yield held


def _deref(ref: str, root: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Follow one local ``$ref``; anything this cannot resolve is left to :func:`validate`."""
    if not ref.startswith("#/"):
        return None
    target: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(target, Mapping) and part in target:
            target = target[part]
        else:
            return None
    return target if isinstance(target, Mapping) else None


def _format_is_checked(kind: Any) -> bool:
    return isinstance(kind, str) and kind in _FORMATS


def _pattern_is_checked(pattern: Any) -> bool:
    if not isinstance(pattern, str) or not pattern:
        return False
    try:
        re.compile(pattern)
    except re.error:
        return False
    return True


__all__ = ["ANNOTATION_ONLY", "ASSERTED_BY_OWNER", "validate", "verifiable"]
