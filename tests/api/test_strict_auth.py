"""Strict auth v0 at the API (ADR-0030): owner and app tokens, binding, owner-only reads.

Every test runs the real API over the fake-backed Runtime with ``StrictAuth``: the owner token is
fixed, app tokens are minted through ``POST /v0/apps/{app}/token``.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest

from ppma.api.auth import StrictAuth
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.errors import FORBIDDEN, NOT_FOUND, UNAUTHORIZED, VALIDATION, ErrorResponse
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.tokens import AppToken, AppTokenRequest, AppTokenRevocation
from tests.api import helpers

_SPACE = "space1"
_OWNER = "owner-secret-0123456789abcdefghijklmnop"


def _bearer(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


_OWNER_HEADERS = _bearer(_OWNER) | helpers.JSON_HEADERS


@asynccontextmanager
async def _strict(root: Path) -> AsyncIterator[helpers.AppBuilt]:
    async with helpers.running_backend(root, auth=StrictAuth(_OWNER)) as built:
        yield built


async def _register(built: helpers.AppBuilt, app: str) -> None:
    response = await helpers.request(
        built.app,
        "PUT",
        f"/v0/apps/{app}/manifest",
        headers=_OWNER_HEADERS,
        body=helpers.json_body(helpers.manifest(app)),
    )
    assert response.status == 200, response.body


async def _mint(built: helpers.AppBuilt, app: str, *, revoke_previous: bool = False) -> str:
    response = await helpers.request(
        built.app,
        "POST",
        f"/v0/apps/{app}/token",
        headers=_OWNER_HEADERS,
        body=helpers.json_body(AppTokenRequest(revoke_previous=revoke_previous)),
    )
    assert response.status == 200, response.body
    issued = AppToken.model_validate_json(response.body)
    assert issued.app == app
    return issued.token


async def _app(built: helpers.AppBuilt, app: str) -> str:
    await _register(built, app)
    return await _mint(built, app)


def _assert_error(response: helpers.Response, status: int, code: str) -> None:
    assert response.status == status, (response.status, response.body)
    assert ErrorResponse.model_validate_json(response.body).error == code


async def _post(built: helpers.AppBuilt, token: str, *messages: object) -> helpers.Response:
    return await helpers.request(
        built.app,
        "POST",
        f"/v0/spaces/{_SPACE}/messages",
        headers=_bearer(token) | helpers.JSON_HEADERS,
        body=helpers.json_body(MessageBatch.model_validate({"messages": list(messages)})),
    )


@pytest.mark.anyio
async def test_an_unknown_token_is_unauthorized(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        response = await helpers.request(
            built.app, "GET", f"/v0/spaces/{_SPACE}/dispatches", headers=_bearer("guess")
        )
        _assert_error(response, 401, UNAUTHORIZED)


@pytest.mark.anyio
async def test_only_the_owner_mints_and_revokes(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        notes = await _app(built, "notes")
        await _register(built, "mail")
        for method in ("POST", "DELETE"):
            response = await helpers.request(
                built.app,
                method,
                "/v0/apps/mail/token",
                headers=_bearer(notes) | helpers.JSON_HEADERS,
                body=b"{}" if method == "POST" else b"",
            )
            _assert_error(response, 403, FORBIDDEN)


@pytest.mark.anyio
async def test_minting_for_an_unregistered_app_is_not_found(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        response = await helpers.request(
            built.app, "POST", "/v0/apps/mail/token", headers=_OWNER_HEADERS, body=b"{}"
        )
        _assert_error(response, 404, NOT_FOUND)


@pytest.mark.anyio
async def test_the_manifest_is_the_owners_or_its_own_apps(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        notes = await _app(built, "notes")
        await _register(built, "mail")
        own = await helpers.request(
            built.app,
            "PUT",
            "/v0/apps/notes/manifest",
            headers=_bearer(notes) | helpers.JSON_HEADERS,
            body=helpers.json_body(helpers.manifest("notes", version="2.0.0")),
        )
        other = await helpers.request(
            built.app,
            "PUT",
            "/v0/apps/mail/manifest",
            headers=_bearer(notes) | helpers.JSON_HEADERS,
            body=helpers.json_body(helpers.manifest("mail", version="2.0.0")),
        )
        assert own.status == 200
        _assert_error(other, 403, FORBIDDEN)


@pytest.mark.anyio
async def test_an_app_posts_only_as_itself_and_a_wrong_source_records_nothing(
    tmp_path: Path,
) -> None:
    async with _strict(tmp_path) as built:
        notes = await _app(built, "notes")
        own = helpers.event(_SPACE, "notes.page_saved", app="notes")
        forged = helpers.event(_SPACE, "mail.received", app="mail")

        rejected = await _post(built, notes, own, forged)
        _assert_error(rejected, 403, FORBIDDEN)
        assert ErrorResponse.model_validate_json(rejected.body).ids == [forged.id]
        assert await built.ledger.head(_SPACE) == 0

        accepted = await _post(built, notes, own)
        assert accepted.status == 202
        assert IngestResult.model_validate_json(accepted.body).accepted == [own.id]


@pytest.mark.anyio
async def test_the_owner_token_is_not_an_app(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        response = await _post(built, _OWNER, helpers.event(_SPACE, "notes.page_saved"))
        _assert_error(response, 403, FORBIDDEN)
        assert await built.ledger.head(_SPACE) == 0


@pytest.mark.anyio
async def test_an_app_streams_only_its_own_commands(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        notes = await _app(built, "notes")
        other = await helpers.request(
            built.app, "GET", f"/v0/spaces/{_SPACE}/stream?app=mail", headers=_bearer(notes)
        )
        _assert_error(other, 403, FORBIDDEN)

        status, _, body = await helpers.open_stream(
            built.app, "GET", f"/v0/spaces/{_SPACE}/stream?app=notes", headers=_bearer(notes)
        )
        try:
            assert status == 200
            await anext(body)
        finally:
            await body.aclose()


@pytest.mark.anyio
async def test_cross_app_reads_and_converse_are_the_owners(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        notes = await _app(built, "notes")
        missing = new_ulid()
        reads = [
            f"/v0/spaces/{_SPACE}/memory/views",
            f"/v0/spaces/{_SPACE}/memory/views/about_me",
            f"/v0/spaces/{_SPACE}/dispatches",
            f"/v0/spaces/{_SPACE}/dispatches/{missing}",
            f"/v0/spaces/{_SPACE}/plans",
            f"/v0/spaces/{_SPACE}/decisions/{missing}/explain",
        ]
        for path in reads:
            refused = await helpers.request(built.app, "GET", path, headers=_bearer(notes))
            _assert_error(refused, 403, FORBIDDEN)
            owner = await helpers.request(built.app, "GET", path, headers=_bearer(_OWNER))
            assert owner.status in {200, 404}, path

        converse = await helpers.request(
            built.app,
            "POST",
            f"/v0/spaces/{_SPACE}/converse",
            headers=_bearer(notes) | helpers.JSON_HEADERS,
            body=helpers.json_body(ConverseRequest(app="notes", text="hi")),
        )
        _assert_error(converse, 403, FORBIDDEN)


@pytest.mark.anyio
async def test_a_revoked_token_is_unauthorized(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        notes = await _app(built, "notes")
        response = await helpers.request(
            built.app, "DELETE", "/v0/apps/notes/token", headers=_bearer(_OWNER)
        )
        assert response.status == 200
        assert AppTokenRevocation.model_validate_json(response.body).revoked == 1

        after = await _post(built, notes, helpers.event(_SPACE, "notes.page_saved"))
        _assert_error(after, 401, UNAUTHORIZED)


@pytest.mark.anyio
async def test_a_lost_token_is_replaced_without_grace(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        lost = await _app(built, "notes")
        rotated = await _mint(built, "notes")
        assert (await _post(built, lost, helpers.event(_SPACE, "notes.a"))).status == 202

        fresh = await _mint(built, "notes", revoke_previous=True)
        _assert_error(await _post(built, lost, helpers.event(_SPACE, "notes.b")), 401, UNAUTHORIZED)
        _assert_error(
            await _post(built, rotated, helpers.event(_SPACE, "notes.c")), 401, UNAUTHORIZED
        )
        assert (await _post(built, fresh, helpers.event(_SPACE, "notes.d"))).status == 202


@pytest.mark.anyio
async def test_dev_auth_lets_any_token_mint_and_post_as_any_app(tmp_path: Path) -> None:
    async with helpers.running_backend(tmp_path) as built:
        await helpers.request(
            built.app,
            "PUT",
            "/v0/apps/notes/manifest",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=helpers.json_body(helpers.manifest("notes")),
        )
        minted = await helpers.request(
            built.app,
            "POST",
            "/v0/apps/notes/token",
            headers=helpers.AUTH | helpers.JSON_HEADERS,
            body=b"{}",
        )
        assert minted.status == 200
        posted = await _post(built, "dev", helpers.event(_SPACE, "mail.received", app="mail"))
        assert posted.status == 202


@pytest.mark.anyio
@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_a_malformed_app_id_on_the_token_routes_is_a_validation_error(
    tmp_path: Path, method: str
) -> None:
    async with _strict(tmp_path) as built:
        response = await helpers.request(
            built.app,
            method,
            "/v0/apps/Bad-App/token",
            headers=_OWNER_HEADERS,
            body=b"{}" if method == "POST" else b"",
        )
        _assert_error(response, 422, VALIDATION)


@pytest.mark.anyio
async def test_revoking_a_token_ends_its_open_stream(tmp_path: Path) -> None:
    async with _strict(tmp_path) as built:
        notes = await _app(built, "notes")
        status, _, body = await helpers.open_stream(
            built.app, "GET", f"/v0/spaces/{_SPACE}/stream?app=notes", headers=_bearer(notes)
        )
        try:
            assert status == 200
            await anext(body)
            revoked = await helpers.request(
                built.app, "DELETE", "/v0/apps/notes/token", headers=_bearer(_OWNER)
            )
            assert revoked.status == 200
            with anyio.fail_after(2):
                async for _ in body:
                    pass  # heartbeats until the stream notices the revocation and ends
        finally:
            await body.aclose()
