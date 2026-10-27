"""Stand-in apps for the soak: listen on ``/stream`` and answer every command (#330).

Each stand-in registers its manifest, reads its own ``/v0/spaces/{space}/stream?app=<app>`` and
answers every command it receives with a ``command.outcome`` by one fixed rule: ``ui.ask`` is
answered ``executed`` on the ``asked`` path with ``{"answer": "yes"}``, anything else ``executed``
on the ``auto`` path with ``{"ok": true}``. The rule never looks at what PPMA asked for, so the
run stays trace-flexible. An outcome's id is derived from the command id and its time is the
command's, so a recorded night replays with the same questions.

PPMA's own app, ``inbox`` (#599), has no stream to read: PPMA runs it and the user answers its
questions in the home feed. ``InboxUser`` stands in for that user (#758): it reads ``/_local/feed``
as the owner and answers each open question through ``POST /_local/feed/{id}/answer`` by the same
rule (``answer_for``). The inbox app itself writes the outcome, so its id and time are its own.

The retired health suite's apps are not used (#1028).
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
INBOX_POLL_S = 0.25
"""How often the stand-in user looks at the feed for an open question."""
INBOX_TIMEOUT_S = 60.0
"""How long one look at the feed, its answers included, may take before it is given up."""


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


OUTCOMES = ("executed", "rejected", "failed")
"""How a stand-in may answer every command (a scenario case's ``setup.apps[].outcome``, spec
§5.2); the soak's own stand-ins always execute."""


def outcome_for(command: Message, app: str, status: str = "executed") -> Message:
    """The fixed-rule ``command.outcome`` a stand-in app sends for ``command``.

    ``status`` other than ``executed`` answers with that status and a fixed ``detail``, never with
    a result, so a case can see how PPMA handles a refusing or failing app."""
    if status not in OUTCOMES:
        raise ValueError(f"a stand-in answers {OUTCOMES}, not {status!r}")
    asked = command.type == "ui.ask"
    payload: dict[str, Any] = {"status": status, "path": "asked" if asked else "auto"}
    if status == "executed":
        payload["result"] = answer_for(command.payload) if asked else {"ok": True}
    else:
        payload["detail"] = f"the stand-in {status} it"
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
    outcome: str = "executed"
    """The status of every outcome it sends (``OUTCOMES``)."""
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
            response = await post(app, outcome_for(message, self.name, self.outcome))
            if response.status != 202:
                self.problems.append(
                    f"{self.name}: outcome for {message.id} answered {response.status}"
                )
        finally:
            self.in_flight -= 1


INBOX_MODES = ("first_option", "dismiss", "silent")
"""How the stand-in user treats an open question (a scenario case's ``setup.inbox_user``, spec
§5.2): answer it by ``answer_for``, dismiss it, or never touch it. The soak answers."""


@dataclass
class InboxUser:
    """The user at the PPMA app's feed: answers every open ``inbox`` question (#758).

    ``run`` reads the feed until cancelled; ``sweep`` reads it once, so the driver can answer what
    is open before it settles. A question is answered once, after its answer was accepted; a failed
    answer is tried again on the next sweep. ``in_flight`` counts a sweep on the wire, as a stand-in
    app counts its outcomes. Each sweep is bounded by ``INBOX_TIMEOUT_S``, and each distinct
    problem is recorded once, however often it recurs."""

    name: str = "inbox"
    mode: str = "first_option"
    """One of ``INBOX_MODES``."""
    answers: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Each answered question's answer, by command id, in the order answered."""
    problems: list[str] = field(default_factory=list)
    in_flight: int = 0
    _sweeping: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def run(self, app: Any) -> None:
        """Answer open questions until cancelled."""
        while True:
            await self.sweep(app)
            await asyncio.sleep(INBOX_POLL_S)

    async def sweep(self, app: Any) -> None:
        """Answer every question the feed lists as open and this user has not answered yet."""
        async with self._sweeping:
            self.in_flight += 1
            try:
                await asyncio.wait_for(self._sweep(app), timeout=INBOX_TIMEOUT_S)
            except TimeoutError:
                self._problem(f"{self.name}: a feed sweep did not finish in {INBOX_TIMEOUT_S:g}s")
            except Exception as exc:  # reported; the next sweep tries again
                self._problem(f"{self.name}: a feed sweep failed: {exc!r}")
            finally:
                self.in_flight -= 1

    def _problem(self, line: str) -> None:
        if line not in self.problems:
            self.problems.append(line)

    async def _sweep(self, app: Any) -> None:
        if self.mode == "silent":
            return
        response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
        if response.status != 200:
            self._problem(f"{self.name}: /_local/feed answered {response.status}")
            return
        for item in response.json():
            if item.get("kind") != "question" or item.get("status") != "pending":
                continue
            command_id = str(item["id"])
            if command_id in self.answers:
                continue  # answered; the feed lists it as pending until the outcome is in
            dismiss = self.mode == "dismiss"
            answer = {} if dismiss else answer_for({"options": item.get("options")})
            answered = await helpers.request(
                app,
                "POST",
                f"/_local/feed/{command_id}/{'dismiss' if dismiss else 'answer'}",
                headers=HEADERS,
                body=helpers.json_body(answer),
                start_timeout=None,  # bounded by the sweep's own timeout
            )
            if answered.status == 202:
                self.answers[command_id] = answer
            elif answered.status != 409:  # 409: not open here yet, or closed meanwhile
                self._problem(
                    f"{self.name}: answer to {command_id} answered {answered.status}: "
                    f"{answered.body[:200]!r}"
                )
