"""Core rule 15 (ADR-0039): PPMA does not do work someone else holds.

Domain-free, through the real API on a scripted ``FakeAgent``: an app reports who holds a piece
of its work with ``app.holder``; the Core keeps it on a ``commitment`` with no model call. A
report that nobody holds it is a bare hold: rule 15 reads it, but no surface shows it until an
ordinary event about the work does (#1107), so open work here is a report plus that event. And
every Commander answer below tries to act on the work anyway (it names the work's URI in its
args or binds the commitment in ``about``). One test per row of the point 5 table, then the
claim's race, attribution by causation, release, the hand-over and its end, ``take_open``, and a
self-set dispatch that binds no holder and runs exactly as before.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import AppManifest, ToolDecl
from ppma_contracts.standard import UI_ASK, UI_NOTIFY
from tests.api import helpers
from tests.api import system_helpers as v0

WORK = "code://github/acme/app/issues/7"
FIX = "code.fix_issue"
CLAIM = "code.claim_issue"
RELEASE = "code.release_claim"
READ = "code.read_issue"


def _tool(name: str, *, effect: str = "create", holding: str | None = None) -> ToolDecl:
    return ToolDecl(
        name=name,
        description=f"Tool {name}",
        input_schema={"type": "object"},
        effect=effect,
        reversible=True,
        holding=holding,
    )


def _manifest(*, claim: bool = True, release: bool = True, app: str = "code") -> AppManifest:
    tools = [_tool(f"{app}.fix_issue"), _tool(f"{app}.read_issue", effect="none")]
    if claim:
        tools.append(_tool(f"{app}.claim_issue", effect="update", holding="claim"))
    if release:
        tools.append(_tool(f"{app}.release_claim", effect="update", holding="release"))
    return AppManifest(app=app, version="1.0.0", display_name=app.title(), tools=tuple(tools))


def holder(
    who: str = "none",
    *,
    strength: str = "hard",
    other: str | None = None,
    offered: bool = False,
    closed: bool = False,
    causation_id: str | None = None,
    app: str = "code",
) -> Message:
    payload: dict[str, Any] = {
        "work": WORK,
        "title": "Crash on start",
        "holder": who,
        "strength": strength,
        "offered": offered,
        "closed": closed,
    }
    if other is not None:
        payload["who"] = other
    return v0.event("app.holder", app=app, payload=payload, causation_id=causation_id)


def _fix(about: list[str] | None = None, *, target: str = "code") -> dict[str, Any]:
    return {
        "target": target,
        "type": f"{target}.fix_issue",
        "args": {"issue": WORK} if about is None else {},
        "about": about or [],
        "confidence": 0.9,
        "reason": "fix it",
        "expires_at": None,
    }


def act(request: AskRequest) -> dict[str, Any]:
    """Every wake: try to fix the issue, naming it by its URI only."""
    return v0.decide([_fix()])


async def _commands(app: Any) -> list[Message]:
    return [m for m in await v0.ledger_messages(app) if m.kind.value == "command"]


async def _types(app: Any) -> list[str]:
    return [m.type for m in await _commands(app)]


async def _commitment(app: Any) -> dict[str, Any]:
    entries = await v0.records(app, "surface/entries/")
    (found,) = [e for e in entries.values() if e.get("hold") is not None]
    return found


async def _holds(app: Any) -> list[str]:
    """Every ``holder_hold`` basis note of the space's decisions."""
    notes: list[str] = []
    for value in (await v0.records(app, "decisions/")).values():
        for ref in value.get("basis", []):
            if ref.get("kind") == "holder_hold":
                notes.append(str(ref.get("note", "")))
    return notes


async def _decides(agent: FakeAgent, count: int) -> None:
    await v0.wait_for(lambda: len(v0.requests_for(agent, "command.decide")) >= count)


async def _settle(app: Any) -> None:
    """Every posted event handled and every wake it caused run (``/_local/settle``)."""
    response = await helpers.request(
        app,
        "POST",
        f"/_local/settle?space={v0.SPACE}",
        headers={**v0.AUTH, **v0.JSON},
        body=helpers.json_body({"timeout": 5.0}),
    )
    assert response.status == 200, response.body


async def post(app: Any, *messages: Message) -> None:
    """Post and wait until PPMA has handled it all."""
    await v0.post(app, *messages)
    await _settle(app)


ISSUE_OPENED = "code.issue_opened"


def opened() -> Message:
    """The ordinary event about the work that brings a bare hold to the surface (#1107)."""
    return v0.event(ISSUE_OPENED, app="code", payload={"issue": WORK, "title": "Crash on start"})


def _is_opened(request: AskRequest) -> bool:
    return ISSUE_OPENED in str(v0.block(request, "EVENT"))


def _gate(request: AskRequest) -> dict[str, Any]:
    return {"verdict": "digest", "categories": ["commitment"], "reason": "an issue", "fast": False}


