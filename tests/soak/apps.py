"""Stand-in apps for the soak: listen on ``/stream`` and answer every command (#330).

Each stand-in registers its manifest, reads its own ``/v0/spaces/{space}/stream?app=<app>`` and
answers every command it receives with a ``command.outcome`` by one fixed rule: ``ui.ask`` is
answered ``executed`` on the ``asked`` path with ``{"answer": "yes"}``, anything else ``executed``
on the ``auto`` path with ``{"ok": true}``. The rule never looks at what PPMA asked for, so the
run stays trace-flexible. An outcome's id is derived from the command id and its time is the
command's, so a recorded night replays with the same questions.

The health suite's apps are not used: the suite is not on ``main`` until the bridge (#137).
"""

import asyncio
import codecs
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ppma_conformance.sse import parse_sse
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers
from tests.soak.scenario import SPACE

HEADERS = {**helpers.AUTH, **helpers.JSON_HEADERS}


def outcome_id(command_id: str) -> str:
    """A fixed, valid ULID for the outcome of ``command_id``."""
    digest = int(hashlib.sha256(command_id.encode("ascii")).hexdigest(), 16)
    return f"01K{digest % 10**23:023d}"


def answer_for(args: Mapping[str, Any]) -> dict[str, Any]:
    """A user's answer to a ``ui.ask``: its first option, else a short free-text reply (#494).

    A fixed "yes" picks none of an options question's options, so PPMA would ask again."""
    options = args.get("options")
    if isinstance(options, list) and options and isinstance(options[0], str):
        return {"answer": options[0], "option_index": 0}
    return {"answer": "Yes, go ahead with what you suggest."}


def outcome_for(command: Message, app: str) -> Message:
    """The fixed-rule ``command.outcome`` a stand-in app sends for ``command``."""
    asked = command.type == "ui.ask"
    payload: dict[str, Any] = {
        "status": "executed",
        "path": "asked" if asked else "auto",
        "result": answer_for(command.payload) if asked else {"ok": True},
    }
    return Message(
        id=outcome_id(command.id),
        kind=Kind.EVENT,
        type="command.outcome",
        space=command.space,
        source=Source(app=app, app_version="1.0.0"),
        occurred_at=command.occurred_at,
        causation_id=command.id,
        payload=payload,
    )


async def post(app: Any, *messages: Message) -> helpers.Response:
    """``POST /v0/spaces/{space}/messages`` with one batch; a non-202 is returned, not raised."""
    return await helpers.request(
        app,
        "POST",
        f"/v0/spaces/{SPACE}/messages",
        headers=HEADERS,
        body=helpers.json_body(MessageBatch(messages=list(messages))),
    )


@dataclass
class StandInApp:
    """One app's stream reader and outcome sender. ``problems`` collects what went wrong."""

    name: str
    commands: list[Message] = field(default_factory=list)
    events: list[Message] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    in_flight: int = 0
    connected: asyncio.Event = field(default_factory=asyncio.Event)

    async def run(self, app: Any) -> None:
        """Read the stream until cancelled, answering each command as it arrives."""
        status, _, body = await helpers.open_stream(
            app, "GET", f"/v0/spaces/{SPACE}/stream?app={self.name}", headers=helpers.AUTH
        )
        if status != 200:
            self.problems.append(f"{self.name}: /stream answered {status}")
            return
        self.connected.set()
        # A chunk boundary may split a UTF-8 character, so decode incrementally.
        decoder = codecs.getincrementaldecoder("utf-8")()
        buffer = ""
        async for chunk in body:
            buffer += decoder.decode(chunk)
            *blocks, buffer = buffer.replace("\r\n", "\n").split("\n\n")
            for block in blocks:
                for sse in parse_sse([*block.split("\n"), ""]):
                    if sse.event in ("command", "event") and sse.data:
                        await self._receive(app, Message.model_validate_json(sse.data))

    async def _receive(self, app: Any, message: Message) -> None:
        if message.kind is not Kind.COMMAND:
            self.events.append(message)
            return
        self.commands.append(message)
        self.in_flight += 1
        try:
            response = await post(app, outcome_for(message, self.name))
            if response.status != 202:
                self.problems.append(
                    f"{self.name}: outcome for {message.id} answered {response.status}"
                )
        finally:
            self.in_flight -= 1
