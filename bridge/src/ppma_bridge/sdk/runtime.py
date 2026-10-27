"""``AppRuntime``: turn a manifest plus tool handlers into a correct contract app.

The runtime names no app. It is the shared engine every suite app (and the mega-entrance) builds
on: it registers the manifest, streams commands, applies the app-side execution policy, shows
pending confirmations to the app UI, executes each command at most once, and reports exactly one
durable ``command.outcome`` per command. The behaviour follows AGENTS.md §6 and ARCHITECTURE.md §2
("one command, end to end").
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import httpx
import jsonschema
from pydantic import ValidationError

from ppma_bridge.client import ContractClient
from ppma_bridge.client.client import InvalidStreamFrame
from ppma_bridge.sdk.calls import Handler, LocalHandler, Refused, ToolCall
from ppma_bridge.sdk.clock import Clock, SystemClock
from ppma_bridge.sdk.decisions import Decision, DecisionAction
from ppma_bridge.sdk.ids import IdSource
from ppma_bridge.sdk.imports import ImportItem, ImportSession
from ppma_bridge.sdk.resources import match_uri_template
from ppma_bridge.sdk.store import CommandRecord, CommandState, Store
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.manifest import (
    AppManifest,
    PolicyEntry,
    ToolDecl,
    ToolEffect,
    apply_learned_threshold,
    should_auto_execute,
)
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    IMPORT_FINISHED,
    IMPORT_STARTED,
    POLICY_SET_THRESHOLD,
    RESOURCES_READ,
    STANDARD_TYPES,
    CommandOutcomePayload,
    Direction,
    OutcomePath,
    OutcomeStatus,
    PolicySetThresholdArgs,
    ResourcesReadArgs,
    ResourcesReadResult,
    UiAskResult,
)

LOG = logging.getLogger("ppma_bridge.sdk")

type ResourceReader = Callable[[str], Awaitable[Any]]
"""A ``resources.read`` reader: takes the URI, returns inline content (see :meth:`resource`)."""

type ReconcileHandler = Callable[[Message], Awaitable[CommandOutcomePayload]]
"""Recovery hook for an interrupted effect outside the SDK store: reconciles with the world."""

type NewInstallHandler = Callable[[sqlite3.Connection], None]
"""Reset app-owned sensing state inside the SDK store's install-switch transaction (#554)."""

INITIAL_BACKOFF = 0.5
MAX_BACKOFF = 30.0
OUTBOX_BATCH_SIZE = 100
"""The north MessageBatch limit; every delivery pass is bounded by its starting sequence."""
OUTBOX_POLL = 1.0
EXPIRY_POLL = 1.0
EXPIRED_ON_ARRIVAL = "expired before it could be shown or executed"
INTERRUPTED_DETAIL = "interrupted; needs reconciliation"
INTERRUPTED_LOCAL_DETAIL = "interrupted before commit; no effect applied"


@dataclass(frozen=True)
class Confirmation:
    """An asked command awaiting the app UI's answer (``pending_confirmations``)."""

    command_id: str
    tool: str
    args: dict[str, Any]
    rationale: str | None
    expires_at: datetime | None
    decision_id: str | None = None
    """The issuing decision, so a UI can offer "Why?" (``explain``, #621)."""
    space: str | None = None
    occurred_at: datetime | None = None
    """When PPMA issued the command, so a list of confirmations can be ordered (#1650)."""


@dataclass(frozen=True)
class Question:
    """A ``ui.ask`` question waiting for the user (``pending_questions``).

    Unlike a :class:`Confirmation`, a question is not an approval of an effect: the user's answer
    *is* the result (AGENTS.md glossary). It also carries the issuing ``decision_id`` so a UI can
    offer "Why?" (``explain``).
    """

    command_id: str
    tool: str
    args: dict[str, Any]
    rationale: str | None
    expires_at: datetime | None
    decision_id: str | None
    space: str | None = None


class _Kind(StrEnum):
    """What a command type resolves to."""

    APP = "app"
    STANDARD = "standard"
    QUESTION = "question"
    READ = "read"
    POLICY = "policy"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class _Handler:
    """A registered handler and whether it is a local (transactional, sync) handler."""

    fn: Handler | LocalHandler
    local: bool


class _CommandAlreadyResolved(Exception):
    """Raised inside a local transaction to roll back when the command is no longer ``started``."""


