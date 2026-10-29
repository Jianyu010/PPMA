"""#934: an API engine is a real, checkable dispatch agent, and never a stale roster row.

#855 / ADR-0028 Amendment 2 intends every slot configured as an openai engine (the GUI's
"API engine") to be dispatchable, run as a text-only mission. So the entry keeps its checkbox,
and the write path accepts every id the view lists. The roster is derived from the engine
slots, so a slot that stops being an openai engine leaves the roster; the settings page re-reads
it after an engine change instead of offering an id the backend would reject.
"""

from pathlib import Path

import pytest

from ppma.bootstrap import _fallback_engine_from
from ppma.hyper_agent.adapters.harnesses.roster import FallbackEngine
from ppma.hyper_agent.ports.settings import DispatchCheckIn, EngineUpdate, EngineView
from tests.hyper_agent.test_dispatch_roster import _manager, _openai, _which


class _Views:
    """A manager whose only part the lookup uses is ``views()``."""

    def __init__(self, *views: EngineView) -> None:
        self._views = list(views)

    def views(self) -> list[EngineView]:
        return self._views


def test_the_fallback_engine_is_the_main_slot_or_none_at_all() -> None:
    """No ``main`` view reads like an unconfigured slot, never StopIteration (#1054 F5)."""
    assert _fallback_engine_from(_Views()) == FallbackEngine()  # type: ignore[arg-type]
    unconfigured = EngineView(slot="main", kind=None, status="not_configured")
    assert _fallback_engine_from(_Views(unconfigured)) == FallbackEngine()  # type: ignore[arg-type]
    named = _fallback_engine_from(
        _Views(  # type: ignore[arg-type]
            EngineView(slot="main", kind="openai", model="llama", status="works")
        )
    )
    assert (named.kind, named.slot, named.model) == ("openai", "main", "llama")


def test_a_cli_or_gateway_main_is_not_recorded_as_an_api_slot() -> None:
    """#773 E03: only an OpenAI-compatible main is an API slot.

    A ``main`` slot can be a CLI or the JiuwenSwarm gateway, and both answer converse asks — so
    the identity recorded for them must keep its own shape rather than claiming the API slot the
    missions layer keys on (§7: a CLI, System-1 and the A2A gateway are not dressed as an LLM API).
    """
    cli = _fallback_engine_from(
        _Views(  # type: ignore[arg-type]
            EngineView(slot="main", kind="claude-code", model="sonnet", status="works")
        )
    )
    assert (cli.kind, cli.slot, cli.model) == ("claude-code", None, "sonnet")
    gateway = _fallback_engine_from(
        _Views(  # type: ignore[arg-type]
            EngineView(
                slot="main",
                kind="jiuwenswarm-a2a",
                base_url="https://gateway.example.test",
                a2a_attested=True,
                status="works",
            )
        )
    )
    assert (gateway.kind, gateway.slot, gateway.model) == ("jiuwenswarm-a2a", "main", None)


def test_the_api_engine_is_a_checkable_dispatch_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    _openai(manager, "main")
    listed = {view.id for view in manager.dispatch_agents()}
    assert "main" in listed
    # Every id the view lists is accepted by the write path in the same snapshot.
    for agent_id in listed:
        updated = manager.set_dispatch(agent_id, DispatchCheckIn(checked_in=True))
        assert updated.id == agent_id


def test_a_slot_that_stops_being_an_api_engine_leaves_the_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    _openai(manager, "main")
    assert "main" in {view.id for view in manager.dispatch_agents()}
    # The settings page re-reads the roster on `ppma:engines-changed` (#934) precisely because
    # the id it just saw is rejected once the slot is no longer an openai engine.
    manager.update("main", EngineUpdate(kind="claude-code"))
    assert "main" not in {view.id for view in manager.dispatch_agents()}
    with pytest.raises(ValueError, match="Unknown dispatch agent"):
        manager.set_dispatch("main", DispatchCheckIn(checked_in=True))


def test_an_unknown_id_is_still_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch)
    assert manager.dispatch_agents() == []
    with pytest.raises(ValueError, match="Unknown dispatch agent"):
        manager.set_dispatch("main", DispatchCheckIn(checked_in=True))
