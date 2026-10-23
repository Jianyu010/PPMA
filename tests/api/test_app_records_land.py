"""Rule 20 (#1318): a record an app reported lands, whatever verb the model got wrong.

Live run 2026-10-23: Google Calendar and the Mac calendar connector reported the same event in
one burst; the jurisdiction answer reinforced an entry id that does not exist with EventKit's
record, the ``reinforce`` was dropped, and EventKit's facts (the event's id, ``writable``) went
with it. The Commander then told the user to move the event themselves.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from tests.api import system_helpers as v0

GCAL = "gcal.event_changed"
EVENTKIT = "eventkit.event_added"
UNKNOWN_ENTRY = "01M5M803E4ADZQ83V7ERSRT64X"
"""The entry id the live model cited: no entry has it, and no repair (#961) reaches one."""
EVENTKIT_DATA: dict[str, Any] = {
    "id": "7A0F6AF9:1DD99D71",
    "writable": True,
    "calendar_id": "cal-home",
}


def _event_type(request: AskRequest) -> str:
    event = v0.block(request, "EVENT")
    return str(event.get("type", "")) if isinstance(event, dict) else ""


def _extract(request: AskRequest) -> dict[str, Any]:
    """Each app asserts its own record of the tennis event; EventKit's carries its handle."""
    if _event_type(request) == EVENTKIT:
        return v0.extract(
            v0.record("Tennis with friends (Mac calendar)", asserted=True, **EVENTKIT_DATA)
        )
    return v0.extract(v0.record("Play tennis with friends 22:15-23:15", asserted=True))


def _wrong_reinforce(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Observe Google's record; reinforce an entry that does not exist with EventKit's."""
    apply: list[dict[str, Any]] = []
    for item in records:
        if "writable" in item["data"]:
            apply.append(
                {
                    "verb": "reinforce",
                    "args": {"entry": UNKNOWN_ENTRY, "record": item["index"]},
                    "reason": "the same tennis event",
                }
            )
        else:
            apply.append(v0.observe(item["index"], confidence=0.9))
    return v0.jurisdiction(*apply)


def _jurisdiction(request: AskRequest) -> dict[str, Any]:
    offered = v0.block(request, "RECORDS")
    return _wrong_reinforce(offered if isinstance(offered, list) else [])


class EventKitFirst(FakeAgent):
    """Holds Google's gate until EventKit's extract was asked, so both judge as one burst."""

    def __init__(self) -> None:
        super().__init__(
            {
                "ingest.extract": _extract,
                "ingest.jurisdiction": _jurisdiction,
                "ingest.burst_jurisdiction": _jurisdiction,
                "command.decide": v0.SILENT_DECIDE,
            },
            clock=v0.utcnow,
        )
        self.eventkit_extracted = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        kind = _event_type(request)
        if request.task == "ingest.gate" and kind == GCAL:
            await self.eventkit_extracted.wait()
        answer = await super().ask(request)
        if request.task == "ingest.extract" and kind == EVENTKIT:
            self.eventkit_extracted.set()
        return answer


@pytest.mark.anyio
async def test_rule_20_an_apps_record_lands_when_the_verb_binding_it_is_dropped(
    tmp_path: Path,
) -> None:
    agent = EventKitFirst()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("gcal"))
        await v0.register(app, v0.manifest("eventkit", "eventkit.move_block"))
        await v0.post(
            app,
            v0.event(GCAL, app="gcal", payload={"title": "Play tennis with friends"}),
            v0.event(EVENTKIT, app="eventkit", payload={"title": "Tennis", **EVENTKIT_DATA}),
        )

        async def two_entries() -> list[dict[str, Any]]:
            entries = await v0.records(app, "surface/entries/")
            return list(entries.values()) if len(entries) >= 2 else []

        entries = await v0.wait_for(two_entries)
        assert len(v0.requests_for(agent, "ingest.burst_jurisdiction")) == 1, "one burst"
        assert not v0.requests_for(agent, "ingest.jurisdiction")

        by_app = {entry["source_app"]: entry for entry in entries}
        assert set(by_app) == {"gcal", "eventkit"}
        eventkit = by_app["eventkit"]
        assert eventkit["origin"] == "app"
        assert eventkit["claim"]["data"] == EVENTKIT_DATA
        assert eventkit["lifecycle"]["state"] == "active"

        decisions = await v0.records(app, "decisions/")
        rationale = " ".join(str(d.get("rationale", "")) for d in decisions.values())
        assert f"unknown entry '{UNKNOWN_ENTRY}'" in rationale, "the drop is still named"
        assert "rule 20" in rationale
