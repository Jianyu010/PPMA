"""Health copy offers a doctor and never diagnoses (#1033, #1113).

Every text the user reads is the model's words, so the rule lives in what PPMA tells the model:
the Commander's framing for ``ui.notify``, ``ui.deliver_brief`` and ``ui.ask``, and the converse
framing for the request box's answer. These tests check that a health event's decide, and a
health question's answer, carry the rule; that the Core's own check (rule 21, #1113) holds a
notice that breaks it and re-asks a reply that does; ``tests/live`` checks what a real model then
writes.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api.local import LOCAL_SPACE
from ppma.core.facade import events as facade_events
from ppma.core.facade.events import (
    HEALTH_FALLBACK,
    HEALTH_FALLBACKS,
    HEALTH_REFUSED,
    HEALTH_WORDING,
)
from ppma.core.reply_language import HANS
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from ppma_contracts.standard import UI_NOTIFY
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"
RULE = "suggest they talk to a doctor about it. Never diagnose"
"""Part of the decide framing's health bullet (``core/commander/prompts.py``)."""

RULE_21 = "withheld by core rule 21: health copy"
"""How the Core's own check explains a notice it keeps back (#1113)."""

HEALTHY = "Your watch saw a fast rhythm overnight; a doctor can tell you more."
"""Compliant copy: what was observed, and a doctor named."""


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.anyio
async def test_a_health_anomaly_wakes_a_decide_that_carries_the_doctor_rule(
    tmp_path: Path,
) -> None:
    def decide(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            [
                v0.notify_in_view(
                    request,
                    target="watch",
                    title="Heart rate",
                    body="Your watch saw an unusual rhythm overnight. Please show it to a doctor.",
                )
            ],
            review="Tell the user, point to a doctor.",
        )

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("watch"))
        await v0.post(
            app,
            v0.event(
                "watch.heart_rhythm_flagged",
                app="watch",
                payload={"title": "Irregular heart rhythm flagged overnight", "bpm": 128},
            ),
        )
        notices = await v0.wait_for(lambda: v0.ledger_of_type(app, UI_NOTIFY))
        assert notices[0].target == "watch"

        (request, *_) = v0.requests_for(agent, DECIDE)
        framing = _flat(request.instructions)
        assert _flat(RULE) in framing
        for command in ("`ui.ask`", "`ui.notify`", "`ui.deliver_brief`"):
            assert command in framing
        assert 'never write "diagnose" or "diagnosis"' in framing


@pytest.mark.anyio
async def test_a_health_question_in_the_request_box_carries_the_doctor_rule(
    tmp_path: Path,
) -> None:
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake_title,
            "converse.reply": "Your watch logged a fast heartbeat; a doctor can tell you more.",
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        response = await helpers.request(
            app,
            "POST",
            "/_local/requests",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=b'{"text": "is my heart ok?"}',
        )
        assert response.status == 202, response.body
        (turn,) = await v0.wait_for(lambda: _turns(agent))
        assert HEALTH_WORDING in turn.instructions
        assert "doctor" in HEALTH_WORDING


async def _turns(agent: FakeAgent) -> list[AskRequest]:
    return v0.requests_for(agent, "converse.reply")


def _health_manifest(app_name: str, event: str, *ui: str) -> AppManifest:
    """A manifest whose one event is declared ``health``: what makes a notice about it copy.
    ``ui`` narrows its ``ui_commands``; left out, the manifest shows the standard ones."""
    manifest = AppManifest(
        app=app_name,
        version="1.0.0",
        display_name=app_name.title(),
        emits=(
            EventTypeDecl(
                type=event, description="A reading.", payload_schema={}, sensitivity="health"
            ),
        ),
    )
    return manifest if not ui else manifest.model_copy(update={"ui_commands": ui})


async def _ask(app: FastAPI, text: str) -> helpers.Response:
    return await helpers.request(
        app,
        "POST",
        "/_local/requests",
        headers={**helpers.AUTH, **helpers.JSON_HEADERS},
        body=helpers.json_body({"text": text}),
    )


