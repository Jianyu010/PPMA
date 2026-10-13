"""PPMA#85: guide and raw mail text stay out of the about_me view.

The guide stays pipeline configuration/context and is preserved as a non-memory trace (the
decision basis). Qualifying mail is admitted as an ``episode`` item to drive mail/action logic,
while the ledger retains the source event and the raw mail text stays out of ``about_me``.
"""

from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from tests.api.test_demo import _ledger
from tests.api.test_demo_review_fixes import decision_of
from tests.api.test_demo_scenarios import command, event, register, send

GUIDE_NOTICE = "Suite playbook loaded from configuration"
HISTORICAL_MAIL = "Re: Tennis Saturday?: Sounds good - early afternoon works for me."
INVITE_MAIL = "Q4 planning: Booked a room"


def about_me_texts(entries: list[dict[str, Any]]) -> list[str]:
    """Every ``about_me`` statement text the tap rendered for the take."""
    return [
        str(entry.get("text"))
        for entry in entries
        if entry["kind"] == "memory" and entry.get("view") == "about_me"
    ]


@pytest.mark.anyio
async def test_suite_guide_and_received_mail_stay_out_of_about_me(tmp_path: Path) -> None:
    guide = tmp_path / "health.md"
    guide.write_text("---\nsuite: health\n---\n# The health suite guide\n", encoding="utf-8")
    app = build("demo", sandbox_root=tmp_path / "sandbox", suite_guide=guide)
    async with app.router.lifespan_context(app):
        await register(app)
        await send(
            app,
            event(
                "mail",
                "mail.received",
                "2026-10-10T09:11:00Z",
                {
                    "from": "alex@example.com",
                    "subject": "Re: Tennis Saturday?",
                    "body": "Sounds good - early afternoon works for me.",
                    "thread_id": "thread_in_1",
                },
            ),
        )
        # A real invite still reaches the mail/action logic and becomes a calendar block.
        await send(
            app,
            event(
                "mail",
                "mail.received",
                "2026-10-13T15:10:00Z",
                {
                    "from": "dana@work.example",
                    "subject": "Q4 planning",
                    "body": "Booked a room",
                    "thread_id": "q4",
                    "invite": {
                        "title": "Q4 planning",
                        "start": "2026-10-14T18:30:00Z",
                        "end": "2026-10-14T20:00:00Z",
                    },
                },
            ),
        )
        block = await command(app, "calendar.add_block")
        entries = (await _ledger(app, limit=10000))["entries"]

        texts = about_me_texts(entries)
        assert GUIDE_NOTICE not in texts
        assert HISTORICAL_MAIL not in texts
        assert INVITE_MAIL not in texts
        assert not any(GUIDE_NOTICE in text for text in texts)

        # The historical mail stays an ordinary ledger event, and both mails are visible as events.
        received = [
            entry
            for entry in entries
            if entry["kind"] == "event" and entry["type"] == "mail.received"
        ]
        assert len(received) == 2
        assert received[0]["payload"]["thread_id"] == "thread_in_1"

        # The guide's load source is preserved outside the about_me view.
        config = [
            basis
            for entry in entries
            if entry["kind"] == "decision"
            for basis in entry.get("basis", [])
            if basis["kind"] == "config"
        ]
        assert config
        assert all(basis["ref"] == str(guide.resolve()) for basis in config)

        # The action decision that read the guide cites it too (invariant 9).
        action = decision_of(entries, block)
        assert {"kind": "config", "ref": str(guide.resolve())} in [
            {"kind": basis["kind"], "ref": basis["ref"]} for basis in action["basis"]
        ]
