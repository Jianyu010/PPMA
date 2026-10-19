"""Strict auth (docs/contract.md §8, ADR-0030): runs only with ``PPMA_CONFORMANCE_AUTH=strict``.

The runner hands the suite the owner token; the suite registers apps and mints their tokens
itself, then checks the binding rules a strict backend must enforce.
"""

from collections.abc import Iterator

import httpx
import pytest

from ppma_conformance.builders import make_event, manifest_for, new_space
from ppma_conformance.client import ConformanceClient
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.envelope import Message, Source
from ppma_contracts.errors import FORBIDDEN, UNAUTHORIZED, ErrorResponse
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import IngestResult, MessageBatch
from ppma_contracts.tokens import AppToken, AppTokenRevocation

APP = "confstrict"
OTHER = "confother"


@pytest.fixture(scope="module")
def owner(base_url: str, owner_token: str, timeout: float) -> Iterator[ConformanceClient]:
    client = ConformanceClient(base_url, token=owner_token, timeout=timeout)
    yield client
    client.close()


def _mint(owner: ConformanceClient, app: str) -> str:
    registered = owner.put_manifest(app, manifest_for(app))
    assert registered.status_code == 200, registered.text
    minted = owner.issue_app_token(app)
    assert minted.status_code == 200, minted.text
    token = AppToken.model_validate_json(minted.content)
    assert token.app == app
    return token.token


def _error(name: str, response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, f"{name}: expected {status}, got {response.status_code}"
    assert ErrorResponse.model_validate_json(response.read()).error == code, name


def _event(space: str, app: str) -> Message:
    return make_event(space, f"{app}.touched", source=Source(app=app, app_version="1.0.0"))


@pytest.fixture
def app_client(
    owner: ConformanceClient, base_url: str, timeout: float
) -> Iterator[ConformanceClient]:
    client = ConformanceClient(base_url, token=_mint(owner, APP), timeout=timeout)
    yield client
    client.close()


def test_a_wrong_source_app_rejects_the_whole_batch_and_records_nothing(
    app_client: ConformanceClient,
) -> None:
    space = new_space()
    own = _event(space, APP)
    forged = _event(space, OTHER)

    rejected = app_client.post_messages(space, MessageBatch(messages=[own, forged]))
    _error("forged batch", rejected, 403, FORBIDDEN)

    again = app_client.post_messages(space, MessageBatch(messages=[own]))
    assert again.status_code == 202, again.text
    result = IngestResult.model_validate_json(again.content)
    assert result.accepted == [own.id], "the rejected batch must not have recorded its own event"


def test_another_apps_stream_is_refused(app_client: ConformanceClient) -> None:
    with app_client.stream(new_space(), app=OTHER) as response:
        _error("stream", response, 403, FORBIDDEN)


def test_an_app_token_is_refused_on_cross_app_reads_and_converse(
    app_client: ConformanceClient,
) -> None:
    space = new_space()
    _error("list_memory_views", app_client.list_memory_views(space), 403, FORBIDDEN)
    _error("get_memory_view", app_client.get_memory_view(space, "about_me"), 403, FORBIDDEN)
    _error("list_dispatches", app_client.list_dispatches(space), 403, FORBIDDEN)
    _error("get_dispatch", app_client.get_dispatch(space, new_ulid()), 403, FORBIDDEN)
    _error("list_plans", app_client.list_plans(space), 403, FORBIDDEN)
    _error("explain", app_client.explain_decision(space, new_ulid()), 403, FORBIDDEN)
    with app_client.converse(space, ConverseRequest(app=APP, text="hi")) as response:
        _error("converse", response, 403, FORBIDDEN)


def test_an_app_token_cannot_read_or_change_the_flow_policy(
    app_client: ConformanceClient,
) -> None:
    space = new_space()
    _error("get_flow_policy", app_client.get_flow_policy(space), 403, FORBIDDEN)
    _error("set_clearance", app_client.set_clearance(space, "health", APP, "full"), 403, FORBIDDEN)
    _error(
        "set_flow_label",
        app_client.set_flow_label(space, f"{APP}.thing_done", "general"),
        403,
        FORBIDDEN,
    )


def test_an_app_token_cannot_read_or_pin_take_open(app_client: ConformanceClient) -> None:
    space = new_space()
    _error("get_holding_policy", app_client.get_holding_policy(space), 403, FORBIDDEN)
    _error("set_take_open", app_client.set_take_open(space, APP, True), 403, FORBIDDEN)


def test_an_app_token_cannot_mint_or_revoke(app_client: ConformanceClient) -> None:
    _error("issue_app_token", app_client.issue_app_token(APP), 403, FORBIDDEN)
    _error("revoke_app_token", app_client.revoke_app_token(APP), 403, FORBIDDEN)


def test_a_revoked_token_is_unauthorized(
    owner: ConformanceClient, base_url: str, timeout: float
) -> None:
    with ConformanceClient(base_url, token=_mint(owner, APP), timeout=timeout) as client:
        space = new_space()
        before = client.post_messages(space, MessageBatch(messages=[_event(space, APP)]))
        assert before.status_code == 202, before.text

        revoked = owner.revoke_app_token(APP)
        assert revoked.status_code == 200, revoked.text
        assert AppTokenRevocation.model_validate_json(revoked.content).revoked >= 1

        after = client.post_messages(space, MessageBatch(messages=[_event(space, APP)]))
        _error("revoked token", after, 401, UNAUTHORIZED)
