"""Link a native App through the product's own flow and prove its fact lands (#1785, spec §7.2).

One attempt is one fresh PPMA on the default path (SQLite in a temporary data dir, strict auth,
the case's engine under a cap of the case's own ``budget.calls``), served on loopback, and one
``tests.native_app`` started the way ``make conformance-linking`` starts it
(``scripts.conformance_linking.start_native_app``). The ``link`` step is the owner's
``POST /_local/apps`` with the App's address, the route the GUI's *Link an app* uses; it counts
only once PPMA reports the App ``connected``. An ``event`` step is the App's own write route, so the
fact reaches PPMA through the link (App → Bridge → ``POST /v0/spaces/me/messages``), never posted
around it.

The case names the App by a handle (``native_app``); the stand-in's real id is the namespace of the
case's event types (``fake.note`` → ``fake``), because a manifest may only declare its own
namespace. The four §7.3 evidence files, and the flow policy PPMA publishes as ``flow.json`` when
it answers that route, are written before the receipt. ``log.txt`` ends with the
attempt's driver-side tail — its ERROR records, the stall it saw if any, and the settle barrier's
outcome — so ``tests/scenarios/case_checks.py`` can decide ``no_errors`` and ``settles`` from it
(#1287). When the evidence cannot be written, or the engine's call count cannot be read, the
receipt omits ``calls_used`` and the runner keeps the attempt BLOCKED: nothing was proven either
way.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import uvicorn

from ppma.bootstrap import build
from ppma.bootstrap.wiring import AGENTS
from scripts import conformance_linking
from tests.scenarios.schema import Case
from tests.soak import driver

SPACE = "me"
POLL_SECONDS = 0.1
STABLE_POLLS = 3
WAIT_SECONDS = 45.0
"""Ceiling of one wait (a link reaching ``connected``, a server starting), as the conformance."""
MARGIN_SECONDS = 20.0
"""Kept back from the case's budget for collecting evidence and stopping the servers."""
ASK_SECONDS = 120.0
"""The engine's default bound for one ask: a stall window shorter than it would call a slow model
a dead end (#564)."""
APP_ID = re.compile(r"^[a-z][a-z0-9]*$")
COUNT = re.compile(r"^(>=|<=|==|>|<)?(\d+)$")
SECRETS = ("PPMA_OWNER_TOKEN", "PPMA_LLM_API_KEY", "OPENAI_API_KEY", "PPMA_BRIDGE_TOKEN")
"""Never handed to the App: it pairs through the Bridge and holds no engine or owner key."""


def _contract(case: dict[str, Any]) -> tuple[Case, str]:
    """The checked case and the stand-in's app id, or ``ValueError`` for any other shape."""
    checked = Case.model_validate(case)
    apps = checked.setup.get("apps") if isinstance(checked.setup, dict) else None
    if (
        set(checked.setup) != {"apps"}
        or not isinstance(apps, list)
        or len(apps) != 1
        or not isinstance(apps[0], dict)
        or set(apps[0]) != {"id", "native"}
        or apps[0]["native"] is not True
        or not isinstance(apps[0]["id"], str)
    ):
        raise ValueError("a link case sets up exactly one native App")
    handle = apps[0]["id"]
    if not checked.steps or checked.steps[0] != {"link": {"app": handle}}:
        raise ValueError("a link case starts by linking its App")
    names: set[str] = set()
    for step in checked.steps[1:]:
        event = step.get("event")
        if set(step) != {"event"} or not isinstance(event, dict) or event.get("app") != handle:
            raise ValueError("after the link, a link case only sends its App's events")
        kind, payload = event.get("type"), event.get("payload")
        if (
            set(event) != {"app", "type", "payload"}
            or not isinstance(kind, str)
            or not kind.endswith(".note")
            or not isinstance(payload, dict)
            or set(payload) != {"text"}
            or not isinstance(payload["text"], str)
            or not payload["text"]
        ):
            raise ValueError("the native stand-in sends only <app>.note {text}")
        names.add(kind.removesuffix(".note"))
    if len(names) != 1 or not APP_ID.fullmatch(next(iter(names))):
        raise ValueError("a link case's events name one app namespace")
    if any(set(item) != {"ledger"} for item in checked.predicates):
        raise ValueError("a link case checks the ledger only")
    return checked, names.pop()


