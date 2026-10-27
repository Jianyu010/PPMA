"""The owner's ``/_local/profiling`` routes (#1530 T02/T18): the saved switch and what is on.

Every test mounts the real routes behind the real ``/_local`` guards on a fake-backed app and a
real ``ProfilingController`` whose preference and log live under ``tmp_path`` — never the
installation's own config or data dir. Strict auth is on throughout, so ``OWNER`` is the install's
owner token and the tests can also show an app token cannot move the switch.

T02 (open, close, refresh, restart) is covered by the persistence and restart tests; T18
(rejections, ``no-store``, no debug leak) by the remaining ones.
"""

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api.app import create_app
from ppma.api.auth import StrictAuth
from ppma.api.local import LocalState
from ppma.bootstrap.profiling import SETTINGS_SCHEMA_VERSION, ProfilingController
from ppma.runtime.observe.activity import ActivityBoard
from ppma.runtime.observe.tap import CursorPool, LedgerTap
from tests.api import helpers
from tests.runtime import helpers as runtime_helpers

PATH = "/_local/profiling"
APP = "notes"
OWNER = "o" * 40
"""The install's owner token (>=32 characters, as ``StrictAuth`` requires)."""
AUTH = {"authorization": f"Bearer {OWNER}"}
JSON = helpers.JSON_HEADERS
LOOPBACK = ("127.0.0.1", 50000)
SENTINEL = "sk-profiling-sentinel-0123456789"
"""A fake prompt/secret; no response body may ever echo it."""

STATUS_FIELDS = {
    "enabled_requested",
    "enabled_effective",
    "state",
    "settings_revision",
    "dropped_records",
    "last_error_code",
    "log_path",
    "active_traces",
}


def _controller(root: Path) -> ProfilingController:
    """The real switch over ``root``: preference beside a fake ``engines.json``, log in data."""
    return ProfilingController(
        settings_path=root / "config" / "profiling.json",
        log_path=root / "logs" / "profile.jsonl",
    )


def _settings(root: Path) -> Path:
    return root / "config" / "profiling.json"


def _log(root: Path) -> Path:
    return root / "logs" / "profile.jsonl"


def _app(root: Path, control: ProfilingController) -> FastAPI:
    """A fake-backed app with the real ``/_local`` guards and the real profiling routes mounted."""
    built = runtime_helpers.build_runtime(root)
    return create_app(
        built.runtime,
        built.views,
        built.core,
        auth=StrictAuth(OWNER),
        local=LocalState(
            tap=LedgerTap(CursorPool()),
            activity=ActivityBoard(clock=runtime_helpers.utcnow, state=built.state),
        ),
        profiling=control,
    )


@contextmanager
def _running(root: Path) -> Iterator[FastAPI]:
    """An app over a fresh controller in ``root``, with the writer shut down afterwards."""
    control = _controller(root)
    app = _app(root, control)
    try:
        yield app
    finally:
        control.shutdown()


async def _get(
    app: FastAPI,
    *,
    headers: dict[str, str] | None = None,
    client: tuple[str, int] = LOOPBACK,
) -> helpers.Response:
    return await helpers.request(
        app, "GET", PATH, headers=AUTH if headers is None else headers, client=client
    )


async def _put(
    app: FastAPI,
    body: dict[str, Any] | bytes,
    *,
    headers: dict[str, str] | None = None,
    client: tuple[str, int] = LOOPBACK,
    content_type: str | None = "application/json",
) -> helpers.Response:
    sent = dict(AUTH)
    if content_type is not None:
        sent["content-type"] = content_type
    sent.update(headers or {})
    payload = body if isinstance(body, bytes) else helpers.json_body(body)
    return await helpers.request(app, "PUT", PATH, headers=sent, body=payload, client=client)


def _writer_threads() -> list[threading.Thread]:
    """The profiler writer threads alive now; reading a status must create none."""
    return [thread for thread in threading.enumerate() if thread.name == "ppma-profile-writer"]


@pytest.mark.anyio
async def test_a_fresh_install_is_off_and_a_status_read_is_read_only(tmp_path: Path) -> None:
    """T02/T18: off is the default, and a GET reports it without starting anything."""
    writers_before = _writer_threads()
    control = _controller(tmp_path)
    app = _app(tmp_path, control)
    try:
        first = await _get(app)
        second = await _get(app)

        assert first.status == 200
        assert first.header("cache-control") == "no-store"
        assert (
            first.json()
            == second.json()
            == {
                "enabled_requested": False,
                "enabled_effective": False,
                "state": "off",
                "settings_revision": 0,
                "dropped_records": 0,
                "last_error_code": None,
                "log_path": str(_log(tmp_path)),
                "active_traces": 0,
            }
        )
        # Reading the status created no preference, no log and no writer thread.
        assert not _settings(tmp_path).exists()
        assert not _log(tmp_path).exists()
        assert _writer_threads() == writers_before
        assert control.profiler.enabled is False

        # Even loading a preference that does not exist changes nothing and starts nothing.
        await control.start()
        assert control.status().state == "off"
        assert control.status().enabled_requested is False
        assert not _settings(tmp_path).exists()
        assert not _log(tmp_path).exists()
    finally:
        control.shutdown()


