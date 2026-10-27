"""Strict auth (docs/contract.md §8, ADR-0030): runs only with ``PPMA_CONFORMANCE_AUTH=strict``.

The runner hands the suite the owner token; the suite registers apps and mints their tokens
itself, then checks the binding rules a strict backend must enforce.
"""

import time
from collections.abc import Iterator
from datetime import timedelta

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
from ppma_contracts.write_scope import WriteScope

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
    _error("list_held_missions", app_client.list_held_missions(space), 403, FORBIDDEN)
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


def test_the_owner_token_is_not_an_app(owner: ConformanceClient) -> None:
    space = new_space()
    posted = owner.post_messages(space, MessageBatch(messages=[_event(space, APP)]))
    _error("owner post_messages", posted, 403, FORBIDDEN)
    with owner.stream(space, app=APP) as response:
        _error("owner stream", response, 403, FORBIDDEN)


def _rotate(owner: ConformanceClient, app: str, *, revoke_previous: bool) -> AppToken:
    rotated = owner.issue_app_token(app, revoke_previous=revoke_previous)
    assert rotated.status_code == 200, rotated.text
    return AppToken.model_validate_json(rotated.content)


def _expected_grace(rotation_grace: timedelta | None) -> tuple[timedelta, timedelta]:
    """The bounds a rotation's grace must lie in: the runner's shortened one, or five minutes."""
    if rotation_grace is None:
        return timedelta(minutes=4), timedelta(minutes=5, seconds=5)
    return rotation_grace - timedelta(seconds=1), rotation_grace + timedelta(seconds=1)


def test_a_rotated_token_stays_valid_for_the_grace_period(
    owner: ConformanceClient, base_url: str, timeout: float, rotation_grace: timedelta | None
) -> None:
    # The immediate half: the old token works right after a rotation, and the grace ends five
    # minutes on (or when the runner's shortened grace ends, #1503).
    app = "confrotate"
    with ConformanceClient(base_url, token=_mint(owner, app), timeout=timeout) as old:
        new = _rotate(owner, app, revoke_previous=False)
        assert new.previous_valid_until is not None
        grace = new.previous_valid_until - new.issued_at
        low, high = _expected_grace(rotation_grace)
        assert low < grace <= high, grace

        space = new_space()
        during = old.post_messages(space, MessageBatch(messages=[_event(space, app)]))
        assert during.status_code == 202, during.text
        with ConformanceClient(base_url, token=new.token, timeout=timeout) as fresh:
            posted = fresh.post_messages(space, MessageBatch(messages=[_event(space, app)]))
            assert posted.status_code == 202, posted.text


def test_a_rotated_token_turns_401_when_its_grace_ends(
    owner: ConformanceClient, base_url: str, timeout: float, rotation_grace: timedelta | None
) -> None:
    # A backend that kept previous tokens valid forever passes the test above (#1503). Waiting
    # out five minutes is too slow, so this half needs the runner's shortened grace.
    if rotation_grace is None:
        pytest.skip("PPMA_CONFORMANCE_ROTATION_GRACE not set; the grace is too long to wait out")
    app = "confexpire"
    with ConformanceClient(base_url, token=_mint(owner, app), timeout=timeout) as old:
        started = time.monotonic()
        new = _rotate(owner, app, revoke_previous=False)
        assert new.previous_valid_until is not None
        low, high = _expected_grace(rotation_grace)
        assert low < new.previous_valid_until - new.issued_at <= high
        # Wait the runner's grace out from before the rotation, plus the bound's slack.
        time.sleep(max(0.0, started + high.total_seconds() - time.monotonic()))
        space = new_space()
        after = old.post_messages(space, MessageBatch(messages=[_event(space, app)]))
        _error("token past its grace", after, 401, UNAUTHORIZED)
        with ConformanceClient(base_url, token=new.token, timeout=timeout) as fresh:
            posted = fresh.post_messages(space, MessageBatch(messages=[_event(space, app)]))
            assert posted.status_code == 202, posted.text


def test_revoke_previous_ends_the_old_token_at_once(
    owner: ConformanceClient, base_url: str, timeout: float
) -> None:
    app = "confleaked"
    with ConformanceClient(base_url, token=_mint(owner, app), timeout=timeout) as old:
        new = _rotate(owner, app, revoke_previous=True)
        space = new_space()
        after = old.post_messages(space, MessageBatch(messages=[_event(space, app)]))
        _error("revoked previous token", after, 401, UNAUTHORIZED)
        with ConformanceClient(base_url, token=new.token, timeout=timeout) as fresh:
            posted = fresh.post_messages(space, MessageBatch(messages=[_event(space, app)]))
            assert posted.status_code == 202, posted.text


def test_write_scope_reports_are_the_apps_and_pins_the_owners(
    owner: ConformanceClient, app_client: ConformanceClient, base_url: str, timeout: float
) -> None:
    space = new_space()
    targets = {"targets": [{"id": "work", "title": "Work"}]}
    _error("owner reports", owner.report_write_targets(space, APP, targets), 403, FORBIDDEN)
    _error(
        "another app's report",
        app_client.report_write_targets(space, OTHER, targets),
        403,
        FORBIDDEN,
    )
    reported = app_client.report_write_targets(space, APP, targets)
    assert reported.status_code == 200, reported.text

    _error("app pins", app_client.set_write_target(space, APP, "work", True), 403, FORBIDDEN)
    pinned = owner.set_write_target(space, APP, "work", True)
    assert pinned.status_code == 200, pinned.text

    with ConformanceClient(base_url, token=_mint(owner, OTHER), timeout=timeout) as other:
        reported = other.report_write_targets(
            space, OTHER, {"targets": [{"id": "x", "title": "X"}]}
        )
        assert reported.status_code == 200, reported.text
        own = WriteScope.model_validate_json(other.get_write_scope(space).content)
        assert [entry.app for entry in own.apps] == [OTHER], "an app reads only its own targets"
    everything = WriteScope.model_validate_json(owner.get_write_scope(space).content)
    assert {entry.app for entry in everything.apps} >= {APP, OTHER}
