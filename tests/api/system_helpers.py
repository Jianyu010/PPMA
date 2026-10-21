"""Shared plumbing for the ``--core v0`` system and rule tests (plan §11, spec §17).

Everything goes through the real HTTP API on a scripted ``FakeAgent``: ``v0_backend`` builds the
fake-profile app on ``--core v0`` and runs its lifespan; ``post``/``register``/``stream_until``
drive the contract; ``decide`` and ``jurisdiction`` build the fake answers of the two asks the
tests script most; ``state_of``/``ledger_of`` read the stores behind the app for assertions
that have no route (records, ``ppma.*`` ledger events that never reach ``/stream``).
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ppma.api.app import create_app
from ppma.api.auth import DevTokenAuth
from ppma.bootstrap import build
from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import Calibrator, FixedCalibrator
from ppma.core.commit import Committer
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.fake import block_value as _block
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.missions.sandbox import Sandbox
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import EventLedgerReader, StateReader
from ppma_contracts.envelope import Message
from ppma_contracts.explain import Explanation
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest, ToolDecl
from ppma_contracts.memory import MemoryView
from tests.api import helpers

AUTH = helpers.AUTH
JSON = helpers.JSON_HEADERS
SPACE = "s1"
SILENT_DECIDE: dict[str, Any] = {
    "review": "nothing to do",
    "commands": [],
    "dispatch": None,
    "plans": [],
    "unmet": [],
    "silence": "nothing worth doing",
}
"""A Commander answer that issues nothing."""

NO_VERBS: dict[str, Any] = {"apply": [], "deviations": []}
"""A jurisdiction answer that changes nothing."""


def utcnow() -> datetime:
    """The agent's clock."""
    return datetime.now(UTC)


# ------------------------------------------------------------------ reading requests
def external_ids(request: AskRequest) -> list[str]:
    """The entry ids on the request's ``SURFACE_EXTERNAL`` block."""
    return _ids_of(request, "SURFACE_EXTERNAL")


def internal_ids(request: AskRequest) -> list[str]:
    """The entry ids on the request's ``SURFACE_INTERNAL`` block."""
    return _ids_of(request, "SURFACE_INTERNAL")