def _count(spec: dict[str, Any], entries: list[Any]) -> bool:
    """One ``ledger`` predicate ``{kind, type, count}`` against the entries seen."""
    match = COUNT.fullmatch(str(spec.get("count")))
    if set(spec) != {"kind", "type", "count"} or match is None:
        return False
    found = sum(
        1
        for row in entries
        if isinstance(row, dict)
        and row.get("kind") == spec["kind"]
        and row.get("type") == spec["type"]
    )
    want = int(match.group(2))
    return {
        ">=": found >= want,
        "<=": found <= want,
        ">": found > want,
        "<": found < want,
        "==": found == want,
        None: found == want,
    }[match.group(1)]


class _Server:
    """PPMA's app on a loopback port, in a thread, retried on a port lost to a race."""

    def __init__(self, app: Any) -> None:
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None
        for _ in range(conformance_linking.BIND_ATTEMPTS):
            port = conformance_linking.free_port()
            config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
            server = uvicorn.Server(config)
            thread = threading.Thread(target=server.run, name="ppma-scenario", daemon=True)
            thread.start()
            deadline = time.monotonic() + WAIT_SECONDS
            while time.monotonic() < deadline and thread.is_alive() and not server.started:
                time.sleep(POLL_SECONDS)
            if server.started:
                self.server, self.thread, self.url = server, thread, f"http://127.0.0.1:{port}"
                return
            server.should_exit = True
            thread.join(timeout=10)
        raise RuntimeError("PPMA did not serve on any free port")

    def stop(self) -> None:
        if self.server is not None and self.thread is not None:
            self.server.should_exit = True
            self.thread.join(timeout=30)


def _wait(probe: Any, deadline: float) -> bool:
    while time.monotonic() < deadline:
        if probe():
            return True
        time.sleep(POLL_SECONDS)
    return False


def _link(owner: httpx.Client, address: str, app_id: str, deadline: float) -> bool:
    """The owner links the App by its address; it counts once PPMA reports it ``connected``."""

    def offered() -> bool:
        listed = owner.get("/_local/apps/available")
        return listed.status_code == 200 and any(
            item.get("candidate_id") == app_id and item.get("kind") == "native"
            for item in listed.json()
        )

    def connected() -> bool:
        links = owner.get("/_local/apps")
        return links.status_code == 200 and any(
            link.get("app_id") == app_id and link.get("status") == "connected"
            for link in links.json()
        )

    if not _wait(offered, min(deadline, time.monotonic() + WAIT_SECONDS)):
        return False
    linked = owner.post("/_local/apps", json={"address": address})
    if linked.status_code != 201 or linked.json().get("kind") != "native":
        return False
    return _wait(connected, min(deadline, time.monotonic() + WAIT_SECONDS))


def _ledger(owner: httpx.Client) -> dict[str, Any]:
    response = owner.get(f"/_local/ledger?space={SPACE}&after=0&limit=10000")
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or not isinstance(body.get("entries"), list):
        raise ValueError("the ledger tap answered no entries")
    return body


def _status(owner: httpx.Client) -> dict[str, Any]:
    response = owner.get(f"/_local/status?space={SPACE}")
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("the status tap answered no object")
    return body


def _stall_seconds(deadline: float) -> float:
    """How long a wait may see no progress before it is a stall (#1287).

    The soak driver's floor is two asks plus a lane backoff (600 s at the 120 s default bound)
    because a night lasts hours; this barrier only has its case's own budget left, so the window is
    capped at half of that, and never below one ask's bound: one slow model call is not a dead end,
    and a barrier that cannot see a stall before its deadline records the deadline's give-up.
    """
    left = max(0.0, deadline - time.monotonic())
    return max(ASK_SECONDS, min(max(600.0, 2 * ASK_SECONDS + 120.0), left / 2))


