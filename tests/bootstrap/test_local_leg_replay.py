"""#773 §20 A01/A02/A03: the local leg has its own cassette namespace, and nothing live under it.

The router is the one piece that decides there will be a second ask, and the local engine is a real
network peer however local it is: ``127.0.0.1`` is a socket, not a recording. Replay's promise is
that an ask spends no network at all, so the *composition root* — not only a hand-wired test — has
to put the local leg behind the cassette with no engine underneath it. Before this, ``build()``
handed the router ``lambda: manager.local_agent``, a live proxy-free client, while the API leg was
wrapped: a local-first ask in replay opened a connection to the owner's own machine. The A02 tests
in ``test_router_replay.py`` were proving a composition the root did not build.

What this file pins:

* **A02, two directions over one store.** Both legs of an ask land in the same cassette, so each has
  to name itself in the key: the local answer replays to the local leg, the API's to the API, and
  neither leg is served the other's words. The recorded ``replay:<leg>`` provenance says which one
  answered, so "the winner and its purpose are right" is checked, not only the text.
* **A03, a miss stays a miss.** The local leg with no recording raises ``ReplayMiss``; the router
  does not cover it with the API, and nothing reaches the local leg at all. The evidence is the
  stand-in's own counter, not a socket error: the stand-in would answer happily if it were
  consulted, so a live leg shows up as a non-zero count. In a real build the same switch is an
  ``OSError`` — a failure the router switches on — which is exactly why this leg has to be a tape.
* **A01, the route is decided again, not replayed.** The cassette is inside each leg, so a replayed
  ask reads the switch as it stands now and looks for *that* leg's record: a take recorded on and
  replayed at 100 raises ``ReplayMiss`` for the API key and reaches no engine, while the same file
  replayed at 0 still answers ``replay:local``. The second half is what makes the first meaningful —
  the recording was there, so the miss is the route and not an empty tape.
* **A01, on both legs.** Each key is the other's key: the local leg names its provider, model,
  endpoint and policy, the API leg names the main slot's adapter, model, endpoint and policy, and an
  engine change on either side starts a new namespace (one model's answer is not another's). The
  switch is deliberately absent from both: the preference decides which leg is asked first, not what
  an engine answers.
* **R11, in both switch states.** With a System-1 model configured, an Options ask is answered by
  a real engine on whichever leg the switch asks first — the local leg on, the API main off — and
  S1 records no ask either way. The peer is named by the router, so the chain below never gets to
  dispatch the shape to the slot it belongs to.

Offline: both engines are counting stand-ins that fail the ask if replay reaches them, and the
"local" one is patched in before the manager builds it, so no client is ever asked.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.bootstrap import _local_key, _local_leg, build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.replay import (
    api_request_key,
    ask_request_key,
    local_request_key,
)
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore, ReplayMiss
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest, OptionsShape
from ppma.hyper_agent.ports.settings import (
    POLICY_VERSION,
    EngineUpdate,
    LocalAttach,
    RoutingUpdate,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from tests.bootstrap.test_wiring import _asked, _cassette, _stand_in_for
from tests.hyper_agent.test_engine_runtime import MemorySecrets

LOCAL_URL = "http://127.0.0.1:11434/v1"
LOCAL_MODEL = "qwen3:4b"
API_URL = "https://api.example.test/v1"
NOW = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)


class _Engine:
    """A stand-in leg: it answers in its own words and remembers being asked at all."""

    def __init__(self, label: str, text: str) -> None:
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
            provenance=ModelProvenance(adapter=self.label, model=self.label, at=NOW),
            usage=Usage(input_tokens=2, output_tokens=1),
        )


def _settings(path: Path, *, enabled: bool, api_model: str = "api-model") -> Path:
    """A saved install: an API main, the local model attached, and the switch where asked."""
    path.parent.mkdir(parents=True, exist_ok=True)
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model=api_model))
    manager.attach_local(
        LocalAttach(mode="external", base_url=LOCAL_URL, model=LOCAL_MODEL, enable=True)
    )
    manager.set_routing(RoutingUpdate(enabled=enabled))
    return path


def _wired(
    root: Path, *, settings: Path, cassette: Path, inference: str, reuse: bool = False
) -> Agent:
    """The composed chain ``build()`` hands the Core, which is where routing actually lives."""
    app = build(
        "default",
        agent="configured",
        data_dir=root / inference,
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings,
        inference=inference,
        cassette=cassette,
        # A second take appends to the first rather than being refused as a reuse.
        cassette_reuse=reuse,
    )
    agent: Agent = app.state.core._events._asks._agent
    return agent


def _stand_ins(monkeypatch: pytest.MonkeyPatch) -> tuple[_Engine, _Engine]:
    """An API engine and a local engine, both patched in before the manager builds either."""
    api, local = _Engine("api", "the api said this"), _Engine("local", "the local said this")
    _stand_in_for(monkeypatch, api)  # type: ignore[arg-type]
    monkeypatch.setattr(EngineManager, "_build_local", lambda self: local)
    return api, local


def test_both_legs_share_one_store_and_replay_to_their_own_side(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A02: recorded in either switch state, replayed from one file onto the right leg."""
    api, local = _stand_ins(monkeypatch)
    take = _cassette(tmp_path)
    request = _asked()

    for enabled, said, adapter in (
        (True, "the local said this", "record:local"),
        (False, "the api said this", "record:api"),
    ):
        recorded = _wired(
            tmp_path / f"took-{enabled}",
            settings=_settings(tmp_path / f"recorded-{enabled}.json", enabled=enabled),
            cassette=take,
            inference="record",
            reuse=not enabled,
        )
        answer = asyncio.run(recorded.ask(request))
        assert (answer.text, answer.provenance.adapter) == (said, adapter), (
            "each direction records its own answer, marked with the leg that gave it"
        )

    assert (len(api.seen), len(local.seen)) == (1, 1), "one live call each, while recording"

    # One file, two legs. Whichever end asks now, the tape answers from its own side, and neither
    # stand-in is reachable: in replay this chain has no engine under either wrapper.
    for enabled, said, adapter in (
        (True, "the local said this", "replay:local"),
        (False, "the api said this", "replay:api"),
    ):
        replayed = _wired(
            tmp_path / f"again-{enabled}",
            settings=_settings(tmp_path / f"replayed-{enabled}.json", enabled=enabled),
            cassette=take,
            inference="replay",
        )
        answer = asyncio.run(replayed.ask(request))
        assert (answer.text, answer.provenance.adapter) == (said, adapter), (
            "a recording belongs to the leg that made it, not to whichever leg happens to ask"
        )

    assert (len(api.seen), len(local.seen)) == (1, 1), "replay reached neither engine"


