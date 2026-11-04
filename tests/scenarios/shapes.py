"""Offline shape checks for the step and predicate kinds that carry a closed structure.

The runner (#1284) executes these kinds; this module only proves, without a server, that a
case asks for something the runner can do. Step kinds without an entry here are checked for
their name only (``schema.STEP_KINDS``); predicate kinds are closed here
(``PREDICATE_KINDS``), so a predicate nested in ``absent`` or ``order`` is checked against the
same set as a top-level one (#1506).
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import datetime
from typing import Any

# Engine kinds a case may switch the main engine to (bootstrap/wiring.py, engine_runtime.py),
# plus the two outage moves: point it at a dead URL, and put the saved engine back.
ENGINE_KINDS = frozenset({"openai", "claude-code", "codex", "opencode", "jiuwenswarm", "fake"})
# ``second`` is the runtime row's second scripted backend (runtime_entrypoint), another
# ``kind`` at another stub URL so a switching case exercises the slot's remembered map.
ENGINE_MOVES = ENGINE_KINDS | {"dead_url", "restore", "second"}
RESTART_SIGNALS = frozenset({"term", "kill"})
# Owner flow clearances a case may set (``live_entrypoint``), per ADR-0033 decision 9.
FLOW_LEVELS = frozenset({"full", "limited", "deny", "ask"})
SENSITIVITY_LABELS = frozenset({"health", "financial", "personal", "general"})
# The only steps a `parallel` step may post at once: each maps to one HTTP route, so the
# sub-steps run concurrently exactly as the spec's "posts the listed steps at once" (#2040).
PARALLEL_STEP_KINDS = frozenset({"event", "request", "answer"})
# Provider calls a connector's stub upstream may be matched with (``connector_entrypoint``).
UPSTREAM_METHODS = frozenset({"GET", "POST", "PATCH", "PUT", "DELETE"})
# Every predicate kind, including the two wrappers; ``schema`` imports this set, so a wrapper
# and a nested predicate cannot drift apart (#1506 F3).
PREDICATE_KINDS = frozenset(
    {
        "ledger",
        "local",
        "feed",
        "app_received",
        "surface",
        "order",
        "absent",
        "install",
        "status",
        "artifact",
        "missions",
        "upstream",
    }
)
OUTCOME_STATUSES = frozenset({"executed", "rejected", "modified", "expired", "failed", "dismissed"})
"""The ``status`` an ``outcome`` ledger row may be filtered on (``command.outcome``)."""
# The only owner-local routes a GUI case may read back as saved state (#1293): the zone PPMA
# writes times in, how readily it acts on its own, the interruption pins (quiet hours and the
# daily cap) that the Proactivity page's own form saves, and the engine settings document the
# Configure-your-model journey persists through (readable only where a scenario serves it, the
# gateway double of #2046). A case names one of these keys, never a path, so it cannot read any
# other owner route.
LOCAL_ROUTES = {
    "timezone": "/_local/timezone",
    "proactivity": "/_local/proactivity",
    "interruptions": "/_local/interruptions",
    "engines": "/_local/engines",
}
# Dashes join the dotted-path alphabet for the runtime row's engine-view predicates
# (``engines.runtime-a.has_api_key``, #2315).
DOTTED_PATH_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$")
SLUG_STEP_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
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


def _choice(kind: str, field: str, value: Any, allowed: Collection[str]) -> None:
    """Check membership as a shape error: an unhashable value (a list or mapping) is malformed,
    not a ``TypeError`` escaping the validator (#1506 F2)."""
    if not isinstance(value, str) or value not in allowed:
        raise ShapeError(f"{kind} {field} must be one of {sorted(allowed)}")


def _positive_seconds(kind: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ShapeError(f"{kind} seconds must be a positive integer")


def _pin_interruptions(kind: str, value: Any) -> None:
    """The interruption budget pin: quiet hours (HH:MM endpoints) and/or a daily cap."""
    setting = _mapping(kind, value, set(), {"quiet_hours", "cap"})
    if not setting:
        raise ShapeError(f"{kind} needs quiet_hours and/or cap")
    if "quiet_hours" in setting:
        hours = _mapping(f"{kind} quiet_hours", setting["quiet_hours"], {"start", "end"}, set())
        for endpoint in ("start", "end"):
            at = hours[endpoint]
            if not isinstance(at, str) or re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at) is None:
                raise ShapeError(f"{kind} quiet_hours {endpoint} must be HH:MM")
    if "cap" in setting:
        cap = setting["cap"]
        if isinstance(cap, bool) or not isinstance(cap, int) or not 0 <= cap <= 1000:
            raise ShapeError(f"{kind} cap must be an integer in [0, 1000]")


def validate_step(kind: str, value: Any) -> None:
    """Raise ``ShapeError`` when a structured step (``restart``, ``engine``, ``wait``,
    ``sync``, ``answer``, ``parallel``, ``clock``, ``pin``, ``poll``, ``assert``) is malformed."""
    """Raise ``ShapeError`` when a closed-structure step is malformed.

    ``restart``, ``reload``, ``engine``, ``wait``, ``sync``, ``answer`` and ``parallel``
    carry a shape this module checks; the other step kinds (including ``backup``,
    ``restore`` and ``money``) are checked for their name only.
    """
    if kind == "restart":
        # ``restart: true`` is a graceful stop; ``{signal: kill}`` simulates a crash;
        # ``{advance: <seconds>}`` (the plans/time row, #2043) moves the controlled clock
        # while the server is down, so timers due in the down window recover as missed.
        if value is True:
            return
        step = _mapping("restart", value, set(), {"signal", "advance", "replay"})
        if "signal" in step and "advance" in step:
            raise ShapeError("restart takes either a signal or a clock advance")
        if "advance" in step:
            _positive_seconds("restart", step["advance"])
        else:
            _choice("restart", "signal", step.get("signal", "term"), RESTART_SIGNALS)
        if "replay" in step and step["replay"] is not True:
            raise ShapeError("restart replay must be true")
    elif kind == "reload":
        # ``reload: true`` reloads the browser page: what a control saved must survive the
        # app's own boot again, not only the click that wrote it (#2046).
        if value is not True:
            raise ShapeError("reload must be true")
    elif kind == "engine":
        # ``model``/``api_key`` pin a scripted backend's saved payload (runtime row); the
        # entrypoints that cannot use them refuse them at admission, like any unknown key.
        step = _mapping("engine", value, {"set"}, {"model", "api_key"})
        _choice("engine", "set", step["set"], ENGINE_MOVES)
        for extra in ("model", "api_key"):
            if extra in step and (not isinstance(step[extra], str) or not step[extra]):
                raise ShapeError(f"engine {extra} must be a nonempty string")
    elif kind == "sync":
        # A connector sync step names no arguments: ``sync: true`` pokes one upstream sync,
        # the webhook notification's offline equivalent (#2050).
        if value is not True:
            raise ShapeError("sync must be true")
    elif kind == "perturb":
        # A named stub/vault mutation between syncs (#2050): the entrypoint owns a closed
        # registry of perturbations per connector (an expired history cursor, a late upstream
        # edit, an on-disk rename), and refuses any other name before anything is built.
        if not isinstance(value, str) or not value.strip():
            raise ShapeError("perturb must be a nonempty name")
    elif kind == "clock":
        # The plans/time row (#2043): move the entrypoint's controlled clock. ``advance``
        # steps a number of seconds forward; ``set`` pins an absolute timezone-aware instant
        # (the DST case). Exactly one form per step; the live-timer anchor case declares no
        # clock step at all and runs on the wall clock.
        step = _mapping("clock", value, set(), {"advance", "set"})
        if ("advance" in step) == ("set" in step):
            raise ShapeError("clock needs exactly one of advance or set")
        if "advance" in step:
            _positive_seconds("clock", step["advance"])
        else:
            at = step["set"]
            if not isinstance(at, str):
                raise ShapeError("clock set must be an ISO 8601 string")
            try:
                parsed = datetime.fromisoformat(at)
            except ValueError as exc:
                raise ShapeError("clock set must be an ISO 8601 string") from exc
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ShapeError("clock set must carry a timezone")
    elif kind == "pin":
        # An owner pin through the real owner routes: the proactivity dial (a number in
        # [0, 1]), the timezone, or the interruption budget (quiet hours and/or a daily cap).
        step = _mapping("pin", value, set(), {"proactivity", "zone", "interruptions"})
        if len(step) != 1:
            raise ShapeError("pin needs exactly one of proactivity, zone, interruptions")
        if "proactivity" in step:
            raw = step["proactivity"]
            if (
                isinstance(raw, bool)
                or not isinstance(raw, (int, float))
                or not 0.0 <= float(raw) <= 1.0
            ):
                raise ShapeError("pin proactivity must be a number in [0, 1]")
        elif "zone" in step:
            if not isinstance(step["zone"], str) or not step["zone"]:
                raise ShapeError("pin zone must be a nonempty IANA name")
        else:
            _pin_interruptions("pin interruptions", step["interruptions"])
    elif kind == "poll":
        # The desktop's release timer, poked by hand: ``POST /_local/interruptions/poll``
        # re-evaluates quiet hours and the daily cap against the controlled clock (#2043).
        if value is not True:
            raise ShapeError("poll must be true")
    elif kind == "assert":
        # A mid-case predicate checked while the case runs (e.g. nothing fired before the
        # due time), not only after the last step; it wraps exactly one predicate.
        if not isinstance(value, dict) or len(value) != 1:
            raise ShapeError("assert must wrap exactly one predicate")
        validate_predicate(*next(iter(value.items())))
    elif kind == "flow":
        # An owner clearance on one label/target pair (#2042): the step is the owner's
        # ``PUT /v0/spaces/{space}/flow/clearances/{label}/{target}``, so a case can prove a
        # held pair stays held, and what a limited or full clearance lets through.
        step = _mapping("flow", value, {"label", "target", "level"}, set())
        _choice("flow", "label", step["label"], SENSITIVITY_LABELS)
        _choice("flow", "level", step["level"], FLOW_LEVELS)
        if not isinstance(step["target"], str) or not step["target"]:
            raise ShapeError("flow target must be a nonempty app id")
    elif kind == "answer":
        # ``answer`` closes one specific feed question in place of the ``inbox_user`` default
        # (spec §5.3): the case names a substring of the question's title and exactly one
        # closing — an option index, or ``dismiss: true``.
        step = _mapping("answer", value, {"match"}, {"option", "dismiss"})
        if not isinstance(step["match"], str) or not step["match"].strip():
            raise ShapeError("answer match must be a nonempty string")
        if ("option" in step) == ("dismiss" in step):
            raise ShapeError("answer needs exactly one of option or dismiss")
        if "option" in step:
            option = step["option"]
            if isinstance(option, bool) or not isinstance(option, int) or option < 0:
                raise ShapeError("answer option must be a non-negative integer")
        elif step["dismiss"] is not True:
            raise ShapeError("answer dismiss must be true")
    elif kind == "parallel":
        # ``parallel`` posts its sub-steps at once; only postable steps may appear, and each is
        # checked with the same closure as its top-level form, so nothing schema-valid hides a
        # step no runner can execute (#2040).
        if not isinstance(value, list) or not value:
            raise ShapeError("parallel must be a nonempty list of steps")
        for item in value:
            if not isinstance(item, dict) or len(item) != 1:
                raise ShapeError("parallel items must be single steps")
            sub_kind, sub_value = next(iter(item.items()))
            _choice("parallel", "step", sub_kind, PARALLEL_STEP_KINDS)
            if sub_kind == "event":
                if not isinstance(sub_value, dict) or not sub_value:
                    raise ShapeError("parallel event must be a nonempty mapping")
            elif sub_kind == "request":
                if not isinstance(sub_value, str) or not sub_value.strip():
                    raise ShapeError("parallel request must be a nonempty string")
            else:
                validate_step("answer", sub_value)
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
    elif kind == "backup":
        # #2044: ``backup: true`` copies the live data directory into the case's default
        # backup root now; ``{root: name}`` names a second destination (the product sweeps
        # a superseded same-version copy, so "the last usable copy" lives in another root),
        # and ``{sabotage: ...}`` corrupts the newest copy of the named root afterwards so
        # a later restore must refuse it.
        if value is True:
            return
        step = _mapping("backup", value, set(), {"sabotage", "root"})
        if not step:
            raise ShapeError("backup needs a root or a sabotage")
        if "sabotage" in step:
            _choice("backup", "sabotage", step["sabotage"], {"database", "manifest"})
        if "root" in step and (
            not isinstance(step["root"], str) or not SLUG_STEP_RE.fullmatch(step["root"])
        ):
            raise ShapeError("backup root must be a lower-case slug")
    elif kind == "restore":
        # ``restore: {into: name}`` puts the checked copy into a fresh target directory the
        # next generation runs on; ``from: root`` reads another of the case's backup roots;
        # ``expect: refuse`` declares a refusal the product must raise (corrupt/newer copy,
        # non-empty target), and ``occupied: true`` seeds the target first so the non-empty
        # refusal has something to refuse.
        step = _mapping("restore", value, {"into"}, {"expect", "from", "occupied"})
        if not isinstance(step["into"], str) or not SLUG_STEP_RE.fullmatch(step["into"]):
            raise ShapeError("restore into must be a lower-case slug")
        if "expect" in step:
            _choice("restore", "expect", step["expect"], {"ok", "refuse"})
        if "from" in step and (
            not isinstance(step["from"], str) or not SLUG_STEP_RE.fullmatch(step["from"])
        ):
            raise ShapeError("restore from must be a lower-case slug")
        if "occupied" in step and step["occupied"] is not True:
            raise ShapeError("restore occupied must be true")
    elif kind == "money":
        # One monetary-budget ledger op against the current data directory's database.
        step = _mapping("money", value, {"op", "attempt"}, {"amount", "actual", "expect"})
        _choice(
            "money",
            "op",
            step["op"],
            {"reserve", "mark_unknown", "settle", "release_unsent"},
        )
        if not isinstance(step["attempt"], str) or not step["attempt"].strip():
            raise ShapeError("money attempt must be a nonempty string")
        allowed = {"reserve": {"amount"}, "settle": {"actual"}}.get(step["op"], set())
        extras = {"amount", "actual"} - allowed
        if extras & set(step):
            raise ShapeError(f"money {step['op']} does not take {sorted(extras & set(step))}")
        if step["op"] == "reserve":
            amount = step.get("amount")
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
                raise ShapeError("money reserve amount must be a positive integer")
        if step["op"] == "settle":
            actual = step.get("actual")
            if isinstance(actual, bool) or not isinstance(actual, int) or actual < 0:
                raise ShapeError("money settle actual must be a non-negative integer")
        if "expect" in step:
            _choice("money", "expect", step["expect"], {"ok", "refuse"})


def validate_predicate(kind: str, value: Any) -> None:
    """Raise ``ShapeError`` when a predicate is malformed.

    Only the two wrappers and ``status``/``local``/``artifact`` carry a closed structure here;
    the other kinds are checked for their name. Predicates nested in ``absent`` or ``order`` go
    through this same function, so an unknown kind or a malformed ``status`` cannot hide inside
    a wrapper (#1506 F3).
    """
    if kind not in PREDICATE_KINDS:
        raise ShapeError(f"predicate kind must be one of {sorted(PREDICATE_KINDS)}")
    if kind == "local":
        # A saved-state read (#1293): a GUI control's click has to survive as the owner route's
        # new value, not merely as a label that happened to render. The route is a key of
        # ``LOCAL_ROUTES`` and the path a dotted walk into its JSON, so the predicate can only
        # ever read those three documents.
        predicate = _mapping("local", value, {"route", "path", "value"}, set())
        _choice("local", "route", predicate["route"], frozenset(LOCAL_ROUTES))
        if not isinstance(predicate["path"], str) or not DOTTED_PATH_RE.fullmatch(
            predicate["path"]
        ):
            raise ShapeError("local path must be a dotted path into the saved-state route")
        expected = predicate["value"]
        if isinstance(expected, str) and expected.startswith("~"):
            _regex("local", expected[1:])
        elif expected is not None and not isinstance(expected, (str, int, float, bool)):
            raise ShapeError("local value must be a scalar, null or a ~regex")
    elif kind in {"status", "missions"}:
        # ``op`` bounds a recorded number (queue delay, call counts) instead of pinning it.
        # Only the status kind honors it — the runtime row's entrypoint is its executor
        # today — so a missions predicate carrying `op` is malformed, not ignored (#2315 F5).
        predicate = _mapping(
            "status", value, {"path", "value"}, {"op"} if kind == "status" else set()
        )
        raw_op = predicate.get("op", "==")
        if not isinstance(raw_op, str) or raw_op not in {"==", "<=", ">="}:
            raise ShapeError("status op must be ==, <= or >=")
        if raw_op != "==" and (
            type(predicate.get("value")) not in (int, float)
            or isinstance(predicate.get("value"), bool)
        ):
            raise ShapeError("a bounded status predicate needs a numeric value")
        if not isinstance(predicate["path"], str) or not DOTTED_PATH_RE.match(predicate["path"]):
            raise ShapeError("status path must be a dotted path into /_local/status")
        expected = predicate["value"]
        if isinstance(expected, str) and expected.startswith("~"):
            _regex("status", expected[1:])
        elif expected is not None and not isinstance(expected, (str, int, float, bool)):
            raise ShapeError("status value must be a scalar, null or a ~regex")
    elif kind == "upstream":
        # A stub-upstream read for connector cases (#2050): exactly one of `calls` (the
        # provider requests the fake upstream counted) or `events` (its stored records),
        # plus an optional count. Both are checked offline against the upstream the attempt
        # itself stubbed, so a case can prove an effect landed (or did not land) upstream.
        predicate = _mapping("upstream", value, set(), {"calls", "events", "count"})
        if ("calls" in predicate) == ("events" in predicate):
            raise ShapeError("upstream needs exactly one of calls or events")
        if "count" in predicate:
            _count("upstream", predicate["count"])
        if "calls" in predicate:
            calls = _mapping("upstream calls", predicate["calls"], set(), {"method", "path"})
            if "method" in calls:
                _choice("upstream calls", "method", calls["method"], UPSTREAM_METHODS)
            if "path" in calls:
                path = calls["path"]
                if not isinstance(path, str) or not path.startswith(("/", "~")):
                    raise ShapeError("upstream calls path must be a /literal or a ~regex")
                if path.startswith("~"):
                    _regex("upstream calls", path[1:])
        else:
            events = _mapping("upstream events", predicate["events"], set(), {"where"})
            if "where" in events:
                where = events["where"]
                if not isinstance(where, dict) or not where:
                    raise ShapeError("upstream events where must be a nonempty mapping")
                for key, expected in where.items():
                    if not isinstance(key, str) or not DOTTED_PATH_RE.match(key):
                        raise ShapeError("upstream events where keys must be dotted paths")
                    if isinstance(expected, str) and expected.startswith("~"):
                        _regex("upstream events", expected[1:])
                    elif expected is not None and not isinstance(expected, (str, int, float, bool)):
                        raise ShapeError(
                            "upstream events where values must be scalars, null or a ~regex"
                        )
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
            nested_kind, nested_value = next(iter(nested.items()))
            validate_predicate(nested_kind, nested_value)
            # Order is positional: it says a before-match precedes an after-match, nothing
            # about how many. A declared ``count`` in a side would be silently ignored by the
            # matcher, so it is refused rather than mistaken for a checked bound (#2040 F8).
            if (
                nested_kind in ("ledger", "feed")
                and isinstance(nested_value, dict)
                and "count" in nested_value
            ):
                raise ShapeError(f"order {side} must not declare count")
