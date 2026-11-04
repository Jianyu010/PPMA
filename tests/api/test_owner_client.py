"""The owner's client for the loopback owner routes (#2229, ADR-0053).

The real app is served on a loopback port and driven with the client ``ppma`` uses, so the
paths, the bearer token, the record shape and every refusal go the way they do in production.
No model call, and no network beyond the loopback socket.
"""

import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

from ppma.api.auth import CredentialLookup, DevTokenAuth, Principal, Role, StrictAuth
from ppma.api.owner_client import (
    ATTENTION_PATH,
    OwnerClient,
    OwnerRefused,
    OwnerTimedOut,
    OwnerUnreachable,
    OwnerUnreadable,
    server_url,
)
from ppma.bootstrap import build
from ppma.core.delivery import PromotionState
from tests.api import delivery_kit, helpers

_OWNER = "o" * 40
_PENDING = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
_SEEN = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A5"
_UNKNOWN = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A9"


class _AppAuth:
    """An authenticator that says the caller is an app: the owner guard's 403."""

    async def check(self, token: str | None, credentials: CredentialLookup) -> Principal | None:
        return Principal(Role.APP, app="notes")


@pytest.mark.anyio
async def test_the_client_lists_the_spaces_deliveries_newest_first(tmp_path: Path) -> None:
    with delivery_kit.serving(tmp_path) as (base, state, _target):
        await delivery_kit.seed(
            state,
            delivery_kit.delivered(_PENDING, promotion=PromotionState.PENDING),
            delivery_kit.delivered(_SEEN, promotion=PromotionState.NONE, minute=5),
        )
        listed = OwnerClient(base, "test-token").deliveries()

    assert [record.delivery_id for record in listed] == [_SEEN, _PENDING]
    assert [record.promotion for record in listed] == [PromotionState.NONE, PromotionState.PENDING]


@pytest.mark.anyio
async def test_an_install_with_no_delivery_lists_nothing(tmp_path: Path) -> None:
    with delivery_kit.serving(tmp_path) as (base, _state, _target):
        assert OwnerClient(base, "test-token").deliveries() == []


@pytest.mark.anyio
async def test_the_client_activates_a_pending_publication_once(tmp_path: Path) -> None:
    with delivery_kit.serving(tmp_path) as (base, state, target):
        await delivery_kit.seed(
            state, delivery_kit.delivered(_PENDING, promotion=PromotionState.PENDING)
        )
        client = OwnerClient(base, "test-token")
        first = client.promote(_PENDING)
        again = client.promote(_PENDING)

    assert first.promotion is PromotionState.PROMOTED
    assert first.promotion_url == delivery_kit.URL
    assert first.promotion_at is not None
    assert again.promotion is PromotionState.PROMOTED
    assert len(target.promotions) == 1, "a second call must not call the target again"
    assert target.promotions[0].kind == "draft"
    assert target.promotions[0].expected_head == delivery_kit.HEAD


@pytest.mark.anyio
async def test_a_refusing_target_answers_a_failed_record(tmp_path: Path) -> None:
    target = delivery_kit.DraftTarget(refusal="still a draft upstream")
    with delivery_kit.serving(tmp_path, target=target) as (base, state, _target):
        await delivery_kit.seed(
            state, delivery_kit.delivered(_PENDING, promotion=PromotionState.PENDING)
        )
        record = OwnerClient(base, "test-token").promote(_PENDING)

    assert record.promotion is PromotionState.FAILED
    assert record.promotion_error == "still a draft upstream"


@pytest.mark.anyio
async def test_an_unknown_delivery_keeps_the_servers_sentence(tmp_path: Path) -> None:
    with (
        delivery_kit.serving(tmp_path) as (base, _state, _target),
        pytest.raises(OwnerRefused) as refused,
    ):
        OwnerClient(base, "test-token").promote(_UNKNOWN)
    assert refused.value.status == 409
    assert "no delivery" in refused.value.reason


@pytest.mark.anyio
async def test_a_policy_of_never_refuses_activation(tmp_path: Path) -> None:
    with delivery_kit.serving(tmp_path) as (base, state, _target):
        await delivery_kit.seed(
            state, delivery_kit.delivered(_PENDING, promotion=PromotionState.SKIPPED)
        )
        with pytest.raises(OwnerRefused) as refused:
            OwnerClient(base, "test-token").promote(_PENDING)
    assert refused.value.status == 409
    assert "never promote" in refused.value.reason


@pytest.mark.anyio
async def test_the_wrong_owner_token_is_refused(tmp_path: Path) -> None:
    with (
        delivery_kit.serving(tmp_path, auth=StrictAuth(_OWNER)) as (base, _state, _target),
        pytest.raises(OwnerRefused) as refused,
    ):
        OwnerClient(base, "a-token-the-server-never-took").deliveries()
    assert refused.value.status == 401


