"""Intake filters end to end (ADR-0042, #952): earned from noise, held before the gate, lifted.

The real Runtime and Core on the fake agent. The gate calls promotional mail from one shop noise;
once it has done so ``ROOT_NOISE`` times, the commit leaves a ``noise_pattern`` wake, the
Commander installs a filter on that pattern, and later mail from the shop is held back with no
gate call (one in ``PROBE_EVERY`` still goes through). A user request about shopping then makes
the Commander lift the filter and read the newest held mail again.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.core import filters, records
from ppma.core.facade.recovery import CURSOR
from ppma.core.skeleton.explain import explain
from ppma.core.triggers import BACKGROUND, EventTrigger, SurfaceChangedTrigger
from ppma.hyper_agent.adapters.agents.fake import block_value
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.errors import AnswerShapeError
from ppma.hyper_agent.ports.tasks import Task
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest
from tests.runtime import helpers

_SPACE = "filters"
_SHOP = "gmail:gmail.message_received|sender_domain=shop.example"


def _mail(sender: str, subject: str) -> Any:
    return helpers.event(
        _SPACE,
        "gmail.message_received",
        app="gmail",
        payload={"headers": {"from": f"Shop <{sender}>", "subject": subject}},
    )


def _gate(request: AskRequest) -> dict[str, Any]:
    event = block_value(request, "EVENT") or {}
    sender = str(event.get("payload", {}).get("headers", {}).get("from", ""))
    lifted = any(row.get("status") == "lifted" for row in block_value(request, "FILTERS") or [])
    if "shop.example" in sender and not lifted:
        return {"verdict": "noise", "categories": [], "reason": "a promotion"}
    return {"verdict": "digest", "categories": ["fact"], "reason": "worth reading"}


class _Decide:
    """Installs a filter on the shop's mail when woken over it; lifts it on the user's request."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []

    def __call__(self, request: AskRequest) -> dict[str, Any]:
        woke = block_value(request, "WOKE_BY") or {}
        patterns = block_value(request, "NOISE_PATTERNS") or []
        active = block_value(request, "FILTERS") or []
        self.seen.append({"woke": woke, "patterns": patterns, "filters": active})
        ops: list[dict[str, Any]] = []
        if any(row["pattern"] == _SHOP for row in patterns):
            ops.append(
                {
                    "op": "install",
                    "filter_id": "shop-promos",
                    "match": _SHOP,
                    "reason": "no shopping on the surface",
                }
            )
        if "user_request" in woke.get("kinds", []) and active:
            ops.append(
                {
                    "op": "lift",
                    "filter_id": "shop-promos",
                    "reason": "the user plans to shop on Saturday",
                    "reread": 2,
                }
            )
        return {"review": "filters", "filters": ops, "silence": None if ops else "nothing"}


def _gate_calls(built: helpers.Built) -> int:
    return sum(1 for request in built.agent.requests if request.task == Task.INGEST_GATE)


async def _send(built: helpers.Built, *messages: Any) -> None:
    for message in messages:
        await built.runtime.doorbell.ingest(message.space, MessageBatch(messages=[message]))
        assert await built.runtime.settle(10.0)