class AppRuntime:
    """A generic contract-app engine bound to one space, one app id."""

    def __init__(
        self,
        manifest: AppManifest,
        client: ContractClient,
        store_path: Path,
        clock: Clock | None = None,
        *,
        can_ask: bool = True,
    ) -> None:
        self._can_ask = can_ask
        self._manifest = manifest
        self._client = client
        self._clock: Clock = clock or SystemClock()
        self._space = client.space
        self._store = Store(store_path)
        self._ids = IdSource(manifest.app, start=self._store.id_counter(manifest.app))
        self._tools: dict[str, _Handler] = {}
        self._standards: dict[str, _Handler] = {}
        self._questions: set[str] = set()
        self._resources: list[tuple[str, ResourceReader]] = []
        self._reconciles: dict[str, ReconcileHandler] = {}
        self._on_new_install: NewInstallHandler | None = None
        self._outbox_wake = asyncio.Event()
        self._delivery_lock = asyncio.Lock()
        self._store.seed_policy(PolicyEntry.from_tool(tool) for tool in manifest.tools)

    @property
    def manifest(self) -> AppManifest:
        """The manifest this runtime registers: the app's, listing the ``ui.*`` commands it has
        a handler for (``ui_commands``) unless the app listed them itself (#738)."""
        if self._manifest.ui_commands is not None:
            return self._manifest
        handled = {*self._standards, *self._questions}
        ui = tuple(sorted(name for name in handled if name.startswith("ui.")))
        return self._manifest.model_copy(update={"ui_commands": ui})

    def on_new_install(self, handler: NewInstallHandler) -> NewInstallHandler:
        """Register a synchronous reset for a move to another linked PPMA installation.

        The callback receives the SDK's open SQLite transaction. It should reset the app's
        imported/sensing tables using that connection, without committing or starting tasks.
        Raising aborts both the reset and the new install identity. Called before the newly
        paired runtime starts, not on first link, same-URL reconnect or process restart.
        """
        if self._on_new_install is not None:
            raise ValueError("on_new_install handler already registered")
        self._on_new_install = handler
        return handler

    def prepare_install(self, ppma_url: str) -> bool:
        """Complete the install switch under one SDK transaction (#554)."""
        return self._store.prepare_install(self._space, ppma_url, self._on_new_install)

    # ---------------------------------------------------------------- registration

    def tool(self, name: str) -> Callable[[Handler], Handler]:
        """Register an async handler for a manifest tool with effect ``none`` or ``external``, or
        a ``create``/``update``/``delete``/``send`` effect that happens outside the SDK store
        (a provider API, EventKit, GitHub, a mail server) when a :meth:`reconcile` hook for the
        tool is registered first (a send cannot be taken back, so recovery must learn whether
        it went out before anything is retried, #1033):
        the effect cannot commit with its outcome, so recovery — after a crash, or when the
        handler raises mid-effect — verifies it through that hook instead of assuming nothing
        was applied (#551). A ``Refused`` stays ``rejected``: it is the handler's assertion
        that no effect was applied. An effect inside the SDK store must use :meth:`local_tool`
        so it commits with its outcome.
        """
        tool = self._manifest.tool(name)
        if tool is None:
            raise ValueError(f"tool {name!r} is not declared in the {self._manifest.app} manifest")
        if (
            tool.effect not in (ToolEffect.NONE, ToolEffect.EXTERNAL)
            and name not in self._reconciles
        ):
            if tool.effect is ToolEffect.SEND:
                raise ValueError(
                    f"tool {name!r} has effect 'send'; register reconcile({name!r}) before tool() "
                    "so recovery can tell whether an interrupted send went out"
                )
            raise ValueError(
                f"tool {name!r} has effect {tool.effect.value!r}; use local_tool() to commit the "
                f"effect with its outcome in the SDK store, or register reconcile({name!r}) "
                "before tool() when the effect lives outside it"
            )

        def decorator(handler: Handler) -> Handler:
            self._tools[name] = _Handler(handler, local=False)
            return handler

        return decorator

    def local_tool(self, name: str) -> Callable[[LocalHandler], LocalHandler]:
        """Register a sync handler for a local effect or an opt-in standard command.

        Allowed for manifest tools whose effect is ``create``/``update``/``delete`` and for the
        standard PPMA-to-app commands :meth:`standard` accepts (e.g. ``ui.notify``); the handler
        runs synchronously inside one transaction with its terminal outcome, else ``ValueError``.
        """
        tool = self._manifest.tool(name)
        if tool is not None:
            if tool.effect not in (ToolEffect.CREATE, ToolEffect.UPDATE, ToolEffect.DELETE):
                raise ValueError(
                    f"tool {name!r} has effect {tool.effect.value!r}; use tool() for "
                    "none/external/send effects"
                )

            def register_manifest(handler: LocalHandler) -> LocalHandler:
                self._tools[name] = _Handler(handler, local=True)
                return handler

            return register_manifest

        self._require_standard_command(name)

        def register_standard(handler: LocalHandler) -> LocalHandler:
            self._standards[name] = _Handler(handler, local=True)
            return handler

        return register_standard

    def standard(self, name: str) -> Callable[[Handler], Handler]:
        """Register an async handler for an opt-in standard command (e.g. ``ui.notify``)."""
        self._require_standard_command(name)

        def decorator(handler: Handler) -> Handler:
            self._standards[name] = _Handler(handler, local=False)
            return handler

        return decorator

    def _require_standard_command(self, name: str) -> None:
        """Reject a name that is not a PPMA-to-app standard command the app may handle."""
        entry = STANDARD_TYPES.get(name)
        if entry is None or entry.kind is not Kind.COMMAND:
            raise ValueError(f"{name!r} is not a standard command")
        if entry.direction is not Direction.PPMA_TO_APP:
            raise ValueError(f"{name!r} is not a PPMA-to-app command")
        if name in (RESOURCES_READ, POLICY_SET_THRESHOLD):
            raise ValueError(f"{name!r} is handled by the runtime and cannot be overridden")

    def question(self, name: str) -> Callable[[Handler], Handler]:
        """Register a standard question command (``ui.ask``) whose answer waits for the user.

        A question never executes on arrival: it is claimed ``new → asking`` and listed by
        :meth:`pending_questions` until the app UI answers it (:meth:`answer`) or dismisses it
        (:meth:`dismiss_question`), or its deadline passes (:meth:`_sweep_expired`). It is not a
        confirmation of an effect—the user's answer is the outcome ``result``. The returned
        decorator accepts (and discards) a handler so the call reads like :meth:`standard`; a
        question needs no execution handler.
        """
        self._require_standard_command(name)
        self._questions.add(name)

        def decorator(handler: Handler) -> Handler:
            return handler

        return decorator

    def resource(self, uri_template: str) -> Callable[[ResourceReader], ResourceReader]:
        """Register a ``resources.read`` reader for a ``{app}://`` URI template.

        The reader returns inline content: a :class:`ResourcesReadResult`, a ``str``, ``bytes``
        (base64-encoded), or a mapping that validates as a ``ResourcesReadResult``.
        """

        def decorator(reader: ResourceReader) -> ResourceReader:
            self._resources.append((uri_template, reader))
            return reader

        return decorator

    def reconcile(self, name: str) -> Callable[[ReconcileHandler], ReconcileHandler]:
        """Register a recovery hook for a tool whose effect happens outside the SDK store.

        Recovery never re-runs an interrupted handler — one cut off by a crash, or one that
        raised mid-effect: it calls the hook with the command as it was executed — a modify
        claims its edited args with the command, so they survive the crash — and records the
        outcome the hook returns on the path the command took, keeping the handler's own
        failure in the detail when the hook cannot confirm the effect. A ``Refused`` is not
        an interruption: it asserts no effect was applied, so it is reported ``rejected``
        without the hook. Register it before :meth:`tool` for a ``create``/``update``/``delete``
        or ``send`` effect — :meth:`tool` accepts such an effect only with a hook (#551, #1033);
        an ``external`` tool may register one at any time. The name must be a declared tool,
        and not one whose effect is ``none``: a read applies no effect outside the SDK store,
        so there is nothing to reconcile.
        """
        tool = self._manifest.tool(name)
        if tool is None:
            raise ValueError(f"tool {name!r} is not declared in the {self._manifest.app} manifest")
        if tool.effect is ToolEffect.NONE:
            raise ValueError(
                f"tool {name!r} has effect 'none'; there is no effect to reconcile outside "
                "the SDK store"
            )

        def decorator(handler: ReconcileHandler) -> ReconcileHandler:
            self._reconciles[name] = handler
            return handler

        return decorator

    # ---------------------------------------------------------------- events

    def queue_event(
        self,
        conn: sqlite3.Connection,
        type_: str,
        payload: dict[str, Any],
        resources: Sequence[str | ResourceRef] | None = None,
        *,
        occurred_at: datetime | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
        causation_id: str | None = None,
    ) -> Message:
        """Validate an event and enqueue it in the runtime outbox on ``conn``.

        ``occurred_at`` preserves the observation time on historical imports; the ULID and
        outbox enqueue time still use the current clock. ``correlation_id`` groups a chain
        (an import session's id on its ``import.*`` messages).

        Builds the envelope with one ULID and writes it through the caller's open transaction, so
        a state change and its event commit together. The outbox loop delivers it with that same
        id until a POST succeeds; a retry never mints a second id (events dedupe on ``id``).
        Raises ``ValueError`` for an undeclared event type and ``jsonschema.ValidationError`` for
        a payload that violates the declared ``payload_schema`` (AGENTS.md §6.5).
        """
        message = self._build_event(
            type_,
            payload,
            resources,
            occurred_at=occurred_at,
            correlation_id=correlation_id,
            message_id=message_id,
            causation_id=causation_id,
        )
        self._store.enqueue_message(conn, message.id, message.space, message.model_dump_json())
        return message

    async def emit(
        self,
        type_: str,
        payload: dict[str, Any],
        resources: Sequence[str | ResourceRef] | None = None,
        *,
        occurred_at: datetime | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
        causation_id: str | None = None,
    ) -> Message:
        """Validate an event, queue it in its own transaction, wake the outbox and return it.

        The outbox loop delivers the queued envelope (with its one stable ``id``); the caller does
        not wait for the POST. Raises ``ValueError`` for an undeclared event type and
        ``jsonschema.ValidationError`` for a payload that violates the declared ``payload_schema``.
        """
        with self._store.transaction() as conn:
            message = self.queue_event(
                conn,
                type_,
                payload,
                resources,
                occurred_at=occurred_at,
                correlation_id=correlation_id,
                message_id=message_id,
                causation_id=causation_id,
            )
        self._wake_outbox()
        return message

    def queue_import(
        self,
        conn: sqlite3.Connection,
        source: str,
        items: Sequence[ImportItem],
        *,
        import_id: str | None = None,
    ) -> ImportSession:
        """Queue a complete import inside the caller's transaction, with original item times.

        Use runtime.transaction(), with no await in the block, to commit a connector's cursor
        with the session. A savepoint prevents partial markers even if the caller catches a
        validation/enqueue error and commits other work. Delivery reuses the queued envelopes.
        """
        if not conn.in_transaction:
            raise RuntimeError("queue_import requires an open runtime transaction")
        conn.execute("SAVEPOINT ppma_import_session")
        try:
            identifier = import_id if import_id is not None else self.new_id()
            messages = [
                self._build_event(
                    IMPORT_STARTED,
                    {"import_id": identifier, "source": source, "expected": len(items)},
                    None,
                    correlation_id=identifier,
                )
            ]
            for item in items:
                if item.type in (IMPORT_STARTED, IMPORT_FINISHED):
                    raise ValueError("an import item cannot contain a session marker")
                messages.append(
                    self._build_event(
                        item.type,
                        item.payload,
                        item.resources,
                        occurred_at=item.occurred_at,
                        correlation_id=identifier,
                        causation_id=item.causation_id,
                    )
                )
            messages.append(
                self._build_event(
                    IMPORT_FINISHED,
                    {"import_id": identifier, "count": len(items)},
                    None,
                    correlation_id=identifier,
                )
            )
            for message in messages:
                self._store.enqueue_message(
                    conn, message.id, message.space, message.model_dump_json()
                )
            conn.execute("RELEASE SAVEPOINT ppma_import_session")
        except BaseException:
            conn.execute("ROLLBACK TO SAVEPOINT ppma_import_session")
            conn.execute("RELEASE SAVEPOINT ppma_import_session")
            raise
        return ImportSession(identifier, tuple(messages))

    async def emit_import(
        self,
        source: str,
        items: Sequence[ImportItem],
        *,
        import_id: str | None = None,
    ) -> ImportSession:
        """Commit the entire session to the outbox, then wake delivery; no network await."""
        with self._store.transaction() as conn:
            session = self.queue_import(conn, source, items, import_id=import_id)
        self._wake_outbox()
        return session

    def _build_event(
        self,
        type_: str,
        payload: dict[str, Any],
        resources: Sequence[str | ResourceRef] | None = None,
        *,
        occurred_at: datetime | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
        causation_id: str | None = None,
    ) -> Message:
        """Validate ``payload`` and build the event envelope with a ULID.

        A type declared in the manifest validates against its ``payload_schema``. A reserved
        app-to-PPMA standard type (e.g. ``user.correction``) validates against that type's payload
        model instead: the manifest cannot declare it, because ``AppManifest`` confines an app's
        events to its own namespace. A PPMA-to-app standard type is rejected: apps report facts,
        they never post a message PPMA is supposed to send (invariant 4).
        """
        declared = next((event for event in self._manifest.emits if event.type == type_), None)
        if declared is not None:
            jsonschema.validate(instance=payload, schema=declared.payload_schema)
        else:
            self._validate_standard_event(type_, payload)
        now = self._clock.now()
        return Message(
            id=message_id if message_id is not None else self.new_id(now),
            kind=Kind.EVENT,
            type=type_,
            space=self._space,
            source=Source(app=self._manifest.app, app_version=self._manifest.version),
            occurred_at=occurred_at if occurred_at is not None else now,
            correlation_id=correlation_id,
            causation_id=causation_id,
            payload=payload,
            resources=[_as_resource_ref(item) for item in (resources or [])],
        )

    def _validate_standard_event(self, type_: str, payload: dict[str, Any]) -> None:
        """Validate a reserved app-to-PPMA standard event; reject anything else.

        Raises ``ValueError`` for a type the manifest does not declare and that is not a
        registered app-to-PPMA standard event, and ``pydantic.ValidationError`` for a payload the
        standard type's model rejects.
        """
        entry = STANDARD_TYPES.get(type_)
        if entry is None or entry.kind is not Kind.EVENT:
            raise ValueError(
                f"event {type_!r} is not declared in the {self._manifest.app} manifest"
            )
        if entry.direction is not Direction.APP_TO_PPMA:
            raise ValueError(
                f"event {type_!r} is a {entry.direction.value} standard type; apps cannot emit it"
            )
        if type_ == COMMAND_OUTCOME:
            # Outcomes go through the runtime's own reporter, which guarantees one per command.
            raise ValueError("command.outcome is reported by the runtime, not queued by an app")
        entry.payload_model.model_validate(payload)

    # ---------------------------------------------------------------- ask path

    def pending_confirmations(self) -> list[Confirmation]:
        """Return the asked commands awaiting a decision from the app UI.

        Questions (:meth:`pending_questions`) are not confirmations and are excluded: they do not
        gate an effect, they wait for an answer.
        """
        confirmations: list[Confirmation] = []
        for record in self._store.commands_in_state(CommandState.ASKING):
            if record.type in self._questions:
                continue
            command = Message.model_validate_json(record.command_json)
            confirmations.append(
                Confirmation(
                    command_id=command.id,
                    tool=command.type,
                    args=dict(command.payload),
                    rationale=command.rationale,
                    expires_at=command.expires_at,
                    decision_id=command.decision_id,
                    space=command.space,
                    occurred_at=command.occurred_at,
                )
            )
        return confirmations

    def pending_questions(self) -> list[Question]:
        """Return the ``ui.ask`` questions waiting for the user, oldest first."""
        questions: list[Question] = []
        for record in self._store.commands_in_state(CommandState.ASKING):
            if record.type not in self._questions:
                continue
            command = Message.model_validate_json(record.command_json)
            questions.append(
                Question(
                    command_id=command.id,
                    tool=command.type,
                    args=dict(command.payload),
                    rationale=command.rationale,
                    expires_at=command.expires_at,
                    decision_id=command.decision_id,
                    space=command.space,
                )
            )
        return questions

    async def answer(self, command_id: str, result: dict[str, Any] | UiAskResult) -> OutcomeStatus:
        """Answer a pending question: claims ``asking → started`` and records the answer.

        ``result`` is validated against ``UiAskResult`` before the command is claimed, so a
        malformed answer leaves the question pending. The one terminal outcome is ``executed``
        with ``path: asked`` and ``result`` = the answer; a question answered only after its
        deadline is ``expired``/``asked`` (ignored), mirroring :meth:`confirm`. Returns the status
        recorded, so a UI can show an answer that arrived too late as expired.
        """
        record = self._store.get_command(self._space, command_id)
        if record is None or record.state is not CommandState.ASKING:
            raise KeyError(f"no pending question {command_id!r}")
        command = Message.model_validate_json(record.command_json)
        validated = (
            result if isinstance(result, UiAskResult) else UiAskResult.model_validate(result)
        )
        if not self._store.claim(
            self._space,
            command_id,
            CommandState.ASKING,
            CommandState.STARTED,
            path=OutcomePath.ASKED.value,
        ):
            raise KeyError(f"no pending question {command_id!r}")
        if self._expired(command):
            await self._finish(command, _payload(OutcomeStatus.EXPIRED, OutcomePath.ASKED))
            return OutcomeStatus.EXPIRED
        await self._finish(
            command,
            _payload(
                OutcomeStatus.EXECUTED,
                OutcomePath.ASKED,
                result=validated.model_dump(mode="json"),
            ),
        )
        return OutcomeStatus.EXECUTED

    async def dismiss_question(self, command_id: str) -> OutcomeStatus:
        """Dismiss a question: ``dismissed``/``asked`` (or ``expired`` past its deadline)."""
        record = self._store.get_command(self._space, command_id)
        if record is None or record.state is not CommandState.ASKING:
            raise KeyError(f"no pending question {command_id!r}")
        command = Message.model_validate_json(record.command_json)
        if not self._store.claim(
            self._space,
            command_id,
            CommandState.ASKING,
            CommandState.STARTED,
            path=OutcomePath.ASKED.value,
        ):
            raise KeyError(f"no pending question {command_id!r}")
        if self._expired(command):
            await self._finish(command, _payload(OutcomeStatus.EXPIRED, OutcomePath.ASKED))
            return OutcomeStatus.EXPIRED
        await self._finish(command, _payload(OutcomeStatus.DISMISSED, OutcomePath.ASKED))
        return OutcomeStatus.DISMISSED

    async def confirm(self, command_id: str, decision: Decision) -> None:
        """Answer an asked command; rechecks ``expires_at`` before executing (AGENTS.md §6.5).

        A ``modify`` decision validates the edited args before claiming the command: invalid args
        raise (and the command stays ``asking`` so the UI can show the error) rather than rejecting
        it, because ``rejected`` means the user said no.
        """
        record = self._store.get_command(self._space, command_id)
        if record is None or record.state is not CommandState.ASKING:
            raise KeyError(f"no pending confirmation {command_id!r}")
        command = Message.model_validate_json(record.command_json)
        kind, handler, tool = self._resolve(command.type)
        modified_args: dict[str, Any] = {}
        if decision.action is DecisionAction.MODIFY:
            modified_args = self._validate_edited_args(command, kind, tool, decision.args or {})
        if not self._store.claim(
            self._space,
            command_id,
            CommandState.ASKING,
            CommandState.STARTED,
            executed_args=(
                json.dumps(modified_args) if decision.action is DecisionAction.MODIFY else None
            ),
            path=OutcomePath.ASKED.value,
        ):
            raise KeyError(f"no pending confirmation {command_id!r}")
        if self._expired(command):
            await self._finish(command, _payload(OutcomeStatus.EXPIRED, OutcomePath.ASKED))
            return
        if decision.action is DecisionAction.REJECT:
            await self._finish(command, _payload(OutcomeStatus.REJECTED, OutcomePath.ASKED))
            return
        if decision.action is DecisionAction.DISMISS:
            await self._finish(command, _payload(OutcomeStatus.DISMISSED, OutcomePath.ASKED))
            return
        if kind not in (_Kind.APP, _Kind.STANDARD) or handler is None:
            await self._finish(
                command,
                _payload(
                    OutcomeStatus.REJECTED,
                    OutcomePath.ASKED,
                    detail=f"unsupported command type {command.type!r}",
                ),
            )
            return
        if decision.action is DecisionAction.MODIFY:
            await self._execute(
                command,
                handler,
                args=modified_args,
                status=OutcomeStatus.MODIFIED,
                path=OutcomePath.ASKED,
                modified_args=modified_args,
            )
        else:
            _, args = self._validate_args(command, kind, tool)
            await self._execute(
                command,
                handler,
                args=args,
                status=OutcomeStatus.EXECUTED,
                path=OutcomePath.ASKED,
            )

    # ---------------------------------------------------------------- engine steps

    async def _register(self) -> None:
        """Register the manifest, waiting for PPMA if it is not up yet.

        An app may start before PPMA (``ppma-suite`` and PPMA are started separately), so a
        connection error or a 5xx backs off and retries; a 4xx (a rejected manifest, a bad token)
        is the app's own fault and is raised.
        """
        backoff = INITIAL_BACKOFF
        while True:
            try:
                await self._client.register_manifest(self.manifest)
                return
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500:
                    raise
                LOG.warning("manifest not registered (%s); retrying in %.1fs", exc, backoff)
            except httpx.TransportError as exc:
                LOG.warning("PPMA not reachable (%s); retrying in %.1fs", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF)

    async def _recover(self) -> None:
        """Resolve commands left ``started`` by a crash: never re-run, report or reconcile."""
        if not self._can_ask:
            for record in self._store.commands_in_state(CommandState.ASKING):
                if record.space != self._space:
                    continue
                command = Message.model_validate_json(record.command_json)
                payload = (
                    _payload(OutcomeStatus.EXPIRED, OutcomePath.ASKED)
                    if self._expired(command)
                    else _payload(
                        OutcomeStatus.REJECTED,
                        OutcomePath.AUTO,
                        detail=self._unanswerable_detail(command.type),
                    )
                )
                await self._finish(command, payload, expected=CommandState.ASKING)
        for record in self._store.commands_in_state(CommandState.STARTED):
            if record.space != self._space:
                continue
            command = Message.model_validate_json(record.command_json)
            # The claim stored the route the command took — accept and modify alike (#551);
            # only a row from before #551 recomputes it, from a policy that may have
            # changed across the restart.
            path = _recorded_path(record) or self._route(command, self._manifest.tool(command.type))
            if self._is_local(command.type):
                # The effect committed with its outcome or not at all: a rolled-back transaction
                # guarantees no local effect was applied.
                await self._finish(
                    command,
                    _payload(OutcomeStatus.FAILED, path, detail=INTERRUPTED_LOCAL_DETAIL),
                )
                continue
            hook = self._reconciles.get(command.type)
            if hook is None:
                await self._finish(
                    command, _payload(OutcomeStatus.FAILED, path, detail=INTERRUPTED_DETAIL)
                )
                continue
            # A modify claimed with edited args crashed mid-effect: reconcile what was
            # actually written, and let the outcome carry the edit, exactly as a live
            # failure would (#551). An edit to empty args is still the executed write.
            edited = _edited_args(record)
            executed = (
                command.model_copy(update={"payload": edited}) if edited is not None else command
            )
            try:
                payload = await hook(executed)
            except Exception as exc:
                payload = _payload(
                    OutcomeStatus.FAILED,
                    path,
                    detail=f"reconcile failed: {type(exc).__name__}: {exc}",
                )
            await self._finish(command, _routed(payload, path, edited))

    async def deliver_outbox(self) -> int:
        """Deliver this space's starting snapshot in ordered batches of at most 100.

        Stop on the first failed POST; all of its envelopes retain their original ids. A lost
        response may replay a batch, so receiver deduplication remains required. Concurrent
        flushes and the background loop share one lock: a later batch cannot overtake a retry.
        Events queued during a POST belong to the next pass, keeping this pass finite.
        """
        async with self._delivery_lock:
            through = self._store.outbox_head(self._space)
            delivered = 0
            while rows := self._store.pending_messages(
                space=self._space, limit=OUTBOX_BATCH_SIZE, through_seq=through
            ):
                try:
                    messages = [Message.model_validate_json(row[3]) for row in rows]
                    await self._client.post_events(messages)
                except Exception:
                    LOG.warning("outbox batch at message %s not delivered; will retry", rows[0][1])
                    break
                self._store.delete_messages(row[0] for row in rows)
                delivered += len(rows)
            return delivered

    async def flush(self) -> dict[str, int]:
        """Deliver the outbox now and report what the director needs to call this app settled.

        ``pending`` is what is still undelivered after the pass (0 means PPMA acknowledged every
        message this app held). ``received`` counts every command this app has taken in, and
        ``unfinished`` those it has not answered yet and is not waiting on a person for: a
        director compares ``received`` with what PPMA says it issued, so a command still on
        the wire is not mistaken for silence. Asks whose deadline the app clock has passed are
        expired first, so the outcome is posted by this call, not by the next wall-clock poll.
        """
        await self._sweep_expired()
        delivered = await self.deliver_outbox()
        # Only this runtime's space: PPMA counts what it issued into the same space.
        states = {
            state: [r for r in self._store.commands_in_state(state) if r.space == self._space]
            for state in CommandState
        }
        return {
            "delivered": delivered,
            "pending": sum(1 for row in self._store.pending_messages() if row[2] == self._space),
            "received": sum(len(records) for records in states.values()),
            "unfinished": len(states[CommandState.NEW]) + len(states[CommandState.STARTED]),
        }

    async def _sweep_expired(self) -> None:
        """Turn unanswered asks whose deadline passed into ``expired`` (``path: asked``)."""
        now = self._clock.now()
        for record in self._store.commands_in_state(CommandState.ASKING):
            if record.space != self._space:
                continue
            command = Message.model_validate_json(record.command_json)
            if command.expires_at is not None and now >= command.expires_at:
                await self._finish(
                    command,
                    _payload(OutcomeStatus.EXPIRED, OutcomePath.ASKED),
                    expected=CommandState.ASKING,
                )

    async def _handle_command(self, command: Message) -> None:
        """Process one inbound command: dedupe, validate, route, execute or ask, report once."""
        if not command.is_command:
            return
        space = command.space
        inserted = self._store.insert_command_if_absent(
            space,
            command.id,
            command.type,
            CommandState.NEW,
            command.model_dump_json(),
            command.expires_at.isoformat() if command.expires_at is not None else None,
        )
        record = self._store.get_command(space, command.id)
        if record is None:  # pragma: no cover - defensive; we just inserted it
            return
        if not inserted and record.state is not CommandState.NEW:
            await self._replay(record)
            return
        kind, handler, tool = self._resolve(command.type)
        invalid, args = self._validate_args(command, kind, tool)
        if kind is _Kind.QUESTION:
            # A question always waits for the user; policy does not auto-answer it.
            asks = invalid is None and not self._expired(command)
        else:
            asks = (
                kind in (_Kind.APP, _Kind.STANDARD)
                and invalid is None
                and not self._expired(command)
            )
            asks = asks and self._route(command, tool) is OutcomePath.ASKED
        target = CommandState.ASKING if asks and self._can_ask else CommandState.STARTED
        if not self._store.claim(
            space,
            command.id,
            CommandState.NEW,
            target,
            path=OutcomePath.AUTO.value if target is CommandState.STARTED else None,
        ):
            return  # another path already took this command
        if invalid is not None:
            # Args are checked before the ask/auto decision: a malformed command is never shown.
            await self._finish(
                command,
                _payload(
                    OutcomeStatus.REJECTED,
                    OutcomePath.AUTO,
                    detail=f"invalid args: {invalid}",
                ),
            )
            return
        if asks:
            if not self._can_ask:
                await self._finish(
                    command,
                    _payload(
                        OutcomeStatus.REJECTED,
                        OutcomePath.AUTO,
                        detail=self._unanswerable_detail(command.type),
                    ),
                )
                return
            return  # now a pending confirmation; the app UI answers it via confirm()
        if kind in (_Kind.UNKNOWN, _Kind.UNSUPPORTED):
            await self._finish(
                command,
                _payload(
                    OutcomeStatus.REJECTED,
                    OutcomePath.AUTO,
                    detail=f"unsupported command type {command.type!r}",
                ),
            )
            return
        if self._expired(command):
            # Never shown to the user, so never `asked`: `expired` + `asked` means "ignored".
            await self._finish(
                command,
                _payload(OutcomeStatus.EXPIRED, OutcomePath.AUTO, detail=EXPIRED_ON_ARRIVAL),
            )
            return
        if kind is _Kind.READ:
            await self._execute_read(command)
            return
        if kind is _Kind.POLICY:
            await self._execute_policy(command)
            return
        assert handler is not None  # app/standard kinds always carry a handler
        await self._execute(
            command,
            handler,
            args=args,
            status=OutcomeStatus.EXECUTED,
            path=OutcomePath.AUTO,
        )

    async def run(self) -> None:
        """Register, recover, then run the stream, outbox and expiry loops until cancelled."""
        await self._register()
        await self._recover()
        tasks = [
            asyncio.create_task(self._stream_loop(), name="suite-runtime-stream"),
            asyncio.create_task(self._outbox_loop(), name="suite-runtime-outbox"),
            asyncio.create_task(self._expiry_loop(), name="suite-runtime-expiry"),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def replace_client(self, client: ContractClient) -> None:
        """Replace transport after its run task stopped; preserve the same app and space."""
        if client.app != self._manifest.app or client.space != self._space:
            raise ValueError("a paired client must keep the app identity and space")
        self._client = client

    def replace_manifest(self, manifest: AppManifest) -> None:
        """Adopt a new declaration of the same app while it runs (#1702).

        An app whose tools describe what it was configured with (the Obsidian write tools name
        the selected vaults) changes its manifest when that configuration changes. The new
        manifest routes and validates commands from now on and seeds policy for any new tool;
        it reaches PPMA through :meth:`register` or the next start.
        """
        if manifest.app != self._manifest.app:
            raise ValueError("a replacement manifest must keep the app identity")
        self._manifest = manifest
        self._store.seed_policy(PolicyEntry.from_tool(tool) for tool in manifest.tools)

    async def register(self) -> None:
        """Send the current manifest to PPMA once; a failure is the caller's to handle."""
        await self._client.register_manifest(self.manifest)

    def close(self) -> None:
        """Close the durable store. The injected client is the caller's to close."""
        self._store.close()

    def known_command(self, command_id: str) -> Message | None:
        """The own command whose provider effect an App is reconciling or correlating."""
        record = self._store.get_command(self._space, command_id)
        return Message.model_validate_json(record.command_json) if record is not None else None

    def recorded_outcome(self, command_id: str) -> Message | None:
        """The persisted terminal outcome, including its stable id, or None while unresolved."""
        record = self._store.get_command(self._space, command_id)
        if record is None or record.outcome_json is None:
            return None
        return Message.model_validate_json(record.outcome_json)

    def record_handled(self, conn: sqlite3.Connection, outcome: Message) -> bool:
        """Record a command an earlier version of this app handled, with its saved outcome.

        For an app migrating its own pre-SDK state (#1725): the at-most-once store starts empty,
        so without this a command the earlier version ran, but whose outcome never reached PPMA,
        would run again when PPMA redelivers it. Runs inside the caller's :meth:`transaction`.
        The command (``outcome.causation_id``) is recorded terminal with ``outcome``, so a
        redelivery re-posts that outcome, same id, and runs nothing. The command itself is gone,
        so its row holds a stand-in naming it. Nothing is queued: an unsent outcome is the
        caller's to queue again. Returns ``False``, writing nothing, when the command is already
        known; raises ``ValueError`` unless ``outcome`` is this app's ``command.outcome`` in this
        runtime's space, naming its command.
        """
        if outcome.type != COMMAND_OUTCOME or outcome.causation_id is None:
            raise ValueError("record_handled takes a command.outcome with its causation_id")
        if outcome.source.app != self._manifest.app:
            raise ValueError(
                f"outcome is from {outcome.source.app!r}, not the {self._manifest.app} app"
            )
        if outcome.space != self._space:
            raise ValueError(f"outcome is in space {outcome.space!r}, not {self._space!r}")
        command_id = outcome.causation_id
        stand_in = Message(
            id=command_id,
            kind=Kind.COMMAND,
            type=f"{self._manifest.app}.migrated_command",
            space=self._space,
            source=Source(app="ppma", app_version="0"),
            target=self._manifest.app,
            occurred_at=outcome.occurred_at,
            expires_at=outcome.occurred_at + timedelta(seconds=1),
            confidence=0.0,
            rationale="Handled by an earlier version of this app.",
            decision_id=command_id,
            payload={},
        )
        assert stand_in.expires_at is not None
        return self._store.insert_terminal_if_absent(
            conn,
            self._space,
            command_id,
            stand_in.type,
            stand_in.model_dump_json(),
            stand_in.expires_at.isoformat(),
            outcome.id,
            outcome.model_dump_json(),
        )

    def new_id(self, now: datetime | None = None) -> str:
        """Mint a deterministic ULID from this app's id source (``ppma_bridge.sdk.ids``).

        The runtime mints its own message and outcome ids from the same source; apps call this for
        every domain id they mint (blocks, meals, sessions, vitals, weights, mails, goals, ...),
        passing their app clock's ``now`` so ids sort by sim time. Two fresh runtimes fed the same
        world actions at the same clock therefore mint identical ids (ARCHITECTURE.md §9).
        """
        if now is None:
            now = self._clock.now()
        identifier = self._ids.new_id(now)
        self._store.set_id_counter(self._manifest.app, self._ids.counter)
        return identifier

    def transaction(self) -> AbstractContextManager[sqlite3.Connection]:
        """Open the runtime's sqlite transaction, yielding the connection.

        Lets an app create its own tables and write its own (non-command) state in the runtime's
        file, and lets a local handler's effect commit with its outcome. App tables must not be
        named ``commands``, ``policy``, ``outbox`` or ``kv``; prefix them with the app id. Inside
        the block use ``execute``, never ``executescript`` or ``commit``, and never ``await``: the
        runtime shares this connection, so any write it makes meanwhile would join (and commit)
        the open transaction.
        """
        return self._store.transaction()

    # ---------------------------------------------------------------- internals

    async def _replay(self, record: CommandRecord) -> None:
        if record.state is CommandState.TERMINAL:
            assert record.outcome_id is not None
            assert record.outcome_json is not None
            self._store.requeue_message(record.outcome_id, record.space, record.outcome_json)
            self._wake_outbox()
        # asking / started: a pending command resumes its existing processing; never start twice.

    def _resolve(self, type_: str) -> tuple[_Kind, _Handler | None, ToolDecl | None]:
        if type_ in self._tools:
            return _Kind.APP, self._tools[type_], self._manifest.tool(type_)
        if type_ in self._standards:
            return _Kind.STANDARD, self._standards[type_], None
        if type_ in self._questions:
            return _Kind.QUESTION, None, None
        if type_ == RESOURCES_READ:
            return _Kind.READ, None, None
        if type_ == POLICY_SET_THRESHOLD:
            return _Kind.POLICY, None, None
        entry = STANDARD_TYPES.get(type_)
        if (
            entry is not None
            and entry.kind is Kind.COMMAND
            and entry.direction is Direction.PPMA_TO_APP
        ):
            return _Kind.UNSUPPORTED, None, None
        return _Kind.UNKNOWN, None, None

    def _is_local(self, type_: str) -> bool:
        """Whether ``type_`` is handled by a local (transactional) handler.

        Only a registered handler can promise the store's transaction: with no handler left
        (an app change), a create/update/delete effect may as well live outside the SDK store
        (#551), so recovery stays conservative and asks for reconciliation instead of claiming
        a rollback that may never have happened.
        """
        registered = self._tools.get(type_) or self._standards.get(type_)
        return registered is not None and registered.local

    def _validate_args(
        self, command: Message, kind: _Kind, tool: ToolDecl | None
    ) -> tuple[str | None, dict[str, Any]]:
        """Validate a command's args before routing; return ``(error, args_to_execute)``.

        App-tool args are checked against the tool's ``input_schema`` and standard-command args
        against their payload model. ``error`` is the first line of the failure, or ``None``.
        """
        if kind is _Kind.APP and tool is not None:
            try:
                jsonschema.validate(instance=command.payload, schema=tool.input_schema)
            except jsonschema.ValidationError as exc:
                return _first_line(exc), dict(command.payload)
            return None, dict(command.payload)
        if kind in (_Kind.STANDARD, _Kind.QUESTION):
            try:
                model = STANDARD_TYPES[command.type].payload_model.model_validate(command.payload)
            except ValidationError as exc:
                return _first_line(exc), dict(command.payload)
            return None, model.model_dump(mode="json")
        return None, dict(command.payload)

    def _validate_edited_args(
        self,
        command: Message,
        kind: _Kind,
        tool: ToolDecl | None,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """Validate user-edited args before claiming a modify; raise on invalid, return the args.

        App-tool edits raise ``jsonschema.ValidationError``; standard-command edits raise
        ``ValueError`` (via the payload model).
        """
        if kind is _Kind.APP and tool is not None:
            jsonschema.validate(instance=args, schema=tool.input_schema)
            return dict(args)
        if kind is _Kind.STANDARD:
            model = STANDARD_TYPES[command.type].payload_model.model_validate(args)
            return model.model_dump(mode="json")
        return dict(args)

    def _expired(self, command: Message) -> bool:
        return command.expires_at is not None and self._clock.now() >= command.expires_at

    def _unanswerable_detail(self, command_type: str) -> str:
        """Explain why a headless runtime cannot route an interactive request."""
        if command_type in self._questions:
            return "question requires the user, but this app cannot ask"
        return "confirmation required, but this app cannot ask the user"

    def _route(self, command: Message, tool: ToolDecl | None) -> OutcomePath:
        """The path this command is routed down: ``auto`` iff the policy auto-executes it."""
        if tool is None:
            return OutcomePath.AUTO
        entry = self._store.get_policy(tool.name) or PolicyEntry.from_tool(tool)
        if command.confidence is None:
            # ADR-0045 point 4: a hand-built command with no confidence fails safe. Reading the
            # absence as 0.0 would auto-run it on a threshold-0 (`Just do it`) row. A `none` tool
            # always runs, so its missing confidence decides nothing. `==`, like
            # `should_auto_execute`: a wire-form string effect still reads as `none`.
            return OutcomePath.AUTO if tool.effect == ToolEffect.NONE else OutcomePath.ASKED
        auto = should_auto_execute(command.confidence, entry, tool)
        return OutcomePath.AUTO if auto else OutcomePath.ASKED

    async def _execute(
        self,
        command: Message,
        handler: _Handler,
        *,
        args: dict[str, Any],
        status: OutcomeStatus,
        path: OutcomePath,
        modified_args: dict[str, Any] | None = None,
    ) -> None:
        """Run a handler and record its outcome; local effects commit with the outcome."""
        call = ToolCall(
            command_id=command.id,
            tool=command.type,
            args=args,
            decision_id=command.decision_id,
        )
        if handler.local:
            await self._execute_local(
                command,
                cast(LocalHandler, handler.fn),
                call=call,
                status=status,
                path=path,
                modified_args=modified_args,
            )
            return
        await self._execute_async(
            command,
            cast(Handler, handler.fn),
            call=call,
            status=status,
            path=path,
            modified_args=modified_args,
        )

    async def _execute_async(
        self,
        command: Message,
        handler: Handler,
        *,
        call: ToolCall,
        status: OutcomeStatus,
        path: OutcomePath,
        modified_args: dict[str, Any] | None = None,
    ) -> None:
        try:
            result = await handler(call)
        except Refused as exc:
            await self._finish(command, _refusal_payload(path, exc.reason))
            return
        except Exception as exc:
            hook = self._reconciles.get(command.type)
            if hook is not None:
                # The handler stopped mid-effect, so its effect state is unknown — the write
                # may have applied outside the SDK store before it raised. Ask the world
                # through the hook, exactly as crash recovery would (#551), with the command
                # as it was executed: the handler wrote the user's edited args, and those
                # are what the hook must check the upstream record against.
                executed = command.model_copy(update={"payload": call.args})
                try:
                    payload = await hook(executed)
                except Exception as hook_exc:
                    LOG.warning("reconcile after handler failure failed: %s", hook_exc)
                else:
                    await self._finish(
                        command, _routed(_explained(payload, exc), path, modified_args)
                    )
                    return
            await self._finish(
                command,
                _payload(OutcomeStatus.FAILED, path, detail=f"{type(exc).__name__}: {exc}"),
            )
            return
        await self._finish(
            command,
            _payload(status, path, result=result, modified_args=modified_args),
        )

    async def _execute_local(
        self,
        command: Message,
        handler: LocalHandler,
        *,
        call: ToolCall,
        status: OutcomeStatus,
        path: OutcomePath,
        modified_args: dict[str, Any] | None = None,
    ) -> None:
        """Run a local effect and its terminal write in one transaction (ARCHITECTURE.md §2)."""
        try:
            with self._store.transaction() as conn:
                result = handler(call, conn)
                outcome = self._outcome(
                    command, _payload(status, path, result=result, modified_args=modified_args)
                )
                written = self._store.write_terminal(
                    conn,
                    command.space,
                    command.id,
                    outcome.id,
                    outcome.model_dump_json(),
                    CommandState.STARTED,
                )
                if not written:
                    # Some other path already made this command terminal; drop the effect.
                    raise _CommandAlreadyResolved(command.id)
        except _CommandAlreadyResolved:
            return
        except Refused as exc:
            # Roll back the local effect before writing a rejected terminal outcome.
            await self._finish(command, _refusal_payload(path, exc.reason))
            return
        except Exception as exc:
            # The transaction rolled back; record the failure in a fresh transaction.
            await self._finish(
                command,
                _payload(OutcomeStatus.FAILED, path, detail=f"{type(exc).__name__}: {exc}"),
            )
            return
        self._wake_outbox()

    async def _execute_read(self, command: Message) -> None:
        try:
            args = ResourcesReadArgs.model_validate(command.payload)
        except ValidationError:
            await self._finish(
                command,
                _payload(OutcomeStatus.REJECTED, OutcomePath.AUTO, detail="invalid args"),
            )
            return
        for template, reader in self._resources:
            if match_uri_template(template, args.uri) is None:
                continue
            try:
                content = await reader(args.uri)
                result = _read_result(content)
            except Exception as exc:
                await self._finish(
                    command,
                    _payload(
                        OutcomeStatus.FAILED,
                        OutcomePath.AUTO,
                        detail=f"{type(exc).__name__}: {exc}",
                    ),
                )
                return
            await self._finish(
                command,
                _payload(
                    OutcomeStatus.EXECUTED, OutcomePath.AUTO, result=result.model_dump(mode="json")
                ),
            )
            return
        await self._finish(
            command,
            _payload(
                OutcomeStatus.REJECTED, OutcomePath.AUTO, detail=f"no reader for {args.uri!r}"
            ),
        )

    async def _execute_policy(self, command: Message) -> None:
        try:
            args = PolicySetThresholdArgs.model_validate(command.payload)
        except ValidationError:
            await self._finish(
                command,
                _payload(OutcomeStatus.REJECTED, OutcomePath.AUTO, detail="invalid args"),
            )
            return
        entry = self._store.get_policy(args.tool)
        if entry is None:
            await self._finish(
                command,
                _payload(
                    OutcomeStatus.REJECTED, OutcomePath.AUTO, detail=f"unknown tool {args.tool!r}"
                ),
            )
            return
        if entry.pinned:
            await self._finish(
                command,
                _payload(
                    OutcomeStatus.REJECTED,
                    OutcomePath.AUTO,
                    detail="entry is pinned; PPMA may not change it",
                ),
            )
            return
        learned = apply_learned_threshold(entry, args.threshold, args.always_ask)
        self._store.upsert_policy(learned)
        await self._finish(
            command,
            _payload(
                OutcomeStatus.EXECUTED,
                OutcomePath.AUTO,
                result={
                    "tool": learned.tool,
                    "threshold": learned.threshold,
                    "always_ask": learned.always_ask,
                    "origin": learned.origin.value,
                },
            ),
        )

    def _outcome(self, command: Message, payload: CommandOutcomePayload) -> Message:
        """Build the ``command.outcome`` envelope for ``command`` carrying ``payload``."""
        now = self._clock.now()
        return Message(
            id=self.new_id(now),
            kind=Kind.EVENT,
            type=COMMAND_OUTCOME,
            space=command.space,
            source=Source(app=self._manifest.app, app_version=self._manifest.version),
            occurred_at=now,
            causation_id=command.id,
            payload=payload.model_dump(mode="json"),
        )

    async def _finish(
        self,
        command: Message,
        payload: CommandOutcomePayload,
        *,
        expected: CommandState = CommandState.STARTED,
    ) -> None:
        """Record the one terminal outcome; a no-op if another path already finished it."""
        outcome = self._outcome(command, payload)
        if self._store.record_terminal(
            command.space, command.id, outcome.id, outcome.model_dump_json(), expected
        ):
            self._wake_outbox()

    def _wake_outbox(self) -> None:
        self._outbox_wake.set()

    async def _stream_loop(self) -> None:
        backoff = INITIAL_BACKOFF
        while True:
            last = self._store.get_last_event_id(self._space)
            try:
                async for frame in self._client._stream_frames_with_invalid(last_event_id=last):
                    if isinstance(frame, InvalidStreamFrame) and frame.id is None:
                        # Without an SSE id no durable checkpoint is possible.
                        # Retain reconnect backoff instead of resetting it.
                        LOG.warning("invalid stream frame lacks SSE id; cannot checkpoint")
                    else:
                        backoff = INITIAL_BACKOFF
                    if not isinstance(frame, InvalidStreamFrame):
                        await self._handle_command(frame.message)
                    if frame.id is not None:
                        self._store.set_last_event_id(self._space, frame.id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOG.warning("stream error: %s; reconnecting in %.1fs", exc, backoff)
            else:
                LOG.info("stream closed; reconnecting in %.1fs", backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF)

    async def _outbox_loop(self) -> None:
        while True:
            self._outbox_wake.clear()
            await self.deliver_outbox()
            with suppress(TimeoutError):
                await asyncio.wait_for(self._outbox_wake.wait(), timeout=OUTBOX_POLL)

    async def _expiry_loop(self) -> None:
        while True:
            await asyncio.sleep(EXPIRY_POLL)
            await self._sweep_expired()


def _refusal_payload(path: OutcomePath, reason: str) -> CommandOutcomePayload:
    """Keep a handler refusal distinct from a user declining an asked confirmation."""
    if path is OutcomePath.ASKED:
        return _payload(OutcomeStatus.FAILED, path, detail=f"handler refused: {reason}")
    return _payload(OutcomeStatus.REJECTED, path, detail=reason)


def _explained(payload: CommandOutcomePayload, exc: Exception) -> CommandOutcomePayload:
    """Keep the handler's failure visible when its hook cannot confirm the effect.

    A hook reports only what it can see — the write is not upstream; the handler's
    exception is why the command stopped, and an operator reading the outcome needs both
    to tell a pre-effect failure from an unverifiable write.
    """
    if payload.status is OutcomeStatus.EXECUTED:
        return payload
    error = f"{type(exc).__name__}: {exc}"
    detail = f"{payload.detail}; handler: {error}" if payload.detail else f"handler: {error}"
    return payload.model_copy(update={"detail": detail})


def _routed(
    payload: CommandOutcomePayload, path: OutcomePath, modified_args: dict[str, Any] | None
) -> CommandOutcomePayload:
    """Record a hook's verdict on the path the command took, with the args the user edited.

    A reconcile hook reports the effect's state; only the runtime knows how the command was
    routed and which args were executed. A hook-verified effect of edited args is
    ``modified`` — docs/contract.md §4 lets ``modified_args`` ride only on that status.
    """
    status = (
        OutcomeStatus.MODIFIED
        if modified_args is not None and payload.status is OutcomeStatus.EXECUTED
        else payload.status
    )
    return _payload(
        status,
        path,
        result=payload.result,
        detail=payload.detail,
        modified_args=modified_args if status is OutcomeStatus.MODIFIED else None,
    )


def _recorded_path(record: CommandRecord) -> OutcomePath | None:
    """The route the command took, as claimed with it (#551).

    Recovery is robust to a malformed row — bit-rot or a future writer — because one
    bad row must not stop the whole loop: the route is recomputed instead.
    """
    if record.path is None:
        return None
    try:
        return OutcomePath(record.path)
    except ValueError:
        LOG.warning(
            "command %s has malformed path %r; recomputing the route",
            record.command_id,
            record.path,
        )
        return None


def _edited_args(record: CommandRecord) -> dict[str, Any] | None:
    """The args a confirmed modify executed, as claimed with the command (#551).

    Recovery is robust to a malformed row — bit-rot or a future writer — because one
    bad row must not stop the whole loop: the original command is reconciled instead.
    """
    if record.executed_args is None:
        return None
    try:
        edited = json.loads(record.executed_args)
    except ValueError:
        edited = None
    if not isinstance(edited, dict):
        LOG.warning(
            "command %s has malformed executed args %r; reconciling as unmodified",
            record.command_id,
            record.executed_args,
        )
        return None
    return edited


def _payload(
    status: OutcomeStatus,
    path: OutcomePath,
    *,
    result: Any = None,
    detail: str | None = None,
    modified_args: dict[str, Any] | None = None,
) -> CommandOutcomePayload:
    return CommandOutcomePayload(
        status=status,
        path=path,
        result=result,
        detail=detail,
        modified_args=modified_args,
    )


def _first_line(exc: BaseException) -> str:
    """The first non-empty line of an exception's message (for a compact outcome detail)."""
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__


def _as_resource_ref(item: str | ResourceRef) -> ResourceRef:
    return item if isinstance(item, ResourceRef) else ResourceRef(uri=item)


def _read_result(content: Any) -> ResourcesReadResult:
    if isinstance(content, ResourcesReadResult):
        return content
    if isinstance(content, bytes):
        return ResourcesReadResult(text=base64.b64encode(content).decode("ascii"))
    if isinstance(content, str):
        return ResourcesReadResult(text=content)
    if isinstance(content, dict):
        return ResourcesReadResult.model_validate(content)
    raise TypeError(f"resource reader returned unsupported {type(content).__name__}")
