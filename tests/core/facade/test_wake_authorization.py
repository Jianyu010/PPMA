"""A decision reached before an authorization changed is not published (§15, A23).

Spec §15 makes a wake commit only what it read: an entry, or a work record, that moved while the
model was thinking reruns the ask. A23 names the authorizations that decide whether the action was
allowed at all, and each of them can move in the same window:

- a **manifest** was re-registered, so the tools the command was validated against are not the
  tools the app now offers;
- a **clearance** the owner set was changed, so rule 13 must judge the command by the new answer;
- a **holder** appeared on the entry the command works on, so rule 15's "work others hold" now
  covers it;
- the command's or the question's **expiry** passed, so the authorization is over.

The first three are version bumps in a place the wake already re-reads before it commits
(``relied_on``, ``_manifest_versions``, ``flow_state.versions``). What was never pinned is that the
re-read really happens *before publication*: the command the model answered with must not go out on
the older world. The first test is the counterweight — a still world publishes, so the others are
not passing because commands are dropped anyway.

The expiry tests pin the two rules that already exist rather than a new one: a command already past
its deadline is withheld when it is issued (``commits.expired``, ADR-0011) however it got there,
including by the ask spending the window; and the cap on a ``ui.ask`` is counted from the clock the
decision is made on, not the one the wake started on — a long ask must not spend the owner's window.

The wake is driven through the real Core over in-memory stores; the only stand-in is the agent,
which changes the authorization right after answering, which is the race itself.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.bootstrap.wiring import wire_core
from ppma.core.calibration import FixedCalibrator
from ppma.core.commander.wakes import wake_key
from ppma.core.commit import Committer
from ppma.core.core import Handled
from ppma.core.facade import EpistemicCore
from ppma.core.facade.wake import WakeInput
from ppma.core.ingestor.surfaces import entry_key
from ppma.core.surface.entry import Claim, Entry, Hold, Origin, Tier, Times
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import AskAnswer, AskRequest
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.flow import ClearanceLevel, Sensitivity
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)
SPACE = "space1"
SPACE_CHANGE = "surface_change"
DECIDE = "command.decide"
DIET = "diet"
TEXT = "The user logged a 1200 kcal lunch."


def _manifest(version: str, description: str) -> AppManifest:
    """The diet app's manifest, in two versions: a re-registration bumps the stored record."""
    return AppManifest(
        app=DIET,
        version=version,
        display_name="Diet",
        tools=(
            ToolDecl(
                name="diet.log_meal",
                description=description,
                input_schema={"type": "object", "properties": {"kcal": {"type": "integer"}}},
                effect=ToolEffect.CREATE,
                reversible=True,
            ),
        ),
    )


MANIFEST_V1 = _manifest("1.0.0", "Log a meal.")
MANIFEST_V2 = _manifest("2.0.0", "Log a meal, in grams since this version.")


def _entry(entry_id: str, text: str, *, held: bool = False) -> Entry:
    return Entry(
        entry_id=entry_id,
        category="thing",
        claim=Claim(text=text),
        origin=Origin.USER,
        confidence=1.0,
        tier=Tier.SITUATION,
        until=NOW + timedelta(days=1),
        times=Times(first_seen=NOW, last_seen=NOW, last_changed=NOW),
        hold=(
            Hold(work=entry_id, holder="user", event_id="evt-1", held_since=NOW) if held else None
        ),
    )


def _command(*, expires_at: datetime | None = None) -> dict[str, Any]:
    """One effect command the model may issue: it changes the app's data, so rule 15 applies."""
    return {
        "target": DIET,
        "type": "diet.log_meal",
        "args": {"kcal": 1200},
        "about": ["e1"],
        "premises": [],
        "confidence": 0.9,
        "reason": "the user logged lunch",
        "expires_at": None if expires_at is None else expires_at.isoformat(),
    }


def _notify(*, expires_at: datetime | None = None) -> dict[str, Any]:
    """A notice to the owner: it changes no app's data, and the owner is told before anything."""
    return {
        "target": DIET,
        "type": "ui.notify",
        "args": {"title": "Logged", "body": "Lunch logged.", "severity": "info"},
        "about": ["e1"],
        "premises": [],
        "confidence": 0.9,
        "reason": "tell the user",
        "expires_at": None if expires_at is None else expires_at.isoformat(),
    }


def _ask(*, expires_at: datetime | None = None) -> dict[str, Any]:
    """A question to the owner, whose life the Core caps at the expiry policy's lifetime."""
    return {
        "target": DIET,
        "type": "ui.ask",
        "args": {"question": "Which lunch was that?", "allow_free_text": True},
        "about": ["e1"],
        "premises": [],
        "confidence": 0.9,
        "reason": "the meal is ambiguous",
        "expires_at": None if expires_at is None else expires_at.isoformat(),
    }


