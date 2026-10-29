"""#773 §20 E07: an explicit agent override keeps the precedence it had before routing.

The handoff's E07 asks that "显式fake/CLI覆盖" keep "原优先级与离线fake契约保持". §17.1 says the
same in wiring terms: the dial sits between the tally and the engines, and the engines it sits over
are the *configured* ones. ``bootstrap/__init__.py`` builds the ``EngineManager`` only for
``agent="configured"`` and the ``LocalRouterAgent`` only when that manager exists, so an owner who
names an agent — ``--agent fake``, a CLI, or an instance handed in by a test — never reads
``engines.json`` at all: a routing switch saved in that file cannot move an ask onto a local engine,
and cannot make the fake depend on a file it did not exist to read.

Nothing tested that. The two tests the row was standing on pin the cassette's contract and the
fake's statelessness (``test_build.py``, ``test_default_path.py``), and neither has a routing switch
in the file the override is supposed to outrank — so a build that read ``engines.json`` for an
agent the owner had already named would have passed both. The row's own note said as much: "显式
fake/CLI覆盖" was read off the code, not off a behaviour.

What this file pins:

* **The file is armed.** The ``engines.json`` the tests below build against reads back through
  ``EngineManager.routing()`` as routing *on*, at dial 0 (local-first), and the comparison block it
  still carries reads back as off (§8.3.2), so nothing here is a build that quietly ignored an off
  file.
* **The control build routes.** ``agent="configured"`` on that same file does put a
  ``LocalRouterAgent`` in the chain, and the router that was built reads the dial as enabled — so
  the absence below is the override winning, not the wiring failing to route at all.
* **The control build answers.** The router E07's control only inspected is asked one interactive
  turn and answers it from the API leg, once, with no local model installed: the dial at 0 still
  has a target when there is nothing local to prefer, which is §7's "no local installed ⇒
  API-only works". A build that routes but cannot answer would have passed the line above.
* **The override wins.** ``agent="fake"``, a handed-in instance and ``agent="claude-code"`` — the
  CLI form E07 names beside the fake — all build a chain with no router in it, and the agent the
  owner named is the one that answers the ask. No turn is sent through the CLI: that needs the
  binary, and E07's claim is about precedence, not about the CLI answering.
* **The offline fake contract is untouched.** Two overridden boots on different files — one armed,
  one with routing off — answer the same question identically and ask once, so the dial has no way
  to reach the fake.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskBudget, AskRequest, TextShape
from ppma.hyper_agent.ports.settings import EngineUpdate, RoutingUpdate
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from tests.hyper_agent.test_engine_runtime import MemorySecrets

API_URL = "https://api.example.test/v1"
NOW = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)


class _Counting:
    """A stand-in agent: it answers in the name it was given and remembers every ask.

    Used both as an instance the owner handed in (E07's precedence claim) and, with a distinct
    label and text, as the armed main slot's leg — so a test can see which of the two answered.
    """

    def __init__(
        self, label: str = "handed-in", text: str = "the handed-in agent said this"
    ) -> None:
        self.label = label
        self.text = text
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        return AskAnswer(
            text=self.text,
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter=self.label, model=self.label, at=NOW, request_id="override-1"
            ),
            usage=Usage(input_tokens=2, output_tokens=1),
        )


def _armed(settings: Path, *, enabled: bool = True) -> None:
    """Write ``engines.json``: a main slot, the switch, and an old comparison left switched on.

    This is the whole of an armed file — the point of E07 is that no agent outside ``configured``
    reads it, so it needs a slot the router could ask and a switch that says local first, not a
    model to be installed and verified.

    The comparison block is written by hand, after the save, because the page that used to offer
    that switch is gone (§8.3.2): the block is what an owner's file can still say, not something
    today's API can set. A file that says it is read with the comparison off, so the two tests
    that read the switch straight back also pin the migration.
    """
    manager = EngineManager(path=settings, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    manager.set_routing(RoutingUpdate(enabled=enabled))
    saved = json.loads(settings.read_text(encoding="utf-8"))
    saved["routing"]["shadow"] = {"enabled": True, "steady_sample_rate": 0.5}
    settings.write_text(json.dumps(saved), encoding="utf-8")


def _chain(agent: Agent) -> list[object]:
    """Every wrapper from the Core's asking agent down to the engine, outermost first."""
    seen: list[object] = []
    node: Any = agent
    while node is not None and len(seen) < 12:
        seen.append(node)
        node = getattr(node, "_inner", None)
    return seen


def _asking_agent(app: Any) -> Agent:
    """The agent the Core asks: the outermost wrapper of the chain this file walks."""
    return cast(Agent, app.state.core._events._asks._agent)


def _interactive_ask() -> AskRequest:
    """One interactive reply: the only task ``INTERACTIVE_TASKS`` lets the dial touch."""
    return AskRequest(
        task="converse.reply",
        instructions="Answer in one word.",
        question="Which city is the capital of France?",
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
        sensitivity=frozenset(),
    )


def test_a_routing_file_does_not_move_an_ask_the_owner_pointed_at_the_fake(
    tmp_path: Path,
) -> None:
    """E07: ``agent="fake"`` outranks a saved dial that says local-first, and the control routes."""
    settings = tmp_path / "engines.json"
    _armed(settings)
    secrets = MemorySecrets()

    # The file is armed: read straight back, it says routing on, local first — and the comparison
    # block it also still carries reads as off (SW13), so no sampling follows from this file.
    armed = EngineManager(path=settings, secrets=secrets).routing()
    assert armed.settings.enabled is True
    assert armed.settings.shadow.enabled is False, "a saved comparison reads as off (SW13)"

    # The control: the same file, read by the only build that consults it. A router is built, and
    # the router that was built reads the dial as enabled — so routing works and this file arms it.
    control = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "control",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        inference="live",
    )
    routers = [
        node for node in _chain(_asking_agent(control)) if isinstance(node, LocalRouterAgent)
    ]
    assert len(routers) == 1, "the configured build must route, or the absence below proves nothing"
    assert routers[0]._state().settings.enabled is True, "the built router reads the armed dial"

    # The override: the same file, and an agent the owner named. No manager, so no router.
    overridden = build(
        "fake",
        agent="fake",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        inference="live",
    )
    chain = _chain(_asking_agent(overridden))
    assert not [node for node in chain if isinstance(node, LocalRouterAgent)], (
        f"an explicit agent must not build the routing chain: {[type(n).__name__ for n in chain]}"
    )

    # And the fake, not a routed leg, is what answers: offline, in its own name, once.
    answer = asyncio.run(_asking_agent(overridden).ask(_interactive_ask()))
    assert (answer.text, answer.provenance.adapter) == ("ok", "fake")

    # The armed file left no trace on the answer: the same build against routing-off answers alike.
    off = tmp_path / "off.json"
    _armed(off, enabled=False)
    plain = build(
        "fake",
        agent="fake",
        engine_settings_path=off,
        engine_secrets=MemorySecrets(),
        inference="live",
    )
    same = asyncio.run(_asking_agent(plain).ask(_interactive_ask()))
    assert (same.text, same.provenance.adapter) == (answer.text, answer.provenance.adapter), (
        "the dial behind an overridden agent must make no difference to what the fake says"
    )


