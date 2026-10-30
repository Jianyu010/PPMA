"""Rehearse a distilled case on the fake profile (#1291, spec §6).

A recording distils into a case whose steps are the owner's requests and the app events the run
saw. Replaying those steps against the in-process `fake` app proves the draft is executable with
zero model calls -- every step runs and every predicate evaluates -- so a draft cannot rot before
an author promotes it. It is deliberately not live evidence: the fake agent's answers are canned,
so `backends: [fake]` keeps a distilled case out of the live rows and a rehearsal can never stand
in for a real backend observation.

The one hard invariant a rehearsal can check is that it never left the app: any attempt to open a
connection fails the whole run rather than being retried. Every step posts into the owner space
`me`, because a manual trace is the owner's own run and a distilled case carries no other space.
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from unittest.mock import patch

from ppma.bootstrap import build
from ppma_contracts.ids import ULID_PATTERN
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers

SPACE = "me"
SETTLE_SECONDS = 20.0
POLL_SECONDS = 0.05
# Consecutive polls whose ledger head must match before a settle counts (#1291 F1).
STABLE_POLLS = 3
COUNT = re.compile(r"^(>=|<=|==|>|<)?(\d+)$")
COMPARE: dict[str | None, Callable[[int, int], bool]] = {
    ">=": lambda found, want: found >= want,
    "<=": lambda found, want: found <= want,
    ">": lambda found, want: found > want,
    "<": lambda found, want: found < want,
    "==": lambda found, want: found == want,
    None: lambda found, want: found == want,
}


class NetworkAttempt(RuntimeError):
    """A step tried to open a connection; a rehearsal must stay inside the app."""


def _refuse(*_: Any, **__: Any) -> Any:
    raise NetworkAttempt("the fake-profile rehearsal may not open a connection")


def _json(response: Any) -> dict[str, Any]:
    body = json.loads(response.body)
    if not isinstance(body, dict):
        raise ValueError("the local route did not answer with an object")
    return body


async def _head(app: Any, after: int = 0) -> dict[str, Any]:
    response = await helpers.request(
        app,
        "GET",
        f"/_local/ledger?space={SPACE}&after={after}&limit=10000",
        headers=helpers.AUTH,
    )
    return _json(response)


async def _state(app: Any) -> Any:
    """The space's state as `/_local/status` reports it, verbatim."""
    response = await helpers.request(
        app, "GET", f"/_local/status?space={SPACE}", headers=helpers.AUTH
    )
    return _json(response).get("state")


async def _settled(app: Any) -> bool:
    """Wait until the app is idle *and* its ledger has stopped growing (spec §5.3, #1291 F1).

    `wait: settled` is the soak's barrier, and idle alone is only half of it: the message route
    answers 202 before the worker picks the message up, so the first `idle` read can precede the
    step's own entries and a predicate would then see an empty ledger. The head therefore has to
    stand still for `STABLE_POLLS` polls as well. A ledger that never stops growing exhausts the
    deadline and reports `False` -- never a settlement that did not happen.
    """
    deadline = time.monotonic() + SETTLE_SECONDS
    previous: int | None = None
    stable = 0
    while time.monotonic() < deadline:
        head = (await _head(app)).get("head")
        if type(head) is not int or head < 0:
            return False
        stable = stable + 1 if head == previous else 0
        previous = head
        if stable >= STABLE_POLLS and await _state(app) == "idle":
            return True
        await asyncio.sleep(POLL_SECONDS)
    return False


def pinned_fields(value: dict[str, Any]) -> dict[str, Any]:
    """The optional ``id``/``occurred_at`` an ``event`` step pins, validated.

    A case pins them to prove idempotency and time integrity (#2047): the same id posted
    twice is recorded once, and a late or out-of-order event keeps its own time instead of
    the arrival time. Malformed pins are a case error, never silently dropped.
    """
    pinned: dict[str, Any] = {}
    if "id" in value:
        message_id = value["id"]
        if not isinstance(message_id, str) or re.fullmatch(ULID_PATTERN, message_id) is None:
            raise ValueError("event id must be a ULID")
        pinned["id"] = message_id
    if "occurred_at" in value:
        raw = value["occurred_at"]
        if not isinstance(raw, str):
            raise ValueError("event occurred_at must be an ISO 8601 string")
        try:
            at = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError("event occurred_at must be an ISO 8601 string") from exc
        if at.tzinfo is None:
            raise ValueError("event occurred_at must carry a timezone")
        pinned["occurred_at"] = at
    return pinned


