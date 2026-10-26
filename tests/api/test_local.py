"""The loopback ``/_local`` observation routes: ledger, status, settle (#113, ADR-0031).

Runs the real ``ppma.bootstrap.build`` app on both profiles over the fake agent and drives it
over the ASGI test client. No model call, no clock move.
"""

import platform
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import ppma.api.local as local_routes
import ppma.cli as cli
import ppma_contracts
from ppma.bootstrap import build
from ppma.common.version import build_version, install_record
from ppma.core import filters
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.errors import CONFLICT, TIMEOUT
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers

AUTH = helpers.AUTH
JSON = helpers.JSON_HEADERS
SPACE = "me"
OWNER = "o" * 40


@asynccontextmanager
async def running(tmp_path: Path, profile: str = "default", **kwargs: Any) -> AsyncIterator[Any]:
    """Build the app and run its lifespan."""
    if profile == "default":
        kwargs.setdefault("data_dir", tmp_path / "data")
    app = build(profile, **kwargs)
    async with app.router.lifespan_context(app):
        yield app


async def _register(app: Any, name: str = "notes") -> None:
    response = await helpers.request(
        app,
        "PUT",
        f"/v0/apps/{name}/manifest",
        headers={**AUTH, **JSON},
        body=helpers.json_body(helpers.manifest(name)),
    )
    assert response.status == 200, response.body


async def _ingest(app: Any, message: Any) -> None:
    response = await helpers.request(
        app,
        "POST",
        f"/v0/spaces/{SPACE}/messages",
        headers={**AUTH, **JSON},
        body=helpers.json_body(MessageBatch(messages=[message])),
    )
    assert response.status == 202, response.body


async def _get(app: Any, path: str) -> Any:
    response = await helpers.request(app, "GET", path, headers=AUTH)
    assert response.status == 200, response.body
    return response.json()


async def _settle(app: Any, timeout: float = 5.0) -> Any:
    response = await helpers.request(
        app,
        "POST",
        f"/_local/settle?space={SPACE}",
        headers={**AUTH, **JSON},
        body=helpers.json_body({"timeout": timeout}),
    )
    assert response.status == 200, response.body
    return response.json()