def test_a_handed_in_agent_keeps_its_precedence_over_the_routing_file(tmp_path: Path) -> None:
    """E07: an instance handed to ``build`` answers every ask, with no router above it."""
    settings = tmp_path / "engines.json"
    _armed(settings)
    instance = _Counting()

    app = build(
        "fake",
        agent_instance=instance,
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        inference="live",
    )
    chain = _chain(_asking_agent(app))
    assert not [node for node in chain if isinstance(node, LocalRouterAgent)], (
        f"a handed-in agent must not be outranked by the dial: {[type(n).__name__ for n in chain]}"
    )

    answer = asyncio.run(_asking_agent(app).ask(_interactive_ask()))
    assert answer.text == "the handed-in agent said this"
    assert answer.provenance.adapter == "handed-in"
    assert len(instance.seen) == 1, "the instance the owner handed in is the only agent asked"


def test_the_control_build_answers_one_turn_with_nothing_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E07: the build E07's control only inspected answers — and with no local engine, API-only."""
    settings = tmp_path / "engines.json"
    _armed(settings)
    api = _Counting("api", "the api leg said this")
    # The one stand-in this file needs: the armed main slot builds from the file, and it is the
    # target that must answer. No local engine is bound anywhere, which is the point of the turn.
    monkeypatch.setattr(
        EngineManager, "_build", lambda self, value, secret: api if value["kind"] else None
    )

    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "answering",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        inference="live",
    )
    routers = [node for node in _chain(_asking_agent(app)) if isinstance(node, LocalRouterAgent)]
    assert len(routers) == 1, "the build must route, or the answer below is not the dial's"
    view = routers[0]._state()
    assert view.settings.enabled is True
    assert view.api_ready is True, "the armed main slot is the peer the dial falls back to"
    assert view.local.deployment_mode == "none", "nothing installed, so nothing local is a target"
    assert view.local.status == "not_installed"

    answer = asyncio.run(_asking_agent(app).ask(_interactive_ask()))
    assert (answer.text, answer.provenance.adapter) == ("the api leg said this", "api")
    assert len(api.seen) == 1, "one target exists, so it is asked once: no local leg to fail over"
    assert api.seen[0].task == "converse.reply"

    # §8.3.4 cancels the local/API comparison in both states, so the skip this turn used to leave
    # behind has nowhere to go: the router is wired with no comparison store, and the one ask above
    # is the whole of what the turn measured.
    assert not hasattr(routers[0], "_shadow"), "no comparison store is wired in either state"


def test_a_named_cli_agent_is_not_moved_by_an_armed_routing_file(tmp_path: Path) -> None:
    """E07: ``--agent claude-code`` is an explicit choice, so the dial behind it is not read.

    The build only constructs an ``EngineManager`` — and with it a router — for
    ``agent="configured"``, so naming the CLI must leave the chain identical whether the
    ``engines.json`` behind it says local-first or nothing at all. No turn is sent here: a
    ``claude-code`` answer needs the CLI binary, which this test suite does not have.
    """

    def chain_names(settings: Path) -> list[str]:
        app = build(
            "default",
            agent="claude-code",
            data_dir=tmp_path / settings.stem,
            engine_settings_path=settings,
            engine_secrets=MemorySecrets(),
            inference="live",
        )
        return [type(node).__name__ for node in _chain(_asking_agent(app))]

    armed = tmp_path / "engines.json"
    _armed(armed)
    off = tmp_path / "off.json"
    _armed(off, enabled=False)

    assert "LocalRouterAgent" not in chain_names(armed), (
        "a named CLI agent must not be routed by a file it never asked for"
    )
    assert chain_names(armed) == chain_names(off), (
        "the routing file must make no difference to the chain a named CLI agent gets"
    )
