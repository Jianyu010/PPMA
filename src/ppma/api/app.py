"""FastAPI binding of the north contract (docs/contract.md §8).

All contract routes are mounted mechanically from ``ppma_contracts.http.ROUTES`` by
``operation_id``, so the server can never drift from the published spec (ADR-0003). Handlers are
thin: they validate with ``ppma_contracts`` models, hand events to the Runtime doorbell, serve
snapshot reads and stream SSE. Every non-2xx body is a contract ``ErrorResponse`` — framework
validation errors, HTTP exceptions, auth failures and ingress rejections are all translated here.

Auth (ADR-0030): every route authenticates its bearer token to a ``Principal``. Owner-only routes
(the cross-app reads, ``converse`` and the token routes) refuse an app token with 403; an app
posts, streams and updates its manifest only as itself, and the doorbell checks every message's
``source.app`` against the token's app before anything is recorded.
"""

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, cast

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ppma.api.apps import AppConfirmations, Apps, apps_router
from ppma.api.auth import Authenticator, Principal, Role
from ppma.api.dismissals import Dismissals
from ppma.api.engine_profiles import router_for as profiles_router_for
from ppma.api.engine_settings import owner_proof_router, router_for
from ppma.api.feed import feed_router
from ppma.api.gui import mount_gui
from ppma.api.imports import imports_router
from ppma.api.inbox import Inbox
from ppma.api.interruptions import interruptions_router
from ppma.api.local import LocalState, local_router, loopback_only
from ppma.api.proactivity import proactivity_router
from ppma.api.profiling import profiling_router
from ppma.api.sse import frame, with_heartbeats
from ppma.api.timezone import timezone_router
from ppma.common.profiling import ProfilerControl
from ppma.core.commander.wakes import FLOW_CLEARED
from ppma.core.core import Core
from ppma.core.facade.write_scope import UnknownTarget
from ppma.core.records import BUILT_IN_APPS
from ppma.core.views import Views
from ppma.hyper_agent.ports.engine_profiles import EngineProfiles
from ppma.hyper_agent.ports.settings import EngineSettings
from ppma.runtime.ingress.doorbell import IngestRejected
from ppma.runtime.service import Runtime
from ppma_contracts.base import APP_ID_PATTERN, MESSAGE_TYPE_PATTERN
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.dispatches import DispatchList, DispatchView
from ppma_contracts.errors import (
    APP_MISMATCH,
    BAD_REQUEST,
    CONFLICT,
    FORBIDDEN,
    INTERNAL,
    METHOD_NOT_ALLOWED,
    NOT_FOUND,
    PAYLOAD_TOO_LARGE,
    TIMEOUT,
    UNAUTHORIZED,
    UNAVAILABLE,
    UNSUPPORTED_MEDIA_TYPE,
    VALIDATION,
    ErrorResponse,
)
from ppma_contracts.explain import Explanation
from ppma_contracts.flow import (
    Clearance,
    ClearanceLevel,
    ClearanceRequest,
    FlowPolicy,
    LabelRequest,
    LabelSetting,
    Sensitivity,
)
from ppma_contracts.held_missions import HeldMissionsResponse
from ppma_contracts.holding import HoldingPolicy, TakeOpenRequest, TakeOpenSetting
from ppma_contracts.http import ROUTES
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.manifest import AppManifest, ManifestReceipt
from ppma_contracts.memory import MemoryView, MemoryViewList
from ppma_contracts.plans import PlansResponse
from ppma_contracts.tokens import AppToken, AppTokenRequest, AppTokenRevocation
from ppma_contracts.write_scope import (
    WriteScope,
    WriteTarget,
    WriteTargetRequest,
    WriteTargetsReport,
)


class ApiError(Exception):
    """A contract-shaped error raised by a handler; mapped to ``ErrorResponse`` by a handler."""

    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