@pytest.mark.anyio
async def test_the_switch_persists_and_answers_the_servers_own_status(tmp_path: Path) -> None:
    """T02: open, refresh, close — the file and both reads agree, and nothing is cached."""
    with _running(tmp_path) as app:
        enabled = await _put(app, {"enabled": True, "expected_revision": 0})

        assert enabled.status == 200
        assert enabled.header("cache-control") == "no-store"
        body = enabled.json()
        assert set(body) == STATUS_FIELDS
        assert body["enabled_requested"] is True
        assert body["enabled_effective"] is True
        assert body["state"] == "on"
        assert body["settings_revision"] == 1
        assert body["dropped_records"] == 0
        assert body["last_error_code"] is None
        assert body["log_path"] == str(_log(tmp_path))
        assert json.loads(_settings(tmp_path).read_text()) == {
            "schema_version": SETTINGS_SCHEMA_VERSION,
            "revision": 1,
            "enabled": True,
        }
        assert _log(tmp_path).exists(), "an accepted ON opens the log it will write"

        # A second read (the page refreshed) sees what the server answered, not the file alone.
        refreshed = await _get(app)
        assert refreshed.status == 200
        assert refreshed.header("cache-control") == "no-store"
        assert refreshed.json() == body

        disabled = await _put(app, {"enabled": False, "expected_revision": 1})

        assert disabled.status == 200
        assert disabled.header("cache-control") == "no-store"
        assert disabled.json()["enabled_requested"] is False
        assert disabled.json()["enabled_effective"] is False
        assert disabled.json()["state"] == "off"
        assert disabled.json()["settings_revision"] == 2
        assert json.loads(_settings(tmp_path).read_text()) == {
            "schema_version": SETTINGS_SCHEMA_VERSION,
            "revision": 2,
            "enabled": False,
        }
        assert (await _get(app)).json()["state"] == "off"


@pytest.mark.anyio
async def test_a_stale_revision_is_a_conflict_and_the_saved_preference_stands(
    tmp_path: Path,
) -> None:
    """T18: a write from a stale read is refused and changes neither memory nor disk."""
    with _running(tmp_path) as app:
        assert (await _put(app, {"enabled": True, "expected_revision": 0})).status == 200

        stale = await _put(app, {"enabled": False, "expected_revision": 0})

        assert stale.status == 409
        assert stale.json()["error"] == "conflict"
        assert stale.json()["detail"] == "Profiling settings changed; read them and try again"
        assert str(tmp_path) not in stale.body.decode()
        assert json.loads(_settings(tmp_path).read_text()) == {
            "schema_version": SETTINGS_SCHEMA_VERSION,
            "revision": 1,
            "enabled": True,
        }
        current = await _get(app)
        assert current.json()["enabled_requested"] is True
        assert current.json()["enabled_effective"] is True
        assert current.json()["settings_revision"] == 1
        assert current.json()["state"] == "on"


@pytest.mark.anyio
async def test_a_restart_starts_from_the_saved_preference(tmp_path: Path) -> None:
    """T02: a new controller over the same files restores the preference it did not write."""
    first = _controller(tmp_path)
    first_app = _app(tmp_path, first)
    try:
        assert (await _put(first_app, {"enabled": True, "expected_revision": 0})).status == 200
        # The first controller has shut its writer down; the files stay.
    finally:
        first.shutdown()
    _log(tmp_path).unlink()

    restarted = _controller(tmp_path)
    restarted_app = _app(tmp_path, restarted)
    try:
        # A read before start must not load the preference and must not start collection.
        before = await _get(restarted_app)
        assert before.json()["enabled_requested"] is False
        assert before.json()["state"] == "off"
        assert not _log(tmp_path).exists()

        await restarted.start()

        after = await _get(restarted_app)
        assert after.status == 200
        assert after.json()["enabled_requested"] is True
        assert after.json()["enabled_effective"] is True
        assert after.json()["state"] == "on"
        assert after.json()["settings_revision"] == 1
        assert after.json()["log_path"] == str(_log(tmp_path))
        assert _log(tmp_path).exists()
    finally:
        restarted.shutdown()