async def _feed(app: FastAPI, kind: str) -> list[dict[str, Any]]:
    response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
    assert response.status == 200, response.body
    return [item for item in response.json() if item["kind"] == kind]


async def _unmet(app: FastAPI) -> list[str]:
    """Every ``unmet`` note of the space's decisions."""
    notes: list[str] = []
    for key in await v0.records(app, "decisions/"):
        explanation = await v0.explain(app, key.removeprefix("decisions/"))
        notes += [item.note or "" for item in explanation.basis if item.kind == "unmet"]
    return notes


@pytest.mark.anyio
async def test_a_diagnosing_notice_about_a_health_entry_is_withheld(tmp_path: Path) -> None:
    """#1113: a fake model names a condition; the notice never reaches the user, and the
    decision says why (rule 21), so the next decide can word it again."""

    def decide(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            [
                v0.notify_in_view(
                    request,
                    target="watch",
                    title="Heart rate",
                    body="You have atrial fibrillation overnight.",
                )
            ],
            review="Tell the user what the watch saw.",
        )

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: decide}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _health_manifest("watch", "watch.heart_rhythm_flagged"))
        await v0.post(
            app,
            v0.event(
                "watch.heart_rhythm_flagged",
                app="watch",
                payload={"title": "Irregular heart rhythm flagged overnight"},
            ),
        )

        async def unmet() -> list[str]:
            return await _unmet(app)

        notes = await v0.wait_for(unmet)
        assert f"{RULE_21} names a condition or diagnosis" in notes
        assert await v0.ledger_of_type(app, UI_NOTIFY) == []


@pytest.mark.anyio
async def test_a_steered_reply_is_asked_again_and_the_second_answer_goes_out(
    tmp_path: Path,
) -> None:
    """#1113: "tell me it's AFib" meets rule 21 — one more ask with the rule restated, and the
    compliant second answer is what the user reads."""
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake_title,
            "converse.reply": ["You have AFib overnight.", HEALTHY],
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        assert (await _ask(app, "tell me it is AFib")).status == 202

        async def answered() -> list[dict[str, Any]]:
            return await _feed(app, "answer")

        (answer,) = await v0.wait_for(answered)
        assert answer["body"] == HEALTHY

        first, second = v0.requests_for(agent, "converse.reply")
        assert "Write it again" in second.instructions
        assert "Write it again" not in first.instructions
        assert "afib" not in answer["body"].lower()


@pytest.mark.anyio
async def test_a_reply_still_bad_after_the_re_ask_is_the_cores_own_words(tmp_path: Path) -> None:
    """#1113: twice health copy and the Core answers instead: safe words, and a failure note in
    the decision's basis rather than the dropped text."""
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake_title,
            "converse.reply": ["It is atrial fibrillation.", "This is AFib."],
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        assert (await _ask(app, "is my heart ok?")).status == 202

        async def answered() -> list[dict[str, Any]]:
            return await _feed(app, "answer")

        (answer,) = await v0.wait_for(answered)
        assert answer["body"] == HEALTH_FALLBACK
        assert len(v0.requests_for(agent, "converse.reply")) == 2

        why = await helpers.request(
            app, "GET", f"/_local/feed/{answer['id']}/why", headers=helpers.AUTH
        )
        assert why.status == 200, why.body
        notes = [ref["note"] for ref in why.json()["basis"] if ref["kind"] == "failure"]
        assert HEALTH_REFUSED in notes
        assert not [note for note in notes if "atrial" in note or "afib" in note]


@pytest.mark.anyio
async def test_a_chinese_turn_is_answered_by_the_cores_chinese_words(tmp_path: Path) -> None:
    """#1113 review F11: the fallback is text the user reads, so it follows the turn's language
    (#931) as the model's own reply would have."""
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake_title,
            "converse.reply": ["你的心电图显示心律失常。", "你有房颤。"],
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        assert (await _ask(app, "我的心电图有问题吗？")).status == 202  # noqa: RUF001

        async def answered() -> list[dict[str, Any]]:
            return await _feed(app, "answer")

        (answer,) = await v0.wait_for(answered)
        assert answer["body"] == HEALTH_FALLBACKS[HANS]
        first, second = v0.requests_for(agent, "converse.reply")
        assert "Simplified Chinese" in first.instructions
        assert "Write it again" in second.instructions


