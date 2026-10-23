"""The user corrects what PPMA knows (#1032): a ``user.correction`` naming a statement.

"What PPMA knows" sends **Edit** (``action: replace``), **That's wrong** (``wrong``) and **Forget
this** (``forget``) as ``user.correction`` events naming the ``about_me`` statement. The Core
applies the named action itself (spec §14 rule 18), whatever the model answered: the next view
shows the user's own statement (``origin: user``) in place of the old one, or nothing for a
forgotten one, and no later app event changes the user's statement (rule 4).
"""

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.api.local import LOCAL_SPACE
from ppma.core.ingestor.corrections import CORRECTED_TTL, NOT_RELIED_ON
from ppma.core.records import INBOX_APP
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma_contracts.standard import USER_CORRECTION
from tests.api import helpers
from tests.api import system_helpers as v0

RUNS = "Runs Mon-Sat at 07:00"


def _take_over(request: AskRequest) -> dict[str, Any]:
    """An app event's jurisdiction that tries to put the old belief back over every entry."""
    applies = [
        {"verb": "replace", "args": {"entry": entry_id, "text": RUNS}, "reason": "the app says"}
        for entry_id in v0.external_ids(request)
    ]
    return v0.jurisdiction(*applies, v0.observe(0))


def _script(intake: Any) -> dict[str, Any]:
    return {
        "ingest.extract": v0.extract_title,
        "ingest.jurisdiction": [v0.jurisdiction(v0.observe(0)), _take_over],
        "ingest.intake": intake,
        "command.decide": v0.SILENT_DECIDE,
    }


def _agent(intake: Any) -> FakeAgent:
    return FakeAgent(_script(intake), clock=v0.utcnow)


async def _learned(app: Any) -> str:
    """Post the app's record of the belief; the id of its ``about_me`` statement."""
    await v0.post(app, v0.event("notes.page_saved", payload={"title": RUNS}))

    async def statement() -> str | None:
        view = await v0.about_me(app)
        found = [s for s in view.statements if s.text == RUNS] if view else []
        return found[0].id if found else None

    statement_id: str = await v0.wait_for(statement)
    return statement_id


async def _statements(app: Any) -> dict[str, str]:
    view = await v0.about_me(app)
    return {} if view is None else {s.text: s.origin.value for s in view.statements}


def _correction(statement_id: str, action: str, text: str) -> Any:
    payload = {"text": text, "statement_id": statement_id, "action": action}
    return v0.event("user.correction", payload=payload)


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["replace", "wrong"])
async def test_a_correction_replaces_its_statement_and_no_app_event_overrides_it(
    tmp_path: Path, action: str
) -> None:
    """The model's intake does nothing with the correction; the Core still replaces the named
    statement with the user's own, and a later app event's attempt to restore it is dropped."""
    said = "Runs Mon-Sat at 06:00" if action == "replace" else f"Not true: {RUNS}"
    async with v0.v0_backend(tmp_path, _agent(v0.intake())) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        assert (await _statements(app))[RUNS] == "inferred"

        await v0.post(app, _correction(statement_id, action, said))

        async def corrected() -> bool:
            return (await _statements(app)) == {said: "user"}

        await v0.wait_for(corrected)
        entries = await v0.records(app, "surface/entries/")
        old = entries[f"surface/entries/{statement_id}"]
        assert old["lifecycle"]["state"] == "retired"
        new = next(e for e in entries.values() if e["claim"]["text"] == said)
        assert old["lifecycle"]["replaced_by"] == new["entry_id"]
        assert new["confidence"] == 1.0

        # A later app event tries to put the old belief back over the user's statement.
        again = v0.event("notes.page_saved", payload={"title": RUNS})
        await v0.post(app, again)

        async def handled() -> bool:
            return f"skeleton/nodes/{again.id}" in await v0.records(app, "skeleton/nodes/")

        await v0.wait_for(handled)
        mine = (await v0.records(app, "surface/entries/"))[f"surface/entries/{new['entry_id']}"]
        assert mine["claim"]["text"] == said
        assert mine["origin"] == "user"
        assert mine["lifecycle"]["state"] == "active"
        assert (await _statements(app))[said] == "user"


