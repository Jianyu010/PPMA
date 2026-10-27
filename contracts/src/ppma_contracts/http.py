"""HTTP binding of the contract: a declarative route table (docs/contract.md §8).

The export script builds ``openapi.json`` from ``ROUTES``; PPMA's API mounts its handlers onto the
same table (by ``operation_id``), so the published spec cannot drift from the server
(ADR-0003). Each route declares its request/response models, stream frame type, error status
codes and auth requirement; a server can mount handlers mechanically from this data.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from pydantic import BaseModel, TypeAdapter

from ppma_contracts.converse import CONVERSE_FRAME_ADAPTER, ConverseRequest
from ppma_contracts.dispatches import DispatchList, DispatchView
from ppma_contracts.envelope import Message
from ppma_contracts.explain import Explanation
from ppma_contracts.flow import (
    Clearance,
    ClearanceRequest,
    FlowPolicy,
    LabelRequest,
    LabelSetting,
)
from ppma_contracts.held_missions import HeldMissionsResponse
from ppma_contracts.holding import HoldingPolicy, TakeOpenRequest, TakeOpenSetting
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

Method = Literal["GET", "POST", "PUT", "DELETE"]


@dataclass(frozen=True)
class Param:
    """One query or header parameter of a route. Path params stay implicit in ``path``."""

    name: str
    location: Literal["query", "header"]
    required: bool
    description: str


@dataclass(frozen=True)
class Route:
    """One endpoint of the north contract."""

    method: Method
    path: str
    operation_id: str
    summary: str
    request_model: type[BaseModel] | None = None
    response_model: type[BaseModel] | None = None
    status_code: int = 200
    params: tuple[Param, ...] = ()
    stream: type[BaseModel] | TypeAdapter[Any] | None = None
    errors: tuple[int, ...] = ()
    auth: bool = True


ROUTES: tuple[Route, ...] = (
    Route(
        method="PUT",
        path="/v0/apps/{app}/manifest",
        operation_id="put_manifest",
        summary="Register / update an app manifest.",
        request_model=AppManifest,
        response_model=ManifestReceipt,
        status_code=200,
        errors=(401, 403, 422),
    ),
    Route(
        method="POST",
        path="/v0/apps/{app}/token",
        operation_id="issue_app_token",
        summary="Mint (or rotate) an app's bearer token; owner only. Returned once.",
        request_model=AppTokenRequest,
        response_model=AppToken,
        status_code=200,
        errors=(401, 403, 404, 422),
    ),
    Route(
        method="DELETE",
        path="/v0/apps/{app}/token",
        operation_id="revoke_app_token",
        summary="Revoke every token of an app at once; owner only.",
        response_model=AppTokenRevocation,
        status_code=200,
        errors=(401, 403),
    ),
    Route(
        method="POST",
        path="/v0/spaces/{space}/messages",
        operation_id="post_messages",
        summary="App → PPMA events, always as a MessageBatch.",
        request_model=MessageBatch,
        response_model=IngestResult,
        status_code=202,
        errors=(401, 403, 422),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/stream",
        operation_id="stream",
        summary="PPMA → App events + commands over SSE.",
        params=(
            Param(
                name="app",
                location="query",
                required=True,
                description="App id; selects PPMA-originated messages with ``target == app`` "
                "or no target.",
            ),
            Param(
                name="Last-Event-ID",
                location="header",
                required=False,
                description="Resume the stream from this ledger cursor (SSE ``Last-Event-ID``).",
            ),
        ),
        stream=Message,
        errors=(401, 403),
    ),
    Route(
        method="POST",
        path="/v0/spaces/{space}/converse",
        operation_id="converse",
        summary="User ↔ PPMA chat, streamed.",
        request_model=ConverseRequest,
        stream=CONVERSE_FRAME_ADAPTER,
        status_code=200,
        errors=(401, 403, 422),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/memory/views",
        operation_id="list_memory_views",
        summary="List memory view snapshots.",
        response_model=MemoryViewList,
        status_code=200,
        errors=(401, 403),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/memory/views/{view}",
        operation_id="get_memory_view",
        summary="Read one memory view snapshot.",
        response_model=MemoryView,
        status_code=200,
        errors=(401, 403, 404),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/dispatches",
        operation_id="list_dispatches",
        summary="List bounded dispatches.",
        response_model=DispatchList,
        status_code=200,
        errors=(401, 403),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/dispatches/{dispatch_id}",
        operation_id="get_dispatch",
        summary="Read one bounded dispatch's status.",
        response_model=DispatchView,
        status_code=200,
        errors=(401, 403, 404),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/plans",
        operation_id="list_plans",
        summary="List the plans PPMA has installed; owner only.",
        response_model=PlansResponse,
        status_code=200,
        errors=(401, 403),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/held-missions",
        operation_id="list_held_missions",
        summary="List missions held for the owner's answers; owner only.",
        response_model=HeldMissionsResponse,
        status_code=200,
        errors=(401, 403),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/decisions/{decision_id}/explain",
        operation_id="explain_decision",
        summary="Explain a decision's full basis.",
        response_model=Explanation,
        status_code=200,
        errors=(401, 403, 404),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/flow",
        operation_id="get_flow_policy",
        summary="Read the space's flow policy: clearances, labels, pending flows; owner only.",
        response_model=FlowPolicy,
        status_code=200,
        errors=(401, 403),
    ),
    Route(
        method="PUT",
        path="/v0/spaces/{space}/flow/clearances/{label}/{target}",
        operation_id="set_clearance",
        summary="Pin whether a sensitivity label may reach a target app; owner only.",
        request_model=ClearanceRequest,
        response_model=Clearance,
        status_code=200,
        errors=(401, 403, 422),
    ),
    Route(
        method="PUT",
        path="/v0/spaces/{space}/flow/labels/{type}",
        operation_id="set_flow_label",
        summary="Set the sensitivity label of an event type in this space; owner only.",
        request_model=LabelRequest,
        response_model=LabelSetting,
        status_code=200,
        errors=(401, 403, 422),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/holding",
        operation_id="get_holding_policy",
        summary="Read whether PPMA may take open work, per registered app; owner only.",
        response_model=HoldingPolicy,
        status_code=200,
        errors=(401, 403),
    ),
    Route(
        method="PUT",
        path="/v0/spaces/{space}/holding/{app}",
        operation_id="set_take_open",
        summary="Pin whether PPMA may claim work nobody holds in an app (teammate/delegate).",
        request_model=TakeOpenRequest,
        response_model=TakeOpenSetting,
        status_code=200,
        errors=(401, 403, 422),
    ),
    Route(
        method="GET",
        path="/v0/spaces/{space}/write-scope",
        operation_id="get_write_scope",
        summary="Read which targets PPMA may change per app: the owner all, an app its own.",
        response_model=WriteScope,
        status_code=200,
        errors=(401,),
    ),
    Route(
        method="PUT",
        path="/v0/spaces/{space}/write-scope/{app}/targets",
        operation_id="report_write_targets",
        summary="An app reports the targets its writes could reach (its own token only).",
        request_model=WriteTargetsReport,
        response_model=WriteScope,
        status_code=200,
        errors=(401, 403, 422),
    ),
    Route(
        method="PUT",
        path="/v0/spaces/{space}/write-scope/{app}/targets/{target}",
        operation_id="set_write_target",
        summary="Pin whether PPMA may change items in one target of an app; owner only.",
        request_model=WriteTargetRequest,
        response_model=WriteTarget,
        status_code=200,
        errors=(401, 403, 404, 422),
    ),
)

ROUTES_BY_ID: Mapping[str, Route] = MappingProxyType(
    {route.operation_id: route for route in ROUTES}
)
"""Routes keyed by ``operation_id`` — the handle servers mount handlers onto."""
