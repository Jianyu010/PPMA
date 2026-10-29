"""ADR-0046 (#1319): one item reported by two apps is one entry with each app's handle.

The live run of 2026-10-23: Google Calendar reported "play tennis with friends" as read-only, the
Mac calendar connector reported the same event as writable. PPMA kept only Google's record, saw
only Google's tool, and told the user to move the event themselves. With handles, one entry
carries both apps' ids and changeability, the read-only sentence leaves the claim, and the
Commander sees which app may move the item.
"""

from functools import partial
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
PR_ID = "o/r#7"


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


def _payload(request: AskRequest) -> dict[str, Any]:
    event = v0.block(request, "EVENT")
    payload = event.get("payload") if isinstance(event, dict) else None
    return payload if isinstance(payload, dict) else {}


def _pr_extract(request: AskRequest) -> dict[str, Any]:
    """One episode per event, carrying the state it reports: two reports of one PR differ."""
    payload = _payload(request)
    return v0.extract(
        v0.record(
            f"{payload.get('title')} ({payload.get('state')})",
            category="episode",
            asserted=True,
            state=payload.get("state"),
        )
    )


def _pull_request(**changes: Any) -> dict[str, Any]:
    """A GitHub item payload as the ``code`` connector emits it (``ITEM``, #1279)."""
    return {
        "id": PR_ID,
        "repo": "o/r",
        "number": 7,
        "kind": "pr",
        "title": "Fix the parser",
        "url": "https://github.com/o/r/pull/7",
        "state": "open",
        "author": "someone",
        **changes,
    }


@pytest.mark.anyio
async def test_a_pull_requests_events_keep_one_entry(tmp_path: Path) -> None:
    """#1279: the item's own id folds its events onto the entry its first report made.

    The connector names the pull request in every event (``payload["id"]``), so the Core's
    ADR-0046 handle rule sees the second report as the item it already holds: a changed report
    is the app's own update, ``replace``, and the item keeps one line instead of one per event.
    """
    agent = FakeAgent(
        {
            "ingest.extract": _pr_extract,
            "ingest.jurisdiction": lambda request: v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("code"))

        async def sole_entry(text: str | None = None) -> dict[str, Any] | None:
            entries = list((await v0.records(app, "surface/entries/")).values())
            if len(entries) != 1:
                return None
            return entries[0] if text in (None, entries[0]["claim"]["text"]) else None

        await v0.post(app, v0.event("code.pr_opened", app="code", payload=_pull_request()))
        opened = await v0.wait_for(sole_entry)
        [handle] = opened["handles"]
        assert (handle["app"], handle["item_id"]) == ("code", PR_ID)
        assert opened["claim"]["text"] == "Fix the parser (open)"

        merged = v0.event("code.pr_merged", app="code", payload=_pull_request(state="closed"))
        await v0.post(app, merged)

        entry = await v0.wait_for(partial(sole_entry, "Fix the parser (closed)"))
        assert entry["entry_id"] == opened["entry_id"], "the item's own entry, updated in place"
        [handle] = entry["handles"]
        assert (handle["app"], handle["item_id"]) == ("code", PR_ID)
        assert handle["event_id"] == merged.id, "the newest report is the item's evidence"
        assert len(await v0.records(app, "surface/entries/")) == 1, "one item, one entry"