def test_a_local_leg_with_no_recording_is_a_miss_and_not_a_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A03: nothing local on the tape is a ``ReplayMiss``, not a fallback."""
    api, local = _stand_ins(monkeypatch)
    take = _cassette(tmp_path)
    request = _asked()

    # Only the API spoke while recording, so the local leg never made a record.
    recorded = _wired(
        tmp_path / "took",
        settings=_settings(tmp_path / "recorded.json", enabled=False),
        cassette=take,
        inference="record",
    )
    assert asyncio.run(recorded.ask(request)).text == "the api said this"
    assert (len(api.seen), len(local.seen)) == (1, 0)

    # The same take now prefers local, whose answer was never recorded.
    replayed = _wired(
        tmp_path / "again",
        settings=_settings(tmp_path / "preferring.json", enabled=True),
        cassette=take,
        inference="replay",
    )
    with pytest.raises(ReplayMiss):
        asyncio.run(replayed.ask(request))

    assert (len(api.seen), len(local.seen)) == (1, 0), (
        "a miss was not covered by the API, and nothing reached the local leg — this count, not a "
        "socket error, is the evidence: the stand-in answers whenever it is asked"
    )


def test_a_replay_re_decides_the_route_and_does_not_serve_the_recorded_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A01: the cassette answers the leg the router picks now, not the leg that spoke before.

    §17 (line 480) puts record/replay at the *leg*, and §17.1 keeps the existing cassette identity
    when the feature is off — so the router stays outside the recording and runs again on every
    replayed ask. This test pins that consequence in the one direction nothing covered: an answer
    recorded local-first is not served to an ask the switch now sends to the API. The miss is
    the route, and the third step proves it: the same file still holds the local answer.
    """
    api, local = _stand_ins(monkeypatch)
    take = _cassette(tmp_path)
    request = _asked()

    # Recorded local-first, so only the local leg has a record.
    recorded = _wired(
        tmp_path / "took",
        settings=_settings(tmp_path / "recorded.json", enabled=True),
        cassette=take,
        inference="record",
    )
    assert asyncio.run(recorded.ask(request)).text == "the local said this"
    assert (len(api.seen), len(local.seen)) == (0, 1)

    # The same file, asked with the switch off: the router is consulted first, so it wants
    # the API leg's record — which no run ever made.
    replayed = _wired(
        tmp_path / "again",
        settings=_settings(tmp_path / "preferring.json", enabled=False),
        cassette=take,
        inference="replay",
    )
    with pytest.raises(ReplayMiss) as missed:
        asyncio.run(replayed.ask(request))

    # The key names the leg by the name that leg calls itself, so the miss has to be the API's own.
    assert api_request_key(
        request,
        adapter=api.name,
        model="api-model",
        base_url=API_URL,
        policy_version=POLICY_VERSION,
    ) in str(missed.value), "the leg the router chose is the leg whose tape was missing"
    assert (len(api.seen), len(local.seen)) == (0, 1), (
        "a miss did not fall back to the leg that does have a record, and reached no engine"
    )

    # Back at the local end, the very same tape answers: the miss above was the route, not a gap.
    answered = _wired(
        tmp_path / "still-there",
        settings=_settings(tmp_path / "local-again.json", enabled=True),
        cassette=take,
        inference="replay",
    )
    answer = asyncio.run(answered.ask(request))
    assert (answer.text, answer.provenance.adapter) == ("the local said this", "replay:local"), (
        "the recording was there all along; only the switch changed"
    )
    assert (len(api.seen), len(local.seen)) == (0, 1), "replay reached neither engine"


