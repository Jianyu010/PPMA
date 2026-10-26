"""Auth: every route requires a bearer token (docs/contract.md §8)."""

import httpx

from ppma_conformance.builders import (
    TOUCH_TOOL,
    conformance_manifest,
    make_event,
    manifest_for,
    new_space,
)
from ppma_conformance.client import ConformanceClient
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.errors import FORBIDDEN, UNAUTHORIZED, ErrorResponse
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch


def _assert_unauthorized(name: str, response: httpx.Response) -> None:
    assert response.status_code == 401, f"{name}: expected 401, got {response.status_code}"
    # The stream and converse routes use ``client.stream``, so their responses are streaming
    # and must be read into memory before the body can be validated.
    error = ErrorResponse.model_validate_json(response.read())
    assert error.error == UNAUTHORIZED


def test_every_route_requires_auth(base_url: str) -> None:
    client = ConformanceClient(base_url, token=None)
    space = new_space()
    event = make_event(space, TOUCH_TOOL)

    try:
        _assert_unauthorized(
            "put_manifest", client.put_manifest("conformance", conformance_manifest())
        )
        _assert_unauthorized(
            "post_messages", client.post_messages(space, MessageBatch(messages=[event]))
        )
        with client.stream(space, app="conformance") as response:
            _assert_unauthorized("stream", response)
        with client.converse(space, ConverseRequest(app="conformance", text="hi")) as response:
            _assert_unauthorized("converse", response)
        _assert_unauthorized("list_memory_views", client.list_memory_views(space))
        _assert_unauthorized("get_memory_view", client.get_memory_view(space, "about_me"))
        _assert_unauthorized("list_dispatches", client.list_dispatches(space))
        _assert_unauthorized("get_dispatch", client.get_dispatch(space, new_ulid()))
        _assert_unauthorized("explain_decision", client.explain_decision(space, new_ulid()))
    finally:
        client.close()


def test_built_in_app_ids_are_forbidden(client: ConformanceClient) -> None:
    # In dev auth the token is the owner and every app; in strict auth it is the owner. Either
    # way PPMA's own app ids are refused (#607): no linked app may register or hold a token.
    for app in ("files", "inbox"):
        manifest = client.put_manifest(app, manifest_for(app))
        assert manifest.status_code == 403, f"{app} manifest: {manifest.status_code}"
        assert ErrorResponse.model_validate_json(manifest.text).error == FORBIDDEN
        token = client.issue_app_token(app)
        assert token.status_code == 403, f"{app} token: {token.status_code}"
        assert ErrorResponse.model_validate_json(token.text).error == FORBIDDEN