def _extract(request: AskRequest) -> dict[str, Any]:
    """The opened issue as a record naming the work's URI, so it reinforces the held entry."""
    if not _is_opened(request):
        return v0.extract()
    return v0.extract(
        v0.record("Crash on start", category="commitment", work=WORK, what="Crash on start")
    )


def _jurisdiction(request: AskRequest) -> dict[str, Any]:
    return v0.jurisdiction(v0.observe(0)) if _is_opened(request) else v0.jurisdiction()


def _agent(decide: Any, **script: Any) -> FakeAgent:
    return FakeAgent(
        {
            "command.decide": decide,
            "ingest.gate": _gate,
            "ingest.extract": _extract,
            "ingest.jurisdiction": _jurisdiction,
            **script,
        },
        clock=v0.utcnow,
    )


async def open_work(app: Any, **report: Any) -> None:
    """Open work nobody holds: the app's report, then an ordinary event about it (#1107)."""
    await post(app, holder("none", **report))
    await post(app, opened())


async def _claim_of(app: Any) -> Message:
    found = await v0.stream_until(app, lambda m: m.type == CLAIM, app_id="code")
    return found[-1]


# ---------------------------------------------------------------- intake


@pytest.mark.anyio
async def test_a_holder_report_is_a_commitment_kept_with_no_model_call(tmp_path: Path) -> None:
    agent = _agent(v0.SILENT_DECIDE)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, holder("user"))
        await _decides(agent, 1)

        entry = await _commitment(app)
        assert entry["category"] == "commitment"
        assert entry["origin"] == "app"
        assert entry["source_app"] == "code"
        assert entry["claim"]["data"]["work"] == WORK
        assert entry["hold"]["holder"] == "user"
        assert entry["hold"]["strength"] == "hard"
        assert not v0.requests_for(agent, "ingest.extract"), "no model reads a holder"
        assert not v0.requests_for(agent, "ingest.gate")
        (decide,) = v0.requests_for(agent, "command.decide")
        (shown,) = [e for e in v0.surface_entries(decide) if e["id"] == entry["entry_id"]]
        assert shown["holder"]["holder"] == "user"

        # a refresh changes nothing (no new hold, no wake); a new holder updates the same entry
        held_since = entry["hold"]["held_since"]
        await post(app, holder("user"))
        await post(app, holder("other", other="Lin"))
        await _decides(agent, 2)
        again = await _commitment(app)
        assert again["entry_id"] == entry["entry_id"]
        assert again["hold"]["who"] == "Lin"
        assert again["hold"]["held_since"] > held_since
        assert len(v0.requests_for(agent, "command.decide")) == 2

        await post(app, holder("none", closed=True))

        async def retired() -> bool:
            entries = await v0.records(app, "surface/entries/")
            state = entries[f"surface/entries/{entry['entry_id']}"]["lifecycle"]["state"]
            return bool(state == "retired")

        await v0.wait_for(retired)


# ---------------------------------------------------------------- the point 5 table


@pytest.mark.anyio
async def test_user_hard_hold_is_withheld_with_the_holder_named(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, holder("user"))
        await v0.wait_for(lambda: _holds(app))

        notes = await _holds(app)
        assert "held by the user" in notes[0]
        assert WORK in notes[0]
        assert await _types(app) == [], "nothing issued, and no Core notice"


@pytest.mark.anyio
async def test_telling_asking_and_reading_are_never_checked(tmp_path: Path) -> None:
    def tell_and_read(request: AskRequest) -> dict[str, Any]:
        commitment = [e["id"] for e in v0.surface_entries(request) if "holder" in e]
        read = {**_fix(commitment), "type": READ}
        notice = v0.notify(commitment, target="code")
        return v0.decide([read, notice])

    agent = _agent(tell_and_read)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, holder("user"))
        await v0.wait_for(lambda: _types(app))
        assert sorted(await _types(app)) == [READ, UI_NOTIFY]
        assert await _holds(app) == []


@pytest.mark.anyio
async def test_other_hard_hold_is_withheld_even_after_a_hand_over(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, holder("other", other="Lin"))
        await v0.wait_for(lambda: _holds(app))
        await post(app, v0.event("user.request", payload={"text": f"please take {WORK}"}))
        await _decides(agent, 2)
        await v0.wait_for(lambda: _count_holds(app, 2))

        entry = await _commitment(app)
        assert entry["hold"]["handover_kind"] == "request"
        notes = await _holds(app)
        assert len(notes) >= 2
        assert all("someone else (Lin)" in note for note in notes)
        assert FIX not in await _types(app)
        assert CLAIM not in await _types(app)


async def _count_holds(app: Any, count: int) -> bool:
    return len(await _holds(app)) >= count