@pytest.mark.anyio
async def test_an_app_token_may_not_reach_the_owner_routes(tmp_path: Path) -> None:
    with (
        delivery_kit.serving(tmp_path, auth=_AppAuth()) as (base, _state, _target),
        pytest.raises(OwnerRefused) as refused,
    ):
        OwnerClient(base, "an-app-token").deliveries()
    assert refused.value.status == 403


def test_no_server_is_unreachable() -> None:
    with helpers.unserved() as base:
        client = OwnerClient(base, "test-token", timeout=5)
        with pytest.raises(OwnerUnreachable):
            client.deliveries()


def test_a_slow_server_times_out_rather_than_looking_absent() -> None:
    # A socket that accepts and never answers: the client must say "no answer in time", because
    # a promotion may still be running there (#2231 F2).
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        client = OwnerClient(f"http://127.0.0.1:{held.getsockname()[1]}", "test-token", timeout=0.5)
        with pytest.raises(OwnerTimedOut):
            client.deliveries()


@pytest.mark.parametrize("failure", [httpx.ConnectTimeout, httpx.PoolTimeout])
def test_a_connect_timeout_is_an_absent_server_not_a_slow_one(
    monkeypatch: pytest.MonkeyPatch, failure: type[httpx.TimeoutException]
) -> None:
    # No connection ever existed, so "it may still be working" is the wrong advice (#2231 F5).
    def boom(*_args: Any, **_named: Any) -> Any:
        raise failure("timed out")

    monkeypatch.setattr(httpx.Client, "request", boom)
    with pytest.raises(OwnerUnreachable) as raised:
        OwnerClient("https://ppma.example:8765", "test-token", timeout=1).deliveries()
    assert not isinstance(raised.value, OwnerTimedOut)
    assert "could not connect" in str(raised.value)


@pytest.mark.anyio
async def test_a_server_without_delivery_wired_says_so(tmp_path: Path) -> None:
    with delivery_kit.serving(tmp_path, wire=False) as (base, _state, _target):
        client = OwnerClient(base, "test-token")
        assert client.deliveries() == []
        with pytest.raises(OwnerRefused) as refused:
            client.promote(_PENDING)
    assert refused.value.status == 503
    assert "not wired" in refused.value.reason


@pytest.mark.anyio
async def test_the_client_ignores_an_environment_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An operator's proxy has no say in a loopback owner request; a client that honoured it
    # would send the owner token to that proxy instead of the server on this machine.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    # A host's own NO_PROXY would excuse the loopback from the check this test makes.
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    with delivery_kit.serving(tmp_path, auth=DevTokenAuth()) as (base, _state, _target):
        assert OwnerClient(base, "test-token").deliveries() == []


def test_a_bare_host_port_names_an_http_server() -> None:
    assert server_url("127.0.0.1:8765") == "http://127.0.0.1:8765"
    assert server_url("http://127.0.0.1:9000/") == "http://127.0.0.1:9000"
    assert server_url(" https://ppma.example:443 ") == "https://ppma.example:443"


@pytest.mark.parametrize("host", ["ppma.example", "10.0.0.7", "[2001:db8::1]"])
def test_plain_http_carries_the_owner_token_to_this_machine_only(host: str) -> None:
    # The token is the whole install; a non-loopback --server is a proxy in front of the server,
    # and the token must not cross it in the clear (#2231 F1).
    with pytest.raises(ValueError, match="not sent in the clear"):
        OwnerClient(f"http://{host}:8765", "test-token")


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8765",
        "http://127.0.0.1:8765",
        "http://127.0.0.2:8765",
        "http://[::1]:8765",
    ],
)
def test_a_loopback_server_may_speak_plain_http(url: str) -> None:
    assert OwnerClient(url, "test-token").base_url == url


def test_a_remote_server_needs_https() -> None:
    assert OwnerClient("https://ppma.example:8765", "test-token").base_url == (
        "https://ppma.example:8765"
    )


@pytest.mark.parametrize(
    "url", ["", "http://", "ftp://127.0.0.1:8765", "http://127.0.0.1:8765?x=1"]
)
def test_a_server_url_this_client_cannot_use_is_refused_at_once(url: str) -> None:
    with pytest.raises(ValueError, match="server URL"):
        OwnerClient(url, "test-token")


def test_an_empty_owner_token_is_refused_at_once() -> None:
    with pytest.raises(ValueError, match="token is empty"):
        OwnerClient("http://127.0.0.1:8765", " ")


def test_the_client_reads_the_attention_report() -> None:
    with helpers.served(build("fake")) as base:
        report = OwnerClient(base, "test-token").attention(days=2)

    assert report["space"] == "me"
    assert report["timezone"] == "UTC"
    assert len(report["daily"]) == 2
    assert report["totals"]["autonomous_share"] is None


