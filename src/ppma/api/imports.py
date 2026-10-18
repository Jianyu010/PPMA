"""The PPMA app's file import: ``/_local/imports`` (docs/specs/ppma-app.md §3.4; #354, ADR-0031).

The GUI's Import screen sends files here. The route is the importer, an app like any other: its
app id is ``files`` (an app id is also its URI scheme, so a stored file is
``files://sha256/<hex>``), it registers a manifest once per server, and it **never writes memory**.
For one upload of one or more files it:

1. keeps each file in the data directory's file store, content-addressed (``Core.store_file``);
2. posts on the one ingestion path (the doorbell behind ``POST /v0/spaces/{space}/messages``, as
   the ``files`` app): ``import.started``, one ``import.item`` per file (the file as a
   ``ResourceRef`` in ``resources``, its name as ``text``), then ``import.finished``.

Batch intake runs on the session and the job's status comes from the session record (the same
state ``ppma.import_progress`` and ``ppma.import_finished`` report on the ``files`` stream). The
body is ``multipart/form-data`` with one or more ``file`` parts, parsed with the standard library.
PDFs, JSON, plain text and Markdown, and images are accepted, each at most
``MAX_FILE_BYTES``.
"""

import asyncio
import mimetypes
from collections.abc import Sequence
from datetime import UTC, datetime
from email.message import Message as MimeMessage
from email.parser import BytesParser
from email.policy import HTTP
from pathlib import PurePath
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.params import Depends
from fastapi.responses import JSONResponse

from ppma.api.local import LOCAL_SPACE
from ppma.core.commit import PPMA_VERSION
from ppma.core.core import Core
from ppma.core.records import IMPORTER_APP
from ppma.core.views import Views
from ppma.runtime.service import Runtime
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.flow import Sensitivity
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest, ResourceDecl
from ppma_contracts.standard import IMPORT_FINISHED, IMPORT_ITEM, IMPORT_STARTED

IMPORTER = IMPORTER_APP
"""The source app id of the PPMA app's importer (not the reserved ``ppma``)."""

MAX_FILE_BYTES = 20 * 1024 * 1024
"""The largest file accepted; the agents inline a stored file up to the same size."""

MAX_REQUEST_BYTES = 100 * 1024 * 1024
"""The largest upload (all files of one import)."""

MAX_FILES = 98
"""Files per upload: with ``import.started`` and ``import.finished`` one session is one batch of
at most 100 messages, the contract's batch limit."""

SOURCE_PREFIX = "the PPMA app: "

FORMATS: tuple[dict[str, Any], ...] = (
    {
        "format_id": "pdf",
        "label": "PDF",
        "extensions": [".pdf"],
        "description": "Documents, statements, reports: PPMA reads the pages.",
        "mime_types": ["application/pdf"],
    },
    {
        "format_id": "json",
        "label": "JSON",
        "extensions": [".json"],
        "description": "Exports from other apps; PPMA reads them as text.",
        "mime_types": ["application/json"],
    },
    {
        "format_id": "image",
        "label": "Photos",
        "extensions": [".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic"],
        "description": "Photos and screenshots: meals, receipts, whiteboards.",
        "mime_types": ["image/jpeg", "image/png", "image/gif", "image/webp", "image/heic"],
    },
    {
        "format_id": "text",
        "label": "Notes",
        "extensions": [".txt", ".md"],
        "description": "Plain-text or Markdown notes.",
        "mime_types": ["text/plain", "text/markdown"],
    },
)

_BY_EXTENSION = {ext: f for f in FORMATS for ext in f["extensions"]}

MANIFEST = AppManifest(
    app=IMPORTER,
    version="1",
    display_name="Files you import in the PPMA app",
    resources=(
        ResourceDecl(
            uri_template=f"{IMPORTER}://sha256/{{digest}}",
            name="imported file",
            description="A file the user imported, kept by PPMA and named by its sha256 digest.",
        ),
    ),
)


def _now() -> datetime:
    return datetime.now(UTC)


def _parts(request_body: bytes, content_type: str) -> list[MimeMessage]:
    """The ``file`` parts of a ``multipart/form-data`` body."""
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    parsed = BytesParser(policy=HTTP).parsebytes(head + request_body)
    if not parsed.is_multipart():
        raise HTTPException(status_code=422, detail="send the files as multipart/form-data")
    return [
        part
        for part in parsed.iter_parts()
        if part.get_param("name", header="content-disposition") == "file" and part.get_filename()
    ]