def _error_response(
    status_code: int,
    code: str,
    detail: str,
    ids: list[str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(error=code, detail=detail, ids=ids or [])
    return JSONResponse(
        status_code=status_code, content=body.model_dump(mode="json"), headers=headers
    )


def _summarize(errors: Sequence[Any]) -> str:
    """Compact one-line summary of Pydantic's error list for a ``validation_error`` detail."""
    parts = [
        f"{'.'.join(str(part) for part in error.get('loc', ()))}: {error.get('msg', '')}"
        for error in errors
    ]
    return "; ".join(parts) if parts else "request failed contract validation"


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("Authorization")
    if header is None:
        return None
    scheme, separator, value = header.partition(" ")
    if not separator or scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


# ------------------------------------------------------------------ dependencies


def _get_runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


def _get_core(request: Request) -> Core:
    return cast(Core, request.app.state.core)


def _get_views(request: Request) -> Views:
    return cast(Views, request.app.state.views)


def stop_streams(app: FastAPI) -> None:
    """End every open ``/stream`` response: the server is shutting down.

    Without this a server waits for its linked apps to hang up, which they never do (#495).
    """
    cast(asyncio.Event, app.state.stopping).set()


def _get_stopping(request: Request) -> asyncio.Event:
    return cast(asyncio.Event, request.app.state.stopping)


def _get_heartbeat(request: Request) -> float:
    return cast(float, request.app.state.heartbeat_interval)


async def _authenticate(request: Request) -> Principal:
    """The request's principal; 401 for a missing, unknown or revoked token."""
    auth = cast(Authenticator, request.app.state.auth)
    principal = await auth.check(_bearer_token(request), _get_core(request).app_for_token)
    if principal is None:
        raise StarletteHTTPException(status_code=401, detail="missing or invalid bearer token")
    return principal


async def _owner_only(principal: Annotated[Principal, Depends(_authenticate)]) -> None:
    """403 unless the caller is the owner: cross-app reads, converse and the token routes."""
    if not principal.is_owner:
        raise ApiError(403, FORBIDDEN, "this route is the owner's; an app token cannot use it")


Caller = Annotated[Principal, Depends(_authenticate)]

OWNER_ONLY = frozenset(
    {
        "issue_app_token",
        "revoke_app_token",
        "converse",
        "list_memory_views",
        "get_memory_view",
        "list_dispatches",
        "get_dispatch",
        "list_plans",
        "list_held_missions",
        "explain_decision",
        "get_flow_policy",
        "set_clearance",
        "set_flow_label",
        "get_holding_policy",
        "set_take_open",
        "set_write_target",
    }
)
"""Routes only the owner may call in strict mode (ADR-0030 decisions 2, 5; flow: ADR-0033;
holding: ADR-0039)."""


# ------------------------------------------------------------------ handlers


async def put_manifest(
    app: str,
    body: AppManifest,
    core: Annotated[Core, Depends(_get_core)],
    principal: Caller,
) -> ManifestReceipt:
    _check_not_built_in(app)
    if not (principal.is_owner or principal.may_act_as(app)):
        raise ApiError(403, FORBIDDEN, f"only the owner or app {app!r} may update its manifest")
    if body.app != app:
        raise ApiError(422, APP_MISMATCH, f"manifest app {body.app!r} differs from path {app!r}")
    return await core.register_manifest(body)


def _check_app_id(app: str) -> None:
    if re.fullmatch(APP_ID_PATTERN, app) is None:
        raise ApiError(422, VALIDATION, f"app id {app!r} does not match {APP_ID_PATTERN}")


def _check_not_built_in(app: str) -> None:
    if app in BUILT_IN_APPS:
        raise ApiError(403, FORBIDDEN, f"app id {app!r} is PPMA's own; no linked app may use it")


async def issue_app_token(
    app: str,
    body: AppTokenRequest,
    core: Annotated[Core, Depends(_get_core)],
) -> AppToken:
    _check_app_id(app)
    _check_not_built_in(app)
    try:
        issued = await core.issue_app_token(app, revoke_previous=body.revoke_previous)
    except LookupError as exc:
        raise ApiError(404, NOT_FOUND, str(exc)) from exc
    return AppToken(
        app=issued.app,
        token=issued.token,
        issued_at=issued.issued_at,
        previous_valid_until=issued.previous_valid_until,
    )


async def revoke_app_token(
    app: str,
    core: Annotated[Core, Depends(_get_core)],
) -> AppTokenRevocation:
    _check_app_id(app)
    revoked = await core.revoke_app_tokens(app)
    return AppTokenRevocation(app=app, revoked=revoked.revoked, revoked_at=revoked.revoked_at)


async def post_messages(
    space: str,
    body: MessageBatch,
    runtime: Annotated[Runtime, Depends(_get_runtime)],
    principal: Caller,
) -> IngestResult:
    if principal.role is Role.OWNER:
        raise ApiError(403, FORBIDDEN, "the owner token is not an app's; post with an app token")
    return await runtime.doorbell.ingest(space, body, source_app=principal.source_app)


_MAX_CURSOR = 2**63 - 1  # a ledger seq is a SQLite INTEGER


def _parse_last_event_id(value: str | None) -> int:
    """The ledger cursor to resume after; absent or blank means from the start.

    Anything else that is not a non-negative integer is a cursor PPMA never issued: refuse it
    rather than replay the whole stream to a client whose stored cursor is wrong (#1481). A
    ledger seq fits an int64, so more than 19 digits is refused too, before ``int()`` meets a
    string past CPython's digit limit (#1500).
    """
    if value is None or not value.strip():
        return 0
    cursor = value.strip()
    well_formed = cursor.isascii() and cursor.isdigit() and len(cursor) <= 19
    if not well_formed or int(cursor) > _MAX_CURSOR:
        shown = cursor if len(cursor) <= 40 else f"{cursor[:40]}… ({len(cursor)} chars)"
        raise ApiError(
            422,
            VALIDATION,
            f"Last-Event-ID must be a stream event id (a non-negative integer); got {shown!r}",
        )
    return int(cursor)


async def _delivery_bytes(
    runtime: Runtime,
    space: str,
    app: str,
    after: int,
    *,
    allowed: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[bytes]:
    async for entry in runtime.delivery.stream(space, app, after=after):
        if allowed is not None and not await allowed():
            return
        yield frame(
            data=entry.message.model_dump_json(),
            event=entry.message.kind.value,
            id=str(entry.seq),
        )


async def stream(
    space: str,
    app: str,
    request: Request,
    runtime: Annotated[Runtime, Depends(_get_runtime)],
    heartbeat_interval: Annotated[float, Depends(_get_heartbeat)],
    principal: Caller,
) -> StreamingResponse:
    if not principal.may_act_as(app):
        raise ApiError(403, FORBIDDEN, f"this token cannot read app {app!r}'s stream")
    after = _parse_last_event_id(request.headers.get("Last-Event-ID"))
    allowed = _still_valid(request, principal)

    async def ended() -> bool:
        return await request.is_disconnected() or (allowed is not None and not await allowed())

    return StreamingResponse(
        with_heartbeats(
            _delivery_bytes(
                runtime,
                space,
                app,
                after,
                allowed=allowed,
            ),
            interval=heartbeat_interval,
            is_disconnected=ended,
            stop=_get_stopping(request),
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _still_valid(request: Request, principal: Principal) -> Callable[[], Awaitable[bool]] | None:
    """For an app token, a check that it is still valid (revocation ends an open stream)."""
    if principal.role is not Role.APP:
        return None
    token = _bearer_token(request) or ""
    core = _get_core(request)

    async def check() -> bool:
        return await core.app_for_token(token) == principal.app

    return check


async def _converse_bytes(
    runtime: Runtime, space: str, request: ConverseRequest
) -> AsyncIterator[bytes]:
    async for frame_obj in runtime.converse(space, request):
        yield frame(data=frame_obj.model_dump_json(), event=frame_obj.type)


async def converse(
    space: str,
    body: ConverseRequest,
    runtime: Annotated[Runtime, Depends(_get_runtime)],
) -> StreamingResponse:
    return StreamingResponse(_converse_bytes(runtime, space, body), media_type="text/event-stream")


async def list_memory_views(
    space: str,
    views: Annotated[Views, Depends(_get_views)],
) -> MemoryViewList:
    return await views.memory_views(space)


async def get_memory_view(
    space: str,
    view: str,
    views: Annotated[Views, Depends(_get_views)],
) -> MemoryView:
    snapshot = await views.memory_view(space, view)
    if snapshot is None:
        raise ApiError(404, NOT_FOUND, f"no memory view {view!r} in space {space!r}")
    return snapshot


async def list_dispatches(
    space: str,
    views: Annotated[Views, Depends(_get_views)],
) -> DispatchList:
    return await views.dispatches(space)


async def get_dispatch(
    space: str,
    dispatch_id: str,
    views: Annotated[Views, Depends(_get_views)],
) -> DispatchView:
    dispatch = await views.dispatch(space, dispatch_id)
    if dispatch is None:
        raise ApiError(404, NOT_FOUND, f"no dispatch {dispatch_id!r} in space {space!r}")
    return dispatch


async def list_plans(
    space: str,
    views: Annotated[Views, Depends(_get_views)],
) -> PlansResponse:
    return await views.plans(space)


async def list_held_missions(
    space: str,
    views: Annotated[Views, Depends(_get_views)],
) -> HeldMissionsResponse:
    return await views.held_missions(space)


async def explain_decision(
    space: str,
    decision_id: str,
    views: Annotated[Views, Depends(_get_views)],
) -> Explanation:
    explanation = await views.explanation(space, decision_id)
    if explanation is None:
        raise ApiError(404, NOT_FOUND, f"no decision {decision_id!r} in space {space!r}")
    return explanation


async def get_flow_policy(space: str, core: Annotated[Core, Depends(_get_core)]) -> FlowPolicy:
    return await core.flow_policy(space)


async def set_clearance(
    space: str,
    label: Sensitivity,
    target: str,
    body: ClearanceRequest,
    core: Annotated[Core, Depends(_get_core)],
    runtime: Annotated[Runtime, Depends(_get_runtime)],
) -> Clearance:
    _check_app_id(target)
    clearance = await core.set_clearance(space, label, target, body.level)
    if body.level in (ClearanceLevel.FULL, ClearanceLevel.LIMITED):
        # A clearance to ``full`` (or ``limited``) on a held pair commits a wake record outside
        # ``handle`` (#437, ADR-0033 decision 9).
        await runtime.wake_due(space, kind=FLOW_CLEARED)
    return clearance


async def set_flow_label(
    space: str,
    type: str,
    body: LabelRequest,
    core: Annotated[Core, Depends(_get_core)],
) -> LabelSetting:
    if re.fullmatch(MESSAGE_TYPE_PATTERN, type) is None:
        raise ApiError(
            422, VALIDATION, f"event type {type!r} does not match {MESSAGE_TYPE_PATTERN}"
        )
    return await core.set_flow_label(space, type, body.sensitivity)


async def get_holding_policy(
    space: str, core: Annotated[Core, Depends(_get_core)]
) -> HoldingPolicy:
    return await core.holding_policy(space)


async def set_take_open(
    space: str, app: str, body: TakeOpenRequest, core: Annotated[Core, Depends(_get_core)]
) -> TakeOpenSetting:
    _check_app_id(app)
    return await core.set_take_open(space, app, body.take_open)


async def get_write_scope(
    space: str, core: Annotated[Core, Depends(_get_core)], principal: Caller
) -> WriteScope:
    only_app = principal.app if principal.role is Role.APP else None
    return await core.write_scope(space, only_app=only_app)


async def report_write_targets(
    space: str,
    app: str,
    body: WriteTargetsReport,
    core: Annotated[Core, Depends(_get_core)],
    principal: Caller,
) -> WriteScope:
    _check_app_id(app)
    if not principal.may_act_as(app):
        raise ApiError(403, FORBIDDEN, f"only app {app!r} may report its write targets")
    return await core.report_write_targets(space, app, body.targets)


async def set_write_target(
    space: str,
    app: str,
    target: str,
    body: WriteTargetRequest,
    core: Annotated[Core, Depends(_get_core)],
) -> WriteTarget:
    _check_app_id(app)
    try:
        return await core.set_write_target(space, app, target, body.allowed)
    except UnknownTarget as exc:
        raise ApiError(404, NOT_FOUND, str(exc)) from exc


HANDLERS: dict[str, Callable[..., Any]] = {
    "put_manifest": put_manifest,
    "issue_app_token": issue_app_token,
    "revoke_app_token": revoke_app_token,
    "post_messages": post_messages,
    "stream": stream,
    "converse": converse,
    "list_memory_views": list_memory_views,
    "get_memory_view": get_memory_view,
    "list_dispatches": list_dispatches,
    "get_dispatch": get_dispatch,
    "list_plans": list_plans,
    "list_held_missions": list_held_missions,
    "explain_decision": explain_decision,
    "get_flow_policy": get_flow_policy,
    "set_clearance": set_clearance,
    "set_flow_label": set_flow_label,
    "get_holding_policy": get_holding_policy,
    "get_write_scope": get_write_scope,
    "report_write_targets": report_write_targets,
    "set_write_target": set_write_target,
    "set_take_open": set_take_open,
}


# ------------------------------------------------------------------ exception mapping

_STATUS_CODES: dict[int, str] = {
    400: BAD_REQUEST,
    401: UNAUTHORIZED,
    403: FORBIDDEN,
    404: NOT_FOUND,
    405: METHOD_NOT_ALLOWED,
    409: CONFLICT,
    413: PAYLOAD_TOO_LARGE,
    415: UNSUPPORTED_MEDIA_TYPE,
    422: VALIDATION,
    500: INTERNAL,
    503: UNAVAILABLE,
    504: TIMEOUT,
}


def _code_for(status: int) -> str:
    """The contract code for an HTTP status: its own, else the generic one of its class (#1482)."""
    return _STATUS_CODES.get(status, INTERNAL if status >= 500 else BAD_REQUEST)


async def _api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(ApiError, exc)
    return _error_response(error.status_code, error.code, error.detail)


async def _ingest_rejected_handler(request: Request, exc: Exception) -> JSONResponse:
    rejected = cast(IngestRejected, exc)
    return _error_response(rejected.status, rejected.code, rejected.detail, rejected.ids)


async def _validation_handler(request: Request, exc: Exception) -> JSONResponse:
    validation = cast(RequestValidationError, exc)
    return _error_response(422, VALIDATION, _summarize(validation.errors()))


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    http = cast(StarletteHTTPException, exc)
    code = _code_for(http.status_code)
    # A 405's ``Allow`` (RFC 9110) and a 503's ``Retry-After`` travel on the exception (#1501).
    return _error_response(http.status_code, code, str(http.detail), headers=http.headers)


# ------------------------------------------------------------------ app factory


def _with_inbox(
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None,
    inbox: Inbox | None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]] | None:
    """Run the PPMA app's ``inbox`` while the Runtime runs (inside the caller's lifespan)."""
    if inbox is None or lifespan is None:
        return lifespan

    @asynccontextmanager
    async def running(app: FastAPI) -> AsyncIterator[None]:
        async with lifespan(app):
            await inbox.start()
            try:
                yield
            finally:
                await inbox.stop()

    return running


def create_app(
    runtime: Runtime,
    views: Views,
    core: Core,
    *,
    auth: Authenticator,
    heartbeat_interval: float = 15.0,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    local: LocalState | None = None,
    engine_settings: EngineSettings | None = None,
    engine_profiles: EngineProfiles | None = None,
    setup_token: str | None = None,
    apps: Apps | None = None,
    dismissed: Path | None = None,
    profiling: ProfilerControl | None = None,
) -> FastAPI:
    """Build the contract API, mounting handlers onto ``ppma_contracts.http.ROUTES``.

    The published OpenAPI is ``contracts/generated`` (single source of truth), so this app serves
    no OpenAPI of its own (``openapi_url=None``). Runtime start/stop lives in the caller-provided
    ``lifespan`` (see ``ppma.bootstrap``); tests wire their own lifecycle around the app. When
    ``local`` is given, the loopback ``/_local`` observation routes are mounted (owner only).
    ``dismissed`` is the file the PPMA app's inbox keeps dismissed notices in (#647; memory only
    when ``None``); ``profiling`` is the collector's control surface, mounted at
    ``/_local/profiling`` only when it is given (#1530).
    """
    assert set(HANDLERS) == {route.operation_id for route in ROUTES}, (
        f"HANDLERS drift from the contract route table: "
        f"{set(HANDLERS) ^ {route.operation_id for route in ROUTES}}"
    )

    # Only where it runs: with no lifespan nothing would start it, and its answers would 409.
    inbox = (
        Inbox(core, runtime, views, dismissals=Dismissals(dismissed))
        if local is not None and lifespan is not None
        else None
    )
    app = FastAPI(openapi_url=None, lifespan=_with_inbox(lifespan, inbox))
    app.state.runtime = runtime
    app.state.core = core
    app.state.views = views
    app.state.inbox = inbox
    app.state.local = local
    app.state.heartbeat_interval = heartbeat_interval
    app.state.stopping = asyncio.Event()
    app.state.auth = auth
    app.state.profiling = profiling

    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(IngestRejected, _ingest_rejected_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)

    for route in ROUTES:
        dependencies = [Depends(_authenticate)] if route.auth else []
        if route.operation_id in OWNER_ONLY:
            dependencies.append(Depends(_owner_only))
        app.add_api_route(
            route.path,
            HANDLERS[route.operation_id],
            methods=[route.method],
            status_code=route.status_code,
            operation_id=route.operation_id,
            name=route.operation_id,
            response_model=route.response_model,
            dependencies=dependencies,
        )
    if local is not None:
        guards = [Depends(loopback_only), Depends(_authenticate), Depends(_owner_only)]
        app.include_router(local_router(guards))
        app.include_router(timezone_router(guards))
        app.include_router(proactivity_router(guards))
        if profiling is not None:
            app.include_router(profiling_router(profiling, guards))
        app.include_router(interruptions_router(guards, inbox))
        app.include_router(imports_router(guards))
        asked = apps if isinstance(apps, AppConfirmations) else None
        app.include_router(feed_router(views, guards, inbox, confirmations=asked))
        if apps is not None:
            app.include_router(apps_router(apps, guards, liveness=runtime.liveness))
    mount_gui(app)
    if engine_settings is not None:
        if setup_token is None:
            raise ValueError("Engine settings require the install owner token")
        app.include_router(owner_proof_router(setup_token=setup_token))
        app.include_router(router_for(engine_settings, setup_token=setup_token))
    if engine_profiles is not None:
        if setup_token is None:
            raise ValueError("Engine profiles require the install owner token")
        app.include_router(profiles_router_for(engine_profiles, setup_token=setup_token))
    return app
