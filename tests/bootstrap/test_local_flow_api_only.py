"""#773 §20 D01: skipping the local install leaves a complete, API-only flow.

The optional-local rule is that the API-only install must stand on its own: no weights, no runtime
download, no install record, and the owner still gets an answer. The settings-level test
(``test_an_api_only_install_is_ready_without_any_local_model``) proves the *state* — routing ready
with local ``not_installed``. This file proves the *flow* from that state through the composed
chain: with the switch on (a preference and not an instruction), a reply comes
from the API, nothing is pulled, nothing is benchmarked, no install job is opened, and the ask is
not recorded as a switch or a failure.

Offline: the runtime is a stand-in that would answer a pull or a probe if one were ever asked, and
both legs are counting stand-ins, so "nothing was downloaded" is the stand-in's own empty list
rather than an assumption.

What makes this more than a restatement of the settings test: the runtime is *able* to download
(so empty ``pulls`` and ``probes`` mean nobody asked, not that the stand-in could not), and the
store's skip reason is the chain's own word for what it saw. No local leg is handed in at all —
with nothing installed there is no such engine in the process, which is the state being tested.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.ports.settings import EngineUpdate, RoutingUpdate
from tests.bootstrap.test_local_flow_end_to_end import (
    API_URL,
    _interactive_ask,
    _Leg,
    _router_of,
)
from tests.hyper_agent.test_engine_routing_settings import (
    _FakeRuntime,
    _fixed_machine,
    _manager,
)
from tests.hyper_agent.test_engine_runtime import MemorySecrets


def test_a_local_first_switch_still_answers_from_the_api_when_nothing_is_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D01: the API-only path is complete, and switching local-first downloads nothing."""
    _fixed_machine(monkeypatch)
    settings = tmp_path / "engines.json"
    runtime = _FakeRuntime()
    manager = _manager(settings, monkeypatch, install_runtime=runtime)
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    # Local first. If a preference were an instruction, this is the setting that would try to fetch
    # a model; it must not.
    manager.set_routing(RoutingUpdate(enabled=True))

    view = manager.routing()
    assert view.settings.enabled is True, "the reply below is asked local-first"
    assert (view.local.deployment_mode, view.local.status) == ("none", "not_installed")
    assert view.api_ready is True, "the API slot alone is what makes routing usable"
    assert manager.installs() == (), "nothing was installed, so no job exists"

    api = _Leg("api", "the api said this", request_id="ask-1")
    monkeypatch.setattr(
        EngineManager, "_build", lambda self, value, secret: api if value["kind"] else None
    )

    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings,
        inference="live",
    )
    router = _router_of(app.state.core._events._asks._agent)
    # The chain reads the saved preference on every ask, so this is the switch the reply below is
    # asked under — not just the one the settings file was written with.
    assert router._state().settings.enabled is True
    assert router._state().local.deployment_mode == "none"

    answer = asyncio.run(app.state.core._events._asks._agent.ask(_interactive_ask()))

    # The reply is the API's, and it is one call: the local-first preference found no local engine
    # and did not invent one.
    assert (answer.text, answer.provenance.adapter) == ("the api said this", "api")
    assert answer.calls == 1
    assert len(api.seen) == 1

    # Nothing was downloaded, benchmarked or recorded on the way: the stand-in would have answered
    # either call, so empty lists mean nobody asked.
    assert runtime.pulls == [], "no weights were fetched"
    assert runtime.probes == [], "no synthetic check was run"
    assert manager.installs() == (), "no install job was opened"
    assert not (tmp_path / "local-installs.json").exists(), "not even an empty job file was written"

    # The preference is not a switch and not a failure, and the counters do not pretend a choice
    # was made: they count asks *between two targets*, and here there was only one. The pass-through
    # is deliberate (``LocalRouterAgent.ask``'s no-local branch), so an API-only install reports no
    # routed ask at all rather than inflating the API's share with answers it never weighed.
    counts = manager.routing_counts()
    assert (counts.asks, counts.switched, counts.failed) == (0, 0, 0)
    assert (counts.first_api, counts.first_local) == (0, 0)

    # A comparison is not drawn either: the store the runtime owns is still empty after the ask, so
    # "no pairs" is a fact about what ran rather than an unexplained zero. It is also the proof that
    # the router found no local target to prefer (§8.3.4 cancels the comparison in both states).
    assert manager.shadow_pairs.records() == ()
    assert manager.shadow_pairs.counts().held == 0
