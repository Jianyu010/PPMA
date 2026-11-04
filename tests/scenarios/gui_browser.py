"""Bounded, loopback-only browser driver for PPMA GUI scenario steps (#1293).

Run only against an isolated ``ppma serve --profile fake --agent fake --auth dev``
process. The driver does not silently mark missing browsers, routes or checks as PASS.
The shared scenario runner can call ``run`` after its own setup and evidence admission.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from importlib import import_module
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

_MAX_OWNER_RESPONSE = 16 * 1024 * 1024  # A bounded ledger read, never a proxy or redirect.
# A saved-state read follows a click whose PUT is still in flight, so it polls: the panel
# redraws and commits asynchronously, and a single read would race the request it just sent.
_LOCAL_WAIT = 10.0
_LOCAL_POLL = 0.25
_MISSING = object()

_ALLOWED_ROLES = frozenset(
    {
        "button",
        "menuitem",
        "textbox",
        "heading",
        "dialog",
        "checkbox",
        "radio",
        "combobox",
        "slider",
        "spinbutton",
        "link",
        "status",
    }
)
_ALLOWED_ACTIONS = frozenset(
    {"click", "fill", "select", "check", "expect", "expect_value", "expect_focus"}
)
_ALLOWED_KEYS = frozenset({"action", "role", "name", "value"})
# A fill/select/expect_value value of exactly this token resolves to the controlled gateway
# origin the run's own stub serves (#2046). The checked-in case keeps a stable literal, so its
# hash binds the intent, not an ephemeral port.
_GATEWAY_TOKEN = "{gateway}"
_OUTCOME_STATUSES = frozenset(
    {"executed", "rejected", "modified", "expired", "failed", "dismissed"}
)


class GuiCaseError(ValueError):
    """A case was malformed or a required browser/backend action failed."""


class GuiLedgerError(GuiCaseError):
    """The selected case's ledger predicate was not met by the recorded evidence.

    The structured spec travels with the exception so a failure artifact can prove *which*
    predicate failed, not merely that some error mentioned the ledger (#1461 F5).
    """

    def __init__(self, spec: dict[str, str], found: int) -> None:
        super().__init__(
            f"ledger {spec['kind']}/{spec['type']}: expected {spec['count']}, found {found}"
        )
        # Keep every filter the case declared: a status-filtered outcome that fails must name
        # that status in the evidence, not a weaker predicate than the case's (#2302 F5).
        self.predicate = {
            key: spec[key] for key in ("kind", "type", "count", "status") if key in spec
        }
        self.found = found


class GuiLocalError(GuiCaseError):
    """An owner route does not hold the value the case's interaction should have saved.

    The structured spec travels with the exception for the same reason a ledger failure does:
    the artifact must prove *which* saved-state read failed and what it held instead (#1293).
    """

    def __init__(self, spec: dict[str, Any], found: Any) -> None:
        # Render the missing sentinel as text: an object repr would put a memory address in
        # the artifact's error and disagree with the structured `found` field.
        shown = _scalar(found)
        super().__init__(
            f"local {spec['route']}/{spec['path']}: expected {spec['value']!r}, found {shown!r}"
        )
        self.predicate = {key: spec[key] for key in ("route", "path", "value")}
        self.found = shown


def _origin(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise GuiCaseError("GUI driver requires an explicit http://127.0.0.1:<port> origin")
    return f"http://127.0.0.1:{parsed.port}"


def _translated(value: Any, label: str) -> dict[str, str] | str:
    """Accept one string or an ``{en, zh}`` pair of nonempty labels."""
    if isinstance(value, dict):
        if set(value) != {"en", "zh"}:
            raise GuiCaseError(f"translated {label} must provide both en and zh")
        texts = list(value.values())
    else:
        texts = [value]
    if any(not isinstance(text, str) or not text.strip() or len(text) > 180 for text in texts):
        raise GuiCaseError(f"GUI step requires a nonempty {label}")
    return cast(dict[str, str] | str, value)


def validate_gui_step(step: Any) -> dict[str, Any]:
    """Accept only a named accessible control, never CSS, XPath or arbitrary JS."""
    if not isinstance(step, dict) or not set(step) <= _ALLOWED_KEYS:
        raise GuiCaseError("gui step must be a mapping of action, role, name and optional value")
    action, role = step.get("action"), step.get("role")
    if not {"action", "role", "name"} <= set(step):
        raise GuiCaseError("gui step must explicitly name action, role and accessible name")
    if (
        not isinstance(action, str)
        or not isinstance(role, str)
        or action not in _ALLOWED_ACTIONS
        or role not in _ALLOWED_ROLES
    ):
        raise GuiCaseError("unsupported GUI action or accessible role")
    _translated(step["name"], "accessible name")
    if action == "fill":
        # A spinbutton is a number input with bounds: it takes text like a textbox, and the
        # Proactivity page's daily interruption limit is the first case that has to set one.
        if role not in ("textbox", "spinbutton") or not isinstance(step.get("value"), str):
            raise GuiCaseError("fill requires a textbox or spinbutton and a string value")
    elif action == "select":
        # A <select> option is chosen by its visible label, the same exact text a
        # reader sees; a translated label is allowed because option text is localized.
        if role != "combobox" or "value" not in step:
            raise GuiCaseError("select requires a combobox and an option label")
        _translated(step["value"], "option label")
    elif action == "check":
        if role not in ("checkbox", "radio") or "value" in step:
            raise GuiCaseError("check requires a checkbox or radio without a value")
    elif action == "expect_value":
        # The control's current value (a select's chosen option, a field's text): what a save
        # left behind must still be there after a reload, not only the label that rendered (#2046).
        if role not in ("textbox", "combobox", "spinbutton") or "value" not in step:
            raise GuiCaseError(
                "expect_value requires a textbox, combobox or spinbutton and a value"
            )
        _translated(step["value"], "control value")
    elif action == "expect_focus":
        # Focus restoration: after a sheet closes, the invoker holds focus again. The name is
        # the accessible name of the element that must own focus; no value is read.
        if "value" in step:
            raise GuiCaseError("expect_focus takes no value")
    elif "value" in step:
        raise GuiCaseError("only fill, select and expect_value accept a value")
    return cast(dict[str, Any], step)


def _resolve(value: Any, gateway: str | None, *, language: str, label: str) -> Any:
    """Resolve a translated step value for one language, including the gateway token."""
    if isinstance(value, dict):
        value = value[language]
    if value == _GATEWAY_TOKEN:
        if gateway is None:
            raise GuiCaseError(f"{label} names the gateway but this run serves none")
        return gateway
    return value


def _perform(
    page: Any, step: dict[str, Any], *, language: str = "en", gateway: str | None = None
) -> None:
    item = validate_gui_step(step)
    if language not in ("en", "zh"):
        raise GuiCaseError("language must be en or zh")
    names = item["name"]
    name = names[language] if isinstance(names, dict) else names
    locator = page.get_by_role(item["role"], name=name, exact=True)
    value = _resolve(item.get("value"), gateway, language=language, label="GUI step value")
    if item["action"] == "click":
        locator.click(timeout=10_000)
    elif item["action"] == "fill":
        locator.fill(value, timeout=10_000)
    elif item["action"] == "select":
        locator.select_option(label=value, timeout=10_000)
    elif item["action"] == "check":
        locator.check(timeout=10_000)
    elif item["action"] == "expect_value":
        found = locator.input_value(timeout=10_000)
        if found != value:
            raise GuiCaseError(
                f"control {item['role']}/{name}: expected value {value!r}, found {found!r}"
            )
    elif item["action"] == "expect_focus":
        # A fixed, driver-owned script: the case supplies a role and name, never JavaScript.
        focused = locator.evaluate("(el) => el === el.ownerDocument.activeElement")
        if focused is not True:
            raise GuiCaseError(f"control {item['role']}/{name} does not hold focus")
    else:
        locator.wait_for(state="visible", timeout=10_000)


def _local_json(
    origin: str,
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Read an owner-only local route via a direct socket, never browser/proxy routing.

    Playwright's ``page.request`` is a separate HTTP client and is *not* protected by
    ``context.route``. Use an explicit IPv4 loopback socket, with no redirects, instead.
    """
    checked = _origin(origin)
    port = urlsplit(checked).port
    if method not in ("GET", "POST") or not path.startswith("/_local/") or "//" in path:
        raise GuiCaseError("only direct owner-local GET/POST requests are supported")
    if payload is not None and method != "POST":
        raise GuiCaseError("only POST requests may carry a JSON payload")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": "Bearer dev", "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise GuiCaseError(f"{path} returned HTTP {response.status}")
        data = response.read(_MAX_OWNER_RESPONSE + 1)
        if len(data) > _MAX_OWNER_RESPONSE:
            raise GuiCaseError(f"{path} response exceeded size limit")
        try:
            result: Any = json.loads(data)
        except (ValueError, UnicodeDecodeError) as exc:
            raise GuiCaseError(f"{path} returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise GuiCaseError(f"{path} did not return a JSON object")
        return result
    finally:
        connection.close()


def _read_json(origin: str, path: str) -> dict[str, Any]:
    return _local_json(origin, "GET", path)


def _read_document(origin: str, path: str) -> Any:
    """Read an owner route whose top-level JSON may be a list (feed, engines)."""
    checked = _origin(origin)
    port = urlsplit(checked).port
    if not path.startswith("/_local/") or "//" in path:
        raise GuiCaseError("only direct owner-local GET requests are supported")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
    try:
        connection.request(
            "GET", path, headers={"Authorization": "Bearer dev", "Accept": "application/json"}
        )
        response = connection.getresponse()
        if response.status != 200:
            raise GuiCaseError(f"{path} returned HTTP {response.status}")
        data = response.read(_MAX_OWNER_RESPONSE + 1)
        if len(data) > _MAX_OWNER_RESPONSE:
            raise GuiCaseError(f"{path} response exceeded size limit")
        try:
            result: Any = json.loads(data)
        except (ValueError, UnicodeDecodeError) as exc:
            raise GuiCaseError(f"{path} returned invalid JSON") from exc
        if not isinstance(result, dict | list):
            raise GuiCaseError(f"{path} did not return a JSON object or array")
        return result
    finally:
        connection.close()


def _validate_ledger_spec(spec: Any) -> re.Match[str]:
    """Accept only a fully specified ``{kind, type, count[, status]}`` ledger predicate.

    ``type`` names what a row is of. An ``outcome`` row carries the asked command's
    type in ``command_type`` (``/``docs/contract.md``: its own fields are
    ``command_id, command_type, source_app, status, path, result?``), so that kind
    matches ``type`` there — how a case proves the answer it clicked was recorded
    (``{kind: outcome, type: ui.ask}``, #1293). ``count`` takes any comparison the
    reservoir's ``COUNT_RE`` admits (``>=2``, ``==1``, a bare ``3`` means exactly), so a
    case can require no duplicate submission, not only a floor. ``status`` filters
    outcome rows to one recorded backend outcome (``executed`` vs ``dismissed``, #2046);
    only an outcome row has that field, so it is refused anywhere else.
    """
    from tests.scenarios.shapes import COUNT_RE

    if not isinstance(spec, dict) or not set(spec) <= {"kind", "type", "count", "status"}:
        raise GuiCaseError("ledger predicate must declare kind, type and count")
    if not all(isinstance(spec[k], str) for k in spec):
        raise GuiCaseError("ledger predicate fields must be strings")
    if not {"kind", "type", "count"} <= set(spec):
        raise GuiCaseError("ledger predicate must declare kind, type and count")
    match = re.fullmatch(r"(>=|<=|>|<|==)?(\d+)", spec["count"])
    if not match or not COUNT_RE.match(spec["count"]):
        raise GuiCaseError("GUI ledger count must be a non-negative integer comparison")
    if "status" in spec and (spec["kind"] != "outcome" or spec["status"] not in _OUTCOME_STATUSES):
        raise GuiCaseError("ledger status is only an outcome row's recorded status")
    return match


def _count_met(comparison: Any, found: int) -> bool:
    """Whether ``found`` satisfies a ``COUNT_RE`` comparison (a bare number means exactly)."""
    if isinstance(comparison, int) and not isinstance(comparison, bool):
        return found == comparison
    if not isinstance(comparison, str):
        return False
    match = re.fullmatch(r"(>=|<=|>|<|==)?(\d+)", comparison)
    if match is None:
        raise GuiCaseError(f"invalid ledger count {comparison!r}")
    operator, digits = match.groups()
    expected = int(digits)
    if operator in (None, "=="):
        return found == expected
    if operator == ">=":
        return found >= expected
    if operator == "<=":
        return found <= expected
    if operator == ">":
        return found > expected
    return found < expected


def _row_is(row: Any, kind: str, type_: str, status: str | None = None) -> bool:
    """Whether one ledger row is of ``kind`` and of ``type_`` (``command_type`` for outcomes)."""
    if not isinstance(row, dict) or row.get("kind") != kind:
        return False
    field = "command_type" if kind == "outcome" else "type"
    if row.get(field) != type_:
        return False
    return status is None or row.get("status") == status


def _check_ledger(origin: str, spec: Any, *, after: int = 0) -> None:
    _validate_ledger_spec(spec)
    ledger = _read_json(origin, f"/_local/ledger?space=me&after={after}&limit=10000")
    head = ledger.get("head")
    if not isinstance(head, int) or isinstance(head, bool) or head < after:
        raise GuiCaseError("ledger head is invalid or the server restarted after the baseline")
    if ledger.get("first", 0) > after + 1:
        raise GuiCaseError("ledger cursor window truncated: evidence cannot be trusted")
    entries = ledger.get("entries")
    if not isinstance(entries, list):
        raise GuiCaseError("ledger response has no entries array")
    # The request's `after` is not proof that the server honoured it. Validate
    # the actual evidence against the exact baseline and the reported head.
    previous = after
    for row in entries:
        cursor = row.get("cursor") if isinstance(row, dict) else None
        if not isinstance(cursor, int) or isinstance(cursor, bool) or not previous < cursor <= head:
            raise GuiCaseError("ledger evidence is stale, unordered, or beyond head")
        previous = cursor
    found = sum(_row_is(row, spec["kind"], spec["type"], spec.get("status")) for row in entries)
    if not _count_met(spec["count"], found):
        raise GuiLedgerError(spec, found)


def _validate_local_spec(spec: Any) -> tuple[str, str, Any]:
    """Accept only a fully specified ``{route, path, value}`` saved-state predicate.

    ``route`` is a key of :data:`shapes.LOCAL_ROUTES`, never a path: the driver can read the
    timezone, proactivity and interruptions documents and nothing else. ``path`` is a dotted
    walk into the returned JSON, and ``value`` a scalar, ``null`` or a ``~regex`` on the text
    found there.
    """
    # Imported here, not at module scope: this file is also run directly as a script, and only
    # ``main`` knows where the checked-out repository root is at that point.
    from tests.scenarios.shapes import DOTTED_PATH_RE, LOCAL_ROUTES

    if not isinstance(spec, dict) or set(spec) != {"route", "path", "value"}:
        raise GuiCaseError("local predicate must declare route, path and value")
    route, path = spec["route"], spec["path"]
    if not isinstance(route, str) or route not in LOCAL_ROUTES:
        raise GuiCaseError(f"local route must be one of {sorted(LOCAL_ROUTES)}")
    if not isinstance(path, str) or not DOTTED_PATH_RE.fullmatch(path):
        raise GuiCaseError("local path must be a dotted path into the saved-state route")
    expected = spec["value"]
    if isinstance(expected, str) and expected.startswith("~"):
        # Same rule as `shapes._regex`: an empty pattern is refused, not compiled.
        if len(expected) == 1:
            raise GuiCaseError("local pattern must be a nonempty string")
        try:
            re.compile(expected[1:])
        except re.error as exc:
            raise GuiCaseError(f"local pattern does not compile: {exc}") from exc
    elif expected is not None and not isinstance(expected, str | int | float):
        # A boolean is a scalar here; `_matches` still refuses `True == 1`.
        raise GuiCaseError("local value must be a scalar, null or a ~regex")
    return LOCAL_ROUTES[route], path, expected


def _scalar(value: Any) -> Any:
    """A JSON-safe rendering of what a route held: the value itself, or its type's name."""
    if value is _MISSING:
        return "<missing>"
    if value is None or isinstance(value, str | int | float):
        return value
    return type(value).__name__


def _at(document: Any, path: str) -> Any:
    """The value at a dotted ``path`` in ``document``, or ``_MISSING`` when it is absent.

    A numeric segment walks a list by index (``/_local/engines`` is a list of slot views), so
    a case can pin one slot's saved row without a second route (#2046).
    """
    current = document
    for key in path.split("."):
        if isinstance(current, dict):
            if key not in current:
                return _MISSING
            current = current[key]
        elif isinstance(current, list) and key.isdigit() and int(key) < len(current):
            current = current[int(key)]
        else:
            return _MISSING
    return current


def _matches(expected: Any, actual: Any) -> bool:
    """Whether the route's value is what the case asked for (a ``~regex`` matches text)."""
    if isinstance(expected, str) and expected.startswith("~"):
        return isinstance(actual, str) and re.search(expected[1:], actual) is not None
    if isinstance(expected, bool) or isinstance(actual, bool):
        # `True == 1` in Python: a boolean predicate must never be met by a number.
        return isinstance(expected, bool) and isinstance(actual, bool) and expected is actual
    return bool(actual == expected)


def _check_local(origin: str, spec: Any, *, wait: float = 0.0) -> None:
    """Read the owner route back and require the saved value; poll briefly when it is in flight."""
    route, path, expected = _validate_local_spec(spec)
    # Only the engines document is a top-level JSON list; every other saved-state route is
    # an object, and the driver has always read those through `_read_json`.
    read = _read_document if route == "/_local/engines" else _read_json
    deadline = time.monotonic() + wait
    while True:
        found = _at(read(origin, route), path)
        if found is not _MISSING and _matches(expected, found):
            return
        if time.monotonic() >= deadline:
            raise GuiLocalError(spec, found)
        time.sleep(_LOCAL_POLL)


_FEED_FIELDS = frozenset({"kind", "status", "app", "text", "count"})
"""Spec §8.2 ``feed`` matcher fields, the same surface the live entrypoint implements."""


def _feed_ids(origin: str) -> set[str]:
    """The ids of every feed item present now: what a feed predicate may not count as new."""
    feed = _read_document(origin, "/_local/feed")
    if not isinstance(feed, list):
        raise GuiCaseError("/_local/feed did not return a JSON array")
    return {str(item["id"]) for item in feed if isinstance(item, dict) and item.get("id")}


def _check_feed(origin: str, spec: Any, *, before: set[str] | None = None) -> None:
    """Count ``/_local/feed`` items matching a spec §8.2 feed predicate.

    ``text`` matches a question's title, every other field the item's own; a ``~regex`` is
    searched in the value's string form. The feed answers the GUI with the same dev bearer,
    so the driver reads it over the same direct loopback socket as the ledger. Items whose
    id was already present in ``before`` are skipped: like the ledger's ``after`` cursor,
    evidence from before the run cannot satisfy the case (#2302 F19).
    """
    if not isinstance(spec, dict) or not spec or not set(spec) <= _FEED_FIELDS:
        raise GuiCaseError(f"feed predicate fields must be among {sorted(_FEED_FIELDS)}")
    from tests.scenarios.shapes import ShapeError, validate_predicate

    try:
        validate_predicate("feed", spec)
    except ShapeError as exc:
        raise GuiCaseError(f"invalid feed predicate: {exc}") from exc
    feed = _read_document(origin, "/_local/feed")
    if not isinstance(feed, list):
        raise GuiCaseError("/_local/feed did not return a JSON array")
    preexisting = before if before is not None else set()
    count = spec.get("count", ">=1")
    matched = 0
    for item in feed:
        if not isinstance(item, dict):
            continue
        if item.get("id") is not None and str(item["id"]) in preexisting:
            continue
        text = item.get("title") if item.get("kind") == "question" else item.get("body")
        checks = {"kind": item.get("kind"), "status": item.get("status"), "app": item.get("app")}
        if all(
            _matches(expected, text if name == "text" else checks.get(name))
            for name, expected in spec.items()
            if name != "count"
        ):
            matched += 1
    if not _count_met(count, matched):
        raise GuiCaseError(f"feed predicate matched {matched} item(s), expected {count}")


def _first_unmet(
    origin: str, predicates: Any, cursor: Any
) -> GuiLedgerError | GuiLocalError | None:
    """The first declared predicate a failed run left unmet, or ``None`` when all are met.

    A step can fail *because* an earlier request never reached PPMA — the broken-route
    negative denies it — so the missing control cannot name the proof while the ledger
    predicate can (#1293). Diagnosing must never replace the original failure, so any
    other error in an evidence read answers ``None``. The saved-state reads are single-shot
    here: a failed facade is not retried, it is reported.
    """
    if not isinstance(cursor, int) or isinstance(cursor, bool) or not isinstance(predicates, list):
        return None
    for predicate in predicates:
        if not isinstance(predicate, dict):
            return None
        try:
            if "ledger" in predicate:
                _check_ledger(origin, predicate["ledger"], after=cursor)
            elif "local" in predicate:
                _check_local(origin, predicate["local"])
            elif "feed" in predicate:
                # A feed spec is not the broken-route proof: it has no cursor to be short
                # of, so walking on lets a later ledger predicate name the failure (#2302 F18).
                continue
            else:
                return None
        except (GuiLedgerError, GuiLocalError) as missed:
            return missed
        except Exception:
            return None
    return None


def _is_control_timeout(error: BaseException) -> bool:
    """Whether ``error`` is Playwright's own action timeout for a control that never appeared."""
    try:
        timeout_error = import_module("playwright.sync_api").TimeoutError
    except Exception:  # Playwright is an optional group; its absence is not a diagnosis.
        return False
    return isinstance(error, timeout_error)


def _denied_route_unmet(
    origin: str,
    *,
    deny_request_route: bool,
    denied_hits: int,
    step: Any,
    error: BaseException,
    predicates: Any,
    cursor: Any,
) -> GuiLedgerError | GuiLocalError | None:
    """The unmet predicate that a *denied* request route left behind, or ``None``.

    Only the case's own control step timing out after the route was actually intercepted
    counts: the denial starves the page of the request that produces the next control, and
    the ledger predicate is then the proof. A browser crash, a settle failure, an evidence
    read error or an unseeded step is a different failure — labeling any of those "ledger"
    would turn a flaky run into verified negative evidence (#1293 F1).
    """
    if not deny_request_route or denied_hits <= 0:
        return None
    if not isinstance(step, dict) or "gui" not in step or not _is_control_timeout(error):
        return None
    return _first_unmet(origin, predicates, cursor)


def _guard(
    route: Any,
    origin: str,
    *,
    deny_request_route: bool = False,
    denied_hits: list[int] | None = None,
) -> None:
    """Block other origins; optionally fault-inject only the fake GUI request route."""
    target = route.request.url
    if (
        deny_request_route
        and target.startswith(origin + "/")
        and urlsplit(target).path == "/_local/requests"
    ):
        if denied_hits is not None:
            denied_hits[0] += 1
        route.abort("blockedbyclient")
        return
    if target == origin or target.startswith(origin + "/"):
        route.continue_()
    else:
        route.abort("blockedbyclient")


def _finalize_request_route_fault(outcome: dict[str, Any], denied_hits: int) -> None:
    """A route fault is FAIL even if the GUI/ledger otherwise returned PASS."""
    outcome["denied_request_count"] = denied_hits
    if denied_hits == 0:
        outcome["status"] = "FAIL"
        outcome.setdefault("error", "request-route fault was never exercised")
    elif outcome["status"] == "PASS":
        outcome["status"] = "FAIL"
        outcome["error"] = "denied request route unexpectedly passed ledger assertions"


def run(
    base_url: str,
    case: dict[str, Any],
    output_dir: Path,
    *,
    language: str = "en",
    executable_path: str | None = None,
    deny_request_route: bool = False,
    gateway: str | None = None,
    strict_console: bool = False,
) -> dict[str, Any]:
    """Execute GUI actions and strict ledger checks; always capture a failure screenshot.

    Browser binary provisioning is external to this driver. A missing browser fails closed.
    ``case`` is a checked-in, schema-validated case mapping, not arbitrary Python code.
    ``gateway`` is the controlled loopback origin a ``{gateway}`` step value resolves to; the
    browser guard keeps blocking every non-origin request regardless. With ``strict_console``,
    any page console error or uncaught page error fails the run: the journey case opts in, and
    the recording is kept for every run either way (#2046).
    """
    origin = _origin(base_url)
    if language not in ("en", "zh"):
        raise GuiCaseError("language must be en or zh")
    output_dir.mkdir(parents=True, exist_ok=True)
    # A successful rerun must not inherit an earlier attempt's failure artifact.
    (output_dir / "failure.png").unlink(missing_ok=True)
    # Hash the validated mapping actually executed, not the report wrapper's case path.
    # This is a consistency binding, not a signed provenance attestation.
    case_digest = hashlib.sha256(
        json.dumps(case, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    outcome: dict[str, Any] = {
        "status": "FAIL",
        "language": language,
        "case_sha256": case_digest,
    }
    denied_hits = [0]
    console_errors: list[str] = []
    page: Any | None = None
    # Bound before the try: a step can fail before the case's predicates are declared, and the
    # except branch asks which one the failure left unmet (#1293).
    predicates: Any = None
    cursor: Any = None
    # The step being executed when a failure happens: only its own timeout may be read as the
    # denied route's work (#1293 F1).
    current_step: Any = None
    try:
        # The Playwright dependency belongs to the optional gui test group, not
        # the default PR check environment. Missing provisioning is a FAIL artifact.
        sync_playwright = import_module("playwright.sync_api").sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=executable_path)
            try:
                context = browser.new_context(
                    locale="zh-CN" if language == "zh" else "en-US", service_workers="block"
                )
                context.add_init_script(
                    "window.localStorage.setItem('ppma.language', " + json.dumps(language) + ");"
                )
                context.route(
                    "**/*",
                    lambda route: _guard(
                        route,
                        origin,
                        deny_request_route=deny_request_route,
                        denied_hits=denied_hits,
                    ),
                )
                context.route_web_socket("**/*", lambda socket: socket.close())
                page = context.new_page()
                # Recorded for every run; only a case that opted into strict_console fails on
                # them. Attach before the first navigation so nothing the app logged escapes.
                page.on(
                    "console",
                    lambda message: (
                        console_errors.append(f"console.error: {getattr(message, 'text', message)}")
                        if getattr(message, "type", None) == "error"
                        else None
                    ),
                )
                page.on(
                    "pageerror",
                    lambda error: console_errors.append(f"pageerror: {error}"),
                )
                # Only the fake/dev profile is supported. The development fragment is
                # stripped by the GUI and is never sent as an HTTP request.
                response = page.goto(
                    origin + "/app/#token=dev", wait_until="domcontentloaded", timeout=15_000
                )
                if response is None or not response.ok:
                    raise GuiCaseError("/app/ did not return HTTP 2xx")
                initial = _read_json(origin, "/_local/ledger?space=me&after=0&limit=1")
                cursor = initial.get("head")
                if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0:
                    raise GuiCaseError("ledger baseline lacks a valid head cursor")
                outcome["ledger_after"] = cursor
                # The feed has no cursor, so its baseline is the set of item ids already
                # present: a feed predicate may only count what this run produced (#2302 F19).
                feed_before = _feed_ids(origin)
                steps = case.get("steps")
                predicates = case.get("predicates")
                if not isinstance(steps, list) or not steps:
                    raise GuiCaseError("case must declare nonempty steps")
                if not isinstance(predicates, list) or not predicates:
                    raise GuiCaseError("case must declare nonempty predicates")
                for predicate in predicates:
                    if not isinstance(predicate, dict) or len(predicate) != 1:
                        raise GuiCaseError("each predicate must name exactly one kind")
                    if "ledger" in predicate:
                        _validate_ledger_spec(predicate["ledger"])
                    elif "local" in predicate:
                        _validate_local_spec(predicate["local"])
                    elif "feed" in predicate:
                        from tests.scenarios.shapes import ShapeError, validate_predicate

                        try:
                            validate_predicate("feed", predicate["feed"])
                        except ShapeError as exc:
                            raise GuiCaseError(f"invalid feed predicate: {exc}") from exc
                    else:
                        raise GuiCaseError(
                            "a GUI case may declare ledger, local or feed predicates"
                        )
                # The artifact names the predicates this run selected, so a failure can be
                # checked against the case that actually ran rather than free text (#1461 F5).
                # Ledger and saved-state reads stay in separate lists: the broken-route report
                # proves a ledger shortfall, and a local spec has no count to be short of.
                outcome["case_ledger"] = [item["ledger"] for item in predicates if "ledger" in item]
                outcome["case_local"] = [item["local"] for item in predicates if "local" in item]
                outcome["case_feed"] = [item["feed"] for item in predicates if "feed" in item]
                for step in steps:
                    if not isinstance(step, dict) or len(step) != 1:
                        raise GuiCaseError("each scenario step must contain one operation")
                    current_step = step
                    if "gui" in step:
                        _perform(page, step["gui"], language=language, gateway=gateway)
                    elif step == {"wait": "settled"}:
                        _local_json(
                            origin,
                            "POST",
                            "/_local/settle",
                            payload={"timeout": 30},
                            timeout=35.0,
                        )
                    elif step == {"reload": True}:
                        # The page boots again from the URL it had: the fragment token survives,
                        # and every claim a control made must now come back from the backend.
                        # A null response means nothing was re-fetched: fail like the first goto.
                        response = page.reload(wait_until="domcontentloaded", timeout=15_000)
                        if response is None or not response.ok:
                            raise GuiCaseError("/app/ reload did not return HTTP 2xx")
                    else:
                        raise GuiCaseError(f"unsupported GUI scenario step: {next(iter(step))}")
                # Past the steps: a predicate failure is its own evidence, never a step's.
                current_step = None
                for predicate in predicates:
                    if "ledger" in predicate:
                        _check_ledger(origin, predicate["ledger"], after=cursor)
                    elif "local" in predicate:
                        _check_local(origin, predicate["local"], wait=_LOCAL_WAIT)
                    else:
                        _check_feed(origin, predicate["feed"], before=feed_before)
                if console_errors:
                    outcome["console_errors"] = console_errors
                    if strict_console:
                        raise GuiCaseError(f"{len(console_errors)} page console error(s)")
                outcome["status"] = "PASS"
            except Exception as original_error:
                # Preserve the first failure if cleanup raises a second exception.
                outcome["error"] = f"{type(original_error).__name__}: {original_error}"
                unmet = (
                    original_error
                    if isinstance(original_error, (GuiLedgerError, GuiLocalError))
                    else _denied_route_unmet(
                        origin,
                        deny_request_route=deny_request_route,
                        denied_hits=denied_hits[0],
                        step=current_step,
                        error=original_error,
                        predicates=predicates,
                        cursor=cursor,
                    )
                )
                if unmet is not None:
                    kind = "local" if isinstance(unmet, GuiLocalError) else "ledger"
                    outcome["failure"] = {
                        "kind": kind,
                        "predicate": unmet.predicate,
                        "found": unmet.found,
                    }
                    if unmet is not original_error:
                        # A step that waits on a request the route denied cannot name the
                        # proof; the predicate it left unmet can, and the artifact says both.
                        outcome["error"] += f"; first unmet {unmet}"
                raise
            finally:
                # Make the *final* denial verdict before capturing screenshots or
                # closing Chromium; post-close page.screenshot is unreliable.
                if deny_request_route:
                    _finalize_request_route_fault(outcome, denied_hits[0])
                if page is not None and outcome["status"] != "PASS":
                    try:
                        page.screenshot(path=str(output_dir / "failure.png"), full_page=True)
                    except Exception as screenshot_error:
                        outcome["screenshot_error"] = str(screenshot_error)
                try:
                    browser.close()
                except Exception as cleanup_error:
                    outcome["status"] = "FAIL"
                    outcome.setdefault("error", f"{type(cleanup_error).__name__}: {cleanup_error}")
                    if page is not None and not (output_dir / "failure.png").exists():
                        try:
                            page.screenshot(path=str(output_dir / "failure.png"), full_page=True)
                        except Exception as screenshot_error:
                            outcome["screenshot_error"] = str(screenshot_error)
    except Exception as exc:
        outcome["status"] = "FAIL"
        outcome.setdefault("error", f"{type(exc).__name__}: {exc}")
        if page is not None and not (output_dir / "failure.png").exists():
            try:
                page.screenshot(path=str(output_dir / "failure.png"), full_page=True)
            except Exception as screenshot_error:
                outcome["screenshot_error"] = str(screenshot_error)
    # Browser launch can fail before entering the inner try/finally.
    if deny_request_route and "denied_request_count" not in outcome:
        _finalize_request_route_fault(outcome, denied_hits[0])
    (output_dir / "result.json").write_text(
        json.dumps(outcome, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return outcome


def _stop_server_process(process: subprocess.Popen[bytes]) -> None:
    """Stop the disposable server session, including surviving child processes.

    start_new_session=True makes the child PID its POSIX process-group ID.
    Never signal the caller's own process group.
    """
    pid = getattr(process, "pid", None)
    if os.name == "posix" and isinstance(pid, int) and pid > 0:
        # poll()/wait() reap the session leader and release its PID/PGID.
        # Never signal that PGID after reaping: the ID may be recycled.
        if getattr(process, "returncode", None) is not None:
            return
        term_sent = True
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            term_sent = False  # Do not replace the original browser failure.
        if term_sent:
            # Do not reap the leader before the final group sweep: its zombie
            # reserves the PGID even if TERM exits it while children remain.
            time.sleep(0.1)
            with suppress(OSError):
                os.killpg(pid, signal.SIGKILL)
        else:
            # The child may have left its original process group (setsid).
            # Kill only the known Popen child; never signal an unowned PGID.
            with suppress(OSError):
                process.kill()
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)
        return

    # Non-POSIX and test doubles without a session PID. The child can exit
    # between poll and terminate; teardown must preserve the first GUI error.
    if process.poll() is None:
        with suppress(OSError):
            process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            process.kill()
        # A stubborn process must not mask the original GUI failure.
        with suppress(OSError, subprocess.TimeoutExpired):
            process.wait(timeout=5)
    except OSError:
        pass


def _proc_loopback_hex(byteorder: Literal["little", "big"]) -> str:
    """Linux /proc/net/tcp stores IPv4 words in the host's byte order."""
    return f"{int.from_bytes(socket.inet_aton('127.0.0.1'), byteorder):08X}"


def _listener_owned_by_child(
    pid: int, port: int, *, proc_root: Path = Path("/proc")
) -> bool | None:
    """Verify loopback listener ownership without trusting ledger-shaped HTTP.

    True means the listener inode is open by the spawned PID, False means
    no such owned listener was found; None means ownership could not be
    verified on this platform or with these procfs permissions. Only True
    permits readiness. The fake server is explicitly IPv4 loopback-bound:
    wildcard and IPv6 listeners are not accepted as proof.
    """
    if sys.platform != "linux":
        return None
    if pid <= 0 or not 0 < port <= 65535:
        return False
    try:
        inodes: set[str] = set()
        loopback_hex = _proc_loopback_hex(sys.byteorder)
        for row in (proc_root / "net" / "tcp").read_text(encoding="ascii").splitlines()[1:]:
            fields = row.split()
            if len(fields) < 10:
                continue  # A malformed procfs row is not evidence of ownership.
            try:
                address, raw_port = fields[1].split(":")
                matches = (
                    int(address, 16) == int(loopback_hex, 16)
                    and fields[3] == "0A"
                    and int(raw_port, 16) == port
                )
            except ValueError:
                continue
            if matches:
                inodes.add(fields[9])
        if not inodes:
            return False
        owned_inodes = {f"socket:[{inode}]" for inode in inodes}
        any_readable = False
        any_unreadable = False
        for fd in (proc_root / str(pid) / "fd").iterdir():
            try:
                target = os.readlink(fd)
            except OSError:
                any_unreadable = True
                continue
            any_readable = True
            if target in owned_inodes:
                return True
        # A denied or vanished fd may have owned the socket. Likewise an
        # empty fd directory cannot prove that a live child lacks the socket.
        if any_unreadable or not any_readable:
            return None
    except OSError:
        return None
    return False


def _private_env(root: Path) -> dict[str, str]:
    """The sanitized environment an isolated server child gets: no credentials, a private HOME."""
    allowed = {
        "PATH",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "LD_LIBRARY_PATH",
        "LANG",
        "LC_ALL",
        "SYSTEMROOT",
        "WINDIR",
        "TMPDIR",
    }
    env = {key: value for key, value in os.environ.items() if key in allowed}
    env.update(
        HOME=str(root),
        XDG_CONFIG_HOME=str(root / "config"),
        XDG_DATA_HOME=str(root / "data"),
        XDG_CACHE_HOME=str(root / "cache"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def _await_server_ready(
    process: subprocess.Popen[bytes], port: int, startup_seconds: float
) -> None:
    """Poll the ledger until the spawned child owns the loopback listener, or fail closed."""
    deadline = time.monotonic() + startup_seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise GuiCaseError("isolated fake PPMA exited before becoming ready")
        # A direct socket client cannot follow redirects or honor proxy env vars.
        # A foreign listener on the selected port must not cause an off-host request.
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.4)
        ready = False
        try:
            connection.request(
                "GET",
                "/_local/ledger?space=me&after=0&limit=1",
                headers={"Authorization": "Bearer dev"},
            )
            response = connection.getresponse()
            data = response.read(_MAX_OWNER_RESPONSE + 1)
            if len(data) > _MAX_OWNER_RESPONSE:
                raise GuiCaseError("readiness response exceeded size limit")
            payload = json.loads(data)
            ready = (
                response.status == 200
                and isinstance(payload, dict)
                and isinstance(payload.get("head"), int)
                and not isinstance(payload["head"], bool)
                and isinstance(payload.get("entries"), list)
            )
        except GuiCaseError:
            raise  # A semantic safety violation must not be retried.
        except (OSError, ValueError, TimeoutError, http.client.HTTPException):
            pass
        finally:
            connection.close()
        if ready:
            # A process that dies during readiness is not evidence.
            if process.poll() is not None:
                raise GuiCaseError("isolated fake PPMA died during readiness")
            ownership = _listener_owned_by_child(getattr(process, "pid", -1), port)
            if ownership is None:
                raise GuiCaseError("cannot verify readiness listener: Linux /proc unavailable")
            if not ownership:
                raise GuiCaseError("readiness listener is not owned by spawned fake PPMA")
            return
        time.sleep(0.1)
    raise GuiCaseError("isolated fake PPMA did not become ready before timeout")


@contextmanager
def isolated_fake_server(
    *, startup_seconds: float = 20.0, fake_script: Mapping[str, Any] | None = None
) -> Iterator[str]:
    """Boot a disposable fake PPMA backend; never touch the user's live server.

    The launcher uses an explicit loopback port, a private HOME, and a minimal
    environment without inherited model credentials. The server is terminated
    even if browser navigation or assertions fail. ``fake_script`` is the fake
    agent's own task→answer script (``--fake-script``, #1293), written inside the
    private temporary directory: it is how a case seeds a decision, such as the
    ``ui.ask`` a feed question needs, without a model.
    """
    if sys.platform != "linux":
        raise GuiCaseError("isolated fake listener identity requires Linux /proc")
    with tempfile.TemporaryDirectory(prefix="ppma-gui-fake-") as directory:
        root = Path(directory)
        # The server must bind its own port; a failed bind exits rather than
        # silently falling back to an already-running personal instance.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        env = _private_env(root)
        command = [
            sys.executable,
            "-m",
            "ppma.cli",
            "serve",
            "--profile",
            "fake",
            "--agent",
            "fake",
            "--auth",
            "dev",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]
        if fake_script is not None:
            script = root / "fake-script.json"
            script.write_text(json.dumps(dict(fake_script), ensure_ascii=False), encoding="utf-8")
            command += ["--fake-script", str(script)]
        process = subprocess.Popen(
            command,
            env=env,
            cwd=str(root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            _await_server_ready(process, port, startup_seconds)
            yield origin
            return
        finally:
            _stop_server_process(process)


@contextmanager
def isolated_proxy_server(
    *, startup_seconds: float = 30.0, fake_script: Mapping[str, Any] | None = None
) -> Iterator[str]:
    """Boot the journey's server: a gateway double fronting the real fake PPMA child (#2046).

    The spawned process (``tests.scenarios.gui_gateway``) binds the claimed outer port, spawns
    ``ppma serve --profile fake --agent fake --auth dev`` on its own inner loopback port with
    the same sanitized environment, answers the engine-settings surface itself, and forwards
    everything else. Readiness and listener ownership are proven on the outer port exactly like
    the plain fake server, so the safety properties of :func:`isolated_fake_server` carry over.
    """
    if sys.platform != "linux":
        raise GuiCaseError("isolated fake listener identity requires Linux /proc")
    with tempfile.TemporaryDirectory(prefix="ppma-gui-gateway-") as directory:
        root = Path(directory)
        # Claim both sockets at once: two sequential bind-claim-close probes could be handed
        # the same ephemeral port, and then the child could never bind its inner port (#2302 F9).
        # Two sockets bound concurrently can never share a port, so no re-roll is needed.
        with (
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as outer,
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as inner,
        ):
            outer.bind(("127.0.0.1", 0))
            inner.bind(("127.0.0.1", 0))
            port = outer.getsockname()[1]
            inner_port = inner.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        repository_root = str(Path(__file__).resolve().parents[2])
        env = _private_env(root)
        python_path = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            repository_root if not python_path else repository_root + os.pathsep + python_path
        )
        env["PPMA_GUI_GATEWAY_ROOT"] = str(root)
        if fake_script is not None:
            (root / "fake-script.json").write_text(
                json.dumps(dict(fake_script), ensure_ascii=False), encoding="utf-8"
            )
        command = [
            sys.executable,
            "-m",
            "tests.scenarios.gui_gateway",
            "--port",
            str(port),
            "--inner-port",
            str(inner_port),
        ]
        process = subprocess.Popen(
            command,
            env=env,
            cwd=str(root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            _await_server_ready(process, port, startup_seconds)
            yield origin
            return
        finally:
            _stop_server_process(process)


@contextmanager
def _no_gateway() -> Iterator[str | None]:
    yield None


def main(argv: list[str] | None = None) -> int:
    """Run one checked-in GUI case against an already-running isolated fake backend."""
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--base-url", help="Existing isolated fake PPMA server (never a personal instance)"
    )
    target.add_argument(
        "--spawn-fake",
        action="store_true",
        help="Start and stop a disposable fake PPMA server seeded with gui_seed.SEED_SCRIPT",
    )
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--language", choices=("en", "zh"), default="en")
    parser.add_argument("--chromium", default=os.environ.get("PPMA_GUI_CHROMIUM"))
    parser.add_argument(
        "--deny-request-route",
        action="store_true",
        help="Negative browser test: abort /_local/requests (isolated --spawn-fake only)",
    )
    args = parser.parse_args(argv)

    try:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "failure.png").unlink(missing_ok=True)
        if args.deny_request_route and not args.spawn_fake:
            raise GuiCaseError("--deny-request-route requires --spawn-fake")
        # Running this file directly sets sys.path[0] to tests/scenarios,
        # so add the checked-out repository root for canonical schema imports.
        if not __package__:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        # Both module and file CLI forms must validate through the reservoir.
        from tests.scenarios.schema import Case, _read_yaml

        # Preserve user-specified GUI step shape, without synthesized None values.
        case = Case.model_validate(_read_yaml(args.case)).model_dump(mode="json", exclude_none=True)
        if args.spawn_fake:
            # The documented standalone invocation must run the checked-in cases too, so the
            # disposable backend boots with the same seed the scenario worker uses (#1293 F2).
            # A journey case declares its seed and its gateway need in its own setup block.
            from tests.scenarios import gui_gateway, gui_seed

            raw_setup = case.get("setup")
            setup = raw_setup if isinstance(raw_setup, dict) else {}
            script = (
                gui_seed.JOURNEY_SCRIPT if setup.get("seed") == "journey" else gui_seed.SEED_SCRIPT
            )
            spawn = (
                isolated_proxy_server(fake_script=script)
                if setup.get("gateway") is True
                else isolated_fake_server(fake_script=script)
            )
            with (
                spawn as origin,
                (
                    gui_gateway.stub_gateway() if setup.get("gateway") is True else _no_gateway()
                ) as gateway,
            ):
                result = run(
                    origin,
                    case,
                    args.out,
                    language=args.language,
                    executable_path=args.chromium,
                    deny_request_route=args.deny_request_route,
                    gateway=gateway,
                    strict_console=setup.get("strict_console") is True,
                )
        else:
            result = run(
                args.base_url,
                case,
                args.out,
                language=args.language,
                executable_path=args.chromium,
            )
    except Exception as exc:
        # A failed backend startup is a failed GUI case, never an absent result.
        args.out.mkdir(parents=True, exist_ok=True)
        result = {
            "status": "FAIL",
            "language": args.language,
            "error": f"{type(exc).__name__}: {exc}",
        }
        (args.out / "result.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