@pytest.mark.anyio
@pytest.mark.parametrize("profile", ["default", "fake"])
async def test_status_ledger_and_settle_follow_a_request(
    tmp_path: Path, profile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_WORKERS", raising=False)  # the default: on (#990 F3)
    async with running(tmp_path, profile) as app:
        status = await _get(app, f"/_local/status?space={SPACE}")
        assert status["version"] == build_version()  # ADR-0021 Amendment 14
        assert status["state"] == "idle"
        assert status["head"] == 0
        assert status["inference"]["mode"] == "live"
        assert status["inference"]["cassette"] is None
        assert status["inference"]["live"]["asks"] == 0
        assert status["calibration"]["judged"] == 0  # #821: no judged outcome yet, no score
        assert status["calibration"]["brier"] is None
        # #918: the workers block is there, all zeros, before any Worker exists.
        assert status["workers"]["enabled"] is True
        assert status["workers"]["live"] == {"idle": 0, "running": 0, "pending": 0}
        assert status["workers"]["mission_cache"]["read_tokens"] == 0

        await _register(app)
        await _ingest(
            app, helpers.event(SPACE, "user.request", payload={"text": "remind me to stretch"})
        )
        settled = await _settle(app)
        assert settled["issued"].get("notes", 0) >= 1

        ledger = await _get(app, f"/_local/ledger?space={SPACE}&limit=10000")
        kinds = {entry["kind"] for entry in ledger["entries"]}
        assert {"event", "decision", "command"} <= kinds
        assert ledger["head"] == settled["head"] == ledger["entries"][-1]["cursor"]
        assert ledger["first"] == 1

        status = await _get(app, f"/_local/status?space={SPACE}")
        assert status["inference"]["live"]["asks"] > 0
        assert status["inference"]["hits"]["asks"] == 0
        assert status["inference"]["misses"] == 0
        phases = {activity["phase"] for activity in status["recent"]}
        assert "intake" in phases
        # The command waits for an outcome from notes, which holds no stream: nothing is owed,
        # but the status still names it as waiting.
        assert status["state"] == "waiting"
        assert any(wait["kind"] == "command" for wait in status["waiting_for"])


@pytest.mark.anyio
async def test_filters_lists_the_intake_filters_and_starts_empty(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        body = await _get(app, "/_local/filters")
    assert body == {"space": "me", "filters": []}


async def _set_filter(app: Any, filter_id: str = "mine") -> None:
    """A user's filter, as the Commander would have installed it (#1116)."""
    record = filters.IntakeFilter(
        filter_id=filter_id,
        match="code:*",
        exceptions=("code:*|label=nightly-failure",),
        reason="the user asked to hear only of nightly failures",
        installed_at=datetime(2026, 10, 22, 9, tzinfo=UTC),
        installed_by="01J0000000000000000000DC01",
        set_by="user",
    )
    await app.state.views._state.commit(
        SPACE,
        [StateChange(filters.active_key(filter_id), record.model_dump(mode="json"))],
        CommitProvenance(
            actor="test", trigger="install", decision_id=None, basis=(), at=datetime.now(UTC)
        ),
    )


async def _lift(app: Any, filter_id: str, body: dict[str, Any] | None = None) -> Any:
    return await helpers.request(
        app,
        "POST",
        f"/_local/filters/{filter_id}/lift",
        headers={**AUTH, **JSON},
        body=helpers.json_body(body) if body is not None else b"",
    )


@pytest.mark.anyio
async def test_the_owner_lifts_a_filter_and_explain_reads_their_action(tmp_path: Path) -> None:
    """#1149: Stop filtering commits a decision; the filter shows lifted, in plain words."""
    async with running(tmp_path) as app:
        await _set_filter(app)
        listed = (await _get(app, "/_local/filters"))["filters"]
        assert [row["status"] for row in listed] == ["active"]
        assert listed[0]["holds"] == "code events"
        assert listed[0]["except"] == ["code events labelled nightly-failure"]

        response = await _lift(app, "mine", {"reread": 0})
        assert response.status == 200, response.body
        lifted = response.json()
        assert (lifted["filter_id"], lifted["released"]) == ("mine", 0)

        row = (await _get(app, "/_local/filters"))["filters"][0]
        assert row["status"] == "lifted"
        assert row["lifted_by"] == lifted["decision_id"]
        explained = await _get(app, f"/v0/spaces/{SPACE}/decisions/{lifted['decision_id']}/explain")
        assert "the owner stopped intake filter mine" in explained["rationale"]
        again = await _lift(app, "mine")
        assert again.status == 409, "a lifted filter is lifted once"
        assert again.json()["error"] == CONFLICT


@pytest.mark.anyio
async def test_a_lift_reads_again_at_most_fifty_and_knows_no_unknown_filter(
    tmp_path: Path,
) -> None:
    async with running(tmp_path, "fake") as app:
        assert (await _lift(app, "nope")).status == 404
        await _set_filter(app)
        assert (await _lift(app, "mine", {"reread": filters.MAX_REREAD + 1})).status == 422
        assert (await _lift(app, "mine", {"reread": -1})).status == 422
        stored = await app.state.views._state.get(SPACE, filters.active_key("mine"))
        assert stored.value["status"] == "active", "a refused request lifts nothing"


@pytest.mark.anyio
async def test_settle_reports_504_when_work_never_settles(tmp_path: Path) -> None:
    async with running(tmp_path, "fake") as app:
        runtime = app.state.runtime
        runtime.busy = lambda: True
        response = await helpers.request(
            app,
            "POST",
            "/_local/settle",
            headers={**AUTH, **JSON},
            body=helpers.json_body({"timeout": 0.05}),
        )
        assert response.status == 504
        assert response.json()["error"] == TIMEOUT


@pytest.mark.anyio
@pytest.mark.parametrize("client", ["10.0.0.7", "192.168.1.20", "testclient"])
async def test_local_routes_reject_a_non_loopback_client(tmp_path: Path, client: str) -> None:
    async with running(tmp_path, "fake") as app:
        for path in ("/_local/status", "/_local/ledger", "/_local/about"):
            response = await helpers.request(app, "GET", path, headers=AUTH, client=(client, 40000))
            assert response.status == 403


@pytest.mark.anyio
@pytest.mark.parametrize("client", ["127.0.0.1", "::1"])
async def test_local_routes_serve_a_loopback_client(tmp_path: Path, client: str) -> None:
    async with running(tmp_path, "fake") as app:
        response = await helpers.request(
            app, "GET", "/_local/status", headers=AUTH, client=(client, 40000)
        )
        assert response.status == 200


@pytest.mark.anyio
async def test_local_routes_need_the_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    async with running(tmp_path, "fake", auth="strict") as app:
        anonymous = await helpers.request(app, "GET", "/_local/status")
        assert anonymous.status == 401
        assert (await helpers.request(app, "GET", "/_local/about")).status == 401
        wrong = await helpers.request(
            app, "GET", "/_local/status", headers={"authorization": "Bearer nope"}
        )
        assert wrong.status == 401
        owner = await helpers.request(
            app, "GET", "/_local/status", headers={"authorization": f"Bearer {OWNER}"}
        )
        assert owner.status == 200


@pytest.mark.anyio
async def test_about_names_the_build_the_install_and_the_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1314: what About PPMA copies into a bug report; names and versions, never a secret."""
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    record = {"channel": "stable", "ref": "ppma-v0.2.0", "version": "0.2.0", "commit": "c" * 40}
    monkeypatch.setattr(local_routes, "install_record", lambda: record)
    async with running(tmp_path, "fake", auth="strict") as app:
        response = await helpers.request(
            app, "GET", "/_local/about", headers={"authorization": f"Bearer {OWNER}"}
        )
        assert response.status == 200, response.body
        about = response.json()
    assert about["version"] == build_version()
    assert about["install"] == record
    assert about["contracts"] == ppma_contracts.__version__
    assert about["os"]["name"] in {"macOS", "Linux", "Windows"}
    assert about["os"]["version"]
    assert about["python"] == platform.python_version()
    assert about["arch"] == (platform.machine() or None)
    assert OWNER not in response.body.decode()
    assert str(tmp_path) not in response.body.decode()


def test_install_record_reads_what_the_installer_wrote(tmp_path: Path) -> None:
    record = tmp_path / "install.json"
    assert install_record(record) is None  # a checkout run: nothing installed it
    record.write_text('{"channel": "main", "ref": "main", "version": "", "commit": "abc"}')
    assert install_record(record) == {
        "channel": "main",
        "ref": "main",
        "version": None,
        "commit": "abc",
    }
    record.write_text("[]")
    assert install_record(record) is None
    record.write_text('{"version": "", "channel": null}')  # #1324: a record naming nothing
    assert install_record(record) is None


@pytest.mark.parametrize(
    ("release", "version", "shown"),
    [("10", "10.0.22631", "11"), ("10", "10.0.19045", "10"), ("11", "10.0.26100", "11")],
)
def test_windows_11_reads_as_windows_11(
    monkeypatch: pytest.MonkeyPatch, release: str, version: str, shown: str
) -> None:
    """#1324: Python may report Windows 11 as release 10; the build number tells them apart."""
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "release", lambda: release)
    monkeypatch.setattr(platform, "version", lambda: version)
    assert local_routes.about()["os"] == {"name": "Windows", "version": shown}


@pytest.mark.anyio
async def test_about_runs_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1324: the first call from a checkout runs git, which must not block other requests."""
    seen: list[bool] = []

    def about() -> dict[str, Any]:
        seen.append(threading.current_thread() is threading.main_thread())
        return {}

    monkeypatch.setattr(local_routes, "about", about)
    async with running(tmp_path, "fake") as app:
        await _get(app, "/_local/about")
    assert seen == [False]


@pytest.mark.anyio
async def test_no_demo_routes_remain(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        for path in ("/_demo/clock", "/_demo/status", "/_demo/ledger"):
            response = await helpers.request(app, "GET", path, headers=AUTH)
            assert response.status == 404


# ------------------------------------------------------------------ the command


def _capture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def fake_build(profile: str, **kwargs: Any) -> Any:
        seen.clear()
        seen.update(kwargs, profile=profile)
        return object()

    monkeypatch.setattr(cli, "build", fake_build)
    monkeypatch.setattr(cli, "_run_server", lambda *a, **k: None)
    return seen


def test_cli_serves_the_default_path_unless_told_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    assert cli.main(["serve"]) == 0
    assert seen["profile"] == "default"
    assert seen["data_dir"] is None
    assert cli.main(["serve", "--data-dir", "/tmp/x", "--calibration", "c.toml"]) == 0
    assert seen["data_dir"] == Path("/tmp/x")
    assert seen["calibration"] == Path("c.toml")
    assert cli.main(["serve", "--profile", "fake"]) == 0
    assert seen["profile"] == "fake"


def test_cli_refuses_a_data_dir_for_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture(monkeypatch)
    with pytest.raises(SystemExit):
        cli.main(["serve", "--profile", "fake", "--data-dir", "/tmp/x"])


@pytest.mark.parametrize("flag", ["--take-dir", "--resume", "--settle-timeout", "--demo-epoch"])
def test_cli_has_no_demo_flags(flag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _capture(monkeypatch)
    with pytest.raises(SystemExit):
        cli.main(["serve", flag, "1"])
    with pytest.raises(SystemExit):
        cli.main(["serve", "--profile", "demo"])


def test_cli_threads_auth_through(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    assert cli.main(["serve", "--host", "0.0.0.0", "--auth", "strict"]) == 0
    assert seen["auth"] == "strict"
    assert cli.main(["serve"]) == 0
    assert seen["auth"] == "dev"