def test_a_report_this_client_cannot_read_is_a_refusal() -> None:
    app = _app_returning({"daily": "not a list", "totals": {}})

    with helpers.served(app) as base, pytest.raises(OwnerUnreadable, match="attention report"):
        OwnerClient(base, "test-token").attention()


def _app_returning(answer: dict[str, Any]) -> Any:
    """A server that answers the attention route with exactly ``answer``."""
    from fastapi import FastAPI

    app = FastAPI()

    @app.get(ATTENTION_PATH)
    def attention() -> dict[str, Any]:
        return answer

    return app


def _row(**overrides: Any) -> dict[str, Any]:
    """One cohort row as ``AttentionMetrics`` writes it, with every field the report reads."""
    row: dict[str, Any] = {
        "date": "2026-11-03",
        "explicit_inputs": 2,
        "actions_executed": 1,
        "actions_auto": 1,
        "actions_asked": 0,
        "unknown_tools": 0,
        "actions_issued": 1,
        "questions": 0,
        "questions_dismissed": 0,
        "questions_unanswered_expired": 0,
        "calibration_samples": 1,
        "autonomous_share": 1.0,
        "outcome_proxy_brier": 0.1,
        "reliability": [],
    }
    row.update(overrides)
    return row


def _row_without(*missing: str) -> dict[str, Any]:
    """A cohort row with ``missing`` fields deleted: what a renamed or older answer looks like."""
    row = _row()
    for key in missing:
        del row[key]
    return row


def _report(**overrides: Any) -> dict[str, Any]:
    """A whole report as ``AttentionMetrics`` writes it, with any field replaced."""
    report: dict[str, Any] = {
        "space": "me",
        "truncated": False,
        "timezone": "UTC",
        "as_of": "2026-11-03T12:00:00+00:00",
        "totals": _row(date="2026-11-03"),
        "daily": [_row()],
    }
    report.update(overrides)
    return report


@pytest.mark.parametrize(
    "daily",
    [
        ["2026-11-03"],
        [_row_without("date")],
        [{**_row(), "date": 20261103}],
    ],
    ids=["a-string", "a-row-without-a-date", "a-number-for-a-date"],
)
def test_a_day_this_client_cannot_read_is_a_refusal(daily: list[Any]) -> None:
    app = _app_returning(_report(daily=daily))
    with helpers.served(app) as base, pytest.raises(OwnerUnreadable, match="attention report"):
        OwnerClient(base, "test-token").attention()


@pytest.mark.parametrize(
    "field",
    [
        "explicit_inputs",
        "actions_executed",
        "actions_auto",
        "questions",
        "questions_dismissed",
        "questions_unanswered_expired",
        "outcome_proxy_brier",
    ],
)
def test_a_missing_count_is_a_refusal_not_a_zero(field: str) -> None:
    # A day of 20 inputs whose field was renamed must never print as a compliant day of 0.
    row = _row(explicit_inputs=20)
    del row[field]

    app = _app_returning(_report(daily=[row]))
    with helpers.served(app) as base, pytest.raises(OwnerUnreadable, match="attention report"):
        OwnerClient(base, "test-token").attention()


@pytest.mark.parametrize(
    "totals",
    [
        {**_row(), "actions_auto": "1"},
        {key: value for key, value in _row().items() if key != "questions"},
        {**_row(), "outcome_proxy_brier": "0.1"},
    ],
    ids=["a-string-count", "a-missing-count", "a-string-brier"],
)
def test_totals_this_client_cannot_read_are_a_refusal(totals: dict[str, Any]) -> None:
    app = _app_returning(_report(totals=totals))
    with helpers.served(app) as base, pytest.raises(OwnerUnreadable, match="attention report"):
        OwnerClient(base, "test-token").attention()


@pytest.mark.parametrize(
    "overrides",
    [
        {"truncated": None},
        {"timezone": None},
        {"timezone": ""},
    ],
    ids=["no-truncation-flag", "no-timezone", "an-empty-timezone"],
)
def test_a_report_that_does_not_say_what_it_covers_is_a_refusal(
    overrides: dict[str, Any],
) -> None:
    app = _app_returning(_report(**overrides))
    with helpers.served(app) as base, pytest.raises(OwnerUnreadable, match="attention report"):
        OwnerClient(base, "test-token").attention()


@pytest.mark.parametrize("days", [0, 367])
def test_a_window_outside_one_to_366_days_is_refused_before_any_request(days: int) -> None:
    with pytest.raises(ValueError, match="days"):
        OwnerClient("http://127.0.0.1:8765", "test-token").attention(days=days)
