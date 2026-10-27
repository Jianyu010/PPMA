"""File import from the PPMA app: ``/_local/imports`` over the default path (#354, ADR-0031).

An upload of a PDF, a JSON file and a photo is kept content-addressed in the data directory and
posted on the one ingestion path as one import session of the ``files`` app; batch intake reads
the three ``import.item`` events with the files attached, and a restart re-processes nothing.
"""

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.core.facade import SCHEDULING_NOOPS, EpistemicCore
from ppma.core.facade.imports import LATE_OPEN, Imports
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import NotClearedError, TransientInferenceError
from ppma.storage.ports.read import LedgerEntry
from ppma_contracts.errors import PAYLOAD_TOO_LARGE, UNSUPPORTED_MEDIA_TYPE
from ppma_contracts.standard import IMPORT_FINISHED, IMPORT_ITEM, IMPORT_STARTED
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.soak.driver import ledger

SPACE = "me"
PDF = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
JSON = b'{"runs": [{"day": "2026-10-01", "km": 5}]}'
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _multipart(files: list[tuple[str, str, bytes]]) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    body = b""
    for name, mime, data in files:
        body += (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                f'filename="{name}"\r\nContent-Type: {mime}\r\n\r\n'
            ).encode()
            + data
            + b"\r\n"
        )
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


async def _upload(app: FastAPI, files: list[tuple[str, str, bytes]]) -> helpers.Response:
    body, content_type = _multipart(files)
    return await helpers.request(
        app,
        "POST",
        "/_local/imports",
        headers={**helpers.AUTH, "content-type": content_type},
        body=body,
    )


async def _jobs(app: FastAPI) -> list[dict[str, Any]]:
    response = await helpers.request(app, "GET", "/_local/imports", headers=helpers.AUTH)
    assert response.status == 200, response.body
    jobs: list[dict[str, Any]] = response.json()
    return jobs


def _one_record_per_event(request: AskRequest) -> dict[str, Any]:
    chunk = v0.block(request, "CHUNK")
    events = chunk if isinstance(chunk, list) else []
    return {
        "records": [
            {"event_id": e["id"], "category": "fact", "text": f"imported {e['payload']['text']}"}
            for e in events
            if isinstance(e, dict)
        ],
        "other_categories": [],
    }


class NoModel:
    def __init__(self) -> None:
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        return "no-model"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.requests.append(request)
        raise AssertionError(f"a restart asked a model: {request.task}")


@asynccontextmanager
async def serving(data: Path, agent: Any) -> AsyncIterator[FastAPI]:
    app = build("default", data_dir=data, agent_instance=agent)
    async with app.router.lifespan_context(app):
        yield app


@pytest.mark.anyio
async def test_the_formats_name_pdf_json_photos_and_notes(tmp_path: Path) -> None:
    async with serving(tmp_path / "data", FakeAgent(clock=v0.utcnow)) as app:
        response = await helpers.request(
            app, "GET", "/_local/imports/formats", headers=helpers.AUTH
        )
        ids = [f["format_id"] for f in response.json()]
        assert ids == ["pdf", "json", "image", "text"]


