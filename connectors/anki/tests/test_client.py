"""The AnkiConnect client speaks the add-on's wire format and types every failure (#1002)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from ppma_anki.client import API_VERSION, AnkiConnect, AnkiRefused, AnkiUnavailable

from .fake_anki import FakeAnki


def _answer(body: object, *, status: int = 200) -> httpx.MockTransport:
    """Serve one canned answer so a client test needs no fake collection."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)


def _text(body: str, *, status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=body)

    return httpx.MockTransport(handler)


def _run(client: AnkiConnect, action: str, **params: object) -> object:
    """Call one action and close the client, whatever the answer was."""

    async def call() -> object:
        try:
            return await client.call(action, **params)
        finally:
            await client.aclose()

    return asyncio.run(call())


def _version(client: AnkiConnect) -> int:
    async def call() -> int:
        try:
            return await client.version()
        finally:
            await client.aclose()

    return asyncio.run(call())


def test_a_normalised_loopback_address_keeps_the_configured_port() -> None:
    assert AnkiConnect("http://localhost:8766").url == "http://127.0.0.1:8766"


def test_a_non_loopback_address_is_refused() -> None:
    with pytest.raises(AnkiUnavailable):
        AnkiConnect("http://192.168.1.5:8765")


def test_the_result_is_returned_and_the_version_is_checked() -> None:
    fake = FakeAnki(decks=("Default", "Spanish"))
    assert _run(AnkiConnect(transport=fake.transport()), "deckNames") == ["Default", "Spanish"]
    assert fake.calls == ["deckNames"]
    assert _version(AnkiConnect(transport=fake.transport())) == API_VERSION


def test_an_older_api_version_is_unavailable_with_its_number() -> None:
    fake = FakeAnki(version=API_VERSION - 1)
    with pytest.raises(AnkiUnavailable, match="API version"):
        _version(AnkiConnect(transport=fake.transport()))


def test_an_add_on_refusal_is_typed() -> None:
    fake = FakeAnki()
    fake.refusals = {"deckNames": "collection is locked"}
    with pytest.raises(AnkiRefused, match="collection is locked"):
        _run(AnkiConnect(transport=fake.transport()), "deckNames")


def test_a_closed_port_is_unavailable_not_empty() -> None:
    fake = FakeAnki()
    fake.down = True
    with pytest.raises(AnkiUnavailable, match="not reachable"):
        _run(AnkiConnect(transport=fake.transport()), "deckNames")


def test_a_foreign_json_body_is_unavailable_not_empty() -> None:
    with pytest.raises(AnkiUnavailable, match="unexpected body"):
        _run(AnkiConnect(transport=_answer({"hello": "world"})), "deckNames")


def test_an_http_failure_is_unavailable() -> None:
    with pytest.raises(AnkiUnavailable, match="HTTP 502"):
        _run(AnkiConnect(transport=_text("bad gateway", status=502)), "deckNames")


def test_a_non_json_answer_is_unavailable() -> None:
    with pytest.raises(AnkiUnavailable, match="not JSON"):
        _run(AnkiConnect(transport=_text("<html>login</html>")), "deckNames")


def test_a_redirect_is_not_followed_as_if_it_were_an_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"location": "http://127.0.0.1:9999/"})

    client = AnkiConnect(transport=httpx.MockTransport(handler))
    with pytest.raises(AnkiUnavailable, match="HTTP 307"):
        _run(client, "deckNames")


def test_every_answer_is_one_bounded_post() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"result": API_VERSION, "error": None})

    _run(AnkiConnect(transport=httpx.MockTransport(handler)), "version")
    assert seen == [{"action": "version", "version": API_VERSION, "params": {}}]
