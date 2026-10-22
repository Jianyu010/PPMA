"""A dropped command stream surfaces an entry; the reconnect retires it (#603).

A confirmed outage and a recovery go through ordinary memory intake, so the "<app> command
stream disconnected" entry is the model's. Whether it still holds is not the model's to judge:
the stream state is PPMA's own trusted observation, so the Core retires the entry
deterministically when the app's stream is ok again.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent, block_value
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.runtime.service import Runtime
from tests.api import system_helpers as v0
from tests.api.system_helpers import SPACE


def stream_extract(request: AskRequest) -> dict[str, Any]:
    """One ``fact`` record per stream-status event, its text naming the app and state."""
    event = block_value(request, "EVENT")
    payload = event.get("payload", {}) if isinstance(event, dict) else {}
    app = str(payload.get("app", "app")) if isinstance(payload, dict) else "app"
    state = str(payload.get("state", "?")) if isinstance(payload, dict) else "?"
    return v0.extract(v0.record(f"{app} command stream {state}"))


@pytest.mark.anyio
async def test_a_reconnected_stream_retires_its_disconnected_entry(tmp_path: Path) -> None:
    agent = FakeAgent({"ingest.extract": stream_extract}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        runtime = app.state.runtime
        assert isinstance(runtime, Runtime)
        await runtime.liveness.stop()  # Drive the observer clock explicitly.
        runtime.liveness.grace = 0.01
        stream = (SPACE, "notes")

        runtime.delivery._streams[stream] = 1
        await runtime.liveness.poll()  # First connection: recorded without business inference.
        assert await runtime.settle(5)
        assert "notes command stream" not in await v0.about_me_texts(app)

        del runtime.delivery._streams[stream]
        await runtime.liveness.poll()  # The loss is remembered; the grace period runs.
        await asyncio.sleep(0.02)
        await runtime.liveness.poll()  # Past the grace: the confirmed outage is recorded.
        assert await runtime.settle(5)
        assert "notes command stream disconnected" in await v0.about_me_texts(app)

        runtime.delivery._streams[stream] = 1
        await runtime.liveness.poll()  # The reconnect retires the disconnected entry.
        assert await runtime.settle(5)
        assert "notes command stream disconnected" not in await v0.about_me_texts(app)