@pytest.mark.anyio
async def test_forget_this_retires_the_statement_without_a_replacement(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent(v0.intake())) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)

        await v0.post(app, _correction(statement_id, "forget", "Forget this"))

        async def forgotten() -> bool:
            return RUNS not in await _statements(app)

        await v0.wait_for(forgotten)
        assert await _statements(app) == {}
        old = (await v0.records(app, "surface/entries/"))[f"surface/entries/{statement_id}"]
        assert old["lifecycle"]["state"] == "retired"
        assert old["lifecycle"]["replaced_by"] is None
        assert "forget" in old["lifecycle"]["reason"]


@pytest.mark.anyio
async def test_a_correction_applies_when_the_model_fails_for_good(tmp_path: Path) -> None:
    """User authority: PPMA must accept the correction even when the intake ask fails."""
    agent = _agent(PermanentInferenceError("the model returned garbage"))
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)

        await v0.post(app, _correction(statement_id, "replace", "Runs Mon-Fri at 06:30"))

        async def corrected() -> bool:
            return (await _statements(app)) == {"Runs Mon-Fri at 06:30": "user"}

        await v0.wait_for(corrected)


@pytest.mark.anyio
async def test_a_correction_without_an_action_stays_plain_user_input(tmp_path: Path) -> None:
    """No ``action``: the model weighs it as before (an unknown action reads as none)."""
    async with v0.v0_backend(tmp_path, _agent(v0.intake())) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        payload = {"text": "I like mornings", "statement_id": statement_id, "action": "later"}
        handled = v0.event("user.correction", payload=payload)
        await v0.post(app, handled)

        async def done() -> bool:
            return f"skeleton/nodes/{handled.id}" in await v0.records(app, "skeleton/nodes/")

        await v0.wait_for(done)
        assert (await _statements(app)) == {RUNS: "inferred"}


async def _correct(app: Any, body: dict[str, Any]) -> helpers.Response:
    return await helpers.request(
        app,
        "POST",
        "/_local/corrections",
        headers={**helpers.AUTH, **helpers.JSON_HEADERS},
        body=json.dumps(body).encode(),
    )


@pytest.mark.anyio
async def test_the_gui_posts_a_correction_through_the_inbox(tmp_path: Path) -> None:
    """``POST /_local/corrections``: the inbox posts the owner's Edit as a ``user.correction``
    in space ``me`` on the one ingestion path, and the next view shows it as the user's."""
    async with v0.v0_backend(tmp_path, _agent(v0.intake())) as app:
        await v0.register(app, v0.manifest())
        await v0.post(
            app,
            v0.event("notes.page_saved", payload={"title": RUNS}, space=LOCAL_SPACE),
            space=LOCAL_SPACE,
        )

        async def statement() -> str | None:
            view = await v0.about_me(app, LOCAL_SPACE)
            return view.statements[0].id if view and view.statements else None

        statement_id = await v0.wait_for(statement)
        edit = {"text": " Runs at 06:00 ", "statement_id": statement_id, "action": "replace"}
        response = await _correct(app, edit)
        assert response.status == 202, response.body
        accepted = response.json()

        messages = await v0.ledger_messages(app, space=LOCAL_SPACE)
        (posted,) = [m for m in messages if m.type == USER_CORRECTION]
        assert posted.id == accepted["id"]
        assert posted.source.app == INBOX_APP
        assert posted.payload == {**edit, "text": "Runs at 06:00"}

        async def corrected() -> bool:
            view = await v0.about_me(app, LOCAL_SPACE)
            mine = {s.text: s.origin.value for s in view.statements} if view else {}
            return mine == {"Runs at 06:00": "user"}

        await v0.wait_for(corrected)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        {"text": "Runs at 06:00", "action": "replace"},
        {"text": "Runs at 06:00", "statement_id": "e1"},
        {"text": "  ", "statement_id": "e1", "action": "forget"},
        {"text": "Runs at 06:00", "statement_id": "e1", "action": "later"},
    ],
)
async def test_a_correction_without_its_statement_or_action_is_refused(
    tmp_path: Path, body: dict[str, Any]
) -> None:
    async with v0.v0_backend(tmp_path, _agent(v0.intake())) as app:
        response = await _correct(app, body)
        assert response.status == 422, response.body
        messages = await v0.ledger_messages(app, space=LOCAL_SPACE)
        assert [m for m in messages if m.type == USER_CORRECTION] == []