def _settle(
    owner: httpx.Client, app_id: str, kind: str, deadline: float
) -> tuple[bool, list[dict[str, Any]]]:
    """Wait for the App's fact in the ledger, then for an idle PPMA whose ledger stopped growing.

    Returns whether the barrier settled before ``deadline`` and every stall it saw: no movement of
    the ledger head, the status head or the state for :func:`_stall_seconds` while PPMA was not
    idle. A stall is kept when progress resumes after it — ``checks.no_stall`` fails ``settles`` on
    any stall, so a wait that stalled and then recovered is still not settled evidence (#1287 F1).
    A wait that runs out of deadline without a stall is a give-up too; the caller records both as an
    unsettled barrier, never a settlement.
    """
    previous: Any = None
    stable = 0
    # The window is fixed when a no-progress stretch starts: recomputing it each poll would shrink
    # the threshold under the wait and trip it a third of the budget in (#1287 F2).
    window = _stall_seconds(deadline)
    since: float | None = None
    recorded = False
    last_marks: tuple[Any, ...] | None = None
    stalls: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        ledger = _ledger(owner)
        seen = any(
            row.get("type") == kind and row.get("source_app") == app_id
            for row in ledger["entries"]
            if isinstance(row, dict)
        )
        stable = stable + 1 if seen and ledger.get("head") == previous else 0
        previous = ledger.get("head")
        status = _status(owner)
        if stable >= STABLE_POLLS and status.get("state") == "idle":
            return True, stalls
        marks = (ledger.get("head"), status.get("head"), status.get("state"))
        now = time.monotonic()
        if marks != last_marks:
            last_marks, since, recorded = marks, now, False
        elif (
            since is not None
            and not recorded
            and status.get("state") != "idle"
            and now - since >= window
        ):
            recorded = True
            stalls.append(
                {
                    "phase": kind,
                    "state": status.get("state"),
                    "waiting_for": status.get("waiting_for"),
                    "current": status.get("current"),
                    "seconds": round(now - since, 1),
                }
            )
        time.sleep(POLL_SECONDS)
    return False, stalls


def _evidence(owner: httpx.Client) -> dict[str, Any] | None:
    """The attempt's reads (spec §7.2), or ``None`` when PPMA could not answer one of them."""
    try:
        feed = owner.get("/_local/feed")
        feed.raise_for_status()
        return {
            "ledger.json": _ledger(owner),
            "status.json": _status(owner),
            "feed.json": feed.json(),
        }
    except (httpx.HTTPError, ValueError):
        return None


def _flow(owner: httpx.Client) -> dict[str, Any] | None:
    """The flow policy PPMA publishes, or ``None`` when it answers none (ADR-0033).

    Optional evidence (#1287): §8.1's ``flow_policy`` needs this policy and the rule-13 holds
    ``status.json`` carries, so a miss leaves the name unverified instead of failing an attempt
    that otherwise linked and settled.
    """
    try:
        response = owner.get(f"/v0/spaces/{SPACE}/flow")
        if response.status_code != 200:
            return None
        policy = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    return policy if isinstance(policy, dict) and policy else None


def _attempt(
    checked: Case, app_id: str, context: dict[str, Any], root: Path, log: Any
) -> dict[str, Any]:
    backend, agent = context.get("backend"), context.get("agent")
    if backend == "fake" and agent != "fake":
        raise ValueError("the fake backend runs the fake agent")
    if agent not in AGENTS:
        raise ValueError("unknown agent")
    live = backend != "fake"
    budget = checked.budget.calls
    deadline = time.monotonic() + checked.budget.minutes * 60 - MARGIN_SECONDS
    owner_token = secrets.token_urlsafe(32)
    # The Bridge PPMA starts reads the discovery directory from the environment, and strict auth
    # reads the owner token there; both are restored once the attempt ends.
    with (
        driver.capture_errors() as captured,
        patch.dict(
            os.environ, {"PPMA_OWNER_TOKEN": owner_token, "PPMA_NATIVE_DIR": str(root / "native")}
        ),
    ):
        steps = _serve(checked, app_id, context, root, log, owner_token, deadline)
    return {**steps, "errors": list(captured.lines), "live": live, "budget": budget}


