"""Unit tests for the HTTP client: route-table URL building and the bearer header."""

import json
from collections.abc import Callable
from contextlib import AbstractContextManager

import httpx

from ppma_conformance.builders import conformance_manifest, make_event
from ppma_conformance.client import ConformanceClient
from ppma_contracts.ingest import MessageBatch


def _capture(token: str | None, call: Callable[[ConformanceClient], object]) -> httpx.Request:
    captured: httpx.Request | None = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured
        captured = request
        return httpx.Response(200, json={})

    client = ConformanceClient(
        "http://example.test", token=token, transport=httpx.MockTransport(handler)
    )
    try:
        call(client)
    finally:
        client.close()
    assert captured is not None
    return captured


def _enter(context: AbstractContextManager[httpx.Response]) -> None:
    with context as response:
        response.read()


def test_put_manifest_builds_url_and_sends_bearer() -> None:
    request = _capture("secret", lambda c: c.put_manifest("conformance", conformance_manifest()))
    assert request.method == "PUT"
    assert request.url.path == "/v0/apps/conformance/manifest"
    assert request.headers["authorization"] == "Bearer secret"


def test_post_messages_serializes_batch() -> None:
    event = make_event("conf-1", "conformance.touch")

    def call(c: ConformanceClient) -> None:
        c.post_messages("conf-1", MessageBatch(messages=[event]))

    request = _capture("token", call)
    assert request.method == "POST"
    assert request.url.path == "/v0/spaces/conf-1/messages"
    body = json.loads(request.content)
    assert body["messages"][0]["id"] == event.id


def test_raw_dict_body_is_passed_through() -> None:
    def call(c: ConformanceClient) -> None:
        c.post_messages("conf-1", {"messages": []})

    request = _capture("token", call)
    assert json.loads(request.content) == {"messages": []}


def test_stream_sets_app_query_and_last_event_id_header() -> None:
    def call(c: ConformanceClient) -> None:
        _enter(c.stream("conf-1", app="conformance", last_event_id="7"))

    request = _capture("token", call)
    assert request.method == "GET"
    assert request.url.path == "/v0/spaces/conf-1/stream"
    assert request.url.params["app"] == "conformance"
    assert request.headers["last-event-id"] == "7"


def test_no_token_omits_authorization_header() -> None:
    request = _capture(None, lambda c: c.list_dispatches("conf-1"))
    assert request.method == "GET"
    assert request.url.path == "/v0/spaces/conf-1/dispatches"
    assert "authorization" not in request.headers


def test_token_routes_build_urls_from_the_route_table() -> None:
    minted = _capture("owner", lambda c: c.issue_app_token("notes", revoke_previous=True))
    assert (minted.method, minted.url.path) == ("POST", "/v0/apps/notes/token")
    assert json.loads(minted.content) == {"revoke_previous": True}
    revoked = _capture("owner", lambda c: c.revoke_app_token("notes"))
    assert (revoked.method, revoked.url.path) == ("DELETE", "/v0/apps/notes/token")
