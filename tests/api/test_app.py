"""Black-box tests of the API binding: auth, errors, reads, streams and the walkthrough.

Each test drives the real FastAPI app over a minimal ASGI client (docs/contract.md §8) so the
full binding — route mounting, auth, error mapping and SSE framing — is exercised end to end
against a fake-backed Runtime (docs/plans/2026-10-09-phase2-fake-backend.md).
"""

from pathlib import Path

import anyio
import pytest
from fastapi import HTTPException

from ppma_conformance.sse import SseEvent
from ppma_contracts.converse import ConverseDone, ConverseRequest
from ppma_contracts.dispatches import DispatchList
from ppma_contracts.envelope import Message
from ppma_contracts.errors import (
    APP_MISMATCH,
    BAD_REQUEST,
    COMMANDS_NOT_ACCEPTED,
    CONFLICT,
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
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.manifest import ManifestReceipt
from ppma_contracts.memory import MemoryView, MemoryViewList, StatementOrigin
from ppma_contracts.standard import PPMA_MEMORY_UPDATED, UI_NOTIFY
from tests.api import helpers

_SPACE = "space1"


@pytest.mark.anyio
async def test_every_route_requires_auth(tmp_path: Path) -> None:
    built = helpers.build_app(tmp_path)
    app = built.app
    token_id = new_ulid()
    cases: list[tuple[str, str, bytes, dict[str, str]]] = [
        (
            "PUT",
            "/v0/apps/notes/manifest",
            helpers.json_body(helpers.manifest()),
            helpers.JSON_HEADERS,
        ),
        (
            "POST",
            f"/v0/spaces/{_SPACE}/messages",
            helpers.json_body(MessageBatch(messages=[helpers.event(_SPACE, "notes.page_saved")])),
            helpers.JSON_HEADERS,
        ),
        ("GET", f"/v0/spaces/{_SPACE}/stream?app=notes", b"", {}),
        ("POST", "/v0/apps/notes/token", b"{}", helpers.JSON_HEADERS),
        ("DELETE", "/v0/apps/notes/token", b"", {}),
        (
            "POST",
            f"/v0/spaces/{_SPACE}/converse",
            helpers.json_body(ConverseRequest(app="notes", text="hi")),
            helpers.JSON_HEADERS,
        ),
        ("GET", f"/v0/spaces/{_SPACE}/memory/views", b"", {}),
        ("GET", f"/v0/spaces/{_SPACE}/memory/views/about_me", b"", {}),
        ("GET", f"/v0/spaces/{_SPACE}/dispatches", b"", {}),
        ("GET", f"/v0/spaces/{_SPACE}/dispatches/{token_id}", b"", {}),
        ("GET", f"/v0/spaces/{_SPACE}/decisions/{token_id}/explain", b"", {}),
    ]
    for method, path, body, headers in cases:
        response = await helpers.request(app, method, path, headers=headers, body=body)
        assert response.status == 401, f"{method} {path}: expected 401, got {response.status}"
        assert ErrorResponse.model_validate_json(response.body).error == UNAUTHORIZED


@pytest.mark.anyio
async def test_put_manifest_app_mismatch(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        response = await helpers.request(
            built.app,
            "PUT",
            "/v0/apps/calendar/manifest",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(helpers.manifest("notes")),
        )
        assert response.status == 422
        assert ErrorResponse.model_validate_json(response.body).error == APP_MISMATCH


@pytest.mark.anyio
async def test_batch_with_command_is_rejected_and_records_nothing(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        event_msg = helpers.event(_SPACE, "notes.page_saved")
        command_msg = helpers.command(_SPACE, "notes.touch", target="notes")
        response = await helpers.request(
            built.app,
            "POST",
            f"/v0/spaces/{_SPACE}/messages",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(MessageBatch(messages=[event_msg, command_msg])),
        )
        assert response.status == 422
        error = ErrorResponse.model_validate_json(response.body)
        assert error.error == COMMANDS_NOT_ACCEPTED
        assert error.ids == [command_msg.id]
        assert await built.ledger.head(_SPACE) == 0


@pytest.mark.anyio
async def test_validation_error_shape(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        response = await helpers.request(
            built.app,
            "POST",
            f"/v0/spaces/{_SPACE}/messages",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body({"messages": []}),
        )
        assert response.status == 422
        error = ErrorResponse.model_validate_json(response.body)
        assert error.error == VALIDATION
        assert error.detail


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "code"),
    [
        (400, BAD_REQUEST),
        (405, METHOD_NOT_ALLOWED),
        (409, CONFLICT),
        (413, PAYLOAD_TOO_LARGE),
        (415, UNSUPPORTED_MEDIA_TYPE),
        (503, UNAVAILABLE),
        (504, TIMEOUT),
        (418, BAD_REQUEST),
        (500, INTERNAL),
    ],
)
async def test_each_http_status_has_its_own_error_code(
    tmp_path: Path, status: int, code: str
) -> None:
    """A conflict or a timeout is not a ``validation_error`` (#1482)."""
    app = helpers.build_app(tmp_path).app

    async def refuse() -> None:
        raise HTTPException(status_code=status, detail="refused")

    app.add_api_route("/_test/refuse", refuse)
    response = await helpers.request(app, "GET", "/_test/refuse")
    assert response.status == status
    error = ErrorResponse.model_validate_json(response.body)
    assert (error.error, error.detail) == (code, "refused")


@pytest.mark.anyio
async def test_a_wrong_method_is_method_not_allowed(tmp_path: Path) -> None:
    app = helpers.build_app(tmp_path).app
    response = await helpers.request(
        app, "DELETE", f"/v0/spaces/{_SPACE}/memory/views", headers=helpers.AUTH
    )
    assert response.status == 405
    assert ErrorResponse.model_validate_json(response.body).error == METHOD_NOT_ALLOWED
    allow = {value.strip() for value in (response.header("allow") or "").split(",")}
    # RFC 9110 §15.5.6: a 405 names the allowed methods (#1501). FastAPI's APIRoute lists only
    # GET; Starlette's Route would add HEAD, which is just as allowed.
    assert "GET" in allow
    assert allow <= {"GET", "HEAD"}


@pytest.mark.anyio
async def test_an_http_exception_keeps_its_headers(tmp_path: Path) -> None:
    """``Retry-After`` on a 503 survives the error handler (#1501)."""
    app = helpers.build_app(tmp_path).app

    async def busy() -> None:
        raise HTTPException(status_code=503, detail="busy", headers={"Retry-After": "7"})

    app.add_api_route("/_test/busy", busy)
    response = await helpers.request(app, "GET", "/_test/busy")
    assert response.status == 503
    assert response.header("retry-after") == "7"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "cursor",
    [
        "abc",
        "01JABCDEFGHJKMNPQRSTVWXYZ0",
        "-1",
        "1.5",
        pytest.param("1" * 20, id="20-digits"),
        pytest.param("1" * 5000, id="5000-digits"),
    ],
)
async def test_a_malformed_last_event_id_is_refused(tmp_path: Path, cursor: str) -> None:
    """A cursor PPMA never issued is a 422 naming the header, not a replay from 0 (#1481).

    Past int64's 19 digits no ledger seq can match, and past 4300 digits ``int()`` itself raises
    (#1500). The time bound makes a regression to a 200 event stream fail instead of hang.
    """
    async with helpers.running_backend(tmp_path) as built:
        with anyio.fail_after(5):
            response = await helpers.request(
                built.app,
                "GET",
                f"/v0/spaces/{_SPACE}/stream?app=notes",
                headers=helpers.AUTH | {"Last-Event-ID": cursor},
            )
        assert response.status == 422
        error = ErrorResponse.model_validate_json(response.body)
        assert error.error == VALIDATION
        assert "Last-Event-ID" in error.detail


@pytest.mark.anyio
async def test_reads_return_not_found_when_missing(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        missing = new_ulid()
        cases = [
            (f"/v0/spaces/{_SPACE}/memory/views/conf-no-such-view"),
            (f"/v0/spaces/{_SPACE}/dispatches/{missing}"),
            (f"/v0/spaces/{_SPACE}/decisions/{missing}/explain"),
        ]
        for path in cases:
            response = await helpers.request(built.app, "GET", path, headers=helpers.AUTH)
            assert response.status == 404, path
            assert ErrorResponse.model_validate_json(response.body).error == NOT_FOUND


@pytest.mark.anyio
async def test_empty_read_lists_round_trip(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        for path in (f"/v0/spaces/{_SPACE}/memory/views", f"/v0/spaces/{_SPACE}/dispatches"):
            response = await helpers.request(built.app, "GET", path, headers=helpers.AUTH)
            assert response.status == 200
            if path.endswith("memory/views"):
                MemoryViewList.model_validate_json(response.body)
            else:
                DispatchList.model_validate_json(response.body)


@pytest.mark.anyio
async def test_walkthrough_manifest_request_command_outcome_explain(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        app = built.app

        put = await helpers.request(
            app,
            "PUT",
            "/v0/apps/notes/manifest",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(helpers.manifest()),
        )
        assert put.status == 200
        assert ManifestReceipt.model_validate_json(put.body).app == "notes"

        request_msg = helpers.event(_SPACE, "user.request", payload={"text": "remind me please"})
        post = await helpers.request(
            app,
            "POST",
            f"/v0/spaces/{_SPACE}/messages",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(MessageBatch(messages=[request_msg])),
        )
        assert post.status == 202
        assert IngestResult.model_validate_json(post.body).accepted == [request_msg.id]

        status, _, events = await helpers.read_sse(
            app,
            "GET",
            f"/v0/spaces/{_SPACE}/stream?app=notes",
            headers=helpers.AUTH,
            predicate=lambda sse: (
                sse.event == "command" and Message.model_validate_json(sse.data).type == UI_NOTIFY
            ),
        )
        assert status == 200
        command_sse = events[-1]
        command = Message.model_validate_json(command_sse.data)
        assert command.type == UI_NOTIFY
        assert command.target == "notes"
        assert command.decision_id is not None
        assert command_sse.id is not None

        outcome = helpers.event(
            _SPACE,
            "command.outcome",
            payload={"status": "executed", "path": "auto"},
            causation_id=command.id,
        )
        outcome_response = await helpers.request(
            app,
            "POST",
            f"/v0/spaces/{_SPACE}/messages",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(MessageBatch(messages=[outcome])),
        )
        assert outcome_response.status == 202

        explain = await helpers.request(
            app,
            "GET",
            f"/v0/spaces/{_SPACE}/decisions/{command.decision_id}/explain",
            headers=helpers.AUTH,
        )
        assert explain.status == 200
        explanation = Explanation.model_validate_json(explain.body)
        assert explanation.decision_id == command.decision_id
        assert explanation.rationale
        assert explanation.basis


@pytest.mark.anyio
async def test_stream_resume_delivers_only_later_entries(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        app = built.app
        corrections = [
            helpers.event(_SPACE, "user.correction", payload={"text": "I prefer mornings"}),
            helpers.event(_SPACE, "user.correction", payload={"text": "I like tea"}),
        ]
        for correction in corrections:
            response = await helpers.request(
                app,
                "POST",
                f"/v0/spaces/{_SPACE}/messages",
                headers=helpers.AUTH | helpers.JSON_HEADERS,
                body=helpers.json_body(MessageBatch(messages=[correction])),
            )
            assert response.status == 202

        seen: list[str] = []

        def two_memory_updates(sse: SseEvent) -> bool:
            if (
                sse.event == "event"
                and Message.model_validate_json(sse.data).type == PPMA_MEMORY_UPDATED
            ):
                seen.append(sse.data)
            return len(seen) >= 2

        _, _, events = await helpers.read_sse(
            app,
            "GET",
            f"/v0/spaces/{_SPACE}/stream?app=notes",
            headers=helpers.AUTH,
            predicate=two_memory_updates,
        )
        delivered = [
            sse
            for sse in events
            if Message.model_validate_json(sse.data).type == PPMA_MEMORY_UPDATED
        ]
        assert len(delivered) >= 2
        first_sse, second_sse = delivered[0], delivered[1]
        assert first_sse.id is not None
        assert second_sse.id is not None
        second_message = Message.model_validate_json(second_sse.data)

        _, _, resumed = await helpers.read_sse(
            app,
            "GET",
            f"/v0/spaces/{_SPACE}/stream?app=notes",
            headers=helpers.AUTH | {"Last-Event-ID": first_sse.id},
            max_events=1,
        )
        assert resumed
        assert Message.model_validate_json(resumed[0].data).id == second_message.id


@pytest.mark.anyio
async def test_converse_streams_done_frame_with_explainable_decision(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        app = built.app
        status, _, events = await helpers.read_sse(
            app,
            "POST",
            f"/v0/spaces/{_SPACE}/converse",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(ConverseRequest(app="notes", text="hello world")),
        )
        assert status == 200
        assert events, "converse streamed no frames"
        assert events[-1].event == "converse.done"
        done = ConverseDone.model_validate_json(events[-1].data)

        explain = await helpers.request(
            app,
            "GET",
            f"/v0/spaces/{_SPACE}/decisions/{done.decision_id}/explain",
            headers=helpers.AUTH,
        )
        assert explain.status == 200
        assert Explanation.model_validate_json(explain.body).decision_id == done.decision_id


@pytest.mark.anyio
async def test_user_correction_lands_in_memory_view(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        app = built.app
        correction = helpers.event(_SPACE, "user.correction", payload={"text": "I prefer mornings"})
        response = await helpers.request(
            app,
            "POST",
            f"/v0/spaces/{_SPACE}/messages",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(MessageBatch(messages=[correction])),
        )
        assert response.status == 202

        with anyio.fail_after(5.0):
            while (await built.views.memory_view(_SPACE, "about_me")) is None:
                await anyio.sleep(0.01)

        view_response = await helpers.request(
            app,
            "GET",
            f"/v0/spaces/{_SPACE}/memory/views/about_me",
            headers=helpers.AUTH,
        )
        assert view_response.status == 200
        view = MemoryView.model_validate_json(view_response.body)
        assert any(statement.origin is StatementOrigin.USER for statement in view.statements)
        assert any(statement.text == "I prefer mornings" for statement in view.statements)