def _steps(
    checked: Case,
    app_id: str,
    root: Path,
    log: Any,
    owner: httpx.Client,
    deadline: float,
    steps: list[bool],
    settle: dict[str, Any],
) -> Any:
    """Start the App, link it, send its notes and settle; marks each step in ``steps``.

    Returns the App's process once started (the caller stops it), even when a later step raises.
    ``settle`` records the barrier's own outcome (:func:`_settle`), or stays empty when a step
    failed first and no barrier ever ran (#1287).
    """
    app_env = {key: value for key, value in os.environ.items() if key not in SECRETS}
    log.write(b"link: starting the native App\n")
    started = conformance_linking.start_native_app(app_env, root, log, 0, app_id=app_id)
    if started is None:
        raise RuntimeError("the native App did not serve")
    child, address = started
    try:
        steps[0] = _link(owner, address, app_id, deadline)
        log.write(f"link: {'connected' if steps[0] else 'refused or never connected'}\n".encode())
        with httpx.Client(trust_env=False, timeout=10) as client:
            for index, step in enumerate(checked.steps[1:], start=1):
                if not steps[index - 1]:
                    break
                sent = client.post(f"{address}/{app_id}/note", json=step["event"]["payload"])
                steps[index] = sent.status_code == 201
                log.write(f"event {index}: app answered {sent.status_code}\n".encode())
        if all(steps):
            settle["ran"] = True
            settle["settled"], settle["stalls"] = _settle(owner, app_id, f"{app_id}.note", deadline)
            log.write(f"link: settle {'reached' if settle['settled'] else 'gave up'}\n".encode())
    except BaseException:
        conformance_linking.stop(child)
        raise
    return child


def _serve(
    checked: Case,
    app_id: str,
    context: dict[str, Any],
    root: Path,
    log: Any,
    owner_token: str,
    deadline: float,
) -> dict[str, Any]:
    agent, live = str(context.get("agent")), context.get("backend") != "fake"
    model = context.get("model")
    app = build(
        "default",
        data_dir=root / "ppma",
        agent=agent,
        agent_model=str(model) if live and agent not in ("fake", "openai") else None,
        auth="strict",
        # The engine sees only the case's synthetic note (ADR-0033).
        agent_clear=("health", "financial", "personal"),
        max_calls=checked.budget.calls if live else None,
    )
    steps = [False] * len(checked.steps)
    settle: dict[str, Any] = {}
    server = _Server(app)
    child = None
    try:
        with httpx.Client(
            base_url=server.url,
            headers={"Authorization": f"Bearer {owner_token}"},
            trust_env=False,
            timeout=10,
        ) as owner:
            try:
                child = _steps(checked, app_id, root, log, owner, deadline, steps, settle)
            except (httpx.HTTPError, ValueError, RuntimeError) as error:
                # A step cut short is a failed step, not a crashed worker: the steps not reached
                # stay False, and the evidence (with the App's own output) is still read and kept.
                # Only the error's type is logged; its text may carry an address or a body.
                log.write(f"attempt stopped: {type(error).__name__}\n".encode())
                if all(steps):
                    # Every step answered but the settle was cut short: never a pass.
                    steps[-1] = False
            evidence = _evidence(owner)
            if evidence is not None and (policy := _flow(owner)) is not None:
                evidence["flow.json"] = policy
    finally:
        if child is not None:
            conformance_linking.stop(child)
        server.stop()
    return {"steps": steps, "evidence": evidence, "settle": settle}


