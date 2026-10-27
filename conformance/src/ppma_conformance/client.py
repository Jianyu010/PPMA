"""Thin HTTP client for the conformance suite (docs/contract.md §8).

One method per ``operation_id`` in ``ppma_contracts.http.ROUTES``; URLs are built from the route
table, never hand-written strings. Every request carries a static bearer token (from
``PPMA_TOKEN``); construct with ``token=None`` to test the unauthenticated path.
"""

from contextlib import AbstractContextManager
from types import TracebackType
from typing import Any

import httpx
from pydantic import BaseModel

from ppma_contracts.http import ROUTES_BY_ID

JsonBody = BaseModel | dict[str, Any] | list[Any]
"""A JSON request body: a contract model, or a raw dict/list for deliberately-invalid payloads."""


def _json(body: JsonBody | None) -> Any:
    """Serialize a contract model to JSON-safe form; pass raw dicts/lists through unchanged."""
    if isinstance(body, BaseModel):
        return body.model_dump(mode="json")
    return body


class ConformanceClient:
    """Black-box client for one backend under test."""

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        """Close the underlying connection pool."""
        self._client.close()

    def __enter__(self) -> "ConformanceClient":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._client.close()

    def _path(self, operation_id: str, **path_params: str) -> str:
        return ROUTES_BY_ID[operation_id].path.format(**path_params)

    def put_manifest(self, app: str, body: JsonBody) -> httpx.Response:
        """``PUT /v0/apps/{app}/manifest`` (register / update an app manifest)."""
        return self._client.put(self._path("put_manifest", app=app), json=_json(body))

    def issue_app_token(self, app: str, *, revoke_previous: bool = False) -> httpx.Response:
        """``POST /v0/apps/{app}/token`` (owner only: mint or rotate an app token)."""
        return self._client.post(
            self._path("issue_app_token", app=app), json={"revoke_previous": revoke_previous}
        )

    def revoke_app_token(self, app: str) -> httpx.Response:
        """``DELETE /v0/apps/{app}/token`` (owner only: revoke every token of the app)."""
        return self._client.delete(self._path("revoke_app_token", app=app))

    def post_messages(self, space: str, body: JsonBody) -> httpx.Response:
        """``POST /v0/spaces/{space}/messages`` (ingest a batch of events)."""
        return self._client.post(self._path("post_messages", space=space), json=_json(body))

    def stream(
        self, space: str, app: str, last_event_id: str | None = None
    ) -> AbstractContextManager[httpx.Response]:
        """``GET /v0/spaces/{space}/stream?app={app}``, streamed; resume via ``Last-Event-ID``."""
        headers = {"Last-Event-ID": last_event_id} if last_event_id is not None else {}
        return self._client.stream(
            "GET", self._path("stream", space=space), params={"app": app}, headers=headers
        )

    def converse(self, space: str, body: JsonBody) -> AbstractContextManager[httpx.Response]:
        """``POST /v0/spaces/{space}/converse``, streamed reply frames."""
        return self._client.stream("POST", self._path("converse", space=space), json=_json(body))

    def list_memory_views(self, space: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/memory/views`` (list memory view snapshots)."""
        return self._client.get(self._path("list_memory_views", space=space))

    def get_memory_view(self, space: str, view: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/memory/views/{view}`` (read one view)."""
        return self._client.get(self._path("get_memory_view", space=space, view=view))

    def list_dispatches(self, space: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/dispatches`` (list bounded dispatches)."""
        return self._client.get(self._path("list_dispatches", space=space))

    def get_dispatch(self, space: str, dispatch_id: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/dispatches/{dispatch_id}`` (read one dispatch's status)."""
        return self._client.get(self._path("get_dispatch", space=space, dispatch_id=dispatch_id))

    def list_plans(self, space: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/plans`` (the Commander's plans; owner only)."""
        return self._client.get(self._path("list_plans", space=space))

    def list_held_missions(self, space: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/held-missions`` (missions held for the owner; owner only)."""
        return self._client.get(self._path("list_held_missions", space=space))

    def explain_decision(self, space: str, decision_id: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/decisions/{decision_id}/explain`` (decision basis)."""
        return self._client.get(
            self._path("explain_decision", space=space, decision_id=decision_id)
        )

    def get_flow_policy(self, space: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/flow`` (clearances, labels, pending flows; owner only)."""
        return self._client.get(self._path("get_flow_policy", space=space))

    def set_clearance(self, space: str, label: str, target: str, level: str) -> httpx.Response:
        """``PUT /v0/spaces/{space}/flow/clearances/{label}/{target}`` (owner only)."""
        return self._client.put(
            self._path("set_clearance", space=space, label=label, target=target),
            json={"level": level},
        )

    def set_flow_label(self, space: str, event_type: str, sensitivity: str) -> httpx.Response:
        """``PUT /v0/spaces/{space}/flow/labels/{type}`` (owner only)."""
        return self._client.put(
            self._path("set_flow_label", space=space, type=event_type),
            json={"sensitivity": sensitivity},
        )

    def get_holding_policy(self, space: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/holding`` (``take_open`` per app; owner only)."""
        return self._client.get(self._path("get_holding_policy", space=space))

    def set_take_open(self, space: str, app: str, take_open: bool) -> httpx.Response:
        """``PUT /v0/spaces/{space}/holding/{app}`` (owner only)."""
        return self._client.put(
            self._path("set_take_open", space=space, app=app), json={"take_open": take_open}
        )

    def get_write_scope(self, space: str) -> httpx.Response:
        """``GET /v0/spaces/{space}/write-scope`` (the owner: every app; an app: its own)."""
        return self._client.get(self._path("get_write_scope", space=space))

    def report_write_targets(self, space: str, app: str, body: JsonBody) -> httpx.Response:
        """``PUT /v0/spaces/{space}/write-scope/{app}/targets`` (the app's own token only)."""
        return self._client.put(
            self._path("report_write_targets", space=space, app=app), json=_json(body)
        )

    def set_write_target(self, space: str, app: str, target: str, allowed: bool) -> httpx.Response:
        """``PUT /v0/spaces/{space}/write-scope/{app}/targets/{target}`` (owner only)."""
        return self._client.put(
            self._path("set_write_target", space=space, app=app, target=target),
            json={"allowed": allowed},
        )