@pytest.mark.anyio
async def test_a_filter_is_earned_from_noise_holds_mail_and_lifts_with_a_reread(
    tmp_path: Path,
) -> None:
    decide = _Decide()
    agent = helpers.fake_agent({"ingest.gate": _gate, "command.decide": decide})
    built = helpers.build_runtime(tmp_path, agent=agent)
    await built.core.register_manifest(
        AppManifest(app="gmail", version="1.0.0", display_name="Gmail")
    )
    await built.runtime.start()
    try:
        await _send(
            built,
            *(_mail("deals@shop.example", f"sale {n}") for n in range(filters.ROOT_NOISE)),
        )
        tally = filters.parse_pattern(
            (await built.state.get(_SPACE, filters.pattern_key(_SHOP))).value  # type: ignore[union-attr]
        )
        assert tally is not None
        assert tally.noise == filters.ROOT_NOISE
        assert tally.rooted()
        installed = filters.parse_filter(
            (await built.state.get(_SPACE, filters.active_key("shop-promos"))).value  # type: ignore[union-attr]
        )
        assert installed is not None
        assert installed.active
        assert installed.root is not None
        assert installed.root.noise == filters.ROOT_NOISE
        assert any(filters.NOISE_PATTERN in item["woke"].get("kinds", []) for item in decide.seen)

        before = _gate_calls(built)
        held = [_mail("deals@shop.example", f"later sale {n}") for n in range(3)]
        await _send(built, *held)
        assert _gate_calls(built) == before, "a held event never reaches the gate"
        record = await built.state.get(_SPACE, filters.held_key("shop-promos"))
        assert record is not None
        tally_held = filters.parse_held(record.value)
        assert tally_held is not None
        assert tally_held.held == 3
        decisions = [dict(row.value) for row in await built.state.list(_SPACE, prefix="decisions/")]
        held_ids = {message.id for message in held}
        reasons = [row["rationale"] for row in decisions if row.get("trigger") in held_ids]
        assert len(reasons) == 3
        assert all("shop-promos" in reason for reason in reasons)

        # Other mail still reaches the gate.
        await _send(built, _mail("friend@mail.example", "dinner?"))
        assert _gate_calls(built) == before + 1

        before = _gate_calls(built)
        await _send(
            built, helpers.event(_SPACE, "user.request", payload={"text": "shopping on Saturday"})
        )
        lifted = filters.parse_filter(
            (await built.state.get(_SPACE, filters.active_key("shop-promos"))).value  # type: ignore[union-attr]
        )
        assert lifted is not None
        assert lifted.status == "lifted"
        assert lifted.lifted_reason == "the user plans to shop on Saturday"
        reread = [
            request
            for request in built.agent.requests[-40:]
            if request.task == Task.INGEST_GATE
            and (block_value(request, "EVENT") or {}).get("id") in {held[1].id, held[2].id}
        ]
        assert len(reread) == 2, "the lift reads the two newest held events again"
        assert _gate_calls(built) >= before + 2
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_no_filter_without_a_root(tmp_path: Path) -> None:
    """A Commander that installs a filter on a pattern the gate has barely seen gets nothing."""

    def eager(request: AskRequest) -> dict[str, Any]:
        return {
            "review": "hold promos",
            "filters": [{"op": "install", "filter_id": "early", "match": _SHOP, "reason": "noise"}],
        }

    agent = helpers.fake_agent({"ingest.gate": _gate, "command.decide": eager})
    built = helpers.build_runtime(tmp_path, agent=agent)
    await built.runtime.start()
    try:
        await _send(
            built,
            _mail("deals@shop.example", "sale"),
            helpers.event(_SPACE, "user.request", payload={"text": "hello"}),
        )
        assert await built.state.get(_SPACE, filters.active_key("early")) is None
        decisions = [dict(row.value) for row in await built.state.list(_SPACE, prefix="decisions/")]
        assert any("no root" in str(row.get("basis")) for row in decisions)
    finally:
        await built.runtime.stop()


async def _installed(tmp_path: Path, gate: Any) -> tuple[helpers.Built, _Decide]:
    """A running Runtime whose ``shop-promos`` filter the Commander has installed."""
    decide = _Decide()
    built = helpers.build_runtime(
        tmp_path, agent=helpers.fake_agent({"ingest.gate": gate, "command.decide": decide})
    )
    await built.core.register_manifest(
        AppManifest(app="gmail", version="1.0.0", display_name="Gmail")
    )
    await built.runtime.start()
    await _send(
        built, *(_mail("deals@shop.example", f"sale {n}") for n in range(filters.ROOT_NOISE))
    )
    assert await built.state.get(_SPACE, filters.active_key("shop-promos")) is not None
    return built, decide