def _media_type(name: str, declared: str) -> str | None:
    """The accepted media type of a file named ``name``, or ``None`` when PPMA cannot read it."""
    suffix = PurePath(name).suffix.lower()
    found = _BY_EXTENSION.get(suffix)
    if found is None:
        return None
    if declared in found["mime_types"]:
        return declared
    guessed = mimetypes.guess_type(name)[0]
    if guessed in found["mime_types"]:
        return guessed
    if suffix == ".md":
        return "text/markdown"
    return str(found["mime_types"][0])


def _event(
    space: str, type_: str, import_id: str, payload: dict[str, Any], **extra: Any
) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=space,
        source=Source(app=IMPORTER, app_version=PPMA_VERSION),
        occurred_at=_now(),
        correlation_id=import_id,
        payload=payload,
        **extra,
    )


def _job(import_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """One ``ImportJob`` (docs/specs/ppma-app.md §3.4) from an import session record."""
    status = record.get("status")
    chunks = record.get("chunks") or []
    failures = list(record.get("failures") or [])
    if status == "closed":
        state, events = "done", record.get("events")
        detail = f"{record.get('entries_created', 0)} things PPMA now holds from it"
        if failures:
            detail = f"{detail}; {len(failures)} part(s) could not be read: {failures[0]}"
    elif status == "failed":
        state, events = "failed", record.get("events")
        detail = failures[-1] if failures else "the import failed"
    elif chunks:
        state, events = "importing", record.get("events")
        part = min(int(record.get("chunks_done", 0)) + 1, len(chunks))
        detail = f"reading part {part} of {len(chunks)}"
    else:
        state, events, detail = "queued", None, "waiting to be read"
    source = str(record.get("source") or "")
    return {
        "import_id": import_id,
        "file_name": source.removeprefix(SOURCE_PREFIX),
        "format_id": None,
        "sensitivity": record.get("sensitivity"),
        "status": state,
        "detail": detail,
        "events": events,
        "created_at": record.get("started_at"),
        "finished_at": record.get("closed_at"),
        # #530: parts that could not be read (an engine refused them, say) can be read again.
        "can_read_again": state in ("done", "failed") and bool(failures),
    }


def imports_router(dependencies: Sequence[Depends]) -> APIRouter:
    """``/_local/imports``: formats, past imports, a new import (loopback, owner)."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))
    registered: set[int] = set()
    uploading: dict[str, asyncio.Lock] = {}
    registering = asyncio.Lock()

    @router.get("/_local/imports/formats")
    async def formats() -> list[dict[str, Any]]:
        return [{k: v for k, v in f.items() if k != "mime_types"} for f in FORMATS]

    @router.get("/_local/imports")
    async def jobs(request: Request, space: str = LOCAL_SPACE) -> JSONResponse:
        views = cast(Views, request.app.state.views)
        sessions = [
            _job(import_id, record)
            for import_id, record in await views.import_sessions(space)
            if record.get("started_app") == IMPORTER
        ]
        for job in sessions:
            job["sensitivity"] = await views.import_label(space, job["import_id"])
        sessions.sort(key=lambda job: str(job["created_at"] or ""), reverse=True)
        return JSONResponse(sessions, headers={"Cache-Control": "no-store"})

    @router.post("/_local/imports/{import_id}/again", status_code=202)
    async def again(
        request: Request,
        import_id: str,
        space: str = LOCAL_SPACE,
        sensitivity: Sensitivity | None = None,
    ) -> JSONResponse:
        """Read a past import's kept files again as a new session (#530); nothing is uploaded."""
        views = cast(Views, request.app.state.views)
        resources = await views.import_items(space, import_id)
        if not resources:
            raise HTTPException(status_code=404, detail=f"no import {import_id} to read again")
        core = cast(Core, request.app.state.core)
        runtime = cast(Runtime, request.app.state.runtime)
        lock = uploading.setdefault(space, asyncio.Lock())
        async with lock:
            job = await _post_session(
                core,
                runtime,
                space,
                [(ref.title or ref.uri, ref) for ref in resources],
                registered,
                registering,
                sensitivity=sensitivity
                if sensitivity is not None
                else await views.import_label(space, import_id),
            )
        return JSONResponse(job, status_code=202, headers={"Cache-Control": "no-store"})

    @router.post("/_local/imports", status_code=202)
    async def upload(
        request: Request, space: str = LOCAL_SPACE, sensitivity: Sensitivity | None = None
    ) -> JSONResponse:
        length = int(request.headers.get("content-length") or 0)
        if length > MAX_REQUEST_BYTES:
            raise HTTPException(status_code=413, detail="send at most 100 MB at a time")
        content_type = request.headers.get("content-type", "")
        if not content_type.lower().startswith("multipart/form-data"):
            raise HTTPException(status_code=422, detail="send the files as multipart/form-data")
        chunks: list[bytes] = []
        received = 0
        async for chunk in request.stream():  # counted as it arrives: chunked bodies too
            received += len(chunk)
            if received > MAX_REQUEST_BYTES:
                raise HTTPException(status_code=413, detail="send at most 100 MB at a time")
            chunks.append(chunk)
        body = b"".join(chunks)
        parts = _parts(body, content_type)
        if not parts:
            raise HTTPException(status_code=422, detail="choose at least one file")
        if len(parts) > MAX_FILES:
            raise HTTPException(
                status_code=413, detail=f"choose at most {MAX_FILES} files at a time"
            )
        files: list[tuple[str, str, bytes]] = []
        for part in parts:
            name = PurePath(str(part.get_filename())).name or "file"
            data = part.get_payload(decode=True)
            if not isinstance(data, bytes):
                data = b""
            media = _media_type(name, part.get_content_type())
            if media is None:
                raise HTTPException(
                    status_code=415, detail=f"{name}: PPMA can't read this kind of file yet"
                )
            if len(data) > MAX_FILE_BYTES:
                raise HTTPException(status_code=413, detail=f"{name}: a file can be at most 20 MB")
            files.append((name, media, data))

        core = cast(Core, request.app.state.core)
        runtime = cast(Runtime, request.app.state.runtime)
        # One upload at a time per space: the Core holds one open import per space and reads its
        # members from the ledger range, so two sessions must never interleave.
        async with uploading.setdefault(space, asyncio.Lock()):
            job = await _post(
                core, runtime, space, files, registered, registering, sensitivity=sensitivity
            )
        return JSONResponse(job, status_code=202, headers={"Cache-Control": "no-store"})

    return router


async def _post(
    core: Core,
    runtime: Runtime,
    space: str,
    files: list[tuple[str, str, bytes]],
    registered: set[int],
    registering: asyncio.Lock,
    *,
    sensitivity: Sensitivity | None = None,
) -> dict[str, Any]:
    """Keep the files and post one import session for them; the job as first listed."""
    resources: list[tuple[str, ResourceRef]] = []
    for name, media, data in files:
        stored = await core.store_file(space, data, mime_type=media, origin_uri=None)
        uri = f"{IMPORTER}://sha256/{stored.file_id}"
        resources.append((name, ResourceRef(uri=uri, mime_type=media, title=name)))
    return await _post_session(
        core, runtime, space, resources, registered, registering, sensitivity=sensitivity
    )


async def _post_session(
    core: Core,
    runtime: Runtime,
    space: str,
    resources: list[tuple[str, ResourceRef]],
    registered: set[int],
    registering: asyncio.Lock,
    *,
    sensitivity: Sensitivity | None = None,
) -> dict[str, Any]:
    """Post one import session for files already kept; the job as first listed."""
    async with registering:
        if id(core) not in registered:
            await core.register_manifest(MANIFEST)
            registered.add(id(core))
    import_id = new_ulid()
    names = ", ".join(name for name, _ in resources)
    messages = [
        _event(
            space,
            IMPORT_STARTED,
            import_id,
            {
                "import_id": import_id,
                "source": f"{SOURCE_PREFIX}{names}",
                "expected": len(resources),
            },
        ),
        *(
            _event(space, IMPORT_ITEM, import_id, {"text": name}, resources=[resource])
            for name, resource in resources
        ),
        _event(space, IMPORT_FINISHED, import_id, {"import_id": import_id}),
    ]
    if sensitivity is not None:
        await core.label_import(space, messages, sensitivity)
    await runtime.doorbell.ingest(space, MessageBatch(messages=messages), source_app=IMPORTER)
    job = _job(
        import_id,
        {
            "status": "open",
            "source": f"{SOURCE_PREFIX}{names}",
            "started_at": _now().isoformat(),
            "sensitivity": sensitivity.value if sensitivity is not None else None,
        },
    )
    return job