def test_the_local_key_names_the_engine_and_leaves_the_switch_out() -> None:
    """A01: the leg, its endpoint, its model and the policy — never the preference."""
    request = _asked()
    base = {
        "provider": "ollama",
        "model": LOCAL_MODEL,
        "base_url": LOCAL_URL,
        "policy_version": POLICY_VERSION,
    }
    key = local_request_key(request, **base)

    assert key != ask_request_key(request), "the local leg is not the API leg's recording"
    assert local_request_key(request, **{**base, "model": "qwen3:8b"}) != key, (
        "another model's answer is another engine's, not a stale hit"
    )
    assert local_request_key(request, **{**base, "base_url": "http://127.0.0.1:11435/v1"}) != key
    assert local_request_key(request, **{**base, "policy_version": "0.0.1"}) != key, (
        "an answer recorded under older routing semantics is not one this policy would produce"
    )
    assert local_request_key(request, **base) == key, "stable for one engine and one policy"


def test_the_api_key_names_the_engine_and_leaves_the_switch_out() -> None:
    """A01: the API leg names its adapter, model, endpoint and policy, never the preference."""
    request = _asked()
    base: dict[str, str] = {
        "adapter": "openai",
        "model": "api-model",
        "base_url": API_URL,
        "policy_version": POLICY_VERSION,
    }
    key = api_request_key(request, **base)

    assert key != ask_request_key(request), (
        "the legacy key names no engine: a take from an openai main would replay to any other main"
    )
    assert key != local_request_key(
        request,
        provider="ollama",
        model=LOCAL_MODEL,
        base_url=LOCAL_URL,
        policy_version=POLICY_VERSION,
    ), "the two legs are two recordings"
    assert api_request_key(request, **{**base, "adapter": "claude-code"}) != key, (
        "a claude-code main's words are not an openai main's answer"
    )
    assert api_request_key(request, **{**base, "model": "another-model"}) != key
    assert api_request_key(request, **{**base, "base_url": "https://other.example.test/v1"}) != key
    assert api_request_key(request, **{**base, "policy_version": "0.0.1"}) != key
    assert api_request_key(request, **base) == key, "stable for one engine and one policy"


def test_an_api_take_names_the_main_engine_so_another_main_cannot_play_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A01: the same prompt on another main is a miss, not the first main's words."""
    api, local = _stand_ins(monkeypatch)
    take = _cassette(tmp_path)
    request = _asked()

    recorded = _wired(
        tmp_path / "took",
        settings=_settings(tmp_path / "recorded.json", enabled=False),
        cassette=take,
        inference="record",
    )
    assert asyncio.run(recorded.ask(request)).text == "the api said this"

    # The owner re-points the main slot at another model: same adapter, same endpoint, new engine.
    repointed = _wired(
        tmp_path / "repointed-ask",
        settings=_settings(tmp_path / "repointed.json", enabled=False, api_model="another-model"),
        cassette=take,
        inference="replay",
    )
    with pytest.raises(ReplayMiss):
        asyncio.run(repointed.ask(request))

    # The recording is still the first engine's, so the binding that made it still replays it.
    again = _wired(
        tmp_path / "again",
        settings=_settings(tmp_path / "same.json", enabled=False),
        cassette=take,
        inference="replay",
    )
    assert asyncio.run(again.ask(request)).provenance.adapter == "replay:api"
    assert (len(api.seen), len(local.seen)) == (1, 0), "no replay reached an engine"


def test_the_leg_is_none_until_an_engine_is_attached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A01 (§8.1): with nothing attached the router's no-local branch is unchanged."""
    local = _Engine("local", "the local said this")
    monkeypatch.setattr(EngineManager, "_build_local", lambda self: local)
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    take = CassetteStore.open(_cassette(tmp_path), mode="replay")

    assert _local_leg(manager, take, "replay")() is None, "nothing bound, nothing to wrap"
    assert _local_leg(manager, None, "live")() is None, "and live is not a cassette question"

    manager.attach_local(LocalAttach(mode="external", base_url=LOCAL_URL, model=LOCAL_MODEL))
    assert _local_leg(manager, take, "replay")() is not None
    assert _local_leg(manager, None, "live")() is not None, "live hands back the engine itself"


