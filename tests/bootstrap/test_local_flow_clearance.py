"""#773 §20 E02: the two engines' clearances are separate, and the dial cannot merge them.

The handoff's E02 asks for separate credentials **and** clearance per engine. The credentials half
is pinned in ``test_local_flow_credentials.py``: an attach writes no credential of its own and the
API slot's key keeps working. What no test did was show that the *clearances* stay separate through
the routed chain — the file's shape was read, and the conclusion ("``set_trust`` replaces only the
local wrapper, so the two lists cannot be written onto each other") was an inference about code
nobody had asked both engines on one turn.

What this file pins, with the real composed chain rather than a bare router:

* **Each engine answers only what its own list clears.** The local binding is cleared for
  ``health`` and the API slot for ``personal``, saved in the same ``engines.json`` the chain reads.
  An ask labelled ``health`` is answered by the local engine and the API slot is never sent it; an
  ask labelled ``personal`` is answered by the API and the local engine is never sent it.
* **The refusal happens before the send, not after.** Both legs count what they were asked, and the
  refused one is asked nothing at all — the clearance is the engine's own, applied by
  ``ClearedAgent`` around each leg, not a filter the router could skip.
* **The dial is a preference, not data authorisation.** The refusal is answered by the other
  engine at both ends, so a clearance the owner gave one engine is never overridden by where the
  slider sits. §7's "the two roles are independent only if they are different engines" is the same
  point from the other side: two clearances exist because two engines do.

Offline: both legs are stand-ins injected where the real client would be built, so the trust each
one is wrapped in is the one the file saved, and no socket is opened.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from ppma.bootstrap import engine_runtime as engine_module
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskBudget, AskRequest, TextShape
from ppma.hyper_agent.ports.errors import NotClearedError
from ppma.hyper_agent.ports.settings import EngineUpdate, RoutingUpdate, TrustUpdate
from ppma.hyper_agent.ports.trust import TrustLevel
from tests.bootstrap.test_local_flow_end_to_end import _Leg, _router_of
from tests.hyper_agent.test_engine_routing_settings import _attach, _manager
from tests.hyper_agent.test_engine_runtime import MemorySecrets

API_URL = "https://api.example.test/v1"
API_CLEARED = ["personal"]
LOCAL_CLEARED = ["health"]


def _two_clearances(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Save one API slot and one local binding, each cleared for a different label.

    The local clearance is written into the file the same way the owner's answer would store it:
    the local section keeps its own ``trust`` pin (#773 §8.1), and an attach does not touch it, so
    the two lists are separate by construction rather than by a test's bookkeeping.
    """
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    manager.set_trust("main", TrustUpdate(trust=TrustLevel.CLOUD, cleared=API_CLEARED))
    manager.attach_local(_attach())
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["slots"]["main"]["cleared"] == API_CLEARED
    assert saved["local"]["trust"]["cleared"] == sorted({"health", "financial", "personal"}), (
        "the attach leaves the local clearance at the level's default"
    )
    saved["local"]["trust"] = {"level": "local", "cleared": LOCAL_CLEARED}
    path.write_text(json.dumps(saved), encoding="utf-8")
    return path


def _chain(
    path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    strictness: int,
    api: _Leg,
    local: _Leg,
) -> tuple[Any, LocalRouterAgent]:
    """Build the composed chain at one dial position, with both legs stood in for.

    ``_build`` is replaced for the slots, whose trust is applied outside it by ``_guarded``; the
    local leg is injected at the ``OpenAIAgent`` the real ``_build_local`` calls, so the
    ``ClearedAgent`` around it is the one the saved file asked for rather than one a test wrapped.
    """
    dial = _manager(path, monkeypatch)
    dial.set_routing(RoutingUpdate(enabled=True, strictness=strictness))
    monkeypatch.setattr(
        EngineManager, "_build", lambda self, value, secret: api if value["kind"] else None
    )
    monkeypatch.setattr(
        engine_module, "OpenAIAgent", lambda client, *, clock=None, files=None: local
    )
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=path,
        inference="live",
    )
    return app, _router_of(app.state.core._events._asks._agent)


def _ask(agent: Agent, label: str) -> AskAnswer:
    """One interactive reply carrying exactly one sensitive label."""
    request = AskRequest(
        task="converse.reply",
        instructions="Answer in one word.",
        question="Which city is the capital of France?",
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
        sensitivity=frozenset({label}),
    )
    return asyncio.run(agent.ask(request))


@pytest.mark.parametrize("strictness", [99, 100])
def test_an_api_cleared_for_one_label_never_sees_the_other_in_api_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strictness: int
) -> None:
    """E02: at the API-first end, the API answers its own label and refuses the other unsent."""
    path = _two_clearances(tmp_path, monkeypatch)
    api, local = _Leg("api", "the api said this"), _Leg("local", "the local said this")
    app, _ = _chain(path, tmp_path, monkeypatch, strictness=strictness, api=api, local=local)
    agent = app.state.core._events._asks._agent

    # The control: the label the API is cleared for is answered by it, with no switch.
    cleared = _ask(agent, "personal")
    assert (cleared.text, cleared.provenance.adapter) == ("the api said this", "api")
    assert [len(api.seen), len(local.seen)] == [1, 0], "the preferred engine answered"

    # A clearance refusal may use local at 99; API-only at 100 preserves the refusal unsent.
    if strictness == 100:
        with pytest.raises(NotClearedError):
            _ask(agent, "health")
        assert [len(api.seen), len(local.seen)] == [1, 0]
        return
    refused = _ask(agent, "health")
    assert (refused.text, refused.provenance.adapter) == ("the local said this", "local")
    assert len(api.seen) == 1, "the API slot was never sent the label it is not cleared for"
    assert len(local.seen) == 1, "the one engine cleared for it answered once, not twice"


def test_a_local_engine_cleared_for_one_label_never_sees_the_other_even_at_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E02: at the local-first end the same separation holds, mirrored.

    The local binding answers ``health`` — the label the API slot does not hold — so the dial's
    two ends are answered by two different engines for the same reason: their own clearances, not
    the slider. Without this half, a chain that sent everything to the local engine would pass the
    test above and quietly make the API's pin irrelevant at its own end.
    """
    path = _two_clearances(tmp_path, monkeypatch)
    api, local = _Leg("api", "the api said this"), _Leg("local", "the local said this")
    app, _ = _chain(path, tmp_path, monkeypatch, strictness=0, api=api, local=local)
    agent = app.state.core._events._asks._agent

    cleared = _ask(agent, "health")
    assert (cleared.text, cleared.provenance.adapter) == ("the local said this", "local")
    assert [len(local.seen), len(api.seen)] == [1, 0], "the preferred engine answered"

    refused = _ask(agent, "personal")
    assert (refused.text, refused.provenance.adapter) == ("the api said this", "api")
    assert len(local.seen) == 1, "the local engine was never sent the label it is not cleared for"
    assert len(api.seen) == 1, "the one engine cleared for it answered once, not twice"