def _supersedes_with(text: str) -> Any:
    """A live-like intake that supersedes the statement with ``text`` itself (review F1)."""

    def answer(request: AskRequest) -> dict[str, Any]:
        (target,) = v0.external_ids(request)
        supersede = {
            "verb": "supersede",
            "args": {"entry": target, "text": text, "record": 0, "confidence": 1.0},
        }
        return v0.intake(v0.record(text), apply=({**supersede, "reason": "the user says"},))

    return answer


@pytest.mark.anyio
async def test_a_paraphrase_the_model_put_in_place_gives_way_to_the_users_words(
    tmp_path: Path,
) -> None:
    """Review F1: the model superseded the statement with its own wording; the user's exact
    text is what lands, and the paraphrase is retired into it."""
    said = "Runs Mon-Sat at 06:00"
    async with v0.v0_backend(tmp_path, _agent(_supersedes_with("Runs at about six"))) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        await v0.post(app, _correction(statement_id, "replace", said))

        async def corrected() -> bool:
            return (await _statements(app)) == {said: "user"}

        await v0.wait_for(corrected)
        entries = {
            e["claim"]["text"]: e for e in (await v0.records(app, "surface/entries/")).values()
        }
        paraphrase = entries["Runs at about six"]
        assert paraphrase["lifecycle"]["state"] == "retired"
        assert paraphrase["lifecycle"]["replaced_by"] == entries[said]["entry_id"]


@pytest.mark.anyio
async def test_the_models_own_copy_gives_way_to_the_rules_entry(tmp_path: Path) -> None:
    """Review F5: the model wrote the user's very words, but at a low confidence with a due
    ``until``; one entry holds the correction, on the rule's terms (confidence 1, the
    statement's category and tier, a fresh ``until``), and ``wrong`` links ``contradicts``."""
    said = f"Not true: {RUNS}"
    soon = (v0.utcnow() + timedelta(minutes=30)).isoformat()

    def weak_copy(request: AskRequest) -> dict[str, Any]:
        (target,) = v0.external_ids(request)
        args = {"entry": target, "text": said, "record": 0, "confidence": 0.2}
        args |= {"tier": "situation", "until": soon}
        supersede = {"verb": "supersede", "args": args, "reason": "the user says"}
        return v0.intake(v0.record(said), apply=(supersede,))

    async with v0.v0_backend(tmp_path, _agent(weak_copy)) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        await v0.post(app, _correction(statement_id, "wrong", said))

        async def corrected() -> bool:
            return (await _statements(app)) == {said: "user"}

        await v0.wait_for(corrected)
        copies = [
            e
            for e in (await v0.records(app, "surface/entries/")).values()
            if e["claim"]["text"] == said
        ]
        (mine,) = [e for e in copies if e["lifecycle"]["state"] == "active"]
        assert mine["confidence"] == 1.0
        target = (await v0.records(app, "surface/entries/"))[f"surface/entries/{statement_id}"]
        assert mine["tier"] == target["tier"]
        if mine["tier"] == "situation":
            until = datetime.fromisoformat(mine["until"])
            assert until >= v0.utcnow() + CORRECTED_TTL - timedelta(minutes=1)
        assert {"kind": "contradicts", "to": statement_id} in mine["links"]
        (copy,) = [e for e in copies if e["lifecycle"]["state"] == "retired"]
        assert copy["lifecycle"]["replaced_by"] == mine["entry_id"]


@pytest.mark.anyio
async def test_forget_also_retires_what_the_model_made_from_the_correction(
    tmp_path: Path,
) -> None:
    """Review F2: nothing the forget itself produced stands in the statement's place."""
    intake = v0.intake(v0.record(f"Forget: {RUNS}"), apply=(v0.observe(0),))
    async with v0.v0_backend(tmp_path, _agent(intake)) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        forget = _correction(statement_id, "forget", f"Forget: {RUNS}")
        await v0.post(app, forget)

        async def done() -> bool:
            return f"skeleton/nodes/{forget.id}" in await v0.records(app, "skeleton/nodes/")

        await v0.wait_for(done)
        assert await _statements(app) == {}
        made = [
            e
            for e in (await v0.records(app, "surface/entries/")).values()
            if e["claim"]["text"] == f"Forget: {RUNS}"
        ]
        assert made, "the model made an entry from the forget"
        assert all(e["lifecycle"]["state"] == "retired" for e in made)


