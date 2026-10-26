"""Offline shape checks for the step and predicate kinds that carry a closed structure.

The runner (#1284) executes these kinds; this module only proves, without a server, that a
case asks for something the runner can do. Kinds without an entry here are checked for their
name only (``schema.STEP_KINDS`` / ``schema.PREDICATE_KINDS``).
"""

from __future__ import annotations

import re
from typing import Any

# Engine kinds a case may switch the main engine to (bootstrap/wiring.py, engine_runtime.py),
# plus the two outage moves: point it at a dead URL, and put the saved engine back.
ENGINE_KINDS = frozenset({"openai", "claude-code", "codex", "opencode", "jiuwenswarm", "fake"})
ENGINE_MOVES = ENGINE_KINDS | {"dead_url", "restore"}
RESTART_SIGNALS = frozenset({"term", "kill"})
DOTTED_PATH_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*$")
COUNT_RE = re.compile(r"^(?:>=|<=|>|<|==)?\d+$")


class ShapeError(ValueError):
    """A step or predicate whose structure the runner could not execute."""


def _mapping(kind: str, value: Any, required: set[str], optional: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ShapeError(f"{kind} must be a mapping")
    keys = set(value)
    if missing := required - keys:
        raise ShapeError(f"{kind} lacks {sorted(missing)}")
    if extra := keys - required - optional:
        raise ShapeError(f"{kind} has unknown keys {sorted(extra)}")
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
        if step.get("signal", "term") not in RESTART_SIGNALS:
            raise ShapeError(f"restart signal must be one of {sorted(RESTART_SIGNALS)}")
    elif kind == "engine":
        step = _mapping("engine", value, {"set"}, set())
        if step["set"] not in ENGINE_MOVES:
            raise ShapeError(f"engine set must be one of {sorted(ENGINE_MOVES)}")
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
    """Raise ``ShapeError`` when a ``status`` or ``artifact`` predicate is malformed.

    Predicates nested in ``absent`` or ``order`` are checked the same way, so a malformed
    ``status`` cannot hide inside a wrapper.
    """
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
    elif kind == "absent" and isinstance(value, dict) and len(value) == 1:
        validate_predicate(*next(iter(value.items())))
    elif kind == "order" and isinstance(value, dict):
        for side in ("before", "after"):
            nested = value.get(side)
            if isinstance(nested, dict) and len(nested) == 1:
                validate_predicate(*next(iter(nested.items())))