@pytest.mark.anyio
async def test_a_probe_the_gate_digests_wakes_the_commander_over_its_filter(
    tmp_path: Path,
) -> None:
    def gate(request: AskRequest) -> dict[str, Any]:
        # Once the filter is in, the shop's mail matters (the gate digests the probe).
        if block_value(request, "FILTERS"):
            return {"verdict": "digest", "categories": ["fact"], "reason": "a discount"}
        return _gate(request)

    built, decide = await _installed(tmp_path, gate)
    try:
        await _send(
            built,
            *(_mail("deals@shop.example", f"more {n}") for n in range(filters.PROBE_EVERY)),
        )
        tally = filters.parse_held(
            (await built.state.get(_SPACE, filters.held_key("shop-promos"))).value  # type: ignore[union-attr]
        )
        assert tally is not None
        assert (tally.held, tally.probes) == (filters.PROBE_EVERY - 1, 1)
        woken = [item["woke"] for item in decide.seen]
        assert any(filters.FILTER_PROBE in woke.get("kinds", []) for woke in woken)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_released_event_a_crash_left_unread_is_owed_on_restart(tmp_path: Path) -> None:
    built, _ = await _installed(tmp_path, _gate)
    held = [_mail("deals@shop.example", f"later {n}") for n in range(2)]
    try:
        await _send(built, *held)
    finally:
        await built.runtime.stop()
    # The Runtime is down: the lift commits, but nothing queues the re-reads it owes.
    request = helpers.event(_SPACE, "user.request", payload={"text": "shopping on Saturday"})
    recorded = await built.core.ingest(request)
    await built.core.handle(
        EventTrigger(space=_SPACE, seq=recorded.entry.seq, message=request), BACKGROUND
    )
    await built.core.handle(
        SurfaceChangedTrigger(space=_SPACE, diff=(), at=helpers.utcnow(), version=0), BACKGROUND
    )
    lifted = filters.parse_filter(
        (await built.state.get(_SPACE, filters.active_key("shop-promos"))).value  # type: ignore[union-attr]
    )
    assert lifted is not None
    assert lifted.status == "lifted"
    assert set(lifted.released) == {message.id for message in held}
    owed = [entry.message.id for entry in await built.core.unhandled(_SPACE)]
    assert [event_id for event_id in owed if event_id in lifted.released] == [
        message.id for message in held
    ]
    # Review F12: a released event whose re-read failed for good is not owed on every start.
    await built.core.record_failure(
        EventTrigger(space=_SPACE, seq=0, message=held[0]), "gave up", permanent=True
    )
    owed_now = [entry.message.id for entry in await built.core.unhandled(_SPACE)]
    assert held[0].id not in owed_now
    assert held[1].id in owed_now
    # Review F4: those released events lie before the cursor; marking them never moves it back.
    marker = await built.state.get(records.SYSTEM_SPACE, records.space_key(_SPACE))
    assert marker is not None
    cursor = int(marker.value.get(CURSOR, 0))
    await built.core.mark_recovered(_SPACE, await built.core.unhandled(_SPACE))
    after = await built.state.get(records.SYSTEM_SPACE, records.space_key(_SPACE))
    assert after is not None
    assert int(after.value.get(CURSOR, 0)) >= cursor


