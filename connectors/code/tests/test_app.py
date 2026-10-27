"""The code connector on the App SDK: import sessions, changes, tools, dialogs and pairing."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import keyring
import pytest
from keyring.backend import KeyringBackend
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ManualClock
from ppma_bridge.sdk.dialogs import LATER, Choice, NoAnswer, Why

from ppma_code import app as app_module
from ppma_code import credentials
from ppma_code.app import FIRST_KEY, SENSOR_KEY, CodeApp
from ppma_code.github import GitHub, GitHubError
from ppma_code.manifest import APP, MANIFEST
from ppma_code.sensor import Sensor
from ppma_code.tools import Tools
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

from .conftest import Repo

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
H = timedelta(hours=1)
ME = "owner"


class North:
    """A canned PPMA backend: records attempts and accepted messages."""

    def __init__(self) -> None:
        self.attempts: list[str] = []
        self.messages: dict[str, dict[str, Any]] = {}
        self.fail = False

    def reply(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            body = json.loads(request.content)["messages"]
            self.attempts.extend(message["id"] for message in body)
            if self.fail:
                return httpx.Response(503)
            self.messages.update((message["id"], message) for message in body)
            return httpx.Response(202, json={"accepted": [], "duplicates": []})
        return httpx.Response(404)

    def types(self) -> list[str]:
        return [message["type"] for message in self.messages.values()]


class FakeAsker:
    """A stand-in user: returns a canned button and records what it was shown."""

    def __init__(self, answer: str | Exception | None = None) -> None:
        self.answer = answer
        self.notified: list[tuple[str, str, str]] = []
        self.refs: list[Any] = []
        self.shown: list[tuple[str, str, list[str], float]] = []
        self.whys: list[Why | None] = []
        self.choices: list[list[Choice]] = []

    async def notify(
        self, title: str, body: str, *, kind: str = "update", app: Any = None, ref: Any = None
    ) -> None:
        self.notified.append((title, body, kind))
        self.refs.append(ref)

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Any,
        timeout_s: float,
        *,
        kind: str = "decision",
        why: Why | None = None,
        app: Any = None,
    ) -> str | None:
        self.shown.append((heading, prompt, [c.label for c in choices], timeout_s))
        self.whys.append(why)
        self.choices.append(list(choices))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def text(self, heading: str, prompt: str, timeout_s: float, **_: Any) -> str | None:
        return None

    async def pick(
        self, heading: str, prompt: str, choices: Any, timeout_s: float, **_: Any
    ) -> str | None:
        return None


def build(
    tmp_path: Path,
    *,
    repos: list[Path] | None = None,
    github: GitHub | None = None,
    asker: FakeAsker | None = None,
) -> tuple[North, ContractClient, AppRuntime, CodeApp]:
    north = North()
    client = ContractClient(
        "http://127.0.0.1:8765",
        "app-token",
        space="me",
        app=APP,
        transport=httpx.MockTransport(north.reply),
    )
    clock = ManualClock(NOW)
    runtime = AppRuntime(MANIFEST, client, tmp_path / "app.db", clock=clock)
    sensor = Sensor(repos or [], github, clock.now)
    tools = Tools(github) if github is not None else None
    app = CodeApp(runtime, sensor, tools, asker or FakeAsker(), clock)
    return north, client, runtime, app


def command(type_: str, args: dict[str, Any], *, confidence: float = 0.9) -> Message:
    return Message(
        id=new_ulid(NOW),
        kind=Kind.COMMAND,
        type=type_,
        space="me",
        source=Source(app="ppma", app_version="0"),
        target=APP,
        occurred_at=NOW,
        expires_at=NOW + H,
        confidence=confidence,
        rationale="test",
        decision_id=new_ulid(NOW),
        payload=args,
    )


async def close(runtime: AppRuntime, client: ContractClient) -> None:
    runtime.close()
    await client.aclose()


def status(runtime: AppRuntime, command_id: str) -> Any:
    """The outcome status of a finished command; fails if it has no outcome yet."""
    outcome = runtime.recorded_outcome(command_id)
    assert outcome is not None
    return outcome.payload["status"]


@pytest.mark.anyio
async def test_source_reads_are_registered_and_auto_executed_in_app_runtime(
    tmp_path: Path,
) -> None:
    """A manifest tool must also have a runtime handler; no approval or GitHub write."""
    requests: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.headers["Authorization"] == "Bearer token"
        requests.append(request.url.path)
        if request.url.path == "/repos/o/private/contents":
            return httpx.Response(
                200,
                json=[
                    {"name": "a.py", "path": "a.py", "type": "file", "sha": "blob", "size": 2},
                ],
            )
        assert request.url.path == "/repos/o/private/contents/a.py"
        return httpx.Response(
            200,
            json={
                "type": "file",
                "size": 2,
                "sha": "blob",
                "encoding": "base64",
                "content": "YQo=",
            },
        )

    gh = GitHub("token", transport=httpx.MockTransport(reply))
    asker = FakeAsker()
    _, client, runtime, _app = build(tmp_path, github=gh, asker=asker)
    try:
        listing = command("code.list_repository_files", {"repo": "o/private"}, confidence=0.01)
        await runtime._handle_command(listing)
        assert status(runtime, listing.id) == "executed"

        reading = command(
            "code.read_repository_file",
            {"repo": "o/private", "path": "a.py"},
            confidence=0.01,
        )
        await runtime._handle_command(reading)
        assert status(runtime, reading.id) == "executed"
        assert requests == [
            "/repos/o/private/contents",
            "/repos/o/private/contents/a.py",
        ]
        assert asker.shown == []
    finally:
        await close(runtime, client)
        await gh.aclose()


@pytest.mark.anyio
async def test_first_poll_is_one_import_session_then_only_changes(
    tmp_path: Path, github: Any
) -> None:
    github.hit(7, title="Add thing")
    north, client, runtime, app = build(tmp_path, github=github.client())
    try:
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        holders = [m for m in north.messages.values() if m["type"] == "app.holder"]
        assert [m["payload"]["work"] for m in holders] == ["code://github/o/r/pulls/7"]
        assert holders[0]["correlation_id"] is None  # a plain event after the session
        imported_session = [m for m in north.messages.values() if m["type"] != "app.holder"]
        assert imported_session[0]["type"] == "import.started"
        assert imported_session[-1]["type"] == "import.finished"
        assert list(north.messages.values())[-1]["type"] == "app.holder"
        session = imported_session[0]["correlation_id"]
        assert session
        assert {message["correlation_id"] for message in imported_session} == {session}
        markers = imported_session
        imported = len(markers) - 2
        assert markers[0]["payload"]["source"] == "Git and GitHub history"
        assert markers[0]["payload"]["expected"] == imported
        assert markers[-1]["payload"] == {"import_id": session, "count": imported}

        north.messages.clear()
        north.attempts.clear()
        assert await app.poll_once() == 0  # nothing changed

        github.hit(
            8,
            pr=False,
            title="Bug",
            author="alice",
            updated="2026-10-19T09:00:00Z",
            created="2026-10-19T09:00:00Z",
        )
        assert await app.poll_once() == 2
        await runtime.deliver_outbox()
        assert north.types() == ["code.issue_opened", "app.holder"]
        assert next(iter(north.messages.values()))["correlation_id"] is None
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_a_restart_reports_nothing_again(tmp_path: Path, github: Any) -> None:
    github.hit(7)
    north, client, runtime, app = build(tmp_path, github=github.client())
    await app.poll_once()
    await runtime.deliver_outbox()
    assert north.types()[0] == "import.started"
    await close(runtime, client)

    again, client2, runtime2, app2 = build(tmp_path, github=github.client())
    try:
        assert await app2.poll_once() == 0
        await runtime2.deliver_outbox()
        assert again.messages == {}
    finally:
        await close(runtime2, client2)


@pytest.mark.anyio
async def test_a_failed_post_is_retried_with_the_same_ids(tmp_path: Path, github: Any) -> None:
    github.hit(7)
    north, client, runtime, app = build(tmp_path, github=github.client())
    await app.poll_once()
    north.fail = True
    assert await runtime.deliver_outbox() == 0
    tried = list(north.attempts)
    assert tried
    await close(runtime, client)

    again, client2, runtime2, _ = build(tmp_path, github=github.client())
    try:
        await runtime2.deliver_outbox()
        assert again.attempts == tried
        assert again.types().count("import.started") == 1
    finally:
        await close(runtime2, client2)


@pytest.mark.anyio
async def test_a_failed_commit_puts_the_sensor_back(
    tmp_path: Path, github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.hit(7, title="Add thing")
    north, client, runtime, app = build(tmp_path, github=github.client())
    write = app_module._write

    def failing(conn: Any, key: str, value: str) -> None:
        if key == SENSOR_KEY:
            raise OSError("disk full")
        write(conn, key, value)

    try:
        before = app.sensor.dump()
        monkeypatch.setattr(app_module, "_write", failing)
        with pytest.raises(OSError, match="disk full"):
            await app.poll_once()
        assert app.sensor.dump() == before  # not ahead of what was saved
        assert app.first is True
        await runtime.deliver_outbox()
        assert north.messages == {}

        monkeypatch.setattr(app_module, "_write", write)
        assert await app.poll_once() >= 1  # the same changes are reported now
        await runtime.deliver_outbox()
        assert north.types()[0] == "import.started"
        assert north.types()[-2:] == ["import.finished", "app.holder"]
        assert len(north.types()) >= 4
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_a_confirmation_nobody_answered_is_shown_again(tmp_path: Path, github: Any) -> None:
    github.hit(7)
    asker = FakeAsker(answer=NoAnswer("timed out"))
    _, client, runtime, app = build(tmp_path, github=github.client(), asker=asker)
    try:
        low = command(
            "code.draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"}, confidence=0.4
        )
        await runtime._handle_command(low)
        assert await app.confirm_pending() == 1
        assert runtime.recorded_outcome(low.id) is None  # still asked
        asker.answer = "Allow"
        assert await app.confirm_pending() == 1  # shown again
        await runtime.deliver_outbox()
        assert status(runtime, low.id) == "executed"
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_a_closed_or_failed_confirmation_is_shown_again(tmp_path: Path, github: Any) -> None:
    github.hit(7)
    asker = FakeAsker(answer=None)  # closed without a choice
    _, client, runtime, app = build(tmp_path, github=github.client(), asker=asker)
    try:
        low = command(
            "code.draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"}, confidence=0.4
        )
        await runtime._handle_command(low)
        assert await app.confirm_pending() == 1
        asker.answer = RuntimeError("osascript broke")
        assert await app.confirm_pending() == 1  # shown again after the close
        asker.answer = "Allow"
        assert await app.confirm_pending() == 1  # shown again after the failure
        await runtime.deliver_outbox()
        assert status(runtime, low.id) == "executed"
        assert await app.confirm_pending() == 0
        assert app.confirmer.shown == set()  # the answered id is forgotten
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_ask_me_later_waits_ten_minutes_and_the_question_says_why(
    tmp_path: Path, github: Any
) -> None:
    # #621: the whole matter, every choice with its effect, and the decision to explain.
    github.hit(7)
    asker = FakeAsker(answer=LATER)
    _, client, runtime, app = build(tmp_path, github=github.client(), asker=asker)
    try:
        low = command(
            "code.draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"}, confidence=0.4
        )
        await runtime._handle_command(low)
        assert await app.confirm_pending() == 1
        why = asker.whys[0]
        assert why is not None
        assert (why.decision_id, why.rationale, why.space) == (low.decision_id, "test", "me")
        assert all(choice.effect for choice in asker.choices[0])
        assert "repo: o/r" in asker.shown[0][1]
        assert await app.confirm_pending() == 0  # put off
        app.clock.advance(timedelta(minutes=10))  # type: ignore[attr-defined]  # ManualClock
        asker.answer = "Allow"
        assert await app.confirm_pending() == 1
        await runtime.deliver_outbox()
        assert status(runtime, low.id) == "executed"
    finally:
        await close(runtime, client)


def test_set_token_without_a_keyring_exits_with_a_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import sys

    from keyring.errors import NoKeyringError

    from ppma_code import main as main_module

    def broken(service: str, account: str, token: str) -> None:
        raise NoKeyringError("none")

    monkeypatch.setattr(keyring, "set_password", broken)
    monkeypatch.setattr(sys, "argv", ["ppma-code", "--set-token"])
    monkeypatch.setattr(sys, "stdin", io.StringIO("ghp_test\n"))
    with pytest.raises(SystemExit, match="no usable keyring"):
        main_module.main()


@pytest.mark.anyio
async def test_a_github_error_queues_nothing_and_keeps_state(tmp_path: Path) -> None:
    broken = GitHub("token", transport=httpx.MockTransport(lambda _: httpx.Response(502)))
    north, client, runtime, app = build(tmp_path, github=broken)
    try:
        with pytest.raises(GitHubError):
            await app.poll_once()
        await runtime.deliver_outbox()
        assert north.messages == {}
        assert app.first is True
        assert app.sensor.cursors == {}
    finally:
        await close(runtime, client)
        await broken.aclose()


@pytest.mark.anyio
async def test_draft_runs_at_the_threshold_and_is_asked_below_it(
    tmp_path: Path, github: Any
) -> None:
    github.hit(7)
    asker = FakeAsker(answer="Allow")
    _, client, runtime, app = build(tmp_path, github=github.client(), asker=asker)
    try:
        auto = command("code.draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"})
        await runtime._handle_command(auto)
        await runtime.deliver_outbox()
        assert status(runtime, auto.id) == "executed"
        assert asker.shown == []

        low = command(
            "code.draft_review_comment",
            {"repo": "o/r", "number": 7, "body": "line"},
            confidence=0.4,
        )
        await runtime._handle_command(low)
        assert runtime.recorded_outcome(low.id) is None
        assert await app.confirm_pending() == 1
        await runtime.deliver_outbox()
        assert status(runtime, low.id) == "executed"
        assert asker.shown[0][0].startswith("PPMA wants to:")
        assert asker.shown[0][2] == ["Allow", "Don't allow"]
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_discard_is_asked_and_allow_or_reject_decides(tmp_path: Path, github: Any) -> None:
    github.hit(7)
    asker = FakeAsker(answer="Allow")
    _, client, runtime, app = build(tmp_path, github=github.client(), asker=asker)
    try:
        draft = command("code.draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"})
        await runtime._handle_command(draft)
        await runtime.deliver_outbox()

        allow = command("code.discard_draft_review", {"repo": "o/r", "number": 7}, confidence=0.5)
        await runtime._handle_command(allow)
        assert runtime.recorded_outcome(allow.id) is None  # asked, below 0.7
        assert await app.confirm_pending() == 1
        await runtime.deliver_outbox()
        assert status(runtime, allow.id) == "executed"
        assert github.reviews[7] == []

        again = command("code.draft_review_comment", {"repo": "o/r", "number": 7, "body": "y"})
        await runtime._handle_command(again)
        await runtime.deliver_outbox()
        asker.answer = "Don't allow"
        refuse = command("code.discard_draft_review", {"repo": "o/r", "number": 7}, confidence=0.5)
        await runtime._handle_command(refuse)
        assert await app.confirm_pending() == 1
        await runtime.deliver_outbox()
        assert status(runtime, refuse.id) == "rejected"
        assert github.reviews[7]  # the draft is left alone
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_own_reviews_survive_a_restart(tmp_path: Path, github: Any) -> None:
    github.hit(7)
    _, client, runtime, app = build(tmp_path, github=github.client())
    draft = command("code.draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"})
    await runtime._handle_command(draft)
    await runtime.deliver_outbox()
    assert app.tools is not None
    assert "o/r#7" in app.tools.own_reviews
    await close(runtime, client)

    _, client2, runtime2, app2 = build(tmp_path, github=github.client())
    try:
        assert app2.tools is not None
        assert "o/r#7" in app2.tools.own_reviews
        discard = command("code.discard_draft_review", {"repo": "o/r", "number": 7}, confidence=0.7)
        await runtime2._handle_command(discard)
        await runtime2.deliver_outbox()
        assert status(runtime2, discard.id) == "executed"
        assert github.reviews[7] == []
    finally:
        await close(runtime2, client2)


@pytest.mark.anyio
async def test_a_refusal_becomes_rejected_with_the_reason(tmp_path: Path, github: Any) -> None:
    github.hit(7)
    github.reviews[7].append(
        {"id": 5, "node_id": "R5", "state": "PENDING", "user": {"login": ME}, "body": "mine"}
    )
    asker = FakeAsker()
    _, client, runtime, _ = build(tmp_path, github=github.client(), asker=asker)
    try:
        cmd = command("code.draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"})
        await runtime._handle_command(cmd)
        await runtime.deliver_outbox()
        outcome = runtime.recorded_outcome(cmd.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert "your own pending review" in (outcome.payload["detail"] or "")
        assert github.writes == []
    finally:
        await close(runtime, client)


class FakeKeyring(KeyringBackend):
    """An in-memory keyring so the token lookup needs no OS backend."""

    priority = 1

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


def test_token_from_env_beats_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    original = keyring.get_keyring()
    backend = FakeKeyring()
    keyring.set_keyring(backend)
    try:
        credentials.set_token("keyring-token")
        monkeypatch.setenv(credentials.ENV, "env-token")
        assert credentials.get_token() == "env-token"
        monkeypatch.delenv(credentials.ENV)
        assert credentials.get_token() == "keyring-token"
        credentials.forget_token()
        assert credentials.get_token() is None
    finally:
        keyring.set_keyring(original)


@pytest.mark.anyio
async def test_an_unreadable_frame_is_skipped_and_the_stream_moves_on(
    tmp_path: Path, github: Any
) -> None:
    first = command("code.pr_status", {"repo": "o/r", "number": 7})
    second = command("code.pr_status", {"repo": "o/r", "number": 8})
    body = (
        f"id: 1\nevent: command\ndata: {first.model_dump_json()}\n\n"
        "id: 2\nevent: command\ndata: {not json\n\n"
        f"id: 3\nevent: command\ndata: {second.model_dump_json()}\n\n"
    )
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=body.encode()
        )
    )
    # The SDK's own client skips an unreadable frame itself (#550); the pairing needs no subclass.
    client = ContractClient(
        "http://127.0.0.1:8765", "app-token", space="me", app=APP, transport=transport
    )
    try:
        frames = [frame async for frame in client.stream_frames()]
        assert [frame.id for frame in frames] == ["1", "3"]
        assert [frame.message.type for frame in frames] == ["code.pr_status", "code.pr_status"]
    finally:
        await client.aclose()


@pytest.mark.anyio
async def test_another_install_reports_history_again(tmp_path: Path, github: Any) -> None:
    github.hit(7)
    north, client, runtime, app = build(tmp_path, github=github.client())
    try:
        runtime.prepare_install("http://127.0.0.1:8765")  # the first link: no reset
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert app.first is False
        assert north.types().count("import.started") == 1
        # What NativePairing.connect runs on a move to another install (#554): the SDK
        # transaction resets the connector's sensing state through its hook.
        assert runtime.prepare_install("http://127.0.0.1:9999") is True
        with runtime.transaction() as conn:
            assert app_module._read(conn, FIRST_KEY) == "true"  # memory follows at the next poll
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert north.types().count("import.started") == 2
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_a_relink_during_a_poll_still_reimports(
    tmp_path: Path, github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.hit(7, title="Add thing")
    north, client, runtime, app = build(tmp_path, github=github.client())
    try:
        runtime.prepare_install("http://127.0.0.1:8765")
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert app.first is False
        north.messages.clear()
        observe = Sensor.observe

        async def relinked_meanwhile(self: Sensor, first: bool) -> Any:
            found = await observe(self, first)
            monkeypatch.setattr(Sensor, "observe", observe)
            # The owner unlinks and relinks to another PPMA while the poll is mid-observe;
            # the old _note_install could not interleave with a poll, the hook can (#630).
            assert runtime.prepare_install("http://127.0.0.1:9999") is True
            return found

        monkeypatch.setattr(Sensor, "observe", relinked_meanwhile)
        assert await app.poll_once() == 0  # its result predates the reset: discarded
        assert app.first is True  # the reset stands, not the poll's first=False
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert north.types().count("import.started") == 1  # history again for the new install
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_a_failed_reset_write_leaves_memory_as_the_database(
    tmp_path: Path, github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.hit(7, title="Add thing")
    _, client, runtime, app = build(tmp_path, github=github.client())
    try:
        runtime.prepare_install("http://127.0.0.1:8765")
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert app.first is False
        before = app.sensor.dump()
        write = app_module._write

        def failing(conn: Any, key: str, value: str) -> None:
            if key == SENSOR_KEY:
                raise OSError("disk full")
            write(conn, key, value)

        monkeypatch.setattr(app_module, "_write", failing)
        with pytest.raises(OSError, match="disk full"):
            runtime.prepare_install("http://127.0.0.1:9999")  # the switch rolls back
        monkeypatch.setattr(app_module, "_write", write)
        assert app.first is False  # memory never saw the reset
        assert app.sensor.dump() == before
        with app.runtime.transaction() as conn:
            assert app_module._read(conn, FIRST_KEY) == "false"  # neither did the database
        assert runtime.prepare_install("http://127.0.0.1:9999") is True  # a retry switches
        with app.runtime.transaction() as conn:
            assert app_module._read(conn, FIRST_KEY) == "true"
    finally:
        await close(runtime, client)


class _FailingSwitch:
    """Wrap the store's connection so the SDK's own install write fails after the hook.

    The install-switch transaction runs the connector's reset hook and only then writes the
    ``linked_install`` row (#630): failing that write rolls the hook's reset back with the
    whole switch, which is exactly the case the hook must not have reached memory for.
    """

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = ()) -> Any:
        if (
            sql.startswith("INSERT INTO kv")
            and params
            and str(params[0]).startswith("linked_install:")
        ):
            raise OSError("disk full")
        return self._conn.execute(sql, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


@pytest.mark.anyio
async def test_a_rolled_back_install_switch_resets_neither_memory_nor_the_next_poll(
    tmp_path: Path, github: Any
) -> None:
    github.hit(7, title="Add thing")
    north, client, runtime, app = build(tmp_path, github=github.client())
    try:
        runtime.prepare_install("http://127.0.0.1:8765")
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert app.first is False
        before = app.sensor.dump()
        north.messages.clear()

        conn = runtime._store._conn
        runtime._store._conn = _FailingSwitch(conn)  # type: ignore[assignment]  # a stand-in whose one write fails
        try:
            with pytest.raises(OSError, match="disk full"):
                runtime.prepare_install("http://127.0.0.1:9999")  # rolls back
        finally:
            runtime._store._conn = conn

        assert app.first is False  # memory never saw the reset
        assert app.sensor.dump() == before
        assert runtime._store.get_value("linked_install:me") == "http://127.0.0.1:8765"
        with runtime.transaction() as saved:
            assert app_module._read(saved, FIRST_KEY) == "false"  # neither did the database
        assert await app.poll_once() == 0  # the next poll diffs; it does not re-import
        await runtime.deliver_outbox()
        assert north.messages == {}
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_a_relink_during_observe_starts_the_next_poll_from_empty_cursors(
    tmp_path: Path, repo: Repo, github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.hit(7, title="Add thing")
    repo.commit("work: base")
    north, client, runtime, app = build(tmp_path, repos=[repo.root], github=github.client())
    try:
        runtime.prepare_install("http://127.0.0.1:8765")
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert app.first is False
        assert app.sensor.cursors  # the pre-reset world has reflog cursors
        north.messages.clear()

        started = asyncio.Event()
        release = asyncio.Event()
        observe = Sensor.observe

        async def suspended(self: Sensor, first: bool) -> Any:
            found = await observe(self, first)  # the pre-reset world's result
            started.set()
            await release.wait()  # the owner relinks to another PPMA here
            return found

        monkeypatch.setattr(Sensor, "observe", suspended)
        task = asyncio.create_task(app.poll_once())
        await started.wait()
        assert runtime.prepare_install("http://127.0.0.1:9999") is True
        release.set()
        assert await task == 0  # its result predates the reset: discarded
        monkeypatch.setattr(Sensor, "observe", observe)

        assert app.first is True  # the next poll starts over for the new install
        assert app.sensor.cursors == {}
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert north.types().count("import.started") == 1
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_a_notice_names_its_command(tmp_path: Path) -> None:
    """#738: the PPMA feed lists this command too; the desktop app shows one notification per
    command id, so the connector hands it over."""
    asker = FakeAsker()
    _, client, runtime, _ = build(tmp_path, asker=asker)
    try:
        note = command("ui.notify", {"title": "PR merged", "body": "#740"})
        await runtime._handle_command(note)
        assert asker.notified == [("PR merged", "#740", "update")]
        assert asker.refs == [note.id]
    finally:
        await close(runtime, client)


@pytest.mark.anyio
async def test_a_repository_edit_before_the_next_poll_keeps_a_pending_reset(
    tmp_path: Path, repo: Repo, github: Any
) -> None:
    """#630 review F3: a repository edit after an install switch adopts the reset first, so it
    never saves the old cursors over it; the next poll imports the history again."""
    github.hit(7, title="Add thing")
    repo.commit("work: base")
    north, client, runtime, app = build(tmp_path, repos=[repo.root], github=github.client())
    try:
        runtime.prepare_install("http://127.0.0.1:8765")
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert app.sensor.cursors
        north.messages.clear()
        assert runtime.prepare_install("http://127.0.0.1:9999") is True
        app.set_repos([repo.root])  # before the next poll adopted the reset
        assert app.first is True
        with runtime.transaction() as conn:
            assert json.loads(app_module._read(conn, SENSOR_KEY) or "{}").get("cursors") in (
                None,
                {},
            )
        assert await app.poll_once() >= 1
        await runtime.deliver_outbox()
        assert north.types().count("import.started") == 1
    finally:
        await close(runtime, client)