def _ids_of(request: AskRequest, label: str) -> list[str]:
    value = _block(request, label)
    if isinstance(value, list):
        return [str(item.get("id")) for item in value if isinstance(item, dict)]
    content = next((b.content for b in request.context if b.label == label), "")
    ids: list[str] = []
    for line in content.splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{"):
            ids.append(str(json.loads(line).get("id")))
    return ids


def surface_entries(request: AskRequest, label: str = "SURFACE_EXTERNAL") -> list[dict[str, Any]]:
    """The entries a surface block shows now, as dicts, read as its prompt says (#677): a
    later line for an id replaces every earlier one, and ``left_surface`` removes it."""
    content = next((b.content for b in request.context if b.label == label), "")
    found: dict[str, dict[str, Any]] = {}
    for line in content.splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{"):
            entry = json.loads(line)
            if entry.get("left_surface"):
                found.pop(entry["id"], None)
            else:
                found[entry["id"]] = entry
    return list(found.values())


def block(request: AskRequest, label: str) -> Any:
    """The parsed JSON (or text) of the block labelled ``label``."""
    return _block(request, label)


def requests_for(agent: FakeAgent, task: str) -> list[AskRequest]:
    """Every request the agent received for ``task``."""
    return [request for request in agent.requests if request.task == task]


# ------------------------------------------------------------------ fake answers
def decide(
    commands: Sequence[Mapping[str, Any]] = (),
    *,
    review: str = "Something changed; here is what PPMA does.",
    dispatch: Mapping[str, Any] | None = None,
    plans: Sequence[Mapping[str, Any]] = (),
    unmet: Sequence[str] = (),
    silence: str | None = None,
) -> dict[str, Any]:
    """One ``command.decide`` answer in the prompts doc's shape (§5)."""
    return {
        "review": review,
        "commands": list(commands),
        "dispatch": dict(dispatch) if dispatch is not None else None,
        "plans": list(plans),
        "unmet": list(unmet),
        "silence": silence,
    }


def notify(
    about: Sequence[str],
    *,
    target: str = "notes",
    title: str = "Noted",
    body: str = "On record.",
    confidence: float = 0.9,
    expires_at: str | None = None,
) -> dict[str, Any]:
    """One ``ui.notify`` command of a Commander answer."""
    return {
        "target": target,
        "type": "ui.notify",
        "args": {"title": title, "body": body, "severity": "info"},
        "about": list(about),
        "confidence": confidence,
        "reason": "acknowledge",
        "expires_at": expires_at,
    }


def notify_in_view(request: AskRequest, **kwargs: Any) -> dict[str, Any]:
    """A ``ui.notify`` about the first entry the request shows (none when the surface is empty)."""
    return notify(external_ids(request)[:1], **kwargs)


def observe(
    record: int = 0,
    *,
    confidence: float = 0.8,
    reason: str = "new",
    **args: Any,
) -> dict[str, Any]:
    """One ``observe`` application (extra ``args`` pass through: ``until``, ``tier``, ...)."""
    return {
        "verb": "observe",
        "args": {"record": record, "confidence": confidence, **args},
        "reason": reason,
    }


def jurisdiction(*apply: Mapping[str, Any], deviations: Sequence[str] = ()) -> dict[str, Any]:
    """One jurisdiction answer (prompts doc §3)."""
    return {"apply": list(apply), "deviations": list(deviations)}


def intake(
    *records: Mapping[str, Any],
    apply: Sequence[Mapping[str, Any]] = (),
    deviations: Sequence[str] = (),
    other: Sequence[str] = (),
) -> dict[str, Any]:
    """One ``ingest.intake`` answer (prompts doc §2a): records and applications together."""
    return {
        "records": [dict(record) for record in records],
        "other_categories": list(other),
        "apply": list(apply),
        "deviations": list(deviations),
    }


def extract(*records: Mapping[str, Any]) -> dict[str, Any]:
    """One extract answer; each record needs ``category`` and ``text``."""
    return {"records": [dict(record) for record in records], "other_categories": []}


def record(
    text: str, *, category: str = "fact", asserted: bool = False, **data: Any
) -> dict[str, Any]:
    """One extract record."""
    return {"category": category, "text": text, "data": dict(data), "asserted": asserted}


def extract_title(request: AskRequest) -> dict[str, Any]:
    """An extract answer with one ``fact`` record whose text is the event payload's ``title``."""
    return extract(record(_title_text(request)))


def intake_title(request: AskRequest) -> dict[str, Any]:
    """An intake answer with one ``fact`` record whose text is the event payload's ``title``,
    observed once: the user-event counterpart of :func:`extract_title` (#858)."""
    return intake(record(_title_text(request)), apply=(observe(),))


def _title_text(request: AskRequest) -> str:
    """The ``title`` (else the type) of the request's ``EVENT`` block."""
    event = block(request, "EVENT")
    payload = event.get("payload", {}) if isinstance(event, dict) else {}
    title = payload.get("title") if isinstance(payload, dict) else None
    kind = event.get("type", "event") if isinstance(event, dict) else "event"
    return str(title or kind)


# ------------------------------------------------------------------ the app
@asynccontextmanager
async def v0_backend(tmp_path: Path, agent: FakeAgent) -> AsyncIterator[FastAPI]:
    """Build the default-path app (SQLite in a temp data dir) with ``agent``; run its lifespan."""
    app = build("default", data_dir=tmp_path / "data", agent_instance=agent)
    async with app.router.lifespan_context(app):
        yield app


@asynccontextmanager
async def v0_backend_tuned(
    tmp_path: Path,
    agent: FakeAgent,
    *,
    trim_threshold: int | None = None,
    calibrator: Calibrator | None = None,
) -> AsyncIterator[FastAPI]:
    """The same app, wired by hand so a facade knob (``trim_threshold``, the calibrator) can be set.

    Mirrors ``bootstrap._wire`` over in-memory stores.
    """
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state)
    kwargs: dict[str, Any] = {}
    if trim_threshold is not None:
        kwargs["trim_threshold"] = trim_threshold
    wired = wire_core(
        committer,
        state,
        ledger,
        agent,
        calibrator=calibrator if calibrator is not None else FixedCalibrator(),
        clock=utcnow,
        ids=_ulid,
        **kwargs,
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        wired.harness,
        Sandbox(tmp_path),
        clock=utcnow,
        state=state,
    )
    app = create_app(runtime, wired.views, wired.core, auth=DevTokenAuth())
    await runtime.start()
    try:
        yield app
    finally:
        await runtime.stop()


def _ulid() -> str:
    from ppma_contracts.ids import new_ulid

    return new_ulid()


def state_of(app: FastAPI) -> StateReader:
    """The state store behind the app (reads only)."""
    reader: StateReader = app.state.views._state
    return reader


def ledger_of(app: FastAPI) -> EventLedgerReader:
    """The event ledger behind the app (reads only)."""
    reader: EventLedgerReader = app.state.runtime.delivery._ledger
    return reader


async def ledger_messages(app: FastAPI, space: str = SPACE) -> list[Message]:
    """Every message recorded in ``space``, in ledger order."""
    ledger = ledger_of(app)
    found: list[Message] = []
    after = 0
    while True:
        page = await ledger.read(space, after=after, limit=200)
        if not page:
            return found
        found.extend(entry.message for entry in page)
        after = page[-1].seq


async def ledger_of_type(app: FastAPI, type_: str, space: str = SPACE) -> list[Message]:
    """The recorded messages of one type."""
    return [m for m in await ledger_messages(app, space) if m.type == type_]


async def records(app: FastAPI, prefix: str, space: str = SPACE) -> dict[str, dict[str, Any]]:
    """Logical records for behavior assertions, with cold history hydrated when requested.

    Storage-layout tests read the StateReader directly instead of this helper.
    """
    from ppma.core.history import inline_history

    state = state_of(app)
    if prefix in ("surface/entries/", "skeleton/nodes/"):
        snapshot = inline_history(await state.list(space))
        return {r.key: dict(r.value) for r in snapshot if r.key.startswith(prefix)}
    return {r.key: dict(r.value) for r in await state.list(space, prefix=prefix)}


async def work_settled(app: FastAPI, work_id: str, space: str = SPACE) -> dict[str, Any]:
    """The work record of ``work_id`` once a Commander decision has closed it (#377)."""

    async def settled() -> dict[str, Any] | None:
        record = (await records(app, "surface/work/", space)).get(f"surface/work/{work_id}")
        return record if record is not None and record["status"] == "settled" else None

    found: dict[str, Any] = await wait_for(settled)
    return found


def manifest(app: str = "notes", *tools: str) -> AppManifest:
    """A manifest declaring ``<app>.add_block`` plus any extra tool names."""
    names = (f"{app}.add_block", *tools)
    return AppManifest(
        app=app,
        version="1.0.0",
        display_name=app.title(),
        tools=tuple(
            ToolDecl(
                name=name,
                description=f"Tool {name}",
                input_schema={"type": "object"},
                effect="create",
                reversible=True,
            )
            for name in names
        ),
    )


async def register(app: FastAPI, manifest_: AppManifest) -> None:
    """``PUT /v0/apps/{app}/manifest``."""
    response = await helpers.request(
        app,
        "PUT",
        f"/v0/apps/{manifest_.app}/manifest",
        headers={**AUTH, **JSON},
        body=helpers.json_body(manifest_),
    )
    assert response.status == 200, response.body


async def post(app: FastAPI, *messages: Message, space: str = SPACE) -> None:
    """``POST /v0/spaces/{space}/messages`` with one batch."""
    response = await helpers.request(
        app,
        "POST",
        f"/v0/spaces/{space}/messages",
        headers={**AUTH, **JSON},
        body=helpers.json_body(MessageBatch(messages=list(messages))),
    )
    assert response.status == 202, response.body


def event(
    type_: str,
    *,
    app: str = "notes",
    payload: Mapping[str, Any] | None = None,
    causation_id: str | None = None,
    correlation_id: str | None = None,
    occurred_at: datetime | None = None,
    space: str = SPACE,
) -> Message:
    """An inbound app event for ``space``."""
    message = helpers.event(space, type_, app=app, payload=payload, causation_id=causation_id)
    update: dict[str, Any] = {}
    if correlation_id is not None:
        update["correlation_id"] = correlation_id
    if occurred_at is not None:
        update["occurred_at"] = occurred_at
    return message.model_copy(update=update) if update else message


def outcome(
    command: Message,
    *,
    status: str = "executed",
    result: Mapping[str, Any] | None = None,
    app: str = "notes",
) -> Message:
    """The ``command.outcome`` of ``command``."""
    payload: dict[str, Any] = {"status": status, "path": "auto"}
    if result is not None:
        payload["result"] = dict(result)
    return event("command.outcome", app=app, payload=payload, causation_id=command.id)


async def stream_until(
    app: FastAPI,
    predicate: Callable[[Message], bool],
    *,
    app_id: str = "notes",
    timeout: float = 10.0,
    space: str = SPACE,
) -> list[Message]:
    """Read ``/stream`` for ``app_id`` until ``predicate`` holds; every message seen so far."""
    _, _, events = await helpers.read_sse(
        app,
        "GET",
        f"/v0/spaces/{space}/stream?app={app_id}",
        headers=AUTH,
        predicate=lambda sse: (
            sse.event in ("command", "event") and predicate(Message.model_validate_json(sse.data))
        ),
        timeout=timeout,
    )
    return [Message.model_validate_json(sse.data) for sse in events if sse.data]


async def stream_commands(
    app: FastAPI, *, app_id: str = "notes", timeout: float = 1.5, space: str = SPACE
) -> list[Message]:
    """The commands on ``/stream`` for ``app_id`` within ``timeout`` (no predicate)."""
    try:
        seen = await stream_until(app, lambda m: False, app_id=app_id, timeout=timeout, space=space)
    except TimeoutError:
        return []
    return [m for m in seen if m.kind.value == "command"]


async def wait_for(
    condition: Callable[[], Any], *, timeout: float = 10.0, interval: float = 0.02
) -> Any:
    """Poll ``condition`` (sync or async) until it is truthy; its value, or ``TimeoutError``."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        value = condition()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        if loop.time() > deadline:
            raise TimeoutError("condition did not hold in time")
        await asyncio.sleep(interval)


async def about_me(app: FastAPI, space: str = SPACE) -> MemoryView | None:
    """``GET .../memory/views/about_me``, ``None`` when the space has no entries yet."""
    view = await helpers.request(
        app, "GET", f"/v0/spaces/{space}/memory/views/about_me", headers=AUTH
    )
    if view.status == 404:
        return None
    assert view.status == 200, view.body
    return MemoryView.model_validate_json(view.body)


async def about_me_texts(app: FastAPI, space: str = SPACE) -> list[str]:
    """The statement texts of ``about_me`` (empty when there is no view)."""
    view = await about_me(app, space)
    return [] if view is None else [s.text for s in view.statements]


async def explain(app: FastAPI, decision_id: str, space: str = SPACE) -> Explanation:
    """``GET .../decisions/{id}/explain``."""
    response = await helpers.request(
        app, "GET", f"/v0/spaces/{space}/decisions/{decision_id}/explain", headers=AUTH
    )
    assert response.status == 200, response.body
    return Explanation.model_validate_json(response.body)


async def failures(app: FastAPI, space: str = SPACE) -> list[dict[str, Any]]:
    """The NOOP failure decisions (``could not decide on ...``) recorded in ``space``."""
    found = []
    for value in (await records(app, "decisions/", space)).values():
        if str(value.get("rationale", "")).startswith("could not decide on"):
            found.append(value)
    return found