@pytest.mark.anyio
async def test_a_corrected_situation_does_not_inherit_a_due_until(tmp_path: Path) -> None:
    """Review F4: the replacement of a situation gets at least ``CORRECTED_TTL``."""
    soon = (v0.utcnow() + timedelta(minutes=30)).isoformat()
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, tier="situation", until=soon)),
            "ingest.intake": v0.intake(),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    said = "Runs at 06:00 this week"
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        await v0.post(app, _correction(statement_id, "replace", said))

        async def corrected() -> bool:
            return (await _statements(app)) == {said: "user"}

        await v0.wait_for(corrected)
        mine = next(
            e
            for e in (await v0.records(app, "surface/entries/")).values()
            if e["claim"]["text"] == said
        )
        assert mine["tier"] == "situation"
        until = datetime.fromisoformat(mine["until"])
        assert until >= v0.utcnow() + CORRECTED_TTL - timedelta(minutes=1)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("action", "text"), [("replace", "   "), ("wrong", "   "), ("replace", "\u200b\u3164\u2800")]
)
async def test_a_blank_correction_leaves_the_statement_alone(
    tmp_path: Path, action: str, text: str
) -> None:
    """Review F8: the contract allows a blank text on ``/messages``; nothing replaces the
    statement with an empty one."""
    async with v0.v0_backend(tmp_path, _agent(v0.intake())) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        blank = _correction(statement_id, action, text)
        await v0.post(app, blank)

        async def done() -> bool:
            return f"skeleton/nodes/{blank.id}" in await v0.records(app, "skeleton/nodes/")

        await v0.wait_for(done)
        assert (await _statements(app)) == {RUNS: "inferred"}
        decisions = await v0.records(app, "decisions/")
        assert any(
            "says nothing to put there" in str(d.get("rationale")) for d in decisions.values()
        )


def _app_record_script(intake: Any = None) -> dict[str, Any]:
    """The app asserts its record (``origin: app``), as a calendar does for its own events."""

    def extract(request: AskRequest) -> dict[str, Any]:
        return v0.extract(v0.record(RUNS, asserted=True))

    return {
        "ingest.extract": extract,
        "ingest.jurisdiction": v0.jurisdiction(v0.observe(0)),
        "ingest.intake": intake if intake is not None else v0.intake(),
        "command.decide": v0.SILENT_DECIDE,
    }


def _app_record_agent(intake: Any = None) -> FakeAgent:
    return FakeAgent(_app_record_script(intake), clock=v0.utcnow)


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["replace", "wrong"])
async def test_an_apps_record_stays_and_the_users_correction_stands_beside_it(
    tmp_path: Path, action: str
) -> None:
    """Rule 10 (ADR-0025 Amendment 1): only its app retires an app's record. The user's
    correction lands as the user's own entry, linked ``contradicts``, beside the record."""
    said = "Runs Mon-Sat at 06:00" if action == "replace" else f"Not true: {RUNS}"
    async with v0.v0_backend(tmp_path, _app_record_agent()) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        assert (await _statements(app))[RUNS] == "app"
        await v0.post(app, _correction(statement_id, action, said))

        async def corrected() -> bool:
            return (await _statements(app)) == {RUNS: "app", said: "user"}

        await v0.wait_for(corrected)
        entries = await v0.records(app, "surface/entries/")
        assert entries[f"surface/entries/{statement_id}"]["lifecycle"]["state"] == "active"
        mine = next(e for e in entries.values() if e["claim"]["text"] == said)
        assert {"kind": "contradicts", "to": statement_id} in mine["links"]