def test_re_pointing_the_engine_starts_a_new_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A01: the key is read when the leg is asked, so a moved binding is a moved identity."""
    local = _Engine("local", "the local said this")
    monkeypatch.setattr(EngineManager, "_build_local", lambda self: local)
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    manager.attach_local(LocalAttach(mode="external", base_url=LOCAL_URL, model=LOCAL_MODEL))
    first = _local_key(manager.routing())(_asked())

    manager.attach_local(
        LocalAttach(mode="external", base_url="http://127.0.0.1:11435/v1", model=LOCAL_MODEL)
    )
    assert _local_key(manager.routing())(_asked()) != first, "another endpoint is another engine"


def _per_slot(monkeypatch: pytest.MonkeyPatch, engines: dict[str, _Engine]) -> None:
    """Each slot builds the engine saved for its model, so main and S1 can be told apart."""
    monkeypatch.setattr(
        EngineManager, "_build", lambda self, value, secret: engines.get(value.get("model") or "")
    )


def _options_asked() -> AskRequest:
    """The System-1 shape: exactly one of two options, the ask the runtime sends to S1."""
    return replace(_asked(), shape=OptionsShape(options=("Paris", "Lyon")))


def test_an_options_ask_with_routing_on_answers_from_main_not_s1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R11: two peers, two bindings, and no Options-to-S1 hop while the feature is on."""
    api, s1 = _Engine("api", "the api said this"), _Engine("s1", "the s1 said this")
    _per_slot(monkeypatch, {"api-model": api, "s1-model": s1})
    take = _cassette(tmp_path)
    request = _options_asked()
    settings = _settings(tmp_path / "engines.json", enabled=False)
    # The install the case is about: an Options shape and an S1 model both exist.
    EngineManager(path=settings, secrets=MemorySecrets()).update(
        "system1", EngineUpdate(kind="openai", base_url=API_URL, model="s1-model")
    )

    recorded = _wired(tmp_path / "took", settings=settings, cassette=take, inference="record")
    answer = asyncio.run(recorded.ask(request))
    assert (answer.text, answer.provenance.adapter) == ("the api said this", "record:api")
    assert not s1.seen, "an Options shape does not reach S1 while local routing is on"
    assert len(api.seen) == 1

    # The API leg's key did not move with this: the same take replays the same answer, and
    # neither engine is reachable, so the recording still belongs to the API peer (A02).
    replayed = _wired(tmp_path / "again", settings=settings, cassette=take, inference="replay")
    assert asyncio.run(replayed.ask(request)).provenance.adapter == "replay:api"
    assert (len(api.seen), len(s1.seen)) == (1, 0), "replay reached neither engine"


def test_an_options_ask_at_the_local_end_still_avoids_the_s1_hop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R11: the local-first state does not hop to S1 either — the local leg answers."""
    api, s1 = _Engine("api", "the api said this"), _Engine("s1", "the s1 said this")
    local = _Engine("local", "the local said this")
    # Both slot builds and the local build are stand-ins, so a hop to either is visible as a count.
    _per_slot(monkeypatch, {"api-model": api, "s1-model": s1})
    monkeypatch.setattr(EngineManager, "_build_local", lambda self: local)
    take = _cassette(tmp_path)
    request = _options_asked()
    settings = _settings(tmp_path / "engines.json", enabled=True)
    EngineManager(path=settings, secrets=MemorySecrets()).update(
        "system1", EngineUpdate(kind="openai", base_url=API_URL, model="s1-model")
    )

    recorded = _wired(tmp_path / "took", settings=settings, cassette=take, inference="record")
    answer = asyncio.run(recorded.ask(request))
    assert (answer.text, answer.provenance.adapter) == ("the local said this", "record:local")
    assert not s1.seen, "the local-first state does not reach S1 either"
    assert (len(api.seen), len(local.seen)) == (0, 1), (
        "the local leg took the Options ask: preferring local does not mean asking both engines"
    )

    # Same take, same binding: the local leg's own recording answers, and no engine is reachable.
    replayed = _wired(tmp_path / "again", settings=settings, cassette=take, inference="replay")
    answer = asyncio.run(replayed.ask(request))
    assert (answer.text, answer.provenance.adapter) == ("the local said this", "replay:local")
    assert (len(api.seen), len(s1.seen), len(local.seen)) == (0, 0, 1), "replay reached no engine"