@pytest.mark.anyio
async def test_user_soft_hold_asks_once_and_a_yes_hands_it_over(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, holder("user", strength="soft"))
        ask = (await v0.stream_until(app, lambda m: m.type == UI_ASK, app_id="code"))[-1]
        assert "Crash on start" in ask.payload["question"]
        assert FIX not in await _types(app)

        await v0.post(
            app,
            v0.outcome(ask, result={"answer": "Yes, PPMA takes it", "option_index": 0}, app="code"),
        )
        claim = await _claim_of(app)
        assert claim.payload == {"work": WORK}
        entry = await _commitment(app)
        assert entry["hold"]["handover_kind"] == "answer"
        assert [t for t in await _types(app) if t == UI_ASK] == [UI_ASK], "asked once"


@pytest.mark.anyio
async def test_other_soft_is_treated_as_nobody_and_claimed(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, holder("other", strength="soft", other="Lin"))
        claim = await _claim_of(app)
        assert claim.payload["work"] == WORK
        assert FIX not in await _types(app)


@pytest.mark.anyio
async def test_open_work_is_claimed_first_and_done_once_the_claim_wins(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        assert FIX not in await _types(app), "the effect waits for the claim"
        notes = await _holds(app)
        assert any("claimed first" in note for note in notes)

        await post(app, v0.outcome(claim, app="code"))
        fix = (await v0.stream_until(app, lambda m: m.type == FIX, app_id="code"))[-1]
        assert fix.payload == {"issue": WORK}
        entry = await _commitment(app)
        assert entry["hold"]["holder"] == "ppma"
        assert entry["hold"]["claim_state"] == "won"
        assert [t for t in await _types(app) if t == CLAIM] == [CLAIM], "claimed once"
        extracts = v0.requests_for(agent, "ingest.extract")
        assert all(_is_opened(r) for r in extracts), "no model on claims, only the opened event"


@pytest.mark.anyio
async def test_repeat_claim_proposal_does_not_block_mission_after_success(tmp_path: Path) -> None:
    def claim_and_dispatch(request: AskRequest) -> dict[str, Any]:
        result = _dispatch_on_it(request)
        if result.get("dispatch") is not None:
            result["commands"] = [{**_fix(), "type": CLAIM, "args": {"work": WORK}}]
        return result

    agent = _agent(claim_and_dispatch)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        assert not await v0.records(app, "dispatches/")
        await post(app, v0.outcome(claim, app="code"))
        assert await v0.records(app, "dispatches/"), "mission starts on the won claim"
        assert (await _types(app)).count(CLAIM) == 1


@pytest.mark.anyio
async def test_explicit_repeat_claim_does_not_replace_pending_or_won_claim(tmp_path: Path) -> None:
    def claim_and_act(request: AskRequest) -> dict[str, Any]:
        claim = {**_fix(), "type": CLAIM, "args": {"work": WORK}}
        return v0.decide([claim, claim, _fix()])

    agent = _agent(claim_and_act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        assert (await _types(app)).count(CLAIM) == 1
        await post(app, opened())
        assert (await _types(app)).count(CLAIM) == 1, "pending claim survives another wake"
        await post(app, v0.outcome(claim, app="code"))
        assert FIX in await _types(app), "successful claim lets the effect proceed"
        assert (await _types(app)).count(CLAIM) == 1, "won claim is not issued again"
        entry = await _commitment(app)
        assert entry["hold"]["claim"] == claim.id
        assert entry["hold"]["claim_state"] == "won"


@pytest.mark.anyio
async def test_a_lost_claim_starts_no_work_and_wakes_the_commander(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        await post(app, v0.outcome(claim, status="rejected", app="code"))
        await _decides(agent, 2)
        woke = v0.block(v0.requests_for(agent, "command.decide")[1], "WOKE_BY")
        assert "answer" in woke["kinds"]
        await v0.wait_for(lambda: _lost_noted(app))

        assert FIX not in await _types(app)
        assert (await _commitment(app))["hold"]["claim_state"] == "lost"
        # the app then says who won: Lin holds it, and PPMA keeps out
        await post(app, holder("other", other="Lin"))
        await _decides(agent, 3)
        assert FIX not in await _types(app)
        assert [t for t in await _types(app) if t == CLAIM] == [CLAIM]


async def _lost_noted(app: Any) -> bool:
    return any("was not won" in note for note in await _holds(app))


async def _claim_state(app: Any) -> str | None:
    state = (await _commitment(app))["hold"]["claim_state"]
    return str(state) if state is not None else None


@pytest.mark.anyio
async def test_a_lost_claim_is_not_reclaimed_by_a_model_proposal(tmp_path: Path) -> None:
    def claim_unless_answer(request: AskRequest) -> dict[str, Any]:
        if "answer" in v0.block(request, "WOKE_BY")["kinds"]:
            return v0.SILENT_DECIDE
        claim = {**_fix(), "type": CLAIM, "args": {"work": WORK}}
        return v0.decide([claim, _fix()])

    agent = _agent(claim_unless_answer)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        first = await _claim_of(app)
        await post(app, v0.outcome(first, status="rejected", app="code"))

        async def lost() -> bool:
            return await _claim_state(app) == "lost"

        await v0.wait_for(lost)
        assert (await _types(app)).count(CLAIM) == 1
        # An ordinary wake proposes the claim again; the loss refuses it until a handover.
        await post(app, opened())
        assert (await _types(app)).count(CLAIM) == 1, "a lost claim is not re-claimed"
        assert FIX not in await _types(app)
        # A fresh owner instruction may claim again, always short of execution.
        await post(
            app,
            v0.event("user.request", app="code", payload={"text": f"Please take {WORK} again"}),
        )
        claims = [m for m in await _commands(app) if m.type == CLAIM]
        assert len(claims) == 2
        assert claims[-1].id != first.id
        assert FIX not in await _types(app)


@pytest.mark.anyio
async def test_an_unconfirmed_claim_is_not_recorded_as_a_lost_one(tmp_path: Path) -> None:
    """#2109: a claim whose outcome the app could not report has not been lost by anybody.

    The handler failed (an unreachable app, a timeout): the claim may or may not have landed, so
    the work is not recorded as lost, and the app's next report — caused by the claim, if it did
    land — settles it. Recording it as lost instead blocked the work until the app's state
    changed. Rule 15 waits out ``CLAIM_RETRY`` before it claims again, so a failing app is not
    hammered.
    """
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        await post(app, v0.outcome(claim, status="failed", app="code"))
        hold = (await _commitment(app))["hold"]
        assert not await _lost_noted(app), "nobody proved the claim was lost"
        assert hold["claim"] == claim.id, "the attempt may still be the claim in force"
        assert hold["claim_state"] is None, "not lost, and not retried the moment it failed"
        assert claim.id in hold["claims"]
        assert FIX not in await _types(app), "an unconfirmed claim is not acted on"

        # the app's report shows the first claim did land: ownership is PPMA's, not overwritten
        await post(app, holder("user", causation_id=claim.id))
        hold = (await _commitment(app))["hold"]
        assert hold["holder"] == "ppma"
        assert hold["claim"] == claim.id, "the app settled which claim is in force"
        assert hold["claim_state"] == "won"
        assert FIX in await _types(app), "the settled claim lets the work proceed"


@pytest.mark.anyio
@pytest.mark.parametrize("reference", [WORK, "#7"])
async def test_a_new_owner_request_reopens_a_lost_claim_but_grants_no_ownership(
    tmp_path: Path, reference: str
) -> None:
    """#2165: a refused claim keeps its cause; a fresh owner instruction claims again."""
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        first = await _claim_of(app)
        refused = v0.outcome(first, status="rejected", app="code")
        refused = refused.model_copy(
            update={"payload": {**refused.payload, "detail": "GitHub refused the claim."}}
        )
        await post(app, refused)
        await v0.wait_for(lambda: _lost_noted(app))
        hold = (await _commitment(app))["hold"]
        assert hold["claim_failure"] == "GitHub refused the claim."
        assert (await _types(app)).count(CLAIM) == 1
        assert FIX not in await _types(app)
        await post(
            app,
            v0.event(
                "user.request", app="code", payload={"text": f"Please take {reference} again"}
            ),
        )
        claims = [m for m in await _commands(app) if m.type == CLAIM]
        assert len(claims) == 2
        assert claims[-1].id != first.id
        assert FIX not in await _types(app), "renewed handover is not successful ownership"
        await post(app, v0.outcome(claims[-1], app="code"))
        assert FIX in await _types(app)
        assert (await _commitment(app))["hold"]["claim_failure"] is None


@pytest.mark.anyio
async def test_a_report_caused_by_ppmas_claim_reads_as_ppma(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        # with the user's credential the app sees "the user" holds it; the cause says PPMA
        await post(app, holder("user", causation_id=claim.id))
        fix = (await v0.stream_until(app, lambda m: m.type == FIX, app_id="code"))[-1]
        assert fix.payload == {"issue": WORK}
        hold = (await _commitment(app))["hold"]
        assert hold["holder"] == "ppma"
        # a later refresh of the same hold, uncaused, is still PPMA's
        await post(app, holder("user"))
        assert (await _commitment(app))["hold"]["holder"] == "ppma"


@pytest.mark.anyio
async def test_internal_claim_when_the_app_has_no_claim_tool(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest(claim=False, release=False))
        await open_work(app)
        await v0.wait_for(lambda: _has(app, FIX))
        assert sorted(await _types(app)) == [FIX, UI_NOTIFY]
        notice = next(m for m in await _commands(app) if m.type == UI_NOTIFY)
        assert notice.payload["title"] == "PPMA took on work"
        hold = (await _commitment(app))["hold"]
        assert hold["holder"] == "ppma"
        assert hold["claim"].startswith("internal:")
        # the app cannot see the internal claim: its "nobody" leaves PPMA's hold standing
        await open_work(app)
        assert (await _commitment(app))["hold"]["holder"] == "ppma"


async def _has(app: Any, type_: str) -> bool:
    return type_ in await _types(app)


# ---------------------------------------------------------------- release


def _dispatch_on_it(request: AskRequest) -> dict[str, Any]:
    woke = v0.block(request, "WOKE_BY")
    if "mission_report" in woke.get("kinds", []):
        return v0.SILENT_DECIDE
    return v0.decide(
        dispatch={"goal": f"Fix {WORK}", "context": "", "tools": [], "about": [], "deadline": None}
    )


@pytest.mark.anyio
async def test_a_failed_mission_releases_the_claimed_work(tmp_path: Path) -> None:
    from ppma.hyper_agent.ports.errors import PermanentInferenceError

    agent = _agent(_dispatch_on_it, **{"mission.run": PermanentInferenceError("crashed")})
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        await post(app, v0.outcome(claim, app="code"))
        release = (await v0.stream_until(app, lambda m: m.type == RELEASE, app_id="code"))[-1]
        assert release.payload == {"work": WORK}
        hold = (await _commitment(app))["hold"]
        assert hold["holder"] == "none"
        assert claim.id in hold["released"]
        # a late report the released claim caused no longer reads as PPMA's
        await post(app, holder("ppma", causation_id=claim.id))
        assert (await _commitment(app))["hold"]["holder"] == "none"


@pytest.mark.anyio
async def test_no_release_tool_tells_the_user_once(tmp_path: Path) -> None:
    from ppma.hyper_agent.ports.errors import PermanentInferenceError

    agent = _agent(_dispatch_on_it, **{"mission.run": PermanentInferenceError("crashed")})
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest(release=False))
        await open_work(app)
        claim = await _claim_of(app)
        await post(app, v0.outcome(claim, app="code"))
        await v0.wait_for(lambda: _has(app, UI_NOTIFY))
        notices = [m for m in await _commands(app) if m.type == UI_NOTIFY]
        assert len(notices) == 1
        assert "by hand" in notices[0].payload["body"]
        assert (await _commitment(app))["hold"]["holder"] == "none"


def _dispatch_then_silence(request: AskRequest) -> dict[str, Any]:
    """Dispatch on the work; on the claim's outcome, decide no work after all (#792)."""
    woke = v0.block(request, "WOKE_BY")
    if "answer" in woke.get("kinds", []):
        return v0.decide(silence="the user is already on the branch; nothing for PPMA to do")
    return _dispatch_on_it(request)


@pytest.mark.anyio
async def test_a_won_claim_no_work_uses_is_released(tmp_path: Path) -> None:
    """#792: the dispatch was held for the claim; on its outcome the Commander chose silence,
    so the won claim is dropped work and the Core releases it (point 6)."""
    agent = _agent(_dispatch_then_silence)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        await post(app, v0.outcome(claim, app="code"))
        release = (await v0.stream_until(app, lambda m: m.type == RELEASE, app_id="code"))[-1]
        assert release.payload == {"work": WORK}
        hold = (await _commitment(app))["hold"]
        assert hold["holder"] == "none"
        assert claim.id in hold["released"]
        await post(app, v0.outcome(release, app="code"))
        assert [t for t in await _types(app) if t == RELEASE] == [RELEASE], "released once"
        assert not await v0.records(app, "dispatches/"), "no work was started"


def _dispatch_then_tell(request: AskRequest) -> dict[str, Any]:
    """Dispatch on the work; on the claim's outcome, only tell the user about it."""
    woke = v0.block(request, "WOKE_BY")
    if "answer" in woke.get("kinds", []):
        held = [e["id"] for e in v0.surface_entries(request) if e.get("holder")]
        return v0.decide([v0.notify(held, target="code", title="On it")])
    return _dispatch_on_it(request)


@pytest.mark.anyio
async def test_a_won_claim_the_wake_tells_the_user_about_is_kept(tmp_path: Path) -> None:
    """Telling or asking about the claimed work on its outcome wake is a use: no release."""
    agent = _agent(_dispatch_then_tell)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        await post(app, v0.outcome(claim, app="code"))
        await _decides(agent, 2)
        await _settle(app)
        assert RELEASE not in await _types(app)
        assert (await _commitment(app))["hold"]["holder"] == "ppma"


@pytest.mark.anyio
async def test_a_won_claim_the_wake_works_on_is_kept(tmp_path: Path) -> None:
    """The same wake with work on the claimed commitment keeps the claim: nothing released."""
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        await post(app, v0.outcome(claim, app="code"))
        await v0.wait_for(lambda: _has(app, FIX))
        assert RELEASE not in await _types(app)
        assert (await _commitment(app))["hold"]["holder"] == "ppma"


# ---------------------------------------------------------------- hand-over and take_open


async def _pin(app: Any, take_open: bool, target: str = "code") -> dict[str, Any]:
    response = await helpers.request(
        app,
        "PUT",
        f"/v0/spaces/{v0.SPACE}/holding/{target}",
        headers={**v0.AUTH, **v0.JSON},
        body=b'{"take_open": ' + (b"true" if take_open else b"false") + b"}",
    )
    assert response.status == 200, response.body
    value: dict[str, Any] = json.loads(response.body)
    return value


@pytest.mark.anyio
async def test_take_open_is_teammate_by_default_and_the_owner_pins_it(tmp_path: Path) -> None:
    agent = _agent(v0.SILENT_DECIDE)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        response = await helpers.request(
            app, "GET", f"/v0/spaces/{v0.SPACE}/holding", headers=v0.AUTH
        )
        policy = json.loads(response.body)
        (code,) = [a for a in policy["apps"] if a["app"] == "code"]
        assert code == {**code, "take_open": True, "pinned": False, "acts_as": "user"}
        pinned = await _pin(app, False)
        assert pinned["take_open"] is False
        assert pinned["pinned"] is True
        response = await helpers.request(
            app, "GET", f"/v0/spaces/{v0.SPACE}/holding", headers=v0.AUTH
        )
        (code,) = [a for a in json.loads(response.body)["apps"] if a["app"] == "code"]
        assert code["take_open"] is False
        assert code["pinned"] is True


@pytest.mark.anyio
async def test_delegate_works_only_on_what_was_handed_over(tmp_path: Path) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await _pin(app, False)
        await open_work(app)
        await v0.wait_for(lambda: _holds(app))
        assert "not handed to PPMA" in (await _holds(app))[0]
        assert await _types(app) == []

        await post(app, holder("none", offered=True))
        claim = await _claim_of(app)
        assert claim.payload["work"] == WORK
        assert (await _commitment(app))["hold"]["handover_kind"] == "offered"


@pytest.mark.anyio
async def test_a_hand_over_ends_when_the_user_takes_the_work_in_the_app(tmp_path: Path) -> None:
    def act_unless_claimed(request: AskRequest) -> dict[str, Any]:
        return act(request)

    agent = _agent(act_unless_claimed)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await _pin(app, False)
        await open_work(app)
        await v0.wait_for(lambda: _holds(app))
        await post(app, v0.event("user.request", payload={"text": f"take {WORK} please"}))
        claim = await _claim_of(app)
        assert (await _commitment(app))["hold"]["handover_kind"] == "request"

        # the user then assigns it to themselves in the app: a newer hard hold PPMA did not cause
        await post(app, holder("user"))
        hold = (await _commitment(app))["hold"]
        assert hold["handover"] is None
        await post(app, v0.outcome(claim, status="rejected", app="code"))
        await v0.wait_for(lambda: _user_hold_noted(app))
        assert FIX not in await _types(app)


async def _user_hold_noted(app: Any) -> bool:
    return any("held by the user" in note for note in await _holds(app))


@pytest.mark.anyio
async def test_a_hand_over_survives_a_refresh_of_the_hold_it_was_given_over(
    tmp_path: Path,
) -> None:
    agent = _agent(act)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, holder("user"))
        await v0.wait_for(lambda: _holds(app))
        await post(app, v0.event("user.request", payload={"text": f"you take {WORK}"}))
        claim = await _claim_of(app)
        await post(app, holder("user"))
        hold = (await _commitment(app))["hold"]
        assert hold["handover_kind"] == "request", "a refresh is not a new hold"
        assert hold["claim"] == claim.id


def _give_back(request: AskRequest) -> dict[str, Any]:
    """The user's words wake the Commander, which releases; every other wake works on it."""
    woke = v0.block(request, "WOKE_BY")
    if "user_request" not in woke.get("kinds", []):
        return act(request)
    release = {
        "target": "code",
        "type": RELEASE,
        "args": {"work": WORK},
        "about": [],
        "confidence": 0.9,
        "reason": "the user takes it back",
        "expires_at": None,
    }
    return v0.decide([release])


def _verb_on_the_held(verb: str) -> dict[str, Any]:
    """The scripts that read the user's words as a change to the held commitment: ``supersede``
    with a holderless one, ``deactivate`` it, or ``observe`` a second one for the same work. The
    user event is asked once (#858), so the same attempt rides its ``ingest.intake`` answer;
    ``ingest.jurisdiction`` keeps it for any other event that reaches that stage."""

    def applications(request: AskRequest) -> list[dict[str, Any]]:
        held = [
            e["id"]
            for label in ("SURFACE_EXTERNAL", "SURFACE_INTERNAL")
            for e in v0.surface_entries(request, label)
            if e.get("holder")
        ]
        if verb == "observe" or not held:
            return [v0.observe(0, confidence=0.9)]
        args: dict[str, Any] = {"entry": held[0], "reason": "the user takes the issue back"}
        if verb == "supersede":
            args = {
                "entry": held[0],
                "text": "Crash on start: the user does it",
                "confidence": 0.9,
                "data": {"work": WORK, "owner": "user", "what": "Crash on start"},
                "record": 0,
            }
        return [{"verb": verb, "args": args, "reason": "the user takes it back"}]

    def jurisdiction(request: AskRequest) -> dict[str, Any]:
        return v0.jurisdiction(*applications(request))

    def intake(request: AskRequest) -> dict[str, Any]:
        return v0.intake(
            v0.record("Crash on start: the user does it", category="commitment", work=WORK),
            apply=applications(request),
        )

    return {"ingest.jurisdiction": jurisdiction, "ingest.intake": intake}


@pytest.mark.anyio
@pytest.mark.parametrize("verb", ["supersede", "deactivate", "observe"])
async def test_a_held_commitment_is_not_superseded_and_a_give_back_releases(
    tmp_path: Path, verb: str
) -> None:
    """#792: who holds the work is Core state (point 2). The model's supersede of the held
    commitment is dropped, no holderless duplicate appears, and the user's request reaches the
    Commander, whose release lets go of the work. Retiring it is dropped too, and a second
    commitment for the same work reinforces the held one."""
    agent = _agent(
        _give_back,
        **{
            "ingest.extract": v0.extract(
                v0.record("Crash on start: the user does it", category="commitment", work=WORK)
            ),
            **_verb_on_the_held(verb),
        },
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await open_work(app)
        claim = await _claim_of(app)
        await post(app, v0.outcome(claim, app="code"))
        await v0.wait_for(lambda: _has(app, FIX))
        held_id = (await _commitment(app))["entry_id"]

        text = f"give {WORK} back to me and remove your claim"
        # from the app itself, so rule 13 has nothing to hold (#791 is the flow check's part)
        await post(app, v0.event("user.request", app="code", payload={"text": text}))
        release = (await v0.stream_until(app, lambda m: m.type == RELEASE, app_id="code"))[-1]
        assert release.payload == {"work": WORK}
        entries = await v0.records(app, "surface/entries/")
        active = [
            e
            for e in entries.values()
            if e["category"] == "commitment"
            and e["lifecycle"]["state"] == "active"
            and e["claim"]["data"].get("work") == WORK
        ]
        assert [e["entry_id"] for e in active] == [held_id], "no holderless duplicate"
        hold = active[0]["hold"]
        assert hold["holder"] == "none"
        assert claim.id in hold["released"]


# ---------------------------------------------------------------- PPMA's own initiative


@pytest.mark.anyio
async def test_a_self_set_dispatch_with_no_holder_runs_as_before(tmp_path: Path) -> None:
    def check_again(request: AskRequest) -> dict[str, Any]:
        woke = v0.block(request, "WOKE_BY")
        if "mission_report" in woke.get("kinds", []):
            return v0.SILENT_DECIDE
        return v0.decide(
            dispatch={
                "goal": "Check for updates again and summarise them",
                "context": "",
                "tools": [],
                "about": [e["id"] for e in v0.surface_entries(request) if "holder" not in e],
                "deadline": None,
            }
        )

    agent = _agent(check_again, **{"ingest.extract": v0.extract_title})
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        # held work exists, but the dispatch binds none of it
        await post(app, holder("user"))
        await post(app, v0.event("code.digest_ready", payload={"title": "Weekly digest"}))

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported)
        assert CLAIM not in await _types(app)
        assert await _holds(app) == [], "nothing was checked: the dispatch binds no held work"
        dispatches = await v0.records(app, "dispatches/")
        assert all(d["status"] == "completed" for d in dispatches.values())


# ---------------------------------------------------------------- rule 13 on claims (#791)


def _release_on_request(**extra: Any) -> Any:
    """Fix the issue (so PPMA claims it); asked from the inbox, give it back."""

    def decide(request: AskRequest) -> dict[str, Any]:
        if "user_request" not in v0.block(request, "WOKE_BY").get("kinds", []):
            return act(request)
        release = {
            "target": "code",
            "type": RELEASE,
            "args": {"work": WORK, **extra},
            "about": [],
            "confidence": 0.9,
            "reason": "the owner wants it back",
            "expires_at": None,
        }
        return v0.decide([release])

    return decide


async def _held_by_ppma_then_asked_back(app: Any) -> None:
    await v0.register(app, _manifest())
    await open_work(app)
    claim = await _claim_of(app)
    await post(app, v0.outcome(claim, app="code"))
    await v0.stream_until(app, lambda m: m.type == FIX, app_id="code")
    assert (await _commitment(app))["hold"]["holder"] == "ppma"
    # the unlabelled inbox counts as personal, health and financial (ADR-0033)
    await post(app, v0.event("user.request", app="inbox", payload={"text": "Give #7 back"}))


async def _flow_holds(app: Any) -> list[str]:
    return [
        str(ref.get("ref", ""))
        for value in (await v0.records(app, "decisions/")).values()
        for ref in value.get("basis", [])
        if ref.get("kind") == "flow_hold"
    ]


@pytest.mark.anyio
async def test_a_release_of_the_apps_own_work_needs_no_flow_clearance(tmp_path: Path) -> None:
    """#791: a release carrying only the work's own URI goes back to the work's own app, which
    rule 13 lets through, however unlabelled the request that asked for it."""
    agent = _agent(_release_on_request())
    async with v0.v0_backend(tmp_path, agent) as app:
        await _held_by_ppma_then_asked_back(app)
        release = (await v0.stream_until(app, lambda m: m.type == RELEASE, app_id="code"))[-1]
        assert release.payload == {"work": WORK}
        assert not [ref for ref in await _flow_holds(app) if ref.endswith("/code")]


@pytest.mark.anyio
async def test_a_release_carrying_more_than_the_work_is_still_flow_checked(
    tmp_path: Path,
) -> None:
    agent = _agent(_release_on_request(comment="the owner is ill this week"))
    async with v0.v0_backend(tmp_path, agent) as app:
        await _held_by_ppma_then_asked_back(app)

        async def held() -> bool:
            return any(ref.endswith("/code") for ref in await _flow_holds(app))

        await v0.wait_for(held)
        assert RELEASE not in await _types(app)


@pytest.mark.anyio
async def test_each_untitled_piece_of_work_gets_its_own_ask(tmp_path: Path) -> None:
    """#1067 review F2: rule 15's generic question is the same for every untitled piece of work
    in an app, so the question repeat check must not match a dismissed ask about other work."""
    other = "code://github/acme/app/issues/8"

    def fix_both(request: AskRequest) -> dict[str, Any]:
        return v0.decide([_fix(), {**_fix(), "args": {"issue": other}}])

    def untitled(work: str) -> Message:
        payload = {"work": work, "holder": "user", "strength": "soft"}
        return v0.event("app.holder", app="code", payload=payload)

    agent = _agent(fix_both)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, untitled(WORK))
        first = (await v0.stream_until(app, lambda m: m.type == UI_ASK, app_id="code"))[-1]
        assert first.payload["question"] == (
            "You seem to be working on something in Code. Shall PPMA take it?"
        )
        dismissed = v0.outcome(first, status="dismissed", app="code")
        payload = {**dismissed.payload, "path": "asked"}
        await post(app, dismissed.model_copy(update={"payload": payload}))
        await post(app, untitled(other))
        asks = await v0.stream_until(
            app, lambda m: m.type == UI_ASK and m.id != first.id, app_id="code"
        )
        assert [m.payload["question"] for m in asks if m.type == UI_ASK and m.id != first.id] == [
            first.payload["question"]
        ]


# ---------------------------------------------------------------- bare holds (#1107)


@pytest.mark.anyio
async def test_an_unheld_report_is_a_bare_hold_off_every_surface_but_still_gated(
    tmp_path: Path,
) -> None:
    # #1107: the Gmail connector reported 636 inbox threads as ``holder: none``, and each became
    # an external commitment. Such a report is now a bare hold: kept, so rule 15 still gates the
    # work, but shown on no surface and waking no one.
    def other_news(request: AskRequest) -> dict[str, Any]:
        return v0.extract(v0.record("The build is green"))

    agent = _agent(
        act,
        **{
            "ingest.extract": other_news,
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0)),
        },
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, _manifest())
        await post(app, holder("none"))
        entry = await _commitment(app)
        assert entry["hold"]["holder"] == "none"
        assert not v0.requests_for(agent, "command.decide"), "a bare hold wakes no one"

        # Something else changes the surface: neither ask shows the bare hold, yet the
        # Commander's fix that names the work by its URI is gated and claimed first.
        await post(app, v0.event("code.checks_passed", app="code", payload={"sha": "abc"}))
        claim = await _claim_of(app)
        assert claim.payload["work"] == WORK
        assert FIX not in await _types(app)
        for request in (
            *v0.requests_for(agent, "ingest.jurisdiction"),
            *v0.requests_for(agent, "command.decide"),
        ):
            assert entry["entry_id"] not in v0.external_ids(request)
            assert WORK not in json.dumps([block.content for block in request.context])