@pytest.mark.anyio
async def test_a_digest_verdict_counts_when_a_later_stage_fails_for_good(tmp_path: Path) -> None:
    """Review F1: a pattern's digest count is not lost to an extract that fails for good."""
    agent = helpers.fake_agent(
        {"ingest.gate": _gate, "ingest.extract": AnswerShapeError("no records")}
    )
    built = helpers.build_runtime(tmp_path, agent=agent)
    await built.runtime.start()
    try:
        await _send(built, _mail("friend@mail.example", "dinner?"))
        record = await built.state.get(
            _SPACE, filters.pattern_key("gmail:gmail.message_received|sender=friend@mail.example")
        )
        assert record is not None
        tally = filters.parse_pattern(record.value)
        assert tally is not None
        assert (tally.noise, tally.digest) == (0, 1)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_concurrent_holds_take_exactly_one_probe_in_probe_every(tmp_path: Path) -> None:
    """Review F2: matches screened at once never both take the same probe."""
    built, _ = await _installed(tmp_path, _gate)
    try:
        mails = [_mail("deals@shop.example", f"burst {n}") for n in range(filters.PROBE_EVERY)]
        held = await asyncio.gather(
            *(
                built.core.hold(_SPACE, n + 1000, mail, "shop-promos")
                for n, mail in enumerate(mails)
            )
        )
        assert held.count("probe") == 1
        assert held.count("held") == filters.PROBE_EVERY - 1
        record = await built.state.get(_SPACE, filters.held_key("shop-promos"))
        assert record is not None
        tally = filters.parse_held(record.value)
        assert tally is not None
        assert (tally.seen, tally.probes) == (filters.PROBE_EVERY, 1)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_digested_probe_wakes_the_commander_even_when_extract_fails(
    tmp_path: Path,
) -> None:
    """Review F5: the probe's wake rides on the failure's decision, so the Runtime queues it."""

    def gate(request: AskRequest) -> dict[str, Any]:
        if block_value(request, "FILTERS"):
            return {"verdict": "digest", "categories": ["fact"], "reason": "a discount"}
        return _gate(request)

    decide = _Decide()
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent(
            {
                "ingest.gate": gate,
                "ingest.extract": lambda request: AnswerShapeError("no records"),
                "command.decide": decide,
            }
        ),
    )
    await built.runtime.start()
    try:
        await _send(
            built, *(_mail("deals@shop.example", f"sale {n}") for n in range(filters.ROOT_NOISE))
        )
        assert await built.state.get(_SPACE, filters.active_key("shop-promos")) is not None
        await _send(
            built,
            *(_mail("deals@shop.example", f"more {n}") for n in range(filters.PROBE_EVERY)),
        )
        woken = [item["woke"] for item in decide.seen]
        assert any(filters.FILTER_PROBE in woke.get("kinds", []) for woke in woken)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_hold_after_a_lift_records_nothing_and_leaves_no_lock(tmp_path: Path) -> None:
    """Review F6 and F7: a filter lifted first holds nothing; finished holds keep no lock."""
    built, _ = await _installed(tmp_path, _gate)
    try:
        await built.runtime.stop()
        filtering = built.core._filtering
        mail = _mail("deals@shop.example", "late")
        record = await built.state.get(_SPACE, filters.active_key("shop-promos"))
        assert record is not None
        lifted = dict(record.value, status="lifted")
        await built.state.commit(
            _SPACE,
            (StateChange(filters.active_key("shop-promos"), lifted),),
            CommitProvenance(
                actor="test", trigger="lift", decision_id=None, basis=(), at=helpers.utcnow()
            ),
        )
        assert await built.core.hold(_SPACE, 9999, mail, "shop-promos") == "gone"
        decisions = await built.state.list(_SPACE, prefix="decisions/")
        assert all(row.value.get("trigger") != mail.id for row in decisions)
        assert filtering._holding == {}
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_the_owner_lifts_a_filter_with_one_decision_and_no_model_call(
    tmp_path: Path,
) -> None:
    """#1149, ADR-0042 Amendment 2: Stop filtering commits a lift the Committer applies."""
    built, _ = await _installed(tmp_path, _gate)
    try:
        held = [_mail("deals@shop.example", f"later sale {n}") for n in range(3)]
        await _send(built, *held)
        asked = len(built.agent.requests)

        lift = await built.core.lift_filter(_SPACE, "shop-promos", reread=2)

        assert lift is not None
        assert len(built.agent.requests) == asked, "the owner's lift asks no model"
        assert [trigger.message.id for trigger in lift.released] == [held[1].id, held[2].id]
        record = await built.state.get(_SPACE, filters.active_key("shop-promos"))
        assert record is not None
        lifted = filters.parse_filter(record.value)
        assert lifted is not None
        assert lifted.status == "lifted"
        assert lifted.lifted_by == lift.decision_id
        assert "owner" in lifted.lifted_reason
        assert lifted.released == (held[1].id, held[2].id)
        explanation = await explain(built.state, _SPACE, lift.decision_id)
        assert explanation is not None
        assert "the owner stopped intake filter shop-promos" in explanation.rationale
        assert {(item.kind, item.ref) for item in explanation.basis} >= {
            ("owner", "filter:shop-promos"),
            ("filter", "shop-promos"),
        }
        assert await built.core.lift_filter(_SPACE, "shop-promos") is None, "lifted once"
        assert await built.core.lift_filter(_SPACE, "no-such-filter") is None
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_the_runtime_reads_an_owner_lifts_held_events_again(tmp_path: Path) -> None:
    built, _ = await _installed(tmp_path, _gate)
    try:
        held = [_mail("deals@shop.example", f"later sale {n}") for n in range(3)]
        await _send(built, *held)
        before = _gate_calls(built)

        lifted = await built.runtime.lift_filter(_SPACE, "shop-promos", reread=filters.MAX_REREAD)
        assert await built.runtime.settle(10.0)

        assert lifted is not None
        assert lifted["released"] == 3
        reread = {
            (block_value(request, "EVENT") or {}).get("id")
            for request in built.agent.requests
            if request.task == Task.INGEST_GATE
        }
        assert {message.id for message in held} <= reread, "every held event reaches the gate"
        assert _gate_calls(built) == before + 3
        assert await built.runtime.lift_filter(_SPACE, "shop-promos") is None
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_the_owner_lifts_a_users_pinned_filter(tmp_path: Path) -> None:
    """A filter the user set is lifted on their own word (invariant 11 holds)."""
    built, _ = await _installed(tmp_path, _gate)
    try:
        await built.runtime.stop()
        record = await built.state.get(_SPACE, filters.active_key("shop-promos"))
        assert record is not None
        await built.state.commit(
            _SPACE,
            (
                StateChange(
                    filters.active_key("mine"),
                    dict(record.value, filter_id="mine", set_by="user", root=None),
                ),
            ),
            CommitProvenance(
                actor="test", trigger="install", decision_id=None, basis=(), at=helpers.utcnow()
            ),
        )
        lift = await built.core.lift_filter(_SPACE, "mine")
        assert lift is not None
        assert lift.released == ()
        stored = await built.state.get(_SPACE, filters.active_key("mine"))
        assert stored is not None
        assert stored.value["status"] == "lifted"
    finally:
        await built.runtime.stop()