@pytest.mark.anyio
async def test_forget_on_an_apps_record_challenges_it_and_leaves_it_to_its_app(
    tmp_path: Path,
) -> None:
    """#1143: *Forget this* on an app's record keeps the record (rule 10) and puts the user's
    word against it, so the record is challenged and PPMA stops relying on it."""
    async with v0.v0_backend(tmp_path, _app_record_agent()) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        await v0.post(app, _correction(statement_id, "forget", f"Forget: {RUNS}"))

        async def challenged() -> bool:
            view = await v0.about_me(app)
            return view is not None and any(
                s.id == statement_id and s.challenged_by for s in view.statements
            )

        await v0.wait_for(challenged)
        entries = await v0.records(app, "surface/entries/")
        assert entries[f"surface/entries/{statement_id}"]["lifecycle"]["state"] == "active"
        view = await v0.about_me(app)
        assert view is not None
        record = next(s for s in view.statements if s.id == statement_id)
        mine = next(s for s in view.statements if s.id == record.challenged_by)
        assert mine.origin.value == "user"
        assert mine.text == f"The user asked PPMA not to rely on this: {RUNS}"


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["replace", "wrong"])
async def test_the_users_correction_prevails_over_the_apps_record_in_the_view(
    tmp_path: Path, action: str
) -> None:
    """#1143: the record the user corrected stays, marked ``challenged_by`` the correction."""
    said = "Runs Mon-Sat at 06:00"
    async with v0.v0_backend(tmp_path, _app_record_agent()) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        await v0.post(app, _correction(statement_id, action, said))

        async def corrected() -> bool:
            return (await _statements(app)) == {RUNS: "app", said: "user"}

        await v0.wait_for(corrected)
        view = await v0.about_me(app)
        assert view is not None
        by_text = {s.text: s for s in view.statements}
        assert by_text[RUNS].challenged_by == by_text[said].id
        assert by_text[said].challenged_by is None


@pytest.mark.anyio
async def test_the_models_paraphrase_beside_an_apps_record_gives_way(tmp_path: Path) -> None:
    """Review F16: the model's ``supersede`` of an app's record lands as its own entry linked
    ``contradicts`` (#1125); it gives way to the user's exact words, so one statement holds
    the correction."""
    said = "Runs Mon-Sat at 06:00"
    agent = _app_record_agent(_supersedes_with("Runs at about six"))
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        await v0.post(app, _correction(statement_id, "replace", said))

        async def corrected() -> bool:
            return (await _statements(app)) == {RUNS: "app", said: "user"}

        await v0.wait_for(corrected)
        entries = await v0.records(app, "surface/entries/")
        paraphrase = next(e for e in entries.values() if e["claim"]["text"] == "Runs at about six")
        assert paraphrase["lifecycle"]["state"] == "retired"


@pytest.mark.anyio
async def test_editing_the_correction_of_an_apps_record_keeps_the_record_challenged(
    tmp_path: Path,
) -> None:
    """#1154 review F1: Edit on the user's own correction of an app's record replaces it; the
    new statement takes over the challenge, so the record never comes back unchallenged."""
    first, second = f"Not true: {RUNS}", "Runs Mon-Sat at 06:00"
    async with v0.v0_backend(tmp_path, _app_record_agent()) as app:
        await v0.register(app, v0.manifest())
        record_id = await _learned(app)
        await v0.post(app, _correction(record_id, "wrong", first))

        async def mine(text: str) -> str | None:
            view = await v0.about_me(app)
            found = [s for s in view.statements if s.text == text] if view else []
            return found[0].id if found else None

        first_id = await v0.wait_for(lambda: mine(first))
        await v0.post(app, _correction(str(first_id), "replace", second))
        second_id = await v0.wait_for(lambda: mine(second))
        view = await v0.about_me(app)
        assert view is not None
        record = next(s for s in view.statements if s.id == record_id)
        assert record.challenged_by == second_id


