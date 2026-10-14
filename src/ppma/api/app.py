"""FastAPI binding of the north contract (docs/contract.md §8).

All nine routes are mounted mechanically from ``ppma_contracts.http.ROUTES`` by ``operation_id``,
so the server can never drift from the published spec (ADR-0003). Handlers are thin: they validate
with ``ppma_contracts`` models, hand events to the Runtime doorbell, serve snapshot reads and
stream SSE. Every non-2xx body is a contract ``ErrorResponse`` — framework validation errors,
HTTP exceptions, auth failures and ingress rejections are all translated here.
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Annotated, Any, cast

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ppma.api.auth import Authenticator
from ppma.api.demo import DemoIsolation
from ppma.api.demo import router as demo_router
from ppma.api.sse import frame, with_heartbeats
from ppma.core.core import EpistemicCore
from ppma.core.views import Views
from ppma.runtime.contract_admission import ManifestAdmissionPolicy, admit_manifest
from ppma.runtime.demo.controller import DemoController, Generation
from ppma.runtime.ingress.doorbell import IngestRejected
from ppma.runtime.service import Runtime
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.dispatches import DispatchList, DispatchView
from ppma_contracts.errors import APP_MISMATCH, NOT_FOUND, UNAUTHORIZED, VALIDATION, ErrorResponse
from ppma_contracts.explain import Explanation
from ppma_contracts.http import ROUTES
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.manifest import AppManifest, ManifestReceipt
from ppma_contracts.memory import MemoryView, MemoryViewList


class ApiError(Exception):
    """A contract-shaped error raised by a handler; mapped to ``ErrorResponse`` by a handler."""

    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail


def _error_response(
    status_code: int, code: str, detail: str, ids: list[str] | None = None
) -> JSONResponse:
    body = ErrorResponse(error=code, detail=detail, ids=ids or [])
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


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


def _demo(request: Request) -> DemoController | None:
    return cast(DemoController | None, getattr(request.app.state, "demo", None))


def _get_runtime(request: Request) -> Runtime:
    demo = _demo(request)
    if demo is not None:
        return cast(Generation, request.state.demo_generation).runtime
    return cast(Runtime, request.app.state.runtime)


def _get_core(request: Request) -> EpistemicCore:
    demo = _demo(request)
    if demo is not None:
        return cast(Generation, request.state.demo_generation).core
    return cast(EpistemicCore, request.app.state.core)


def _get_views(request: Request) -> Views:
    demo = _demo(request)
    if demo is not None:
        return cast(Generation, request.state.demo_generation).views
    return cast(Views, request.app.state.views)


def _get_heartbeat(request: Request) -> float:
    return cast(float, request.app.state.heartbeat_interval)


def _manifest_policies(request: Request) -> Mapping[str, ManifestAdmissionPolicy]:
    return cast(Mapping[str, ManifestAdmissionPolicy], request.app.state.manifest_policies)


def _require_auth(auth: Authenticator) -> Callable[[Request], Awaitable[str]]:
    async def dependency(request: Request) -> str:
        principal = auth.check(_bearer_token(request))
        if principal is None:
            raise StarletteHTTPException(status_code=401, detail="missing or invalid bearer token")
        return principal

    return dependency


# ------------------------------------------------------------------ handlers


async def put_manifest(
    app: str,
    body: AppManifest,
    core: Annotated[EpistemicCore, Depends(_get_core)],
    policies: Annotated[Mapping[str, ManifestAdmissionPolicy], Depends(_manifest_policies)],
) -> ManifestReceipt:
    if body.app != app:
        raise ApiError(422, APP_MISMATCH, f"manifest app {body.app!r} differs from path {app!r}")
    policy = policies.get(app)
    if policy is not None:
        admission = admit_manifest(body, policy)
        if not admission.accepted:
            raise ApiError(422, VALIDATION, admission.reason or "APP manifest admission rejected")
    return await core.register_manifest(body)


async def post_messages(
    space: str,
    body: MessageBatch,
    runtime: Annotated[Runtime, Depends(_get_runtime)],
) -> IngestResult:
    return await runtime.doorbell.ingest(space, body)


def _parse_last_event_id(value: str | None) -> int:
    if value is None:
        return 0
    try:
        return int(value.strip())
    except ValueError:
        return 0


async def _delivery_bytes(
    runtime: Runtime, space: str, app: str, after: int, *, clear_cursor: bool = False
) -> AsyncIterator[bytes]:
    async for entry in runtime.delivery.stream(space, app, after=after):
        yield frame(
            data=entry.message.model_dump_json(),
            event=entry.message.kind.value,
            id=str(entry.seq),
        )

    if clear_cursor:
        yield b"id:\n\n"


async def stream(
    space: str,
    app: str,
    request: Request,
    runtime: Annotated[Runtime, Depends(_get_runtime)],
    heartbeat_interval: Annotated[float, Depends(_get_heartbeat)],
) -> StreamingResponse:
    after = _parse_last_event_id(request.headers.get("Last-Event-ID"))
    return StreamingResponse(
        with_heartbeats(
            _delivery_bytes(runtime, space, app, after, clear_cursor=_demo(request) is not None),
            interval=heartbeat_interval,
            is_disconnected=request.is_disconnected,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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


async def explain_decision(
    space: str,
    decision_id: str,
    views: Annotated[Views, Depends(_get_views)],
) -> Explanation:
    explanation = await views.explanation(space, decision_id)
    if explanation is None:
        raise ApiError(404, NOT_FOUND, f"no decision {decision_id!r} in space {space!r}")
    return explanation


HANDLERS: dict[str, Callable[..., Any]] = {
    "put_manifest": put_manifest,
    "post_messages": post_messages,
    "stream": stream,
    "converse": converse,
    "list_memory_views": list_memory_views,
    "get_memory_view": get_memory_view,
    "list_dispatches": list_dispatches,
    "get_dispatch": get_dispatch,
    "explain_decision": explain_decision,
}


# ------------------------------------------------------------------ exception mapping

_STATUS_CODES: dict[int, str] = {
    401: UNAUTHORIZED,
    404: NOT_FOUND,
    422: VALIDATION,
}


async def _api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(ApiError, exc)
    return _error_response(error.status_code, error.code, error.detail)


async def _ingest_rejected_handler(request: Request, exc: Exception) -> JSONResponse:
    rejected = cast(IngestRejected, exc)
    return _error_response(422, rejected.code, rejected.detail, rejected.ids)


async def _validation_handler(request: Request, exc: Exception) -> JSONResponse:
    validation = cast(RequestValidationError, exc)
    return _error_response(422, VALIDATION, _summarize(validation.errors()))


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    http = cast(StarletteHTTPException, exc)
    code = _STATUS_CODES.get(http.status_code, VALIDATION)
    return _error_response(http.status_code, code, str(http.detail))


# ------------------------------------------------------------------ app factory


def create_app(
    runtime: Runtime,
    views: Views,
    core: EpistemicCore,
    *,
    auth: Authenticator,
    heartbeat_interval: float = 15.0,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    demo: DemoController | None = None,
    manifest_policies: Mapping[str, ManifestAdmissionPolicy] | None = None,
) -> FastAPI:
    """Build the contract API, mounting handlers onto ``ppma_contracts.http.ROUTES``.

    The published OpenAPI is ``contracts/generated`` (single source of truth), so this app serves
    no OpenAPI of its own (``openapi_url=None``). Runtime start/stop lives in the caller-provided
    ``lifespan`` (see ``ppma.bootstrap``); tests wire their own lifecycle around the app. When
    ``demo`` is given, contract handlers resolve the CURRENT generation and the demo-only
    ``/_demo`` routes are mounted.
    """
    assert set(HANDLERS) == {route.operation_id for route in ROUTES}, (
        f"HANDLERS drift from the contract route table: "
        f"{set(HANDLERS) ^ {route.operation_id for route in ROUTES}}"
    )

    app = FastAPI(openapi_url=None, lifespan=lifespan)
    app.state.runtime = runtime
    app.state.core = core
    app.state.views = views
    app.state.demo = demo
    app.state.heartbeat_interval = heartbeat_interval
    app.state.manifest_policies = dict(manifest_policies or {})

    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(IngestRejected, _ingest_rejected_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)

    require_auth = _require_auth(auth)
    for route in ROUTES:
        dependencies = [Depends(require_auth)] if route.auth else []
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
    if demo is not None:
        app.include_router(demo_router)
        app.add_middleware(DemoIsolation, controller=demo)
    return app
