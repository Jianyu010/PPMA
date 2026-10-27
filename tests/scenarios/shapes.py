"""Offline shape checks for the step and predicate kinds that carry a closed structure.

The runner (#1284) executes these kinds; this module only proves, without a server, that a
case asks for something the runner can do. Step kinds without an entry here are checked for
their name only (``schema.STEP_KINDS``); predicate kinds are closed here
(``PREDICATE_KINDS``), so a predicate nested in ``absent`` or ``order`` is checked against the
same set as a top-level one (#1506).
"""

from __future__ import annotations

import re
from typing import Any

# Engine kinds a case may switch the main engine to (bootstrap/wiring.py, engine_runtime.py),
# plus the two outage moves: point it at a dead URL, and put the saved engine back.
ENGINE_KINDS = frozenset({"openai", "claude-code", "codex", "opencode", "jiuwenswarm", "fake"})
ENGINE_MOVES = ENGINE_KINDS | {"dead_url", "restore"}
RESTART_SIGNALS = frozenset({"term", "kill"})
# Every predicate kind, including the two wrappers; ``schema`` imports this set, so a wrapper
# and a nested predicate cannot drift apart (#1506 F3).
PREDICATE_KINDS = frozenset(
    {
        "ledger",
        "feed",
        "app_received",
        "surface",
        "order",
        "absent",
        "install",
        "status",
        "artifact",
        "missions",
    }
)
DOTTED_PATH_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$")
COUNT_RE = re.compile(r"^(?:>=|<=|>|<|==)?\d+$")


class ShapeError(ValueError):
    """A step or predicate whose structure the runner could not execute."""


def _names(keys: Any) -> list[str]:
    """Keys as sorted strings: YAML allows numbers and null as mapping keys, so a set of unknown
    keys can mix types, and ``sorted`` on it raises ``TypeError`` instead of a shape error
    (#1543 F1)."""
    return sorted(str(key) for key in keys)


def _mapping(kind: str, value: Any, required: set[str], optional: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ShapeError(f"{kind} must be a mapping")
    keys = set(value)
    if missing := required - keys:
        raise ShapeError(f"{kind} lacks {_names(missing)}")
    if extra := keys - required - optional:
        raise ShapeError(f"{kind} has unknown keys {_names(extra)}")
    return value


def _regex(kind: str, pattern: Any) -> None:
    if not isinstance(pattern, str) or not pattern:
        raise ShapeError(f"{kind} pattern must be a nonempty string")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ShapeError(f"{kind} pattern does not compile: {exc}") from exc


def _count(kind: str, value: Any) -> None:
    as_int = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    if not as_int and not (isinstance(value, str) and COUNT_RE.match(value)):
        raise ShapeError(f"{kind} count must be a non-negative integer or a comparison string")


def _choice(kind: str, field: str, value: Any, allowed: frozenset[str]) -> None:
    """Check membership as a shape error: an unhashable value (a list or mapping) is malformed,
    not a ``TypeError`` escaping the validator (#1506 F2)."""
    if not isinstance(value, str) or value not in allowed:
        raise ShapeError(f"{kind} {field} must be one of {sorted(allowed)}")


def _positive_seconds(kind: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ShapeError(f"{kind} seconds must be a positive integer")


def validate_step(kind: str, value: Any) -> None:
    """Raise ``ShapeError`` when a ``restart``, ``engine`` or ``wait`` step is malformed."""
    if kind == "restart":
        # ``restart: true`` is a graceful stop; ``{signal: kill}`` simulates a crash.
        if value is True:
            return
        step = _mapping("restart", value, set(), {"signal"})
        _choice("restart", "signal", step.get("signal", "term"), RESTART_SIGNALS)
    elif kind == "engine":
        step = _mapping("engine", value, {"set"}, set())
        _choice("engine", "set", step["set"], ENGINE_MOVES)
    elif kind == "wait":
        if value == "settled":
            return
        if isinstance(value, dict) and "until" in value:
            step = _mapping("wait", value, {"until"}, {"seconds"})
            if "seconds" in step:
                _positive_seconds("wait", step["seconds"])
            until = step["until"]
            if not isinstance(until, dict) or len(until) != 1 or not next(iter(until.values())):
                raise ShapeError("wait until must be one nonempty predicate")
            validate_predicate(*next(iter(until.items())))
            return
        step = _mapping("wait", value, {"seconds"}, set())
        _positive_seconds("wait", step["seconds"])


def validate_predicate(kind: str, value: Any) -> None:
    """Raise ``ShapeError`` when a predicate is malformed.

    Only the two wrappers and ``status``/``artifact`` carry a closed structure here; the other
    kinds are checked for their name. Predicates nested in ``absent`` or ``order`` go through
    this same function, so an unknown kind or a malformed ``status`` cannot hide inside a
    wrapper (#1506 F3).
    """
    if kind not in PREDICATE_KINDS:
        raise ShapeError(f"predicate kind must be one of {sorted(PREDICATE_KINDS)}")
    if kind in {"status", "missions"}:
        predicate = _mapping("status", value, {"path", "value"}, set())
        if not isinstance(predicate["path"], str) or not DOTTED_PATH_RE.match(predicate["path"]):
            raise ShapeError("status path must be a dotted path into /_local/status")
        expected = predicate["value"]
        if isinstance(expected, str) and expected.startswith("~"):
            _regex("status", expected[1:])
        elif expected is not None and not isinstance(expected, (str, int, float, bool)):
            raise ShapeError("status value must be a scalar, null or a ~regex")
    elif kind == "artifact":
        predicate = _mapping("artifact", value, {"pattern"}, {"files", "count"})
        _regex("artifact", predicate["pattern"])
        files = predicate.get("files", "**/*")
        if (
            not isinstance(files, str)
            or not files
            or files.startswith(("/", "~"))
            or ".." in files.split("/")
        ):
            raise ShapeError("artifact files must be a glob inside the run's artifact directory")
        if "count" in predicate:
            _count("artifact", predicate["count"])
    elif kind == "absent":
        if not isinstance(value, dict) or len(value) != 1:
            raise ShapeError("absent must wrap exactly one predicate")
        validate_predicate(*next(iter(value.items())))
    elif kind == "order":
        if not isinstance(value, dict):
            raise ShapeError("order must be a mapping")
        if missing := {"before", "after"} - set(value):
            raise ShapeError(f"order lacks {sorted(missing)}")
        if extra := set(value) - {"before", "after"}:
            raise ShapeError(f"order has unknown keys {_names(extra)}")
        for side in ("before", "after"):
            nested = value[side]
            if not isinstance(nested, dict) or len(nested) != 1:
                raise ShapeError(f"order {side} must be one predicate")
            validate_predicate(*next(iter(nested.items())))