def _tail(seen: dict[str, Any]) -> str:
    """The driver-side tail of ``log.txt``: the attempt's errors, stalls and settle outcome (#1287).

    ``tests/scenarios/case_checks.py`` decides ``no_errors`` and ``settles`` from the trailing
    ``unsettled: <n>`` line and the ``error:``/``stall:`` lines above it, so a barrier that ran is
    reported whole, and one that never ran (a step failed first) reports no settle outcome at all
    rather than a settlement it did not observe.
    """
    lines = [f"error: {line}" for line in seen.get("errors") or ()]
    settle = seen.get("settle")
    if not isinstance(settle, dict) or not settle.get("ran"):
        return "".join(f"{line}\n" for line in lines)
    for stall in settle.get("stalls") or ():
        lines.append(f"stall: {json.dumps(stall, sort_keys=True)}")
    lines.append(f"unsettled: {0 if settle.get('settled') else 1}")
    return "".join(f"{line}\n" for line in lines)


def _settled(seen: dict[str, Any]) -> bool:
    """Whether the attempt's settle barrier reached an idle, still PPMA and never stalled.

    ``case_checks`` decides §8.1 ``settles`` from the same log as "no barrier gave up *and* no
    stall", so a barrier that recovered from a stall is not a clean one here either: the receipt
    may not say the hard invariants held while the attempt's own evidence fails them (#1287 F6).
    """
    settle = seen.get("settle")
    return isinstance(settle, dict) and settle.get("settled") is True and not settle.get("stalls")


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Run one link case and return the receipt the runner validates (``runner._case_result``)."""
    checked, app_id = _contract(case)
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("a link case needs its attempt directory")
    output = Path(artifact_dir)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ppma-link-case-") as directory:
        root = Path(directory).resolve()
        log_path = root / "servers.log"
        with log_path.open("wb") as log:
            seen = _attempt(checked, app_id, context, root, log)
        evidence = seen["evidence"]
        if evidence is None:
            return _blocked(checked)
        try:
            for name in ("ledger.json", "status.json", "feed.json"):
                (output / name).write_text(json.dumps(evidence[name], indent=2), encoding="utf-8")
            if "flow.json" in evidence:
                (output / "flow.json").write_text(
                    json.dumps(evidence["flow.json"], indent=2), encoding="utf-8"
                )
            text = log_path.read_text(encoding="utf-8", errors="replace")
            tail = _tail(seen)
            if tail and text and not text.endswith("\n"):
                text += "\n"
            (output / "log.txt").write_text(text + tail, encoding="utf-8")
        except (OSError, TypeError, ValueError):
            return _blocked(checked)
    entries = evidence["ledger.json"]["entries"]
    predicates = [_count(item["ledger"], entries) for item in checked.predicates]
    if not seen["live"]:
        return {
            "steps": seen["steps"],
            "predicates": predicates,
            # A barrier that gave up never reached an idle, still PPMA: never a pass (§8.1).
            "hard_invariants": _settled(seen),
            "calls_used": 0,
        }
    cap = (evidence["status.json"].get("inference") or {}).get("cap") or {}
    sent, refused = cap.get("sent"), cap.get("refused")
    if type(sent) is not int or type(refused) is not int or cap.get("max_calls") != seen["budget"]:
        # The engine's own count is the only call count this attempt has; without it the cost
        # is unknown, and an unknown cost is never reported as a number.
        return _blocked(checked)
    return {
        "steps": seen["steps"],
        "predicates": predicates,
        # §8.1 `settles`: a barrier that gave up never reached an idle, still PPMA. A refused
        # ask is not a hard invariant here either: it is the case's own `budget.calls` ending
        # the attempt, which the runner fails as a sample (#1284).
        "hard_invariants": _settled(seen),
        "calls_used": sent,
        **({"failure_code": "model_call_refused"} if refused else {}),
    }


def _blocked(checked: Case) -> dict[str, Any]:
    """A receipt without ``calls_used``: the runner records the attempt BLOCKED."""
    return {
        "steps": [False] * len(checked.steps),
        "predicates": [False] * len(checked.predicates),
        "hard_invariants": False,
    }