def _decide(*commands: Mapping[str, Any], review: str = "Log the meal.") -> dict[str, Any]:
    return {
        "review": review,
        "commands": [dict(command) for command in commands],
        "dispatch": None,
        "plans": [],
        "unmet": [],
        "silence": None,
    }


def _json(item: Entry) -> Any:
    return item.model_dump(mode="json")


class _Clock:
    """A clock a test can move: the ask's own duration, spent between the answer and the commit."""

    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


class _ChangesWhileAsked:
    """An agent that changes an authorization right after answering a decide ask.

    The Commander reads and validates the world, asks, and commits only afterwards, so a change
    between the answer and the commit is the race A23 is about. ``change`` is set by the test once
    the built Core exists (it needs the Core to re-register, re-label or hold); ``times`` says how
    many asks still make the change.
    """

    def __init__(self, inner: FakeAgent, *, times: int = 1) -> None:
        self.inner = inner
        self.change: Callable[[], Awaitable[None]] | None = None
        self._left = times
        self.asked = 0

    @property
    def name(self) -> str:
        """The wrapped agent's id: this wrapper is not an engine of its own."""
        return self.inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await self.inner.ask(request)
        if request.task != DECIDE:
            return answer
        self.asked += 1
        if self.change is not None and self._left > 0:
            self._left -= 1
            await self.change()
        return answer


@dataclass
class Built:
    """A real Core over in-memory stores, plus the handles needed to seed and inspect it."""

    core: EpistemicCore
    state: InMemoryStateStore
    agent: _ChangesWhileAsked
    clock: _Clock


