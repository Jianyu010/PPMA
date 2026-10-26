"""ADR-0046 (#1319): one item reported by two apps is one entry with each app's handle.

The live run of 2026-10-23: Google Calendar reported "play tennis with friends" as read-only, the
Mac calendar connector reported the same event as writable. PPMA kept only Google's record, saw
only Google's tool, and told the user to move the event themselves. With handles, one entry
carries both apps' ids and changeability, the read-only sentence leaves the claim, and the
Commander sees which app may move the item.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from tests.api import system_helpers as v0

GCAL = "gcal.event_changed"
EVENTKIT = "eventkit.event_added"
GCAL_ITEM = {"id": "gcal-tennis-1", "writable": False, "calendar": "jianyu010@gmail.com"}
EVENTKIT_ITEM = {"id": "7A0F6AF9:1DD99D71", "writable": True, "calendar": "Home"}
READ_ONLY = "PPMA can read it but not change it"


def _event_type(request: AskRequest) -> str:
    event = v0.block(request, "EVENT")
    return str(event.get("type", "")) if isinstance(event, dict) else ""


def _extract(request: AskRequest) -> dict[str, Any]:
    text = "Tennis (Mac calendar)" if _event_type(request) == EVENTKIT else "Play tennis 22:15"
    return v0.extract(v0.record(text, asserted=True))


def _jurisdiction(request: AskRequest) -> dict[str, Any]:
    """Google's record is new; EventKit's is more evidence for the entry Google's made."""
    if _event_type(request) == EVENTKIT:
        target = v0.external_ids(request)[0]
        return v0.jurisdiction(
            {"verb": "reinforce", "args": {"entry": target, "record": 0}, "reason": "same event"}
        )
    return v0.jurisdiction(v0.observe(0, confidence=0.9))


@pytest.mark.anyio
async def test_two_apps_reporting_one_event_leave_one_entry_with_both_handles(
    tmp_path: Path,
) -> None:
    agent = FakeAgent(
        {
            "ingest.extract": _extract,
            "ingest.jurisdiction": _jurisdiction,
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("gcal"))
        await v0.register(app, v0.manifest("eventkit"))
        await v0.post(app, v0.event(GCAL, app="gcal", payload={"title": "Tennis", **GCAL_ITEM}))

        async def google_read_only() -> list[dict[str, Any]]:
            entries = list((await v0.records(app, "surface/entries/")).values())
            return [e for e in entries if READ_ONLY in e["claim"]["text"]]

        [google] = await v0.wait_for(google_read_only)
        assert google["handles"] == [
            {
                "app": "gcal",
                "item_id": "gcal-tennis-1",
                "container": "jianyu010@gmail.com",
                "kind": "calendar",
                "changeable": False,
                "event_id": google["handles"][0]["event_id"],
                "seen_at": google["handles"][0]["seen_at"],
                "by": "own",
            }
        ]

        await v0.post(
            app, v0.event(EVENTKIT, app="eventkit", payload={"title": "Tennis", **EVENTKIT_ITEM})
        )

        async def both_handles() -> dict[str, Any] | None:
            entry = (await v0.records(app, "surface/entries/"))[
                f"surface/entries/{google['entry_id']}"
            ]
            return entry if len(entry.get("handles", [])) == 2 else None

        entry = await v0.wait_for(both_handles)
        entries = await v0.records(app, "surface/entries/")
        assert len(entries) == 1, "one entry for the one event"
        by_app = {handle["app"]: handle for handle in entry["handles"]}
        assert by_app["gcal"]["changeable"] is False
        assert by_app["eventkit"] | {"event_id": None, "seen_at": None} == {
            "app": "eventkit",
            "item_id": "7A0F6AF9:1DD99D71",
            "container": "Home",
            "kind": "calendar",
            "changeable": True,
            "event_id": None,
            "seen_at": None,
            "by": "model",
        }
        assert entry["source_app"] == "gcal"
        assert READ_ONLY not in entry["claim"]["text"], "EventKit may change it"
        assert entry["claim"]["data"].get("changeable") is not False

        async def decided_with_handles() -> bool:
            return any(
                "7A0F6AF9:1DD99D71" in block.content and '"changeable": true' in block.content
                for request in v0.requests_for(agent, "command.decide")
                for block in request.context
            )

        await v0.wait_for(decided_with_handles)