def _message(step: dict[str, Any]) -> Any | None:
    """The one message a replayable step posts; ``None`` for a step this profile cannot replay."""
    kind, value = next(iter(step.items()))
    if kind == "request" and isinstance(value, str) and value.strip():
        return helpers.event(SPACE, "user.request", payload={"text": value.strip()})
    if kind == "event" and isinstance(value, dict) and isinstance(value.get("type"), str):
        payload = value.get("payload")
        source = value.get("app")
        return helpers.event(
            SPACE,
            value["type"],
            app=source if isinstance(source, str) else "notes",
            payload=payload if isinstance(payload, dict) else {},
            **pinned_fields(value),
        )
    return None


def _count(spec: Any, found: int) -> bool:
    """One ``ledger`` predicate's ``{kind, type, count}`` against the entries seen."""
    if not isinstance(spec, dict) or set(spec) != {"kind", "type", "count"}:
        return False
    if not all(isinstance(spec[key], str) for key in ("kind", "type", "count")):
        return False
    match = COUNT.fullmatch(spec["count"])
    if match is None:
        return False
    return COMPARE[match.group(1)](found, int(match.group(2)))


async def _rehearse(case: dict[str, Any]) -> dict[str, Any]:
    steps = case.get("steps")
    predicates = case.get("predicates")
    if not isinstance(steps, list) or not isinstance(predicates, list):
        raise ValueError("the case has no steps or predicates")
    app = build("fake")
    run: list[bool] = [False] * len(steps)
    async with app.router.lifespan_context(app):
        baseline = (await _head(app)).get("head")
        if type(baseline) is not int or baseline < 0:
            raise ValueError("the ledger tap reported no usable head")
        start = baseline
        for index, step in enumerate(steps):
            if not isinstance(step, dict) or len(step) != 1:
                continue
            kind, value = next(iter(step.items()))
            if kind == "wait" and value == "settled":
                run[index] = await _settled(app)
                continue
            message = _message(step)
            if message is None:
                continue
            response = await helpers.request(
                app,
                "POST",
                f"/v0/spaces/{SPACE}/messages",
                headers={**helpers.AUTH, **helpers.JSON_HEADERS},
                body=helpers.json_body(MessageBatch(messages=[message])),
            )
            run[index] = response.status == 202
            if not run[index]:
                break
            await _settled(app)
        entries = (await _head(app, start)).get("entries")
        seen = entries if isinstance(entries, list) else []
        checked = [
            _count(
                item.get("ledger"),
                sum(
                    1
                    for row in seen
                    if isinstance(row, dict)
                    and row.get("kind") == item["ledger"].get("kind")
                    and row.get("type") == item["ledger"].get("type")
                ),
            )
            if isinstance(item, dict) and isinstance(item.get("ledger"), dict)
            else False
            for item in predicates
        ]
    return {"steps": run, "predicates": checked, "calls_used": 0}


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Rehearse one case on the fake profile and return the receipt the runner validates."""
    if context.get("backend") != "fake":
        raise ValueError("a rehearse-only entrypoint runs on the fake profile alone")
    for step in case.get("steps") or []:
        if not isinstance(step, dict) or len(step) != 1:
            continue
        kind, value = next(iter(step.items()))
        if kind != "event" or not isinstance(value, dict):
            continue
        try:
            pinned_fields(value)
        except ValueError as exc:
            return {"blocked": str(exc), "calls_used": 0}
    receipt = {
        "steps": [False] * len(case.get("steps") or []),
        "predicates": [False] * len(case.get("predicates") or []),
        "hard_invariants": False,
        "calls_used": 0,
    }
    # Build the loop before the socket patches: Windows implements the event loop's self-pipe
    # with `socket.socketpair()`, which calls `connect()` on a loopback socket, so the guard
    # would refuse the loop itself and no step would ever run.
    loop = asyncio.new_event_loop()
    try:
        with (
            patch.object(socket.socket, "connect", _refuse),
            patch.object(socket, "create_connection", _refuse),
        ):
            receipt.update(loop.run_until_complete(_rehearse(case)))
        receipt["hard_invariants"] = True
    except NetworkAttempt:
        # Leave every step and predicate False: an attempted connection is not a pass.
        pass
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()
    return receipt
