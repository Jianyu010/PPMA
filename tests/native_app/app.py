"""A minimal native App on the bridge SDK, standing in for the retired health suite (#1028).

One process is one App. ``NATIVE_APP_ID`` (default ``health``) names it and ``NATIVE_APP_PORT``
its port. It pairs through ``NativePairing`` as a real connector does, reports
``<app>.weight_recorded`` from ``POST /<app>/weight`` and ``<app>.note`` from ``POST /<app>/note``
(the scenario runner's synthetic fact, #1785), and answers the ``<app>.project_weight``
query tool. Its store lives under ``PPMA_SUITE_DATA``. It is only for linking conformance and
the bridge smoke; nothing ships it.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ToolCall, app_data_dir
from ppma_bridge.sdk.pairing import NativePairing
from pydantic import BaseModel, Field

from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl, ToolEffect

VERSION = "0.1.0"
READY_PATH = "/ready"
"""200 once the App serves and its pairing has advertised (503 before); runners poll it.

Every answer echoes ``NATIVE_APP_NONCE``, so a runner can tell its own App from another process
that took the same port first."""


class Note(BaseModel):
    """One synthetic note, as a scenario case sends it."""

    text: str = Field(min_length=1)


class Weight(BaseModel):
    """One weighing, as the user records it in the App."""

    kg: float = Field(gt=0)
    measured_at: str


def manifest(app: str) -> AppManifest:
    """Two events and one query tool, all named for ``app``."""
    return AppManifest(
        app=app,
        version=VERSION,
        display_name=app.capitalize(),
        emits=(
            EventTypeDecl(
                type=f"{app}.weight_recorded",
                description="The user's weight was recorded.",
                payload_schema={
                    "type": "object",
                    "properties": {
                        "kg": {"type": "number", "exclusiveMinimum": 0},
                        "measured_at": {"type": "string", "format": "date-time"},
                    },
                    "required": ["kg", "measured_at"],
                    "additionalProperties": False,
                },
            ),
            EventTypeDecl(
                type=f"{app}.note",
                description="The user wrote a short note.",
                payload_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string", "minLength": 1}},
                    "required": ["text"],
                    "additionalProperties": False,
                },
            ),
        ),
        tools=(
            ToolDecl(
                name=f"{app}.project_weight",
                description="Project when a goal weight will be reached at the current trend.",
                effect=ToolEffect.NONE,
                reversible=True,
                default_threshold=0.0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "goal_kg": {"type": "number", "exclusiveMinimum": 0},
                        "by": {"type": "string", "format": "date"},
                    },
                    "required": ["goal_kg", "by"],
                    "additionalProperties": False,
                },
            ),
        ),
    )


def create_app(app_id: str, port: int, nonce: str = "") -> FastAPI:
    """The App's HTTP surface: pairing routes, one write route and the readiness probe."""
    declared = manifest(app_id)
    placeholder = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space="me",
        app=app_id,
        app_version=VERSION,
        trust_env=False,
    )
    store = app_data_dir(app_id) / "app.db"
    store.parent.mkdir(parents=True, exist_ok=True)
    runtime = AppRuntime(declared, placeholder, store)
    pairing = NativePairing(runtime, declared, store, f"http://127.0.0.1:{port}")

    @runtime.tool(f"{app_id}.project_weight")
    async def project_weight(call: ToolCall) -> dict[str, Any]:
        return {"eta": date.fromisoformat(call.args["by"]).isoformat(), "on_track": True}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(pairing.run(), name=f"{app_id}-pairing")
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            runtime.close()
            await placeholder.aclose()

    app = FastAPI(title=f"Native test App: {app_id}", lifespan=lifespan)
    app.include_router(pairing.router())

    @app.get(READY_PATH)
    async def ready() -> JSONResponse:
        # 503 until the pairing has advertised, so a runner never links an App that cannot pair.
        ready = pairing.ready.is_set()
        return JSONResponse({"ready": ready, "nonce": nonce}, status_code=200 if ready else 503)

    @app.post(f"/{app_id}/weight", status_code=201)
    async def record(weight: Weight) -> dict[str, str]:
        message = await runtime.emit(f"{app_id}.weight_recorded", weight.model_dump())
        return {"id": message.id}

    @app.post(f"/{app_id}/note", status_code=201)
    async def note(note: Note) -> dict[str, str]:
        message = await runtime.emit(f"{app_id}.note", note.model_dump())
        return {"id": message.id}

    return app


def main() -> None:
    """Serve the App named by ``NATIVE_APP_ID`` on ``NATIVE_APP_PORT``."""
    app_id = os.environ.get("NATIVE_APP_ID", "health")
    port = int(os.environ["NATIVE_APP_PORT"])
    nonce = os.environ.get("NATIVE_APP_NONCE", "")
    uvicorn.run(create_app(app_id, port, nonce), host="127.0.0.1", port=port, log_level="warning")