@pytest.mark.anyio
async def test_an_upload_is_kept_and_read_as_one_import_session(tmp_path: Path) -> None:
    data = tmp_path / "data"
    agent = FakeAgent(
        {"ingest.batch_extract": _one_record_per_event, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    files = [
        ("statement.pdf", "application/pdf", PDF),
        ("runs.json", "application/json", JSON),
        ("lunch.png", "image/png", PNG),
    ]
    async with serving(data, agent) as app:
        response = await _upload(app, files)
        assert response.status == 202, response.body
        job = response.json()
        assert job["file_name"] == "statement.pdf, runs.json, lunch.png"
        assert job["status"] in ("queued", "importing")

        async def done() -> bool:
            return any(j["status"] == "done" for j in await _jobs(app))

        await v0.wait_for(done, timeout=10.0)
        assert await app.state.runtime.settle(10.0)

        # every file is kept, content-addressed and private
        for _, _, content in files:
            blob = data / "files" / "sha256" / hashlib.sha256(content).hexdigest()
            assert blob.read_bytes() == content
            assert blob.stat().st_mode & 0o777 == 0o600

        # one import session on the one ingestion path, as the files app
        messages = await v0.ledger_messages(app, space=SPACE)
        inbound = [m for m in messages if m.source.app == "files"]
        assert [m.type for m in inbound] == [IMPORT_STARTED, *[IMPORT_ITEM] * 3, IMPORT_FINISHED]
        items = [m for m in inbound if m.type == IMPORT_ITEM]
        assert [m.payload["text"] for m in items] == ["statement.pdf", "runs.json", "lunch.png"]
        uris = [m.resources[0].uri for m in items]
        assert uris == [f"files://sha256/{hashlib.sha256(c).hexdigest()}" for _, _, c in files]
        assert {m.correlation_id for m in inbound} == {job["import_id"]}

        # batch intake read them with the files attached; nothing went through the gate
        assert not v0.requests_for(agent, "ingest.gate")
        (extract,) = v0.requests_for(agent, "ingest.batch_extract")
        assert [a.uri for a in extract.attachments] == uris
        assert [a.mime_type for a in extract.attachments] == [
            "application/pdf",
            "application/json",
            "image/png",
        ]

        (finished,) = await _jobs(app)
        assert finished["status"] == "done"
        assert finished["events"] == 3
        assert finished["finished_at"] is not None
        manifest = await v0.state_of(app).get("_ppma", "apps/files/manifest")
        assert manifest is not None, "the importer's manifest is registered"
        entries = await v0.records(app, "surface/entries/", space=SPACE)
        version = await v0.state_of(app).version(SPACE)

    quiet = NoModel()
    async with serving(data, quiet) as app:
        assert await app.state.runtime.settle(5.0)
        await asyncio.sleep(0.1)
        assert quiet.requests == []
        assert [j["status"] for j in await _jobs(app)] == ["done"], "the import stays done"
        assert await v0.records(app, "surface/entries/", space=SPACE) == entries
        assert await v0.state_of(app).version(SPACE) == version


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("name", "mime", "size", "status", "code"),
    [
        ("report.docx", "application/vnd.openxmlformats", 10, 415, UNSUPPORTED_MEDIA_TYPE),
        ("huge.pdf", "application/pdf", 20 * 1024 * 1024 + 1, 413, PAYLOAD_TOO_LARGE),
    ],
)
async def test_an_unreadable_or_oversize_file_is_refused_and_nothing_is_posted(
    tmp_path: Path, name: str, mime: str, size: int, status: int, code: str
) -> None:
    async with serving(tmp_path / "data", FakeAgent(clock=v0.utcnow)) as app:
        response = await _upload(
            app, [("ok.json", "application/json", JSON), (name, mime, b"x" * size)]
        )
        assert response.status == status
        assert response.json()["error"] == code
        assert name in response.json()["detail"]
        assert await v0.ledger_messages(app, space=SPACE) == []
        assert await _jobs(app) == []


@pytest.mark.anyio
async def test_too_many_files_are_refused_before_anything_is_stored(tmp_path: Path) -> None:
    data = tmp_path / "data"
    async with serving(data, FakeAgent(clock=v0.utcnow)) as app:
        files = [(f"n{i}.txt", "text/plain", f"note {i}".encode()) for i in range(99)]
        response = await _upload(app, files)
        assert response.status == 413
        assert "98" in response.json()["detail"]
        assert not (data / "files" / "sha256").exists() or not any(
            (data / "files" / "sha256").iterdir()
        )
        assert await v0.ledger_messages(app, space=SPACE) == []


@pytest.mark.anyio
async def test_concurrent_uploads_never_interleave_their_sessions(tmp_path: Path) -> None:
    agent = FakeAgent(
        {"ingest.batch_extract": _one_record_per_event, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with serving(tmp_path / "data", agent) as app:
        first, second = await asyncio.gather(
            _upload(app, [(f"a{i}.txt", "text/plain", f"a {i}".encode()) for i in range(5)]),
            _upload(app, [(f"b{i}.txt", "text/plain", f"b {i}".encode()) for i in range(5)]),
        )
        assert first.status == second.status == 202
        assert await app.state.runtime.settle(10.0)
        inbound = [m for m in await v0.ledger_messages(app, space=SPACE) if m.source.app == "files"]
        runs = [m.correlation_id for m in inbound]
        # each session's seven messages are contiguous in the ledger
        assert runs == sorted(runs, key=runs.index)
        assert len(set(runs)) == 2
        assert all(runs.count(r) == 7 for r in set(runs))
        jobs = await _jobs(app)
        assert sorted(j["status"] for j in jobs) == ["done", "done"]
        assert sorted(j["events"] for j in jobs) == [5, 5]


@pytest.mark.anyio
async def test_a_slow_open_never_lets_the_finish_overtake_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two background workers take ``import.started`` and ``import.finished`` at once. If the
    open is slow (a busy machine), the finish must still wait for it: a finish that runs first
    finds no session, and the open session then waits for its idle timer, which ``settle``
    does not count (seen as a flaky ``queued`` job under ``make check`` load)."""
    started = Imports.started

    async def slow_start(self: Imports, space: str, message: Any, *, seq: int) -> Any:
        await asyncio.sleep(0.2)
        return await started(self, space, message, seq=seq)

    monkeypatch.setattr(Imports, "started", slow_start)
    agent = FakeAgent(
        {"ingest.batch_extract": _one_record_per_event, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with serving(tmp_path / "data", agent) as app:
        response = await _upload(app, [("a.txt", "text/plain", b"a")])
        assert response.status == 202
        assert await app.state.runtime.settle(10.0)
        assert [j["status"] for j in await _jobs(app)] == ["done"]


@pytest.mark.anyio
async def test_a_finish_that_gets_the_lock_first_still_closes_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review on #387: the lock serialises, it does not order. If ``import.finished`` reaches
    the lock first (``import.started`` held up before it, e.g. by a retry), the finish opens the
    session from the ledger and closes it; the late ``import.started`` then changes nothing.

    The order comes from synchronization, not from a sleep a loaded runner may not honour: the
    start waits on an event that the finish sets once it holds the ingest lock, so the start can
    only contend for the lock after the finish has it."""
    event = EpistemicCore._event
    finished = Imports.finished
    finish_holds = asyncio.Event()

    async def held_start(
        self: EpistemicCore, space: str, message: Any, seq: int, *, urgent: bool
    ) -> Any:
        if message.type == IMPORT_STARTED:
            await finish_holds.wait()
        return await event(self, space, message, seq, urgent=urgent)

    async def lock_first(self: Imports, space: str, message: Any, *, seq: int) -> Any:
        # Reached only under the ingest lock (``EpistemicCore._event`` calls this holding it):
        # from here on the start may contend, but cannot get ahead of the finish.
        finish_holds.set()
        return await finished(self, space, message, seq=seq)

    monkeypatch.setattr(EpistemicCore, "_event", held_start)
    monkeypatch.setattr(Imports, "finished", lock_first)
    agent = FakeAgent(
        {"ingest.batch_extract": _one_record_per_event, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with serving(tmp_path / "data", agent) as app:
        response = await _upload(app, [("a.txt", "text/plain", b"a")])
        assert response.status == 202
        assert await app.state.runtime.settle(10.0)
        jobs = await _jobs(app)
        assert [(j["status"], j["events"]) for j in jobs] == [("done", 1)]
        assert not app.state.core.import_open(SPACE)
        # the late open's NOOP depends on scheduling only, so the soak does not count it
        rationales = [e.get("rationale") for e in await ledger(app) if e["kind"] == "decision"]
        assert LATE_OPEN in rationales
        assert LATE_OPEN in SCHEDULING_NOOPS


@pytest.mark.anyio
async def test_a_recorded_finish_keeps_a_late_open_from_holding_app_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review on #387 (P1): the finish is recorded with the start, so when ``import.started``
    is handled the session must not be marked open again: an app event recorded before the
    finish runs would be held for the session but fall after its end, and never be read."""
    seen: list[bool] = []
    started, finished = Imports.started, Imports.finished

    async def slow_start(self: Imports, space: str, message: Any, *, seq: int) -> Any:
        await asyncio.sleep(0.2)  # the finish is recorded meanwhile
        return await started(self, space, message, seq=seq)

    async def watch(self: Imports, space: str, message: Any, *, seq: int) -> Any:
        seen.append(self.is_open(space))
        return await finished(self, space, message, seq=seq)

    monkeypatch.setattr(Imports, "started", slow_start)
    monkeypatch.setattr(Imports, "finished", watch)
    agent = FakeAgent(
        {"ingest.batch_extract": _one_record_per_event, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with serving(tmp_path / "data", agent) as app:
        assert (await _upload(app, [("a.txt", "text/plain", b"a")])).status == 202
        assert await app.state.runtime.settle(10.0)
        assert seen == [False]
        assert [j["status"] for j in await _jobs(app)] == ["done"]


@pytest.mark.anyio
async def test_a_finish_with_no_start_reads_no_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review on #387: a stale finish (no ``import.started`` anywhere) must not scan the
    ledger looking for one; the start is known from when it was recorded."""
    reads: list[int] = []
    finished = Imports.finished

    async def counting(self: Imports, space: str, message: Any, *, seq: int) -> Any:
        read = self._ledger.read
        finishing = asyncio.current_task()

        async def spy(*args: Any, **kwargs: Any) -> Any:
            if asyncio.current_task() is finishing:  # not another follower of the ledger (#599)
                reads.append(1)
            return await read(*args, **kwargs)

        monkeypatch.setattr(self._ledger, "read", spy)
        try:
            return await finished(self, space, message, seq=seq)
        finally:
            monkeypatch.setattr(self._ledger, "read", read)

    monkeypatch.setattr(Imports, "finished", counting)
    async with serving(tmp_path / "data", FakeAgent(clock=v0.utcnow)) as app:
        await v0.post(
            app,
            v0.event("import.finished", payload={"import_id": "nope"}, correlation_id="nope"),
        )
        assert await app.state.runtime.settle(10.0)
        assert reads == []


def _marker(type_: str, import_id: str) -> Any:
    payload: dict[str, Any] = {"import_id": import_id}
    if type_ == IMPORT_STARTED:
        payload["source"] = "history"
    return v0.event(type_, payload=payload, correlation_id=import_id)


@pytest.mark.anyio
async def test_replayed_markers_are_noted_like_recorded_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review on #387: after a restart the markers recovery replays are noted as when they
    were recorded, so a replayed finish handled before its start can still open the session."""
    async with serving(tmp_path / "data", FakeAgent(clock=v0.utcnow)) as app:
        core = app.state.core
        start, finish = _marker(IMPORT_STARTED, "imp-r"), _marker(IMPORT_FINISHED, "imp-r")
        owed = [
            LedgerEntry(v0.SPACE, 5, start, v0.utcnow()),
            LedgerEntry(v0.SPACE, 7, finish, v0.utcnow()),
        ]

        async def replayed(space: str) -> list[LedgerEntry]:
            return owed

        monkeypatch.setattr(core._recovery, "unhandled", replayed)
        assert await core.unhandled(v0.SPACE) == owed
        assert core._imports._starts[(v0.SPACE, "imp-r")] == (start, 5)
        assert (v0.SPACE, "imp-r") in core._imports._finishes
        assert not core.import_open(v0.SPACE)


@pytest.mark.anyio
async def test_a_failed_open_keeps_its_note_for_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review on #387: the start's note is dropped only once the open has committed, so a
    finish that is retried after the open failed still opens the session."""
    async with serving(tmp_path / "data", FakeAgent(clock=v0.utcnow)) as app:
        imports = app.state.core._imports
        start = _marker(IMPORT_STARTED, "imp-f")
        imports.note_recorded(start, seq=3)
        get = imports._commit.state.get

        async def broken(*args: Any, **kwargs: Any) -> Any:
            raise TransientInferenceError("storage hiccup")

        monkeypatch.setattr(imports._commit.state, "get", broken)
        with pytest.raises(TransientInferenceError):
            await imports.started(v0.SPACE, start, seq=3)
        monkeypatch.setattr(imports._commit.state, "get", get)
        assert imports._starts[(v0.SPACE, "imp-f")] == (start, 3)


@pytest.mark.anyio
async def test_an_upload_over_the_cap_is_refused_while_it_streams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ppma.api import imports

    monkeypatch.setattr(imports, "MAX_REQUEST_BYTES", 1000)
    async with serving(tmp_path / "data", FakeAgent(clock=v0.utcnow)) as app:
        body, content_type = _multipart([("big.txt", "text/plain", b"x" * 2000)])
        response = await helpers.request(
            app,
            "POST",
            "/_local/imports",
            headers={**helpers.AUTH, "content-type": content_type},  # no content-length
            body=body,
        )
        assert response.status == 413
        assert await v0.ledger_messages(app, space=SPACE) == []


@pytest.mark.anyio
async def test_a_refused_import_can_be_read_again_from_the_kept_files(tmp_path: Path) -> None:
    """#530, #611: a refused import reads its kept files again; only the newest one offers it."""
    refused = {"left": 2}

    def extract(request: AskRequest) -> dict[str, Any]:
        if refused["left"]:
            refused["left"] -= 1
            raise NotClearedError(
                "task=ingest.batch_extract: fake (cloud) is not cleared for health; "
                "nothing was sent",
                engine="fake",
                level="cloud",
                missing=frozenset({"health"}),
            )
        return _one_record_per_event(request)

    agent = FakeAgent(
        {"ingest.batch_extract": extract, "command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow
    )
    async with serving(tmp_path / "data", agent) as app:
        first = (await _upload(app, [("runs.json", "application/json", JSON)])).json()

        async def finished(import_id: str) -> dict[str, Any] | None:
            for job in await _jobs(app):
                if job["import_id"] == import_id and job["status"] in ("done", "failed"):
                    return job
            return None

        async def offers() -> dict[str, bool]:
            return {job["import_id"]: job["can_read_again"] for job in await _jobs(app)}

        async def read_again(import_id: str) -> dict[str, Any]:
            response = await helpers.request(
                app, "POST", f"/_local/imports/{import_id}/again", headers=helpers.AUTH
            )
            assert response.status == 202, response.body
            job: dict[str, Any] = response.json()
            assert job["import_id"] != import_id
            assert job["file_name"] == "runs.json"
            return job

        await v0.wait_for(lambda: finished(first["import_id"]), timeout=10.0)
        assert await app.state.runtime.settle(10.0)
        job = await finished(first["import_id"])
        assert job is not None
        assert job["detail"] == (
            "PPMA learned nothing from these files yet. PPMA's agent (fake) may not see health "
            "details, so PPMA skipped part 1 of 1 of these files. Nothing was sent."
        )
        assert "is not cleared for health" in job["reasons"][0]
        assert job["can_read_again"] is True

        # Reading again hands the offer to the new import at once, before it is even read.
        second = await read_again(first["import_id"])
        assert (await offers())[first["import_id"]] is False

        # Refused again: the card comes back, on the newer import only.
        await v0.wait_for(lambda: finished(second["import_id"]), timeout=10.0)
        assert await app.state.runtime.settle(10.0)
        assert await offers() == {first["import_id"]: False, second["import_id"]: True}

        third = await read_again(second["import_id"])
        await v0.wait_for(lambda: finished(third["import_id"]), timeout=10.0)
        assert await app.state.runtime.settle(10.0)
        redone = await finished(third["import_id"])
        assert redone is not None
        assert redone["detail"] == "PPMA learned 1 thing from these files."
        assert redone["reasons"] == []
        assert set((await offers()).values()) == {False}

        # the same stored file was attached again; nothing was uploaded twice
        extracts = v0.requests_for(agent, "ingest.batch_extract")
        assert [a.uri for a in extracts[-1].attachments] == [
            f"files://sha256/{hashlib.sha256(JSON).hexdigest()}"
        ]

        missing = await helpers.request(
            app, "POST", "/_local/imports/01ZZZZZZZZZZZZZZZZZZZZZZZZ/again", headers=helpers.AUTH
        )
        assert missing.status == 404