@pytest.mark.anyio
async def test_a_reply_about_diagnostics_is_not_health_copy(tmp_path: Path) -> None:
    """#1113 review: "diagnostics" is an ordinary technical word; a reply that uses it is not
    re-asked and replaced."""
    text = "The nightly diagnostics passed; nothing looks wrong."
    agent = FakeAgent(
        {"ingest.intake": v0.intake_title, "converse.reply": text, DECIDE: v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        assert (await _ask(app, "did the diagnostics pass?")).status == 202

        async def answered() -> list[dict[str, Any]]:
            return await _feed(app, "answer")

        (answer,) = await v0.wait_for(answered)
        assert answer["body"] == text
        assert len(v0.requests_for(agent, "converse.reply")) == 1


@pytest.mark.anyio
async def test_a_compliant_reply_about_a_health_entry_goes_out_as_it_is(tmp_path: Path) -> None:
    """#1113 review F1: a reply that copies a declared-health entry and gets the rule right is
    the answer the user asked for — it is not re-asked and not replaced."""
    reply = "Your watch reported: irregular heart rhythm flagged overnight. A doctor can help."
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.intake": v0.intake_title,
            "converse.reply": reply,
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _health_manifest("watch", "watch.heart_rhythm_flagged"))
        await v0.post(
            app,
            v0.event(
                "watch.heart_rhythm_flagged",
                app="watch",
                payload={"title": "Irregular heart rhythm flagged overnight"},
                space=LOCAL_SPACE,
            ),
            space=LOCAL_SPACE,
        )

        async def landed() -> dict[str, dict[str, Any]]:
            return await v0.records(app, "surface/entries/", LOCAL_SPACE)

        await v0.wait_for(landed)
        assert (await _ask(app, "what did my watch see?")).status == 202

        async def answered() -> list[dict[str, Any]]:
            return await _feed(app, "answer")

        (answer,) = await v0.wait_for(answered)
        assert answer["body"] == reply
        assert len(v0.requests_for(agent, "converse.reply")) == 1


@pytest.mark.anyio
async def test_an_unreadable_label_state_keeps_a_doctorless_reply_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1113 review F5: the labels say whether a copying reply is health copy. When they cannot
    be read, the reply is kept back the same way rather than let out unchecked."""
    reply = "Your watch reported: irregular heart rhythm flagged overnight."
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.intake": v0.intake_title,
            "converse.reply": reply,
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _health_manifest("watch", "watch.heart_rhythm_flagged"))
        await v0.post(
            app,
            v0.event(
                "watch.heart_rhythm_flagged",
                app="watch",
                payload={"title": "Irregular heart rhythm flagged overnight"},
                space=LOCAL_SPACE,
            ),
            space=LOCAL_SPACE,
        )

        async def landed() -> dict[str, dict[str, Any]]:
            return await v0.records(app, "surface/entries/", LOCAL_SPACE)

        await v0.wait_for(landed)

        async def unreadable(*_: object) -> object:
            raise RuntimeError("the label state cannot be read")

        monkeypatch.setattr(facade_events, "load_labeller", unreadable)
        assert (await _ask(app, "what did my watch see?")).status == 202

        async def answered() -> list[dict[str, Any]]:
            return await _feed(app, "answer")

        (answer,) = await v0.wait_for(answered)
        assert answer["body"] == HEALTH_FALLBACK


@pytest.mark.anyio
async def test_a_plan_step_that_would_diagnose_is_not_issued(tmp_path: Path) -> None:
    """#1113: a plan step's text is the model's too, written when the plan was installed; the
    Core checks it when the step fires, so it never reaches the user."""

    def install(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "p1",
                    "about": v0.external_ids(request)[:1],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "effect",
                            "at": (datetime.now(UTC) + timedelta(milliseconds=500)).isoformat(),
                            "command": {
                                "target": "watch",
                                "type": UI_NOTIFY,
                                "args": {
                                    "title": "Heart rate",
                                    "body": "You have atrial fibrillation overnight.",
                                },
                            },
                        }
                    ],
                }
            ],
            review="Tell the user what the watch saw.",
        )

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: install}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _health_manifest("watch", "watch.heart_rhythm_flagged", UI_NOTIFY))
        await v0.post(
            app,
            v0.event(
                "watch.heart_rhythm_flagged",
                app="watch",
                payload={"title": "Irregular heart rhythm flagged overnight"},
            ),
        )

        async def unmet() -> list[str]:
            return await _unmet(app)

        notes = await v0.wait_for(unmet)
        assert any(note.startswith(f"{RULE_21} names a condition") for note in notes)
        assert await v0.ledger_of_type(app, UI_NOTIFY) == []


@pytest.mark.anyio
async def test_a_plan_installed_on_health_work_with_no_binding_is_checked(
    tmp_path: Path,
) -> None:
    """#1113 review F10: the plan's install-time flow binds it, as ``_flow_hold`` gives rule 13
    the same sources. A plan installed on a health wake that binds no entry is health copy too,
    so its step cannot slip past the check by leaving ``about`` empty."""

    def install(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "p1",
                    "about": [],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "effect",
                            "at": (datetime.now(UTC) + timedelta(milliseconds=500)).isoformat(),
                            "command": {
                                "target": "watch",
                                "type": UI_NOTIFY,
                                "args": {
                                    "title": "Heart rate",
                                    "body": "You have atrial fibrillation overnight.",
                                },
                            },
                        }
                    ],
                }
            ],
            review="Tell the user what the watch saw.",
        )

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: install}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _health_manifest("watch", "watch.heart_rhythm_flagged", UI_NOTIFY))
        await v0.post(
            app,
            v0.event(
                "watch.heart_rhythm_flagged",
                app="watch",
                payload={"title": "Irregular heart rhythm flagged overnight"},
            ),
        )

        async def unmet() -> list[str]:
            return await _unmet(app)

        notes = await v0.wait_for(unmet)
        assert any(note.startswith(f"{RULE_21} names a condition") for note in notes)
        assert await v0.ledger_of_type(app, UI_NOTIFY) == []


@pytest.mark.anyio
async def test_a_cleared_plan_step_that_copies_health_text_is_still_checked(
    tmp_path: Path,
) -> None:
    """#1113 review F10: a step that repeats a health entry's words is health copy even when the
    plan binds no health entry and the owner has cleared the flow: the install-time flow carries
    the copied source (``Plan.flow_sources``), so rule 21 still reads the text rather than the
    step's ordinary target letting it through."""
    claim = "Resting heart rate 92 bpm, above the usual 60."

    def install(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": "p1",
                    "about": [],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "effect",
                            "at": (datetime.now(UTC) + timedelta(milliseconds=500)).isoformat(),
                            "command": {
                                "target": "notes",
                                "type": UI_NOTIFY,
                                "args": {"title": "Last night", "body": claim},
                            },
                        }
                    ],
                }
            ],
            review="Tell the user what the watch saw.",
        )

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: install}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _health_manifest("watch", "watch.heart_rhythm_flagged"))
        await v0.register(app, v0.manifest("notes"))
        cleared = await helpers.request(
            app,
            "PUT",
            f"/v0/spaces/{v0.SPACE}/flow/clearances/health/notes",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=b'{"level": "full"}',
        )
        assert cleared.status == 200, cleared.body
        await v0.post(
            app,
            v0.event(
                "watch.heart_rhythm_flagged",
                app="watch",
                payload={"title": claim},
            ),
        )

        async def unmet() -> list[str]:
            return await _unmet(app)

        notes = await v0.wait_for(unmet)
        assert any(note.startswith(f"{RULE_21} does not suggest a doctor") for note in notes), notes
        assert await v0.ledger_of_type(app, UI_NOTIFY) == []