@pytest.mark.anyio
@pytest.mark.parametrize("enabled", [1, 0, "true", "false", None])
async def test_the_switch_rejects_a_non_boolean_enabled(tmp_path: Path, enabled: object) -> None:
    """T18: a strict boolean only; ``1``, ``"true"`` and ``null`` are not booleans here."""
    with _running(tmp_path) as app:
        response = await _put(app, {"enabled": enabled, "expected_revision": 0})

        assert response.status == 422
        assert response.json()["error"] == "validation_error"
        assert "body.enabled" in response.json()["detail"]
        assert str(tmp_path) not in response.body.decode()
        assert not _settings(tmp_path).exists()
        assert (await _get(app)).json()["enabled_requested"] is False


@pytest.mark.anyio
async def test_the_write_rejects_fields_it_does_not_know(tmp_path: Path) -> None:
    """T18: extra fields (a request-chosen path, say), a missing switch and a loose revision."""
    with _running(tmp_path) as app:
        extra = await _put(
            app,
            {"enabled": True, "expected_revision": 0, "log_path": "/tmp/chosen-by-the-request"},
        )
        assert extra.status == 422
        assert extra.json()["error"] == "validation_error"
        assert "body.log_path" in extra.json()["detail"]
        assert "/tmp/chosen-by-the-request" not in extra.body.decode()

        missing = await _put(app, {"expected_revision": 0})
        assert missing.status == 422

        loose = await _put(app, {"enabled": True, "expected_revision": "1"})
        assert loose.status == 422

        assert not _settings(tmp_path).exists()
        assert (await _get(app)).json()["state"] == "off"


@pytest.mark.anyio
@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
async def test_the_write_requires_a_json_body(tmp_path: Path, content_type: str | None) -> None:
    """T18: a body that does not declare JSON is 415, before it is parsed or saved."""
    with _running(tmp_path) as app:
        response = await _put(app, b'{"enabled": true}', content_type=content_type)

        assert response.status == 415
        assert response.json()["error"] == "unsupported_media_type"
        assert response.json()["detail"] == "JSON body required"
        assert str(tmp_path) not in response.body.decode()
        assert not _settings(tmp_path).exists()


@pytest.mark.anyio
async def test_a_body_that_claims_json_but_is_not_is_a_validation_error(tmp_path: Path) -> None:
    """T18: malformed JSON is 422 and saves nothing."""
    with _running(tmp_path) as app:
        response = await _put(app, b"{not json")

        assert response.status == 422
        assert response.json()["error"] == "validation_error"
        assert str(tmp_path) not in response.body.decode()
        assert not _settings(tmp_path).exists()
        assert (await _get(app)).json()["state"] == "off"


@pytest.mark.anyio
async def test_a_cross_origin_request_is_forbidden_and_this_origin_is_allowed(
    tmp_path: Path,
) -> None:
    """T18: another site's page cannot read or move the switch; this install's page can."""
    with _running(tmp_path) as app:
        foreign = {"origin": "https://evil.example", "host": "testserver"}
        read = await _get(app, headers={**AUTH, **foreign})
        assert read.status == 403
        assert read.json()["error"] == "forbidden"
        assert "cross-origin" in read.json()["detail"].lower()
        assert str(tmp_path) not in read.body.decode()

        write = await _put(app, {"enabled": True, "expected_revision": 0}, headers=foreign)
        assert write.status == 403
        assert not _settings(tmp_path).exists()

        # Another scheme on the same host is another origin too.
        scheme = await _get(
            app, headers={**AUTH, "origin": "https://testserver", "host": "testserver"}
        )
        assert scheme.status == 403

        # A browser from another site says so even when it sends no Origin at all.
        cross_site = {"sec-fetch-site": "cross-site"}
        fetch_read = await _get(app, headers={**AUTH, **cross_site})
        assert fetch_read.status == 403
        assert fetch_read.json()["error"] == "forbidden"
        assert fetch_read.json()["detail"] == "Cross-origin profiling settings are forbidden"
        fetch_write = await _put(app, {"enabled": True, "expected_revision": 0}, headers=cross_site)
        assert fetch_write.status == 403
        assert not _settings(tmp_path).exists()

        # The two checks are independent: a same-origin Origin does not excuse a cross-site fetch.
        both = await _get(
            app,
            headers={
                **AUTH,
                "origin": "http://testserver",
                "host": "testserver",
                "sec-fetch-site": "cross-site",
            },
        )
        assert both.status == 403
        assert both.json()["detail"] == "Cross-origin profiling settings are forbidden"

        # The page this installation serves is the same origin, with no fetch metadata or its own.
        same = await _get(
            app,
            headers={**AUTH, "origin": "http://testserver", "host": "testserver"},
        )
        assert same.status == 200
        assert same.header("cache-control") == "no-store"
        assert same.json()["state"] == "off"

        same_site = await _get(app, headers={**AUTH, "sec-fetch-site": "same-origin"})
        assert same_site.status == 200
        assert same_site.header("cache-control") == "no-store"
        assert same_site.json()["state"] == "off"


