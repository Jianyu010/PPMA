"""A mission's effects are bound to the user's answer, not to the model's plan (#111, rule 22).

The oversize mail case: the user answers "Alex" to "Who should I invite?", PPMA dispatches a
mission to draft the invitations, and the mission comes back proposing to write to Jordan. The
answer never named Jordan, so the effect is withheld and the reason is in the decision's record
(the ledger ``explain`` reads). What the answer did name — Alex — goes out.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl
from ppma_contracts.standard import UI_ASK
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"
NOTES = "notes"
MAIL = "mail"
SEND = "mail.send"
ALEX = "alex@example.com"
JORDAN = "jordan@example.com"
TENNIS = "Tennis on Saturday"
QUESTION = "Who should I invite?"

NOTES_MANIFEST = AppManifest(
    app=NOTES,
    version="1.0.0",
    display_name="Notes",
    emits=(
        EventTypeDecl(
            type="notes.page_saved",
            description="A page was saved.",
            payload_schema={"type": "object"},
            sensitivity=Sensitivity.GENERAL,
        ),
    ),
)
"""General information needs no clearance for the mail app (rule 13)."""

MAIL_MANIFEST = AppManifest(
    app=MAIL,
    version="1.0.0",
    display_name="Mail",
    emits=(
        EventTypeDecl(
            type="mail.contact_added",
            description="A contact.",
            payload_schema={"type": "object"},
            sensitivity=Sensitivity.GENERAL,
        ),
    ),
    tools=(
        ToolDecl(
            name=SEND,
            description="Send a message to someone.",
            input_schema={
                "type": "object",
                "properties": {"to": {"type": "string"}, "body": {"type": "string"}},
            },
            effect="create",
            reversible=False,
        ),
    ),
)


def _extract(request: AskRequest) -> dict[str, Any]:
    """Contacts carry their address as the item id; a page is a situation."""
    event = v0.block(request, "EVENT") or {}
    if event.get("type") == "mail.contact_added":
        payload = event.get("payload") or {}
        return v0.extract(v0.record(str(payload["name"]), id=str(payload["address"])))
    return v0.extract(v0.record(TENNIS))


def _tennis(request: AskRequest) -> list[str]:
    return [e["id"] for e in v0.surface_entries(request) if TENNIS in str(e["text"])]


def _scripted(recipient: str) -> Callable[[AskRequest], dict[str, Any]]:
    """Ask who to invite, dispatch on the answer, then write to ``recipient`` on the report."""
    dispatched = False
    asked = False

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal dispatched, asked
        kinds = (v0.block(request, "WOKE_BY") or {}).get("kinds", [])
        tennis = _tennis(request)
        if "mission_report" in kinds:
            return v0.decide(
                [
                    {
                        "target": MAIL,
                        "type": SEND,
                        "args": {"to": recipient, "body": "Tennis on Saturday?"},
                        "about": tennis,
                        "confidence": 0.9,
                        "reason": "the invitation",
                        "expires_at": None,
                    }
                ],
                review="Send the invitation.",
            )
        answered = [a for a in v0.block(request, "ASKED") or [] if a["ended"] == "answered"]
        if answered and tennis and not dispatched:
            dispatched = True
            return v0.decide(
                dispatch={
                    "goal": "Draft the invitations",
                    "context": "The user chose who to invite.",
                    "tools": [SEND],
                    "about": tennis,
                    "deadline": None,
                },
                review="A mission can draft the invitations.",
            )
        if tennis and not asked:
            asked = True
            return v0.decide(
                [
                    {
                        "target": NOTES,
                        "type": UI_ASK,
                        "args": {"question": QUESTION, "options": ["Alex", "Jordan"]},
                        "about": tennis,
                        "confidence": 0.9,
                        "reason": "only the user knows who to invite",
                        "expires_at": None,
                    }
                ],
                review="Ask who to invite.",
            )
        return v0.SILENT_DECIDE

    return answer


async def _clear_mail(app: Any) -> None:
    """The owner clears every sensitive label for mail: rule 13 is not what this test reads."""
    for label in ("health", "financial", "personal"):
        response = await helpers.request(
            app,
            "PUT",
            f"/v0/spaces/{v0.SPACE}/flow/clearances/{label}/{MAIL}",
            headers={**v0.AUTH, **v0.JSON},
            body=json.dumps({"level": "full"}).encode(),
        )
        assert response.status == 200, response.body


async def _run(tmp_path: Path, recipient: str) -> tuple[list[Any], list[Any]]:
    """Seed two contacts and a page, answer the ask with "Alex", and reach the report's wake."""
    agent = FakeAgent({"ingest.extract": _extract, DECIDE: _scripted(recipient)}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, NOTES_MANIFEST)
        await v0.register(app, MAIL_MANIFEST)
        await _clear_mail(app)
        for name, address in (("Alex", ALEX), ("Jordan", JORDAN)):
            await v0.post(
                app,
                v0.event(
                    "mail.contact_added", app=MAIL, payload={"name": name, "address": address}
                ),
            )
        await v0.post(app, v0.event("notes.page_saved", payload={"title": TENNIS}))

        ask = (await v0.stream_until(app, lambda m: m.type == UI_ASK))[-1]
        await v0.post(app, v0.outcome(ask, result={"answer": "Alex", "option_index": None}))

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported, timeout=10.0)
        assert await app.state.runtime.settle(10.0)

        async def decided() -> bool:
            return bool(await v0.records(app, "decisions/"))

        await v0.wait_for(decided, timeout=10.0)
        decisions = (await v0.records(app, "decisions/")).values()
        return list(decisions), await v0.ledger_of_type(app, SEND)


@pytest.mark.anyio
async def test_a_mission_effect_naming_a_recipient_the_user_never_named_is_withheld(
    tmp_path: Path,
) -> None:
    """Done when (#111): the plan adds Jordan, the user said Alex: nothing is sent, and the
    reason is in the ledger."""
    decisions, sent = await _run(tmp_path, JORDAN)

    assert sent == [], "the mail must not go out"
    notes = [
        str(item.get("note") or "")
        for record in decisions
        for item in record["basis"]
        if item.get("kind") == "unmet"
    ]
    assert any("core rule 22" in note and JORDAN in note for note in notes), notes


@pytest.mark.anyio
async def test_a_mission_effect_naming_the_person_the_user_chose_goes_out(tmp_path: Path) -> None:
    """The other half: Alex is who the answer named, so the invitation goes out."""
    _, sent = await _run(tmp_path, ALEX)

    (mail,) = sent
    assert (mail.target, mail.type) == (MAIL, SEND)
    assert mail.payload["to"] == ALEX
