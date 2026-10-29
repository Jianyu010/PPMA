"""Which premises a command may cite: a premise's kind is part of what makes it resolve (#1695).

A ``user.request`` that woke this decision is a resolved premise even though no entry holds it —
intake keeps the request's fact in memory, rule 2's fallback episode never exists, and no work
record names the request — so the Commander can only name the event id (#1767 ID14). The fixture
here pairs that ref with one no record holds, in one command, and reads the withheld note: only
the ref that does not resolve may be named, which is also what keeps refs of different kinds from
collapsing into one key.
"""

import asyncio

from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.wakes import APP_REF_PREFIX
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.envelope import Kind, Message, Source
from tests.core.commander.helpers import (
    HEALTH,
    NOW,
    RECORD_ECG,
    SPACE,
    clock,
    command,
    commander,
    decide,
    entry,
    entry_delta,
    health_manifest,
    seed,
    seed_system,
    woke,
)

REQUEST = "01J0000000000000000000RQ01"


def _waking_request() -> Message:
    """The ``user.request`` that woke the decision: on record, and no entry holds it."""
    return Message(
        id=REQUEST,
        kind=Kind.EVENT,
        type="user.request",
        space=SPACE,
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=NOW,
        payload={"text": "note that mum called"},
    )


async def _premised(premises: list[str]) -> CommandProposal:
    """One health command premised on ``premises``, at a wake the request ``REQUEST`` caused."""
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(),))
    await seed(state, SPACE, [entry_delta(entry("s1"))])
    notice = {**command(HEALTH, RECORD_ECG, {"lead": "I"}, about=("s1",)), "premises": premises}
    agent = FakeAgent({"command.decide": decide(commands=[notice])}, clock=clock)
    return await commander(state, agent).wake(
        SPACE,
        # As the facade builds it: the requesting app beside the request's own event id (#1695).
        woke(("user_request",), (f"{APP_REF_PREFIX}{HEALTH}", REQUEST)),
        events=(_waking_request(),),
        waking_requests=(REQUEST,),
    )


def test_only_the_premise_that_does_not_resolve_is_withheld() -> None:
    proposal = asyncio.run(_premised([REQUEST, "nonesuch"]))

    assert not any(draft.type == RECORD_ECG for draft in proposal.commands), (
        "one unresolved premise withholds the command it is premised on"
    )
    unmet = [
        (ref.ref, ref.note)
        for ref in proposal.basis
        if ref.kind == "unmet" and ref.ref == f"{HEALTH}.{RECORD_ECG}"
    ]
    assert unmet == [
        (
            f"{HEALTH}.{RECORD_ECG}",
            "withheld: premise 'nonesuch' names no live entry or PPMA work on record",
        )
    ], "the waking request resolved and is not named; the ref no record holds is named alone"