@pytest.mark.anyio
async def test_the_switch_needs_the_owner_token(tmp_path: Path) -> None:
    """T18: no token or a wrong one is 401; a valid app token is 403, as on every local route."""
    with _running(tmp_path) as app:
        anonymous_read = await helpers.request(app, "GET", PATH)
        assert anonymous_read.status == 401
        anonymous_write = await helpers.request(
            app, "PUT", PATH, headers=JSON, body=b'{"enabled": true}'
        )
        assert anonymous_write.status == 401
        wrong = await helpers.request(
            app, "GET", PATH, headers={"authorization": "Bearer not-the-owner"}
        )
        assert wrong.status == 401

        owner_headers = {**AUTH, **JSON}
        registered = await helpers.request(
            app,
            "PUT",
            f"/v0/apps/{APP}/manifest",
            headers=owner_headers,
            body=helpers.json_body(helpers.manifest(APP)),
        )
        assert registered.status == 200, registered.body
        issued = await helpers.request(
            app,
            "POST",
            f"/v0/apps/{APP}/token",
            headers=owner_headers,
            body=helpers.json_body({"revoke_previous": False}),
        )
        assert issued.status == 200, issued.body
        app_headers = {"authorization": f"Bearer {issued.json()['token']}"}

        app_read = await helpers.request(app, "GET", PATH, headers=app_headers)
        assert app_read.status == 403
        assert app_read.json()["error"] == "forbidden"
        app_write = await helpers.request(
            app, "PUT", PATH, headers={**app_headers, **JSON}, body=b'{"enabled": true}'
        )
        assert app_write.status == 403
        assert not _settings(tmp_path).exists()

        # The owner still may.
        assert (await _get(app)).status == 200


@pytest.mark.anyio
async def test_a_non_loopback_peer_cannot_read_or_write_the_switch(tmp_path: Path) -> None:
    """T18: the routes serve this machine only, even with the owner token."""
    remote = ("10.0.0.7", 40000)
    with _running(tmp_path) as app:
        read = await _get(app, client=remote)
        assert read.status == 403
        assert "loopback" in read.json()["detail"]

        write = await _put(app, {"enabled": True, "expected_revision": 0}, client=remote)
        assert write.status == 403
        assert not _settings(tmp_path).exists()


@pytest.mark.anyio
async def test_an_unwritable_preference_is_an_opaque_503(tmp_path: Path) -> None:
    """T18/T02: a disk that refuses the write is 503, and the answer says nothing else."""
    (tmp_path / "config").write_text("not a directory, so the mkdir must fail")
    with _running(tmp_path) as app:
        response = await _put(app, {"enabled": True, "expected_revision": 0})

        assert response.status == 503
        assert response.json() == {
            "error": "unavailable",
            "detail": "Profiling settings could not be saved",
            "ids": [],
        }
        text = response.body.decode()
        for leaked in (
            str(tmp_path),
            str(_settings(tmp_path)),
            str(_log(tmp_path)),
            "profiling.json",
            "profile.jsonl",
            "Traceback",
            "FileExistsError",
            "Errno",
            "not a directory",
        ):
            assert leaked not in text

        # Nothing was saved and nothing is being collected; the fixed code is the whole story.
        # The status must not claim "off" as though the owner had chosen it (§12): a switch that
        # asked for collection and could not start it reports "error" instead.
        current = await _get(app)
        assert current.status == 200
        assert current.json()["enabled_requested"] is False
        assert current.json()["enabled_effective"] is False
        assert current.json()["state"] == "error"
        assert current.json()["state"] != "off"
        assert current.json()["last_error_code"] == "unwritable"
        assert not _settings(tmp_path).exists()


@pytest.mark.anyio
async def test_no_response_carries_a_prompt_a_log_line_a_secret_or_a_path(tmp_path: Path) -> None:
    """T18: the status is the only body shape, and only its ``log_path`` field names a path."""
    with _running(tmp_path) as app:
        assert (await _put(app, {"enabled": True, "expected_revision": 0})).status == 200
        # A prompt and a secret put where a careless route might read them back.
        with _log(tmp_path).open("a", encoding="utf-8") as log:
            log.write(json.dumps({"prompt": SENTINEL, "text": f"user asked: {SENTINEL}"}) + "\n")

        status = await _get(app)
        text = status.body.decode()
        assert SENTINEL not in text
        assert OWNER not in text

        body = status.json()
        assert set(body) == STATUS_FIELDS
        assert body.pop("log_path") == str(_log(tmp_path))
        assert str(tmp_path) not in json.dumps(body), "log_path is the only path a status names"

        # A rejected write does not echo the value it refused either.
        refused = await _put(
            app,
            {"enabled": True, "expected_revision": 0, "prompt": SENTINEL},
        )
        assert refused.status == 422
        assert SENTINEL not in refused.body.decode()
        assert str(tmp_path) not in refused.body.decode()