_ME = "me"
"""The owner's space: the only one the PPMA inbox reads."""
_CODE = "code"
_NIGHTLY = "code:*|label=nightly-failure"


def _code(type_: str, **payload: Any) -> Any:
    return helpers.event(
        _ME,
        type_,
        app=_CODE,
        payload={"repo": "o/r", "number": 7, "kind": "pr", "title": "T", **payload},
    )


class _Standing:
    """Tells the user about every code event; on the user's request, installs their filter."""

    def __init__(self) -> None:
        self.filters: list[list[dict[str, Any]]] = []

    def __call__(self, request: AskRequest) -> dict[str, Any]:
        woke = block_value(request, "WOKE_BY") or {}
        self.filters.append(block_value(request, "FILTERS") or [])
        if "user_request" in woke.get("kinds", []):
            return {
                "review": "the user wants only nightly failures",
                "commands": [
                    {
                        "target": "inbox",
                        "type": "ui.notify",
                        "args": {"title": "Noted", "body": "Noted.", "severity": "info"},
                        "confidence": 0.9,
                    }
                ],
                "filters": [
                    {
                        "op": "install",
                        "filter_id": "routine-code",
                        "match": "code:*",
                        "except": [_NIGHTLY],
                        "reason": "the user asked to hear only of nightly failures",
                        "requested": True,
                    }
                ],
            }
        if _CODE not in woke.get("came_in", []):
            return {"review": "nothing new", "silence": "nothing to tell"}
        return {
            "review": "a code event",
            "commands": [
                {
                    "target": "inbox",
                    "type": "ui.notify",
                    "args": {"title": "Code", "body": "Something moved.", "severity": "info"},
                    "confidence": 0.9,
                }
            ],
        }


def _digest(request: AskRequest) -> dict[str, Any]:
    return {"verdict": "digest", "categories": ["fact"], "reason": "worth reading"}


async def _notices(built: helpers.Built) -> list[dict[str, Any]]:
    entries = await built.ledger.read(_ME, limit=10_000)
    return [
        dict(entry.message.payload)
        for entry in entries
        if entry.message.is_command and entry.message.type == "ui.notify"
    ]