async def _seed(state: InMemoryStateStore, key: str, value: Any) -> None:
    await state.commit(
        SPACE,
        (StateChange(key=key, value=value),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def _build(script: Mapping[str, Any]) -> Built:
    clock = _Clock(NOW)
    ledger = InMemoryEventLedger(clock=clock)
    state = InMemoryStateStore(clock=clock)
    agent = _ChangesWhileAsked(FakeAgent(script, clock=clock))
    core = wire_core(
        Committer(ledger, state, clock=clock),
        state,
        ledger,
        agent,
        calibrator=FixedCalibrator(),
        clock=clock,
        ids=new_ulid,
    ).core
    await core.register_manifest(MANIFEST_V1)
    # A command carrying an entry's words needs the owner's clearance for every label the entry
    # counts as: one written by no event counts as health, financial and personal at once.
    for label in (Sensitivity.HEALTH, Sensitivity.FINANCIAL, Sensitivity.PERSONAL):
        await core.set_clearance(SPACE, label, DIET, ClearanceLevel.FULL)
    await _seed(state, entry_key("e1"), _json(_entry("e1", TEXT)))
    await _seed(
        state,
        wake_key("d1"),
        {"at": NOW.isoformat(), "kinds": [SPACE_CHANGE], "refs": ["e1"], "text": ""},
    )
    return Built(core=core, state=state, agent=agent, clock=clock)


async def _run(built: Built) -> Handled | None:
    return await built.core._wake.run(SPACE, trigger="test", extra=WakeInput(kinds=(SPACE_CHANGE,)))


def _re_registered(core: EpistemicCore) -> Callable[[], Awaitable[None]]:
    """What an app does when it deploys mid-ask: the manifest record is written again."""

    async def change() -> None:
        await core.register_manifest(MANIFEST_V2)

    return change


def _clearance_changed(core: EpistemicCore) -> Callable[[], Awaitable[None]]:
    """What the owner does mid-ask: the clearance the command needed is denied instead."""

    async def change() -> None:
        await core.set_clearance(SPACE, Sensitivity.PERSONAL, DIET, ClearanceLevel.DENY)

    return change


def _held(state: InMemoryStateStore) -> Callable[[], Awaitable[None]]:
    """What another worker does mid-ask: it reports that it holds the entry's work."""

    async def change() -> None:
        await state.commit(
            SPACE,
            (StateChange(key=entry_key("e1"), value=_json(_entry("e1", TEXT, held=True))),),
            CommitProvenance(
                actor="test", trigger="holder-report", decision_id=None, basis=(), at=NOW
            ),
        )

    return change


def _spent(clock: _Clock, by: timedelta) -> Callable[[], Awaitable[None]]:
    """What a long ask does: the clock moves on while the model is thinking."""

    async def change() -> None:
        clock.at = NOW + by

    return change


def _published(handled: Handled | None) -> list[str]:
    """The effect commands a walk-through decision published, by type."""
    assert handled is not None, "the wake committed a decision"
    return [draft.type for draft in handled.decision.commands]


def _rationale(handled: Handled | None) -> str:
    assert handled is not None, "the wake committed a decision"
    return handled.decision.rationale


async def test_a_still_world_publishes_the_command_the_decision_was_reached_on() -> None:
    # The counterweight for the three tests below: with nothing changing while the model thinks,
    # this same decision does publish the command. Without that, "the command was withheld" would
    # prove nothing about the re-check - it could just as well be dropped for another reason.
    built = await _build({DECIDE: _decide(_command())})

    handled = await _run(built)

    assert built.agent.asked == 1
    assert _published(handled) == ["diet.log_meal"]


async def test_a_manifest_re_registered_during_the_ask_is_not_decided_against() -> None:
    # A23: the command was validated against 1.0.0's tools. The app re-registers while the model is
    # thinking, so the tools it now offers may not be the ones the command needs. Publishing would
    # send work to a tool set that no longer exists; the wake must ask again on the newer manifest.
    built = await _build(
        {
            DECIDE: [
                _decide(_command(), review="Log the meal."),
                _decide(review="Nothing to log now: the app changed."),
            ]
        }
    )
    built.agent.change = _re_registered(built.core)

    handled = await _run(built)

    assert built.agent.asked == 2, "a re-registered app reruns the ask: its tools may have changed"
    assert _published(handled) == [], "the command was not published on the older tool set"
    assert "the app changed" in _rationale(handled), "the committed decision is the second answer's"


async def test_a_clearance_the_owner_changed_during_the_ask_is_not_decided_against() -> None:
    # A23: rule 13 read the world with no clearance for (personal, diet), so the command was clear.
    # The owner denies that flow while the model is thinking: publishing would send personal
    # information to a target the owner just closed. The clearance's version moved, so the ask is
    # reached again and judged by the new answer.
    built = await _build(
        {
            DECIDE: [
                _decide(_command(), review="Log the meal."),
                _decide(review="Nothing to log now: the owner closed the flow."),
            ]
        }
    )
    built.agent.change = _clearance_changed(built.core)

    handled = await _run(built)

    assert built.agent.asked == 2, "rule 13 must judge the command by the clearance as it is now"
    assert _published(handled) == [], "the command was not published across a denied flow"
    assert "closed the flow" in _rationale(handled)


async def test_a_hold_placed_during_the_ask_is_not_decided_against() -> None:
    # A23: rule 15 says work another holds is not taken. The decision worked on e1 while nobody
    # held it, and the holder reported mid-ask. e1 is in the command's ``about``, so it is in
    # ``relied_on``: its version moved and the wake must ask again rather than publish work that
    # now belongs to someone else.
    built = await _build(
        {
            DECIDE: [
                _decide(_command(), review="Log the meal."),
                _decide(review="Nothing to log now: someone else holds it."),
            ]
        }
    )
    built.agent.change = _held(built.state)

    handled = await _run(built)

    assert built.agent.asked == 2, "work that changed hands reruns the ask"
    assert _published(handled) == [], "no command was published on work another now holds"
    assert "holds it" in _rationale(handled)


async def test_a_command_whose_authorization_already_ran_out_is_not_published() -> None:
    # A23's fourth authorization is the expiry: an app is asked to act, and only until a time. The
    # Core withholds a command that is already past it when an app could first see it (ADR-0011:
    # it could only ever be answered ``expired``), and issues the rest of the decision as usual.
    built = await _build(
        {
            DECIDE: _decide(
                _notify(expires_at=NOW - timedelta(minutes=5)),
                _command(),
            )
        }
    )

    handled = await _run(built)

    assert _published(handled) == ["diet.log_meal"], "the expired notice is withheld, the rest goes"


async def test_an_authorization_that_ran_out_while_the_model_thought_is_not_published() -> None:
    # A23: the window was open when the ask started and closed before the model answered. The
    # command is judged where it is issued - against the clock at the commit, not the one the wake
    # started on - so an authorization the ask spent publishes nothing.
    built = await _build({DECIDE: _decide(_command(expires_at=NOW + timedelta(minutes=10)))})
    built.agent.change = _spent(built.clock, timedelta(minutes=20))

    handled = await _run(built)

    assert built.agent.asked == 1, "the surface never moved: no second ask"
    assert _published(handled) == [], "an authorization that lapsed in the ask publishes nothing"


async def test_a_questions_life_is_capped_from_the_moment_it_is_asked() -> None:
    # The owner's question window is capped at the expiry policy's lifetime, and the cap is counted
    # from the clock the decision is made on: a model that thought for twelve hours must not spend
    # twelve hours of the owner's window, which is what the clock the wake started on would do.
    built = await _build({DECIDE: _decide(_ask(expires_at=NOW + timedelta(hours=30)))})
    built.agent.change = _spent(built.clock, timedelta(hours=12))

    handled = await _run(built)

    assert _published(handled) == ["ui.ask"]
    assert handled is not None
    assert handled.decision.commands[0].expires_at == NOW + timedelta(hours=30), (
        "30 h is inside 24 h of the decision, so the model's own deadline stands"
    )