class _SlowIntake(FakeAgent):
    """``_agent`` whose ``ingest.intake`` asks wait, once ``hold`` is set, until ``go`` is."""

    def __init__(self, script: dict[str, Any] | None = None) -> None:
        super().__init__(script if script is not None else _script(v0.intake()), clock=v0.utcnow)
        self.hold = False
        self.waiting = asyncio.Event()
        self.go = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        if self.hold and request.task == "ingest.intake":
            self.waiting.set()
            await self.go.wait()
        return await super().ask(request)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("second", "result"),
    [("replace", {"Runs Mon-Sat at 05:00": "user"}), ("forget", {})],
)
async def test_a_second_correction_sent_before_the_first_commits_wins(
    tmp_path: Path, second: str, result: dict[str, str]
) -> None:
    """#1144: the first correction's intake is slow; the user corrects the same statement again
    (a newer Edit, or *Forget this*). The newer word applies to the first one's replacement."""
    agent = _SlowIntake()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        agent.hold = True
        await v0.post(app, _correction(statement_id, "replace", "Runs Mon-Sat at 06:00"))
        await agent.waiting.wait()
        later = _correction(statement_id, second, "Runs Mon-Sat at 05:00")
        await v0.post(app, later)
        agent.go.set()

        async def settled() -> bool:
            return f"skeleton/nodes/{later.id}" in await v0.records(app, "skeleton/nodes/")

        await v0.wait_for(settled)
        await v0.wait_for(lambda: _is(app, result))
        assert await _statements(app) == result


async def _is(app: Any, expected: dict[str, str]) -> bool:
    return await _statements(app) == expected


@pytest.mark.anyio
async def test_forget_after_an_edit_forgets_the_edited_statement(tmp_path: Path) -> None:
    """#1144: *Forget this* naming a statement the user already edited forgets the edit."""
    edited = "Runs Mon-Sat at 06:00"
    async with v0.v0_backend(tmp_path, _agent(v0.intake())) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        await v0.post(app, _correction(statement_id, "replace", edited))
        await v0.wait_for(lambda: _is(app, {edited: "user"}))

        await v0.post(app, _correction(statement_id, "forget", "Forget this"))

        await v0.wait_for(lambda: _is(app, {}))
        entries = await v0.records(app, "surface/entries/")
        mine = next(e for e in entries.values() if e["claim"]["text"] == edited)
        assert mine["lifecycle"]["state"] == "retired"
        assert "forget" in mine["lifecycle"]["reason"]


@pytest.mark.anyio
async def test_forget_after_an_edit_the_model_superseded_forgets_the_edit(tmp_path: Path) -> None:
    """#1202 review F1: the Edit's intake superseded the statement with its own paraphrase, which
    rule 18 retired into the user's words; *Forget this* naming the original still finds them."""
    edited = "Runs Mon-Sat at 06:00"
    intake = [_supersedes_with("Runs at about six"), v0.intake()]
    async with v0.v0_backend(tmp_path, _agent(intake)) as app:
        await v0.register(app, v0.manifest())
        statement_id = await _learned(app)
        await v0.post(app, _correction(statement_id, "replace", edited))
        await v0.wait_for(lambda: _is(app, {edited: "user"}))

        await v0.post(app, _correction(statement_id, "forget", "Forget this"))

        await v0.wait_for(lambda: _is(app, {}))


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("second", "said"),
    [("replace", "Runs Mon-Sat at 05:00"), ("forget", f"{NOT_RELIED_ON}: {RUNS}")],
)
async def test_a_second_correction_of_an_apps_record_replaces_the_first_beside_it(
    tmp_path: Path, second: str, said: str
) -> None:
    """#1205: an app's record is never retired, so the user's newer word on it (a second Edit,
    or *Forget this*, sent before the first Edit commits) replaces the first Edit beside it."""
    agent = _SlowIntake(_app_record_script())
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        record_id = await _learned(app)
        agent.hold = True
        await v0.post(app, _correction(record_id, "replace", "Runs Mon-Sat at 06:00"))
        await agent.waiting.wait()
        later = _correction(record_id, second, "Runs Mon-Sat at 05:00")
        await v0.post(app, later)
        agent.go.set()

        expected = {RUNS: "app", said: "user"}
        await v0.wait_for(lambda: _is(app, expected))
        view = await v0.about_me(app)
        assert view is not None
        record = next(s for s in view.statements if s.id == record_id)
        mine = next(s for s in view.statements if s.text == said)
        assert record.challenged_by == mine.id
        entries = await v0.records(app, "surface/entries/")
        first = next(e for e in entries.values() if e["claim"]["text"] == "Runs Mon-Sat at 06:00")
        assert first["lifecycle"]["state"] == "retired"
        assert first["lifecycle"]["replaced_by"] == mine.id