@pytest.mark.anyio
async def test_a_users_request_installs_a_pinned_filter_that_holds_routine_code_events(
    tmp_path: Path,
) -> None:
    """#1116: "only tell me if a nightly run fails" sets a real filter, not a "Noted"."""
    decide = _Standing()
    agent = helpers.fake_agent({"ingest.gate": _digest, "command.decide": decide})
    built = helpers.build_runtime(tmp_path, agent=agent, parking=True)
    for app in (_CODE, records.INBOX_APP):
        await built.core.register_manifest(AppManifest(app=app, version="1.0.0", display_name=app))
    await built.runtime.start()
    try:
        await _send(
            built,
            helpers.event(
                _ME,
                "user.request",
                app=records.INBOX_APP,
                payload={"text": "stop telling me about PRs; only tell me if a nightly run fails"},
            ),
        )
        record = await built.state.get(_ME, filters.active_key("routine-code"))
        assert record is not None
        installed = filters.parse_filter(record.value)
        assert installed is not None
        assert installed.active
        assert installed.pinned
        assert installed.root is None
        assert installed.exceptions == (_NIGHTLY,)
        told = [row for row in await _notices(built) if row.get("title") == "Intake filter"]
        assert len(told) == 1
        assert "no longer tell you about code events" in told[0]["body"]
        assert "still tell you about code events labelled nightly-failure" in told[0]["body"]

        before_gate, before_notices = _gate_calls(built), len(await _notices(built))
        routine = [_code("code.review_submitted", review="APPROVED")]
        routine += [_code("code.pr_updated") for _ in range(filters.PROBE_EVERY)]
        await _send(built, *routine)
        assert _gate_calls(built) == before_gate, "a user's filter has no probe"
        assert len(await _notices(built)) == before_notices, "a routine code event tells no one"
        held = await built.state.get(_ME, filters.held_key("routine-code"))
        assert held is not None
        tally = filters.parse_held(held.value)
        assert tally is not None
        assert tally.held == len(routine)

        await _send(
            built,
            _code("code.issue_opened", kind="issue", labels=["nightly-failure"], title="nightly"),
        )
        assert _gate_calls(built) == before_gate + 1
        assert len(await _notices(built)) == before_notices + 1, "a nightly failure is told"
        assert any(
            row.get("filter_id") == "routine-code" and row.get("pinned") is True
            for row in decide.filters[-1]
        ), "the Commander reads the user's filter on later wakes"
    finally:
        await built.runtime.stop()


class _Changing(_Standing):
    """On a second request, changes the user's filter: a lift and an install in one answer."""

    def __call__(self, request: AskRequest) -> dict[str, Any]:
        answer = super().__call__(request)
        active = block_value(request, "FILTERS") or []
        if answer.get("filters") and any(row.get("filter_id") == "routine-code" for row in active):
            answer["commands"] = []
            answer["filters"] = [
                {"op": "lift", "filter_id": "routine-code", "reason": "the user changed it"},
                {**answer["filters"][0], "filter_id": "routine-code-2", "except": []},
            ]
        return answer


@pytest.mark.anyio
async def test_a_changed_user_filter_is_told_as_what_holds_now(tmp_path: Path) -> None:
    """Review F1: a lift and an install of the same match never say "I will tell you again"."""
    agent = helpers.fake_agent({"ingest.gate": _digest, "command.decide": _Changing()})
    built = helpers.build_runtime(tmp_path, agent=agent, parking=True)
    for app in (_CODE, records.INBOX_APP):
        await built.core.register_manifest(AppManifest(app=app, version="1.0.0", display_name=app))
    await built.runtime.start()
    try:
        for text in ("only nightly failures", "not even those"):
            await _send(
                built,
                helpers.event(_ME, "user.request", app=records.INBOX_APP, payload={"text": text}),
            )
        told = [row["body"] for row in await _notices(built) if row.get("title") == "Intake filter"]
        assert len(told) == 2
        assert "lifted" not in told[1]
        assert "no longer tell you about code events (filter routine-code-2)" in told[1]
    finally:
        await built.runtime.stop()
