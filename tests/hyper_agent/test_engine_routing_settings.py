"""#773 D0: the routing preference, the one local engine and the migration boundary.

Offline: the manager builds ``ReplyAgent`` stand-ins for the API slot, and the local engine's
transport is checked rather than called. The probe tests below do open one loopback socket each,
to a server this file starts itself — that is what proves which path PPMA asks for, and no
provider, key or outbound connection is involved.

The §20 cases this file carries by name, and what each one is held to here:

- D02 — reading what this machine could install is a read only: it inspects the machine and filters
  the reviewed catalog, leaves the local engine unbound and routing off, and marks every answer
  no-store so a second read is a fresh reading of the machine rather than the last one handed back.
- D09 — one click is one job: the same idempotency key answers the job it already opened, a second
  install is refused while one is still walking so only one download runs at a time, and a stale
  reading is refused before any bytes are pulled instead of silently re-choosing a model.
- E06 — a restart restores what was saved instead of deciding it again: the preference dial, the
  chosen candidate and the local engine come back in the form they were left (none, a managed
  runtime this PPMA started, or an external service it only attached to), a runtime it did not start
  is never adopted or restarted, a malformed section falls back to off rather than failing the
  server, and a finished install reads back as the same job so the same click cannot install twice.
- D10 — the record, not the process, is what a later click is answered from: one click walks the
  route and the runner to a finished job, and a server opened over the same data directory after
  that answers the same click with the same job instead of downloading the model again, then still
  attaches it.
"""

import asyncio
import contextlib
import json
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ppma.api.engine_settings import router_for
from ppma.bootstrap import _engine_ready
from ppma.bootstrap import engine_runtime as engine_module
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.ollama_client import OllamaClient
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.local.catalog import CATALOG
from ppma.hyper_agent.ports.ask import AskAnswer, AskBudget, AskRequest, TextShape
from ppma.hyper_agent.ports.errors import NotClearedError
from ppma.hyper_agent.ports.local_benchmark import Measurement, SyntheticAsk, SyntheticCheck
from ppma.hyper_agent.ports.local_install import (
    CandidateList,
    HardwareSnapshot,
    InstallJob,
    InstallPhase,
    InstallRequest,
    InstallStart,
)
from ppma.hyper_agent.ports.local_process import ProcessHandle
from ppma.hyper_agent.ports.local_runtime import LocalRuntimeError, PulledModel, PullProgress
from ppma.hyper_agent.ports.settings import (
    POLICY_VERSION,
    DispatchCheckIn,
    EngineUpdate,
    LocalAttach,
    LocalSelectionUpdate,
    RoutingSettings,
    RoutingUpdate,
    TrustUpdate,
)
from ppma.hyper_agent.ports.trust import SENSITIVE
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.runtime.local_benchmark import plan
from ppma.runtime.local_install import InstallJobs
from tests.hyper_agent.test_engine_runtime import MemorySecrets, ReplyAgent

API_URL = EngineUpdate(kind="openai", base_url="https://api.example.test/v1", model="api-model")
LOCAL_URL = "http://127.0.0.1:11434/v1"


def _manager(path: Path, monkeypatch: pytest.MonkeyPatch, **kwargs: object) -> EngineManager:
    monkeypatch.setattr(
        EngineManager,
        "_build",
        lambda self, value, secret: (
            ReplyAgent(value.get("model") or value["kind"]) if value["kind"] else None
        ),
    )
    return EngineManager(path=path, secrets=MemorySecrets(), **kwargs)  # type: ignore[arg-type]


def _attach(**overrides: object) -> LocalAttach:
    payload: dict[str, object] = {
        "mode": "external",
        "base_url": LOCAL_URL,
        "model": "qwen3:4b",
    }
    payload.update(overrides)
    return LocalAttach.model_validate(payload)


# --- the shipped default is off, and an API-only install still works ----------------------


def test_a_fresh_install_ships_switching_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E09: the first slice is default-off: no local model, no routing, nothing to install first."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    view = manager.routing()
    assert view.settings.enabled is False
    assert view.settings.policy_version == POLICY_VERSION
    assert view.settings.interactive_deadline_seconds == 120.0
    assert view.settings.max_target_switches == 1
    assert view.settings.shadow.enabled is False
    assert view.local.deployment_mode == "none"
    assert view.local.status == "not_installed"
    assert view.local.base_url is None
    assert view.local.model is None
    assert view.local.trust == "local"
    assert view.api_ready is False
    assert view.migration_required is False


def test_an_api_only_install_is_ready_without_any_local_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E09/I07: a local model is optional — the API slot alone makes routing usable (§9).

    I07 is the clean-machine case: nothing was ever installed, no job exists, and the settings page
    still answers with a usable view rather than an error or a demand to install something.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", API_URL)
    view = manager.routing()
    assert view.api_ready is True
    assert view.local.status == "not_installed"


def test_a_cli_main_reads_as_ready_without_claiming_an_http_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E03: ``api_ready`` names a configured main target, never an HTTP LLM API (§9).

    The flag keeps the older vocabulary of a slot that was always an API. A main slot may now be
    an OpenAI-compatible endpoint, a CLI or the JiuwenSwarm gateway, and all of them answer a
    converse ask, so what the flag answers is "a main target exists" — the question the GUI's
    "no engine is configured" message asks — and not "a peer speaks HTTP". The docstrings at the
    flag and at ``_engine_ready`` say so; this pins it, including the half that keeps the local
    model out of the API role: the flag may only read a ``main`` slot, and the readiness check
    accepts the local engine separately, so a working local model cannot stand in as this peer.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", EngineUpdate(kind="codex"))
    cli = manager.routing()
    assert cli.api_ready is True, "a CLI main is a configured main target"
    assert cli.local.status == "not_installed", "the local engine had nothing to do with it"

    # One `main` slot answers, whichever kind it is, and that is the whole of the flag's meaning:
    # the same install also satisfies the readiness check the GUI's light reads.
    assert _engine_ready(manager) is True

    # The local engine alone never makes the flag true: `Kind` has no local member, so a working
    # local model with no main slot is ready without being an API peer.
    local_only = _manager(tmp_path / "local-only.json", monkeypatch)
    local_only.attach_local(_attach())
    assert local_only.routing().local.status != "not_installed"
    assert local_only.routing().api_ready is False, "the local model is not the API peer"
    # §8.2: attaching is the owner opting in, so a working local model counts on its own.
    assert local_only.routing().settings.enabled is True
    assert _engine_ready(local_only) is True
    local_only.set_routing(RoutingUpdate(enabled=False))
    assert _engine_ready(local_only) is False, "an API-only install may not use the local model"


def test_a_local_engine_the_main_slot_already_names_is_not_a_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E05: one endpoint and model filling both roles is one target, not two (§7).

    §7: "the two roles must not pass the same endpoint/model off as independent backups." The view
    says so, so the settings page can stop promising a fallback that is the same server.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", EngineUpdate(kind="openai", base_url=LOCAL_URL, model="qwen3:4b"))
    manager.attach_local(_attach())
    view = manager.routing()
    assert view.shared_engine is True


def test_a_file_spelling_the_same_engine_differently_is_still_one_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E05: a saved file that pads the model or keeps a trailing slash is still one engine.

    Both boxes are typed into separately and both are read back from a file a person may have
    edited, so the comparison is the owner's ("the same address, the same model"), not a
    byte-for-byte one. The write path stores the canonical spelling already; this is what makes a
    file someone else wrote harmless.
    """
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.update("main", EngineUpdate(kind="openai", base_url=LOCAL_URL, model="qwen3:4b"))
    manager.attach_local(_attach())
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved["slots"]["main"]["base_url"] = f"{LOCAL_URL}/  "
    saved["slots"]["main"]["model"] = "  qwen3:4b "
    path.write_text(json.dumps(saved), encoding="utf-8")
    assert _manager(path, monkeypatch).routing().shared_engine is True


def test_a_local_engine_on_another_endpoint_is_a_real_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E05: the ordinary case — a cloud API and a loopback model are two targets.

    Without this, a view that always said "shared" would pass the test above while making the
    honest install look degenerate.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", API_URL)
    manager.attach_local(_attach())
    assert manager.routing().shared_engine is False


def test_the_same_endpoint_with_another_model_is_another_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E05: one server can host two models, and then the two roles really are different targets."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", EngineUpdate(kind="openai", base_url=LOCAL_URL, model="qwen3:32b"))
    manager.attach_local(_attach(model="qwen3:4b"))
    assert manager.routing().shared_engine is False


def test_a_local_root_and_a_main_v1_mount_are_the_same_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E05/#2022: Ollama's root and the ``/v1`` mount one segment down are one server.

    The local binding is naturally recorded at the daemon's root while an ``openai`` main slot names
    the OpenAI-shaped mount of the same daemon. Comparing the stored spellings reported two targets
    and promised a fallback that was the same server, which is the overlap E05 exists to warn about.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", EngineUpdate(kind="openai", base_url=LOCAL_URL, model="qwen3:4b"))
    manager.attach_local(_attach(base_url="http://127.0.0.1:11434"))
    assert manager.routing().shared_engine is True


def test_the_gateway_answering_at_the_same_url_is_not_this_local_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E05: only an ``openai`` main is this engine; a JiuwenSwarm gateway is a different thing.

    §7 keeps the API role on ``kind=openai`` and says the gateway does not pretend to be an LLM
    API, so matching its URL would accuse an honest install of sharing an engine it never shared.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update(
        "main",
        EngineUpdate(
            kind="jiuwenswarm-a2a",
            base_url=LOCAL_URL,
            model="qwen3:4b",
            a2a_attested=True,
            allow_insecure_http=True,
        ),
    )
    manager.attach_local(_attach())
    assert manager.routing().shared_engine is False


def test_an_install_with_no_local_model_shares_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E05: with no local binding there is no second role, so there is nothing to deduplicate."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", EngineUpdate(kind="openai", base_url=LOCAL_URL, model="qwen3:4b"))
    assert manager.routing().shared_engine is False


def test_a_file_from_before_the_feature_loads_as_off_without_a_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E01: a pre-#773 file names no routing or local section, so nothing is reinterpreted."""
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps({"version": 1, "slots": {"main": {"kind": None}, "system1": {"kind": None}}}),
        encoding="utf-8",
    )
    manager = _manager(path, monkeypatch)
    view = manager.routing()
    assert view.settings == RoutingSettings()
    assert view.migration_required is False
    assert view.legacy_policy_version is None


# --- the switch is a preference, never a clearance -----------------------------------------


def test_the_switch_is_accepted_and_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.3.1: on is local-first, off is pure API, and the value survives a restart."""
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    assert manager.set_routing(RoutingUpdate(enabled=True)).settings.enabled is True
    assert json.loads(path.read_text(encoding="utf-8"))["routing"]["enabled"] is True
    assert manager.set_routing(RoutingUpdate(enabled=False)).settings.enabled is False
    reloaded = _manager(path, monkeypatch)
    assert reloaded.routing().settings.enabled is False


def test_the_switch_never_touches_a_slots_clearance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0033: the preference says which engine is tried first, not what either may see."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", API_URL)
    before = manager.views()
    manager.set_routing(RoutingUpdate(enabled=True))
    assert manager.views() == before


def test_saving_the_switch_leaves_every_other_saved_block_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§20 Q12: one file holds the slots, the roster, the remembered choices, the pins and the
    local engine, and the switch's save rewrites all of it.

    So everything except the preference has to come back unchanged: a save that rebuilt one of
    those blocks from a stale copy would drop a pin, a remembered choice or a binding the owner
    never touched, which is exactly how a preference would start changing what the Core does.
    """
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.update("main", API_URL)
    manager.set_trust("main", TrustUpdate(trust="approved-cloud", cleared=["health"]))
    manager.attach_local(_attach())
    # A keyed slot, not a CLI kind: the roster lists a CLI only when its executable is
    # installed, so checking in ``claude-code`` would pass on a developer machine and fail on a
    # runner without that CLI. ``main`` is in the roster by configuration.
    assert "main" in {view.id for view in manager.dispatch_agents()}
    manager.set_dispatch("main", DispatchCheckIn(checked_in=True))

    before = json.loads(path.read_text(encoding="utf-8"))
    # Non-vacuous: every block has to be there before "left alone" means anything.
    for block in ("slots", "dispatch", "remembered", "pins"):
        assert before[block], f"{block} is empty, so leaving it alone would prove nothing"
    assert before["local"]["binding"], "the binding has to be there to be left alone"

    manager.set_routing(RoutingUpdate(enabled=True))

    after = json.loads(path.read_text(encoding="utf-8"))
    for block in ("slots", "dispatch", "remembered", "pins", "local"):
        assert after[block] == before[block], f"the switch's save rewrote {block}"
    moved = {
        key
        for key in set(after["routing"]) | set(before["routing"])
        if after["routing"].get(key) != before["routing"].get(key)
    }
    assert moved <= {"enabled", "policy_version"}, moved
    assert after["routing"]["enabled"] is True


@pytest.mark.parametrize(
    "field",
    [{"strictness": 0}, {"strictness": 50}, {"strictness": 100}, {"shadow": {"enabled": True}}],
)
def test_a_save_cannot_ask_for_the_removed_dial_or_comparison(field: dict[str, object]) -> None:
    """§8.3.1/§8.3.4: neither a middle tier nor a shadow rate is a thing a client can still set.

    Both were part of the graded preference v4 replaced. ``extra="forbid"`` is what makes the
    removal real: an old client that keeps sending ``strictness`` is refused, not silently mapped
    to one of the two ends, so no caller can put the grade back behind the owner's back.
    """
    with pytest.raises(ValidationError):
        RoutingUpdate.model_validate(field)


@pytest.mark.parametrize("value", [0.0, -1.0, 120.5, 121.0])
def test_the_interactive_bound_accepts_at_most_120_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: float
) -> None:
    """The owner-confirmed bound cannot exceed 120 seconds from acceptance (ADR-0052)."""
    with pytest.raises(ValidationError):
        RoutingUpdate(interactive_deadline_seconds=value)


def test_the_bound_is_saved_and_survives_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.set_routing(RoutingUpdate(interactive_deadline_seconds=20.0, enabled=True))
    reloaded = _manager(path, monkeypatch)
    view = reloaded.routing()
    assert view.settings.interactive_deadline_seconds == 20.0
    assert view.settings.enabled is True


@pytest.mark.parametrize("value", [2, -1, 1.0, True])
def test_more_than_one_target_switch_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    """At most one switch per request: two would be a loop (§11.1)."""
    with pytest.raises(ValidationError):
        RoutingUpdate(max_target_switches=value)


# --- an older feature configuration is shown, never reinterpreted --------------------------


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        # §8.3.2: the old rightmost end meant "API only", so it becomes off.
        ({"enabled": True, "strictness": 100}, False),
        # …and the leftmost end meant "local first", so it becomes on.
        ({"enabled": True, "strictness": 0}, True),
        # The middle tiers were a graded preference; any of them allowed local answers, so on.
        ({"enabled": True, "strictness": 50}, True),
        ({"enabled": True, "strictness": 1}, True),
        ({"enabled": True, "strictness": 99}, True),
        # The feature being switched off outranks any position that is also saved.
        ({"enabled": False, "strictness": 0}, False),
        # An old config with no position at all cannot be read as an opt-in.
        ({"enabled": True}, False),
    ],
)
def test_an_older_policy_version_is_migrated_by_the_handoffs_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: dict[str, object], expected: bool
) -> None:
    """§8.3.2: the saved switch wins; otherwise the old dial maps to one of the two states.

    The old ends were not the same promise as the switch — the rightmost one meant "no local
    inference" and the middle tiers meant "local may answer" — so the mapping is by intent, not by
    copying the old ``enabled`` flag through.
    """
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "routing": {"policy_version": "strict-two-end-v0", **saved},
            }
        ),
        encoding="utf-8",
    )
    view = _manager(path, monkeypatch).routing()
    assert view.migration_required is True
    assert view.legacy_policy_version == "strict-two-end-v0"
    assert view.settings.enabled is expected


def test_a_newer_policy_version_is_treated_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unknown version cannot be interpreted either, so it is shown, not guessed at."""
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "routing": {"enabled": True, "policy_version": "dual-fallback-v9"},
            }
        ),
        encoding="utf-8",
    )
    view = _manager(path, monkeypatch).routing()
    assert (view.migration_required, view.settings.enabled) == (True, False)


def test_a_saved_comparison_is_read_as_off_even_at_todays_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SW13/§8.3.4: an old file's saved comparison stops, by being read.

    The cancelled feature has two halves and this is the data half: a file that still says "shadow
    on, sample half the asks" - written at today's policy version, so the migration table does not
    see it - is read with the comparison off and with the owner's own switch untouched. Deleting
    the UI alone would leave a file that can turn the comparison back on (§8.3.2: "do not hide the
    slider and keep the middle tiers in the background"), and a save rewrites the block off, so the
    old value does not outlive the first visit to the page.
    """
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "routing": {
                    "enabled": True,
                    "policy_version": POLICY_VERSION,
                    "shadow": {"enabled": True, "steady_sample_rate": 0.5},
                },
            }
        ),
        encoding="utf-8",
    )
    view = _manager(path, monkeypatch).routing()
    assert view.settings.enabled is True, "the switch the owner has today is what is left standing"
    assert view.settings.shadow.enabled is False, "the cancelled comparison cannot be switched on"

    # A save that really changes something, so the file is rewritten at all: a save equal to what is
    # already there writes nothing (`set_routing` persists only a changed settings object), and this
    # test would then be reading the file it started with.
    _manager(path, monkeypatch).set_routing(RoutingUpdate(interactive_deadline_seconds=60.0))
    on_disk = json.loads(path.read_text(encoding="utf-8"))["routing"]
    assert on_disk["shadow"]["enabled"] is False, (
        "the save writes the comparison off, not around it"
    )


def test_saving_under_this_build_resolves_the_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "routing": {
                    "enabled": True,
                    "policy_version": "strict-two-end-v0",
                    "strictness": 0,
                },
            }
        ),
        encoding="utf-8",
    )
    manager = _manager(path, monkeypatch)
    view = manager.set_routing(RoutingUpdate(enabled=True))
    assert (view.migration_required, view.legacy_policy_version) == (False, None)
    assert view.settings.enabled is True
    saved = json.loads(path.read_text(encoding="utf-8"))["routing"]
    assert saved["policy_version"] == POLICY_VERSION
    assert _manager(path, monkeypatch).routing().migration_required is False


# --- a malformed section is dropped, and the engines still work ---------------------------


@pytest.mark.parametrize(
    "section",
    [
        {"enabled": "yes"},
        {"strictness": 500},
        {"unknown_key": 1},
        {"shadow": {"steady_sample_rate": 2.0}},
        ["not", "a", "mapping"],
    ],
)
def test_a_malformed_routing_section_is_ignored_not_fatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: object
) -> None:
    """A preference nobody can read leaves the engine slots working, with switching off."""
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {
                        "kind": "openai",
                        "base_url": "https://api.example.test/v1",
                        "model": "api-model",
                    },
                    "system1": {"kind": None},
                },
                "routing": section,
            }
        ),
        encoding="utf-8",
    )
    manager = _manager(path, monkeypatch)
    view = manager.routing()
    assert view.settings == RoutingSettings()
    assert view.api_ready is True, "the main slot still loaded"
    assert manager.views()[0].status != "failing"


@pytest.mark.parametrize(
    "section",
    [
        {"deployment_mode": "somewhere"},
        {"deployment_mode": "external"},
        {"deployment_mode": "external", "binding": {"base_url": "http://10.0.0.5:11434/v1"}},
        {"deployment_mode": "external", "binding": {"base_url": LOCAL_URL, "model": ""}},
    ],
)
def test_a_malformed_local_section_is_ignored_not_fatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: dict[str, object]
) -> None:
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "local": section,
            }
        ),
        encoding="utf-8",
    )
    manager = _manager(path, monkeypatch)
    assert manager.routing().local.deployment_mode == "none"
    assert manager.local_agent is None


# --- binding a local engine the owner already runs ----------------------------------------


def test_attaching_a_local_service_records_and_builds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.2: an existing service is connected, not downloaded; the local engine is behind trust."""
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    view = manager.attach_local(_attach())
    assert view.settings.enabled is True, "an explicit attach is the owner opting in"
    assert view.local.deployment_mode == "external"
    assert (view.local.base_url, view.local.model, view.local.provider) == (
        LOCAL_URL,
        "qwen3:4b",
        "ollama",
    )
    assert view.local.status == "untested"
    assert view.local.trust == "local"
    assert view.local.cleared == ["financial", "health", "personal"]
    assert isinstance(manager.local_agent, ClearedAgent)
    saved = json.loads(path.read_text(encoding="utf-8"))["local"]
    assert saved["binding"] == {
        "provider": "ollama",
        "base_url": LOCAL_URL,
        "model": "qwen3:4b",
    }
    serialized = json.dumps(saved)
    assert "key" not in serialized
    assert "api_key" not in serialized


def test_the_local_binding_survives_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    _manager(path, monkeypatch).attach_local(_attach())
    reloaded = _manager(path, monkeypatch)
    view = reloaded.routing()
    assert view.local.deployment_mode == "external"
    assert view.local.model == "qwen3:4b"
    assert view.settings.enabled is True
    assert reloaded.local_agent is not None


def test_attaching_without_enabling_keeps_switching_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    view = manager.attach_local(_attach(enable=False))
    assert view.settings.enabled is False
    assert manager.local_agent is not None, "the binding exists; only the switch is off"


@pytest.mark.parametrize(
    "overrides",
    [
        {"base_url": "http://localhost:11434/v1"},
        {"base_url": "http://10.0.0.5:11434/v1"},
        {"base_url": "http://127.0.0.1:11434/v1?x=1"},
        {"base_url": "http://user:pass@127.0.0.1:11434/v1"},
        {"base_url": "file:///tmp/model"},
        {"model": "   "},
        {"mode": "none"},
        {"provider": "  "},
    ],
)
def test_an_unusable_local_binding_is_refused_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, object]
) -> None:
    """A non-loopback or half-set engine is refused before the file is touched (§14.4)."""
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    with pytest.raises(ValueError, match=r"local|loopback|provider|model"):
        manager.attach_local(_attach(**overrides))
    assert not path.exists()
    assert manager.routing().local.deployment_mode == "none"
    assert manager.local_agent is None


def test_a_loopback_tls_endpoint_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    view = manager.attach_local(_attach(base_url="https://[::1]:8443/v1/"))
    assert view.local.base_url == "https://[::1]:8443/v1"


@pytest.mark.anyio
async def test_detaching_forgets_the_binding_and_switches_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.attach_local(_attach())
    view = await manager.detach_local()
    assert view.settings.enabled is False
    assert view.local.deployment_mode == "none"
    assert view.local.base_url is None
    assert view.local.model is None
    assert view.local.status == "not_installed"
    assert manager.local_agent is None
    saved = json.loads(path.read_text(encoding="utf-8"))["local"]
    assert saved["binding"] is None
    assert saved["deployment_mode"] == "none"
    assert _manager(path, monkeypatch).local_agent is None


def test_local_is_not_a_third_slot_and_joins_no_dispatch_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local is a separate binding: it is never a slot, never a keyed engine, never a worker."""
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.attach_local(_attach())
    assert [view.slot for view in manager.views()] == ["main", "system1"]
    assert all("local" not in json.dumps(view.model_dump()) for view in manager.views())
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert set(saved["slots"]) == {"main", "system1"}


# --- the probe never generates ------------------------------------------------------------


def test_a_probe_reports_works_only_when_the_model_is_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []

    def probe(base_url: str, model: str) -> tuple[bool, str | None]:
        calls.append((base_url, model))
        return True, None

    monkeypatch.setattr("ppma.bootstrap.engine_runtime._local_probe", probe)
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach())
    view = asyncio.run(manager.probe_local())
    assert calls == [(LOCAL_URL, "qwen3:4b")]
    assert (view.status, view.detail) == ("works", None)


def test_a_failing_probe_keeps_the_binding_and_explains_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "ppma.bootstrap.engine_runtime._local_probe",
        lambda base_url, model: (False, "The local engine did not answer on its endpoint"),
    )
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach())
    view = asyncio.run(manager.probe_local())
    assert view.status == "failing"
    assert view.detail == "The local engine did not answer on its endpoint"
    assert view.model == "qwen3:4b", "a failed probe never forgets the owner's binding"


def test_a_probe_that_finishes_after_a_rebind_says_nothing_about_the_new_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E08: a hot switch of the binding must not inherit the old engine's health."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach())

    def probe(base_url: str, model: str) -> tuple[bool, str | None]:
        # The owner attaches a different engine while this socket is still open, so the answer
        # below is about the engine that is no longer bound.
        manager.attach_local(_attach(base_url="http://127.0.0.1:11500/v1", model="qwen3:8b"))
        return True, None

    monkeypatch.setattr("ppma.bootstrap.engine_runtime._local_probe", probe)
    view = asyncio.run(manager.probe_local())
    assert view.model == "qwen3:8b"
    assert view.status == "untested", "the old engine's health says nothing about this one"
    assert view.detail is None


def test_probing_with_no_binding_answers_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def probe(base_url: str, model: str) -> tuple[bool, str | None]:
        raise AssertionError("no probe may run without a binding")

    monkeypatch.setattr("ppma.bootstrap.engine_runtime._local_probe", probe)
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    assert asyncio.run(manager.probe_local()).status == "not_installed"


# --- the endpoint spelling the runtime actually serves --------------------------------------


@contextlib.contextmanager
def _endpoint(routes: dict[str, tuple[int, bytes]]) -> Iterator[tuple[str, list[str]]]:
    """A loopback server answering only ``routes``, standing in for a local runtime.

    It is what a real daemon looks like to the probe: ``/v1/models`` answers, the daemon's own
    root does not. Every path asked for is recorded, so a test can assert which address PPMA
    chose instead of only what it concluded.
    """
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        """Answer the mapped paths; 404 everything else, as an unhelpful neighbour would."""

        def do_GET(self) -> None:
            """Answer this path as mapped, recording that it was asked for."""
            seen.append(self.path)
            status, payload = routes.get(self.path, (404, b"404 page not found"))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt: str, *args: object) -> None:
            """Keep one request from printing a line into the test output."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


LISTED = b'{"object":"list","data":[{"id":"qwen3:4b"}]}'


def test_the_probe_reads_a_bare_daemon_root_at_its_protocol_segment() -> None:
    """A pasted Ollama root serves no ``/models``; PPMA asks the path that root mounts (§8.4).

    Measured on a real daemon: ``GET /models`` answers 404 while ``GET /v1/models`` lists the
    models, so this is the difference between a working local engine and one that always fails.
    """
    with _endpoint({"/v1/models": (200, LISTED)}) as (url, seen):
        assert engine_module._local_probe(url, "qwen3:4b") == (True, None)
    assert seen == ["/v1/models"]


def test_a_url_that_already_names_a_path_is_not_rewritten() -> None:
    """The spelling that already works — what the shipped default saves — is left alone."""
    with _endpoint({"/v1/models": (200, LISTED)}) as (url, seen):
        assert engine_module._local_probe(url + "/v1", "qwen3:4b") == (True, None)
    assert seen == ["/v1/models"]


@pytest.mark.parametrize(
    ("saved", "asked"),
    [
        ("http://127.0.0.1:11434", "http://127.0.0.1:11434/v1"),
        ("http://127.0.0.1:11434/", "http://127.0.0.1:11434/v1"),
        ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1"),
        ("http://127.0.0.1:8080/gateway", "http://127.0.0.1:8080/gateway"),
        ("http://[::1]:11434", "http://[::1]:11434/v1"),
    ],
)
def test_a_bare_endpoint_gains_only_the_protocol_segment(saved: str, asked: str) -> None:
    """One rule for both the probe and the routed client, so they cannot drift apart."""
    assert engine_module._local_client_url(saved) == asked


def test_another_service_on_the_port_is_reported_not_killed() -> None:
    """§8.5/D11: an occupied port is identified by what it answers, and nothing is stopped."""
    with _endpoint({}) as (url, seen):
        ready, detail = engine_module._local_probe(url, "qwen3:4b")
    assert ready is False
    assert detail == f"{url}/v1 answered HTTP 404, not a model list"
    assert seen == ["/v1/models"], "a refusal is an answer: the port is spoken to, not restarted"


def test_a_body_that_is_not_a_model_list_is_named_as_such() -> None:
    """A web page on the port is not a runtime, and saying so is what lets the owner look."""
    with _endpoint({"/v1/models": (200, b"<html>not a model server</html>")}) as (url, _seen):
        ready, detail = engine_module._local_probe(url, "qwen3:4b")
    assert ready is False
    assert detail == f"Something answered at {url}/v1, but not a local model runtime"


def test_a_runtime_without_the_model_says_which_model_is_missing() -> None:
    listed = b'{"object":"list","data":[{"id":"llama3.2:3b"}]}'
    with _endpoint({"/v1/models": (200, listed)}) as (url, _seen):
        ready, detail = engine_module._local_probe(url, "qwen3:4b")
    assert ready is False
    assert detail == f"The local engine at {url}/v1 does not list qwen3:4b"


def test_a_closed_port_says_nothing_answered() -> None:
    """The one case where "nothing is there" is the truth, and it names the address too."""
    with _endpoint({}) as (url, _seen):
        pass
    ready, detail = engine_module._local_probe(url, "qwen3:4b")
    assert ready is False
    assert detail == f"Nothing answered at {url}/v1"


def test_the_routed_leg_speaks_the_same_segment_as_the_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The binding keeps the owner's spelling; the client is built on the mounted path (§8.4)."""
    real = OllamaClient
    built: list[str] = []

    def spy(**kwargs: Any) -> Any:
        native = real(**kwargs)
        built.append(native._url)
        return native

    monkeypatch.setattr(engine_module, "OllamaClient", spy)
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(base_url="http://127.0.0.1:11434"))
    saved = json.loads((tmp_path / "engines.json").read_text(encoding="utf-8"))
    assert built == ["http://127.0.0.1:11434/api/chat"]
    assert saved["local"]["binding"]["base_url"] == "http://127.0.0.1:11434"


# --- the loopback transport -----------------------------------------------------------------


def test_the_local_client_never_uses_a_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """§12: a proxy must not receive a prompt bound for 127.0.0.1."""
    from ppma.hyper_agent.adapters.agents import llm_client

    class _Stop(Exception):
        """The opener was built; the transport opened no socket."""

    seen: list[list[object]] = []

    def build(*handlers: object) -> object:
        seen.append(list(handlers))
        raise _Stop

    monkeypatch.setattr(urllib.request, "build_opener", build)
    with pytest.raises(_Stop):
        llm_client.post_json_direct("http://127.0.0.1:11434/v1/chat/completions", {}, {}, 1.0)
    assert any(isinstance(handler, urllib.request.ProxyHandler) for handler in seen[-1]), (
        "the direct transport installs an empty proxy map"
    )
    assert any(isinstance(handler, llm_client._NoRedirect) for handler in seen[-1]), (
        "a redirect is still refused on the direct transport"
    )
    with pytest.raises(_Stop):
        llm_client.post_json("http://127.0.0.1:11434/v1/chat/completions", {}, {}, 1.0)
    assert not any(isinstance(handler, urllib.request.ProxyHandler) for handler in seen[-1]), (
        "the default transport keeps reading the environment"
    )


# --- HTTP surface ---------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as test:
        test.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        yield test


def test_get_routing_is_readable_and_not_cached(client: TestClient) -> None:
    response = client.get("/_local/routing")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["settings"]["enabled"] is False
    assert body["local"]["deployment_mode"] == "none"
    assert body["api_ready"] is False


def test_routing_diagnostics_starts_empty_and_is_not_cached(client: TestClient) -> None:
    """A fresh process has nothing to explain yet, and the numbers are never stale-cached."""
    response = client.get("/_local/routing/diagnostics")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["asks"] == 0
    assert body["answered_api"] == 0
    assert body["answered_local"] == 0
    assert body["switched"] == 0
    assert body["failed"] == 0
    assert body["reasons"] == {}
    assert body["last_reason"] is None
    assert body["last_at"] is None
    assert body["last_latency_ms"] is None, "no reply yet, so there is no duration to report"
    # §8.3.4: the comparison is cancelled in both states, so the answer carries no block for it —
    # not an empty one that would read as "a comparison that has not happened yet".
    assert "shadow" not in body, "a cancelled feature is not reported as a zero"


def test_routing_diagnostics_needs_the_setup_token(client: TestClient) -> None:
    del client.headers["X-PPMA-Setup-Token"]
    assert client.get("/_local/routing/diagnostics").status_code == 401


def test_the_manager_reports_the_counts_the_router_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The counters the router writes are the ones the owner reads: one object, one story."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.switch_stats.record(first="local", answered="api", reason="timeout", latency_ms=2400)
    counts = manager.routing_counts()
    assert counts.asks == 1
    assert counts.first_local == 1
    assert counts.answered_api == 1
    assert counts.switched == 1
    assert counts.reasons == {"timeout": 1}
    assert counts.last_reason == "timeout"
    assert counts.last_latency_ms == 2400, "the duration the router measured reaches the owner"


def test_put_routing_saves_the_switch(client: TestClient) -> None:
    response = client.put("/_local/routing", json={"enabled": True})
    assert response.status_code == 200
    assert response.json()["settings"]["enabled"] is True
    assert client.get("/_local/routing").json()["settings"]["enabled"] is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("interactive_deadline_seconds", 121.0),
        ("local_background_deadline_seconds", 1801.0),
        ("max_target_switches", 2),
        ("enabled", "maybe"),
    ],
)
def test_put_routing_refuses_an_impossible_value(
    client: TestClient, field: str, value: object
) -> None:
    """S09: a refused value is refused *and* leaves the saved preference alone."""
    before = client.get("/_local/routing").json()["settings"][field]
    response = client.put("/_local/routing", json={field: value})
    assert response.status_code == 422
    assert client.get("/_local/routing").json()["settings"][field] == before


@pytest.mark.parametrize(
    "body",
    [
        {"strictness": 500},
        {"strictness": "local"},
        {"interactive_deadline_seconds": 0},
        {"max_target_switches": 2},
        {"shadow": {"warmup_sample_rate": 2.0}},
    ],
)
def test_a_refused_update_writes_nothing_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, object]
) -> None:
    """S09: a refusal is not a partial save — no file, no install, no engine, no send.

    The value-unchanged check above reads the preference back through the same endpoint that
    refused it, so a handler that saved and then rolled back, or that opened an empty file, would
    still look clean. This reads the file itself: a refused preference must not reach the disk.
    """
    runtime = _FakeRuntime()
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        refused = client.put("/_local/routing", json=body)
        assert refused.status_code == 422
        assert path.exists() is False, "a refused preference was written to the disk"
        assert manager.routing().settings == RoutingSettings(), "a refusal moved the default"
        assert manager.local_agent is None, "a refusal attached a local engine"
        assert manager.install_jobs.active() is None, "a refusal started an install"
        assert manager.install_jobs.jobs() == (), "a refusal left an install record behind"
        assert runtime.pulls == [], "a refusal reached the runtime"
        assert runtime.probes == [], "a refusal ran a synthetic check"

        saved = client.put("/_local/routing", json={"enabled": True})
        assert saved.status_code == 200
        before = path.read_bytes()
        assert client.put("/_local/routing", json=body).status_code == 422
        assert path.read_bytes() == before, "a refusal rewrote the saved preference"
        assert manager.routing().settings.enabled is True, "the saved switch moved"


@pytest.mark.parametrize(
    ("peer", "headers"),
    [
        (("10.0.0.7", 40000), {}),
        (("127.0.0.1", 1), {"host": "ppma.example.test"}),
        (("127.0.0.1", 1), {"origin": "https://ppma.example.test"}),
    ],
)
def test_a_request_from_off_this_machine_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    peer: tuple[str, int],
    headers: dict[str, str],
) -> None:
    """S09's other half: the refusals that keep a page or another host out save nothing.

    The value check happens inside the route; these happen before it. A peer that is not loopback,
    a ``Host`` that names something else (a rebinding page) and a browser origin that is not this
    one are refused while the setup token is valid, so the 403 is the boundary and not a token
    miss — and a refused request must leave no preference, no install and no engine behind.
    """
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch, install_runtime=_FakeRuntime())
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=peer) as client:
        response = client.put(
            "/_local/routing",
            json={"enabled": True},
            headers={"X-PPMA-Setup-Token": manager.setup_token} | headers,
        )
        assert response.status_code == 403, response.text
        assert manager.routing().settings == RoutingSettings()
        assert manager.local_agent is None
        assert manager.install_jobs.jobs() == ()
    assert path.exists() is False, "a refused request was written to the disk"


def test_put_routing_requires_json(client: TestClient) -> None:
    response = client.put("/_local/routing", content="enabled=true")
    assert response.status_code == 415


def test_routing_needs_the_setup_token(client: TestClient) -> None:
    del client.headers["X-PPMA-Setup-Token"]
    assert client.get("/_local/routing").status_code == 401
    assert client.put("/_local/routing", json={}).status_code == 401


def test_put_local_attaches_and_probes(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "ppma.bootstrap.engine_runtime._local_probe", lambda base_url, model: (True, None)
    )
    attached = client.put(
        "/_local/routing/local",
        json={"mode": "external", "base_url": LOCAL_URL, "model": "qwen3:4b"},
    )
    assert attached.status_code == 200
    assert attached.json()["local"]["model"] == "qwen3:4b"
    probe = client.post("/_local/routing/local/probe")
    assert probe.status_code == 200
    assert probe.json()["status"] == "works"


def test_put_local_refuses_a_non_loopback_endpoint(client: TestClient) -> None:
    """S07: an endpoint that is not on this machine is not a local engine, and nothing is saved."""
    response = client.put(
        "/_local/routing/local",
        json={"mode": "external", "base_url": "http://192.168.0.9:11434/v1", "model": "m"},
    )
    assert response.status_code == 422
    assert client.get("/_local/routing").json()["local"]["deployment_mode"] == "none"


def test_delete_local_detaches(client: TestClient) -> None:
    client.put("/_local/routing/local", json={"base_url": LOCAL_URL, "model": "qwen3:4b"})
    response = client.delete("/_local/routing/local")
    assert response.status_code == 200
    body = response.json()
    assert body["local"]["deployment_mode"] == "none"
    assert body["settings"]["enabled"] is False


# --- the read half of the install flow ------------------------------------------------------


def test_candidates_report_the_machine_and_are_not_cached(client: TestClient) -> None:
    response = client.get("/_local/routing/local/candidates")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["snapshot"]["snapshot_id"]
    assert body["catalog_revision"]
    assert body["api_only"] is (not body["candidates"])


def test_candidates_need_the_setup_token(client: TestClient) -> None:
    del client.headers["X-PPMA-Setup-Token"]
    assert client.get("/_local/routing/local/candidates").status_code == 401


def test_reading_candidates_installs_nothing(client: TestClient) -> None:
    """The read is inert: the local engine stays unbound and routing stays off (#773 §8.5)."""
    client.get("/_local/routing/local/candidates")
    body = client.get("/_local/routing").json()
    assert body["local"]["deployment_mode"] == "none"
    assert body["local"]["base_url"] is None
    assert body["settings"]["enabled"] is False


# --- choosing a candidate, before anything is installed -------------------------------------

GIB = 1024**3


def _fixed_machine(
    monkeypatch: pytest.MonkeyPatch,
    *,
    memory: int = 16 * GIB,
    free: int = 100 * GIB,
    pressure: str = "unknown",
) -> HardwareSnapshot:
    """Patch the probe so a choice is made against a named machine, not the test box."""
    snapshot = HardwareSnapshot(
        snapshot_id="snap-fixed",
        platform="darwin",
        machine="arm64",
        cpu_count=10,
        memory_bytes=memory,
        free_disk_bytes=free,
        accelerator="apple-silicon",
        memory_pressure=pressure,
    )
    monkeypatch.setattr("ppma.bootstrap.engine_runtime.probe_hardware", lambda: snapshot)
    return snapshot


def test_choosing_a_candidate_records_it_without_installing_anything(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixed_machine(monkeypatch)
    response = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "qwen3-4b", "snapshot_id": "snap-fixed"},
    )
    assert response.status_code == 200
    body = response.json()
    selection = body["local"]["catalog_selection"]
    assert selection["catalog_id"] == "qwen3-4b"
    assert selection["variant"] == "qwen3:4b"
    # A choice carries the pinned digest, so a later install pulls those bytes and no other.
    assert selection["digest"] == (
        "sha256:359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7"
    )
    # The advertised window is not trusted as the usable one.
    assert selection["context_tokens"] == 8192
    # Nothing was bound, enabled or started by choosing (§8.3).
    assert body["local"]["deployment_mode"] == "none"
    assert body["settings"]["enabled"] is False


def test_a_choice_made_against_another_reading_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The machine changed: show the candidates again instead of keeping a stale size."""
    _fixed_machine(monkeypatch)
    response = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "qwen3-4b", "snapshot_id": "some-older-reading"},
    )
    assert response.status_code == 422
    assert "machine changed" in response.json()["detail"]
    assert client.get("/_local/routing").json()["local"]["catalog_selection"] is None


def test_a_candidate_this_machine_is_not_offered_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixed_machine(monkeypatch, memory=3 * GIB)
    response = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed"},
    )
    assert response.status_code == 422
    assert "not a candidate" in response.json()["detail"]


def _disk_moving(monkeypatch: pytest.MonkeyPatch, *frees: int) -> None:
    """The same machine read several times with free disk changing, as a running one does."""
    readings = iter(frees)

    def read() -> HardwareSnapshot:
        return HardwareSnapshot(
            snapshot_id="snap-fixed",
            platform="darwin",
            machine="arm64",
            cpu_count=10,
            memory_bytes=16 * GIB,
            free_disk_bytes=next(readings, frees[-1]),
            accelerator="apple-silicon",
        )

    monkeypatch.setattr("ppma.bootstrap.engine_runtime.probe_hardware", read)


def test_free_disk_moving_between_choosing_and_installing_is_not_a_changed_machine(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A browser writing to disk while the card is open must not refuse the owner's click.

    Free disk is not machine identity: it moves by itself in seconds. When the snapshot id folded
    it in, the confirm step refused with "the machine changed" on a real box — measured here — so
    the install could not be started at all. It is re-checked against the download instead.
    """
    _disk_moving(monkeypatch, 100 * GIB, 97 * GIB, 96 * GIB)
    chosen = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed"},
    )
    assert chosen.status_code == 200
    started = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    )
    assert started.status_code == 202


def test_a_disk_that_no_longer_holds_the_download_says_by_how_much(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other half of not checking disk in the id: check it against the download, and say so.

    "Not a candidate" would be true and useless here — this machine can run the model, it just
    cannot download it right now — so the refusal names both numbers.
    """
    _disk_moving(monkeypatch, 1 * GIB)
    response = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "no longer fits" in detail
    assert "4.9 GB" in detail
    assert "1.0 GB" in detail
    assert "not a candidate" not in detail
    assert client.get("/_local/routing/local/install").json() == []


def test_a_volume_that_cannot_be_read_says_so_rather_than_naming_a_shortfall(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``0`` free is the unreadable sentinel, so it must not be reported as a full disk.

    The refusal is right — no download is promised to fit a volume nobody read — but "0.0 GB is
    free, so free some space" would send the owner hunting for room that may be there in plenty
    (§8.5 安装卷剩余空间). What happened is that the reading failed, and that is what it says.
    """
    _disk_moving(monkeypatch, 0)
    response = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "could not read the free space" in detail
    assert "4.9 GB" in detail
    assert "0.0 GB" not in detail
    assert "free some space" not in detail
    assert "not a candidate" not in detail
    assert client.get("/_local/routing/local/install").json() == []


def test_a_model_withheld_by_tight_memory_says_so_instead_of_denying_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The machine can hold this model; it is only busy right now (§8.5 line 210).

    Pressure is weather: it can turn tight between drawing the chooser and pressing the button, and
    the list then withholds the heavier sizes without the machine having changed. "Not a candidate
    this machine can install" would be false — the same model is offered again the moment the
    pressure clears — so the refusal names the pressure that withheld it.
    """
    _fixed_machine(monkeypatch, pressure="tight")
    response = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "qwen3-4b", "snapshot_id": "snap-fixed"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "memory is tight" in detail
    assert "not a candidate" not in detail
    assert client.get("/_local/routing").json()["local"]["catalog_selection"] is None


def test_a_machine_that_will_not_report_its_memory_says_so(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``memory_bytes == 0`` is an unread reading, not a machine that is too small.

    Nothing is offered on such a machine, so the choice cannot be honoured; what the owner needs to
    know is that the reading failed, which is the same sentence the empty list carries.
    """
    _fixed_machine(monkeypatch, memory=0)
    response = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "qwen3-4b", "snapshot_id": "snap-fixed"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "could not read how much memory" in detail
    assert "0.0 GB" not in detail
    assert "not a candidate" not in detail


def test_a_machine_too_small_for_the_model_does_not_blame_the_volume(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two readings failed at once, and the sentence must not name the wrong one.

    A three-gigabyte machine cannot hold this model with an unreadable volume *and* a readable one,
    so "0.0 GB is free, free some space" would send the owner after room that would not help.
    """
    _fixed_machine(monkeypatch, memory=3 * GIB, free=0)
    response = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed"},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "is free" not in detail
    assert "could not read the free space" not in detail
    assert "not a candidate" in detail


def test_a_window_whose_cache_does_not_fit_is_refused_when_it_is_chosen(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window is priced before it is saved, because the cache is invisible in the file (D05).

    ``llama3.2:3b``'s file is 1.9 GB and its advertised 131072-token window needs 14 GB of cache on
    its own, so the refusal names both numbers: the owner can keep the window narrower, and "not a
    candidate" would hide that this machine can run the model at all.
    """
    _fixed_machine(monkeypatch)
    response = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "llama32-3b", "snapshot_id": "snap-fixed", "context_tokens": 131072},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "131072 tokens" in detail
    assert "16.6 GB" in detail
    assert "12.8 GB" in detail
    # Nothing was saved, so the window is still the owner's to change.
    accepted = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "llama32-3b", "snapshot_id": "snap-fixed"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["local"]["catalog_selection"]["context_tokens"] == 8192


def test_a_saved_window_that_does_not_fit_is_refused_before_a_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window saved before this build priced it is priced again at the last moment (D05).

    The config is the one an older build would have written, so the value never went through the
    chooser's check. It is refused before a byte is pulled, and no job is opened for it.
    """
    _fixed_machine(monkeypatch)
    path = tmp_path / "engines.json"
    first = _manager(path, monkeypatch)
    first.select_local_candidate(
        LocalSelectionUpdate(catalog_id="llama32-3b", snapshot_id="snap-fixed")
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["local"]["catalog_selection"]["context_tokens"] = 131_072
    path.write_text(json.dumps(payload), encoding="utf-8")

    second = _manager(path, monkeypatch)
    with pytest.raises(ValueError, match="131072 tokens") as refused:
        asyncio.run(
            second.start_install(
                InstallStart(
                    catalog_id="llama32-3b", snapshot_id="snap-fixed", idempotency_key="click-1"
                )
            )
        )
    assert "131072 tokens" in str(refused.value)
    assert "16.6 GB" in str(refused.value)
    assert list(second.installs()) == []


def test_an_unknown_candidate_id_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fixed_machine(monkeypatch)
    response = client.put(
        "/_local/routing/local/selection",
        json={"catalog_id": "made-up", "snapshot_id": "snap-fixed"},
    )
    assert response.status_code == 422


def test_a_choice_needs_the_setup_token(client: TestClient) -> None:
    del client.headers["X-PPMA-Setup-Token"]
    response = client.put(
        "/_local/routing/local/selection", json={"catalog_id": "x", "snapshot_id": "y"}
    )
    assert response.status_code == 401


def test_a_saved_choice_survives_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fixed_machine(monkeypatch)
    path = tmp_path / "engines.json"
    first = _manager(path, monkeypatch)
    first.select_local_candidate(
        LocalSelectionUpdate(catalog_id="llama32-3b", snapshot_id="snap-fixed")
    )
    second = _manager(path, monkeypatch)
    selection = second.routing().local.catalog_selection
    assert selection is not None
    assert selection.catalog_id == "llama32-3b"
    assert selection.variant == "llama3.2:3b"


# --- opening an install, the write half of the optional flow --------------------------------

TERMINAL = frozenset({"ready_unprofiled", "cancelled", "failed"})
PINNED = next(candidate for candidate in CATALOG if candidate.catalog_id == "qwen3-8b")
"""The candidate most of these walks install, so a job names one reviewed entry."""
LIGHT = next(candidate for candidate in CATALOG if candidate.catalog_id == "llama32-3b")
"""A second reviewed entry, so a walk can install a different model without leaving this file."""


class _FakeRuntime:
    """A runtime that answers what the test says, so a walk is stepped without a socket."""

    def __init__(
        self,
        *,
        digest: str | None = None,
        digests: Mapping[str, str] | None = None,
        answer: str = "ready",
        seconds: float = 0.25,
        pull_seconds: float = 0.0,
        base_url: str = "http://127.0.0.1:11434",
        media: tuple[str, ...] | None = None,
        window: int | None = None,
        room: int | None = None,
    ) -> None:
        self._digest = digest if digest is not None else (PINNED.digest or "")
        # What each model resolves to; a bare ``digest`` keeps answering for every model, which is
        # what a test that only ever installs one model wants.
        self._digests = dict(digests or {})
        self._answer = answer
        self._seconds = seconds
        self._pull_seconds = pull_seconds
        self._base_url = base_url
        self._media = media
        self._window = window
        self._room = room
        self._held: list[PulledModel] = []
        self.pulls: list[str] = []
        self.probes: list[str] = []
        self.media_asks: list[str] = []
        self.window_asks: list[str] = []
        self.room_asks: list[tuple[str, int]] = []

    provider = "ollama"

    @property
    def base_url(self) -> str:
        """Where this fake says its store lives, so a binding records what was verified."""
        return self._base_url

    def version(self) -> str:
        return "0.12.3"

    def models(self) -> tuple[PulledModel, ...]:
        return tuple(self._held)

    def pull(
        self, model: str, *, on_progress: Callable[[PullProgress], None] | None = None
    ) -> PulledModel:
        self.pulls.append(model)
        time.sleep(self._pull_seconds)
        landed = PulledModel(
            model=model, digest=self._digests.get(model, self._digest), size_bytes=1
        )
        self._held.append(landed)
        return landed

    def measure(self, model: str, ask: SyntheticAsk) -> Measurement:
        """Every synthetic check answers as its own shape asks, so the walk reaches the end."""
        self.probes.append(f"{model}:{ask.check.value}")
        answer = {
            SyntheticCheck.JSON: '{"status": "ok"}',
            SyntheticCheck.TRUNCATION: "1",
            SyntheticCheck.WINDOW: "70",
        }.get(ask.check, self._answer)
        return Measurement(
            text=answer,
            seconds=self._seconds,
            output_tokens=1,
            stopped_at_token_cap=ask.check is SyntheticCheck.TRUNCATION,
        )

    def read_media(self, model: str) -> tuple[str, ...] | None:
        """What the daemon says the model reads; ``None`` when the test does not say (§20 R13)."""
        self.media_asks.append(model)
        return self._media

    def running_window(self, model: str) -> int | None:
        """The window the fake daemon is serving; ``None`` when the test does not say (§20 R13)."""
        self.window_asks.append(model)
        return self._window

    def context_room(self, model: str, window: int) -> int | None:
        """The room the fake daemon accepts at ``window``; ``None`` for "not established" (R13)."""
        self.room_asks.append((model, window))
        return self._room

    def remove(self, model: str) -> None:
        self._held = [held for held in self._held if held.model != model]


def _client_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: _FakeRuntime
) -> Iterator[tuple[TestClient, _FakeRuntime]]:
    """A settings app whose install runtime is the one handed in, so no walk touches a daemon."""
    _fixed_machine(monkeypatch)
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as test:
        test.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        yield test, runtime


@pytest.fixture
def install_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, _FakeRuntime]]:
    """A settings client whose install runtime is a stand-in, so no daemon is touched."""
    yield from _client_for(tmp_path, monkeypatch, _FakeRuntime())


@pytest.fixture
def vision_install_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, _FakeRuntime]]:
    """An install whose daemon says it reads pictures, where the catalog claims text only."""
    yield from _client_for(tmp_path, monkeypatch, _FakeRuntime(media=("text", "image")))


def _wait(
    client: TestClient, job_id: str, *, terminal: frozenset[str] = TERMINAL
) -> dict[str, Any]:
    """Poll a job until its walk stops; the walk runs on the app's own event loop."""
    deadline = time.monotonic() + 10
    while True:
        body: dict[str, Any] = client.get(f"/_local/routing/local/install/{job_id}").json()
        if body["phase"] in terminal or time.monotonic() > deadline:
            return body
        time.sleep(0.01)


def test_confirming_a_pinned_candidate_opens_a_job_and_walks_it_to_ready(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """The record is the answer to the request; the download outlives it (§8.4)."""
    client, runtime = install_client
    response = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    )
    assert response.status_code == 202
    job = response.json()
    assert job["phase"] == "preparing_runtime"
    assert job["digest"] == PINNED.digest

    done = _wait(client, job["job_id"])
    assert done["phase"] == "ready_unprofiled"
    assert done["error"] is None
    assert done["probe_seconds"] == pytest.approx(0.25)
    assert runtime.pulls == [PINNED.model]
    # One call per synthetic check, and the record keeps what they showed.
    assert runtime.probes == [f"{PINNED.model}:{ask.check.value}" for ask in plan()]
    assert done["profile"]["verdict"] == "ready"
    assert done["profile"]["cold_seconds"] == pytest.approx(0.25)


def test_an_install_starts_its_runtime_on_a_conservative_window(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """R13: the advertised window is recorded, and is not the one the daemon is started with."""
    client, _ = install_client
    job = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    ).json()
    assert job["advertised_context_tokens"] == 40960
    assert job["context_tokens"] == 8192


def test_an_install_uses_the_window_the_owner_saved_for_that_candidate(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """A widened window survives into the install, so the trial runs at the size that was asked."""
    client, _ = install_client
    chosen = client.put(
        "/_local/routing/local/selection",
        json={
            "catalog_id": "qwen3-8b",
            "snapshot_id": "snap-fixed",
            "context_tokens": 16384,
        },
    )
    assert chosen.status_code == 200
    job = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    ).json()
    assert job["context_tokens"] == 16384


def test_a_window_saved_for_another_candidate_does_not_carry_over(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """The saved window belongs to one model; another model starts at the conservative default."""
    client, _ = install_client
    client.put(
        "/_local/routing/local/selection",
        json={
            "catalog_id": "qwen3-4b",
            "snapshot_id": "snap-fixed",
            "context_tokens": 32768,
        },
    )
    job = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    ).json()
    assert job["context_tokens"] == 8192


def test_an_install_leaves_the_local_engine_unbound_until_it_finishes(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """Installing is not attaching: the binding still names an endpoint the owner chose (§8.5)."""
    client, _ = install_client
    client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    )
    local = client.get("/_local/routing").json()["local"]
    assert local["deployment_mode"] == "none"
    assert local["base_url"] is None


def test_a_candidate_without_a_pinned_digest_cannot_be_installed(
    install_client: tuple[TestClient, _FakeRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tag can be re-pointed; a digest cannot, so an unresolved one is refused (§8.3).

    Every candidate this build ships is pinned, so the refusal is exercised by removing a digest
    from the offer: the field stays nullable for a future entry, and the guard must keep refusing
    rather than resolve a tag on the way to a download.
    """
    client, runtime = install_client
    unpinned = (PINNED.model_copy(update={"digest": None}),)
    monkeypatch.setattr(
        engine_module,
        "recommend",
        lambda snapshot: CandidateList(
            snapshot=snapshot,
            catalog_revision="rev-unpinned",
            candidates=unpinned,
            api_only=False,
        ),
    )
    response = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    )
    assert response.status_code == 422
    assert "pinned digest" in response.json()["detail"]
    assert runtime.pulls == []


def test_a_stale_reading_is_refused_before_anything_is_downloaded(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, runtime = install_client
    response = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "older", "idempotency_key": "click-1"},
    )
    assert response.status_code == 422
    assert "again" in response.json()["detail"]
    assert runtime.pulls == []


def test_the_same_click_twice_answers_the_same_job(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, runtime = install_client
    body = {
        "catalog_id": "qwen3-8b",
        "snapshot_id": "snap-fixed",
        "idempotency_key": "click-1",
    }
    first = client.post("/_local/routing/local/install", json=body).json()
    second = client.post("/_local/routing/local/install", json=body).json()
    assert first["job_id"] == second["job_id"]
    _wait(client, first["job_id"])
    assert runtime.pulls == [PINNED.model]


def test_a_click_is_answered_from_the_record_after_the_server_that_opened_it_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§20 E06/D10: the data directory, not the process, is what a later click is answered from.

    A record is written while the download runs, so a server that is stopped and started again over
    the same directory can still say what it did. This walks one click through the route and the
    runner to a finished job, closes the app, serves another app over the same directory, and clicks
    the same button again: the answer is the job that already exists, the model is not pulled twice,
    and the finished job still becomes the local engine.
    """
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime()
    path = tmp_path / "engines.json"
    click = {
        "catalog_id": "qwen3-8b",
        "snapshot_id": "snap-fixed",
        "idempotency_key": "click-1",
    }

    first = _manager(path, monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(first, setup_token=first.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": first.setup_token})
        job = client.post("/_local/routing/local/install", json=click).json()
        assert _wait(client, job["job_id"])["phase"] == "ready_unprofiled"
        assert runtime.pulls == [PINNED.model]

    # The process is gone. A fresh manager opens the same data directory and finds the record.
    second = _manager(path, monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(second, setup_token=second.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": second.setup_token})
        listed = client.get("/_local/routing/local/install").json()
        assert [(entry["job_id"], entry["phase"]) for entry in listed] == [
            (job["job_id"], "ready_unprofiled")
        ]
        again = client.post("/_local/routing/local/install", json=click)
        assert again.status_code == 202
        assert again.json()["job_id"] == job["job_id"], "the click answers the job it opened"
        assert runtime.pulls == [PINNED.model], "a restart does not download the model again"
        attached = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
        assert attached.status_code == 200
        assert attached.json()["local"]["model"] == PINNED.model
        assert attached.json()["local"]["base_url"] == runtime.base_url
        assert attached.json()["settings"]["enabled"] is True


WALKING = frozenset({"preparing_runtime", "downloading", "verifying", "starting", "benchmarking"})
"""The phases with work in flight, so a job that comes back in one was being stepped."""


def test_a_walk_that_was_downloading_when_the_server_stopped_comes_back_paused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§20 D10/E06: work in flight is not handed back as running by a server that did not start it.

    The record is written while the download runs, so what a stopping server leaves behind is a job
    in a walking phase that nobody is stepping. Reading that back as ``downloading`` would claim
    work is happening; it comes back ``paused``, naming the phase it stopped in and why, and the
    route's resume then walks it to the end instead of starting another job.
    """
    _fixed_machine(monkeypatch)
    # A pull slow enough that the server stops while it is still running, without a fake blocker
    # to wait on: the app's own shutdown drains the thread, so nothing is written afterwards.
    runtime = _FakeRuntime(pull_seconds=0.5)
    path = tmp_path / "engines.json"
    click = {
        "catalog_id": "qwen3-8b",
        "snapshot_id": "snap-fixed",
        "idempotency_key": "click-1",
    }

    first = _manager(path, monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(first, setup_token=first.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": first.setup_token})
        job = client.post("/_local/routing/local/install", json=click).json()
        caught = _wait(client, job["job_id"], terminal=frozenset({"downloading"}))
        assert caught["phase"] == "downloading", "the download is what the server was doing"

    second = _manager(path, monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(second, setup_token=second.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": second.setup_token})
        back = client.get(f"/_local/routing/local/install/{job['job_id']}").json()
        assert back["phase"] == "paused", "a phase nobody is stepping is not reported as running"
        assert back["error"] == "interrupted"
        assert back["resume_phase"] in WALKING, "the record names the phase it stopped in"
        resumed = client.post(f"/_local/routing/local/install/{job['job_id']}/resume")
        assert resumed.status_code == 200
        assert _wait(client, job["job_id"])["phase"] == "ready_unprofiled"


def test_two_models_install_one_after_the_other_without_losing_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.4/D12: a second install adds a model; it does not take the first one away.

    The reclaim test walks the record store by hand, which proves the card's arithmetic rather than
    the flow. Here both installs go through the route and the runner in one app session, which is
    what shows the second download leaves the first model on disk and offers back its own bytes.
    """
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime(digests={entry.model: entry.digest or "" for entry in CATALOG})
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        lighter = client.post(
            "/_local/routing/local/install",
            json={
                "catalog_id": "llama32-3b",
                "snapshot_id": "snap-fixed",
                "idempotency_key": "click-1",
            },
        ).json()
        assert lighter["digest"] == LIGHT.digest
        assert _wait(client, lighter["job_id"])["phase"] == "ready_unprofiled"
        stronger = client.post(
            "/_local/routing/local/install",
            json={
                "catalog_id": "qwen3-8b",
                "snapshot_id": "snap-fixed",
                "idempotency_key": "click-2",
            },
        ).json()
        assert stronger["job_id"] != lighter["job_id"]
        assert _wait(client, stronger["job_id"])["phase"] == "ready_unprofiled"
        assert runtime.pulls == [LIGHT.model, PINNED.model], "one pull per model, in click order"
        assert [held.model for held in runtime.models()] == [LIGHT.model, PINNED.model]
        offered = client.get("/_local/routing").json()["local"]
        assert (offered["installed_model"], offered["removable"]) == (PINNED.model, True)
        assert offered["reclaimable_bytes"] == PINNED.download_bytes, "the newest model's own bytes"


def test_a_second_install_is_refused_while_one_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two downloads would spend the owner's disk and bandwidth at once (§8.4)."""
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime(pull_seconds=0.5)
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        first = client.post(
            "/_local/routing/local/install",
            json={
                "catalog_id": "qwen3-8b",
                "snapshot_id": "snap-fixed",
                "idempotency_key": "click-1",
            },
        )
        assert first.status_code == 202
        second = client.post(
            "/_local/routing/local/install",
            json={
                "catalog_id": "qwen3-8b",
                "snapshot_id": "snap-fixed",
                "idempotency_key": "click-2",
            },
        )
        assert second.status_code == 422
        assert "already running" in second.json()["detail"]
        _wait(client, first.json()["job_id"])


def test_cancelling_a_running_install_keeps_what_landed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop is the owner's decision, and what already downloaded stays for the next attempt."""
    _fixed_machine(monkeypatch)
    manager = _manager(
        tmp_path / "engines.json", monkeypatch, install_runtime=_FakeRuntime(pull_seconds=0.5)
    )
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        job = client.post(
            "/_local/routing/local/install",
            json={
                "catalog_id": "qwen3-8b",
                "snapshot_id": "snap-fixed",
                "idempotency_key": "click-1",
            },
        ).json()
        cancelled = client.post(f"/_local/routing/local/install/{job['job_id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["phase"] == "cancelled"
        assert cancelled.json()["error"] == "cancelled"
        # The download that was in flight stops rather than finishing into a cancelled record.
        settled = _wait(client, job["job_id"])
        assert settled["phase"] == "cancelled"


def test_a_finished_job_cannot_be_cancelled(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, _ = install_client
    job = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    ).json()
    _wait(client, job["job_id"])
    answered = client.post(f"/_local/routing/local/install/{job['job_id']}/cancel")
    assert answered.status_code == 422
    assert "finished" in answered.json()["detail"]


def test_a_paused_install_can_be_resumed_and_finished(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, runtime = install_client
    job = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    ).json()
    manager_job = _wait(client, job["job_id"])
    assert manager_job["phase"] == "ready_unprofiled"

    resumed = client.post(f"/_local/routing/local/install/{job['job_id']}/resume")
    assert resumed.status_code == 422
    assert "paused" in resumed.json()["detail"]
    assert runtime.pulls == [PINNED.model]


def test_an_unknown_job_is_not_found(install_client: tuple[TestClient, _FakeRuntime]) -> None:
    client, _ = install_client
    assert client.get("/_local/routing/local/install/missing").status_code == 404
    assert client.post("/_local/routing/local/install/missing/cancel").status_code == 404
    assert client.post("/_local/routing/local/install/missing/resume").status_code == 404


def test_the_job_list_starts_empty_and_is_not_cached(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, _ = install_client
    response = client.get("/_local/routing/local/install")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == []


def test_an_answered_job_records_a_reason_instead_of_disappearing(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """A failed attempt stays in the list: the owner's next question is what it did (§16)."""
    client, _ = install_client
    job = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    ).json()
    _wait(client, job["job_id"])
    listed = client.get("/_local/routing/local/install").json()
    assert [entry["job_id"] for entry in listed] == [job["job_id"]]


def test_the_install_endpoints_need_the_setup_token(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, _ = install_client
    del client.headers["X-PPMA-Setup-Token"]
    assert client.get("/_local/routing/local/install").status_code == 401
    assert (
        client.post(
            "/_local/routing/local/install",
            json={"catalog_id": "qwen3-8b", "snapshot_id": "s", "idempotency_key": "k"},
        ).status_code
        == 401
    )


# --- ending the flow: a finished install becomes the local engine ---------------------------

# §8.5's final wizard action. Three things are re-checked here rather than read off the record,
# because a record is a past observation: the job finished, the store still holds the pinned
# model, and no other local endpoint is already attached.


def _ready(client: TestClient) -> dict[str, Any]:
    """Open one install and wait for it to finish, so a test starts from a real ready record."""
    job = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "click-1"},
    ).json()
    return _wait(client, job["job_id"])


def test_a_finished_install_becomes_the_local_engine_in_one_save(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """The whole point of the flow: one action binds the verified model and switches routing on."""
    client, runtime = install_client
    job = _ready(client)
    assert job["phase"] == "ready_unprofiled"
    response = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
    assert response.status_code == 200
    body = response.json()
    assert body["local"]["deployment_mode"] == "external"
    assert body["local"]["model"] == "qwen3:8b"
    assert body["local"]["base_url"] == runtime.base_url
    assert body["local"]["provider"] == "ollama"
    # Routing is on as part of the same save, not as a second step that could fail on its own.
    assert body["settings"]["enabled"] is True
    assert response.headers["cache-control"] == "no-store"
    # The install timed this model answering, so the state row says connected rather than
    # "not checked yet" under a line that just reported the seconds it took.
    assert body["local"]["status"] == "works"
    assert "0.2 s" in (body["local"]["detail"] or "")
    # The record names the volume the probe measured, not this app's config directory.
    assert job["install_volume"] == str(Path.home())


def test_what_the_daemon_says_the_model_reads_beats_the_catalog_line(
    vision_install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """R13: §20's row is about what the runtime says, not what the catalog wrote by hand.

    The catalogued ``media`` is a claim PPMA wrote by hand about a model tag the owner may hold in
    a variant the catalog never saw. Here the catalog says text only and the daemon says the model
    reads pictures, which is exactly the disagreement that had a vision model refused a picture it
    could have read. Both numbers stay on the record — the claim and the measurement — and the
    routing view reports the measurement, which is what the router decides on.
    """
    client, runtime = vision_install_client
    job = _ready(client)
    assert job["phase"] == "ready_unprofiled"
    # The daemon was asked once, about this job's model, before the synthetic calls.
    assert runtime.media_asks == [PINNED.model]
    assert job["media"] == ["text"]
    assert job["media_measured"] == ["text", "image"]

    attached = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
    assert attached.status_code == 200
    assert attached.json()["local"]["media"] == ["text", "image"]
    # The view is what a restart reads back, not just what the attach happened to return.
    assert client.get("/_local/routing").json()["local"]["media"] == ["text", "image"]


def test_a_runtime_that_will_not_describe_the_model_leaves_the_catalog_line(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """R13's fourth state: "the runtime did not say" narrows nothing and is not "reads nothing"."""
    client, runtime = install_client
    job = _ready(client)
    assert runtime.media_asks == [PINNED.model]
    assert job["media_measured"] is None
    attached = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
    assert attached.status_code == 200
    # The catalogued claim stands; read as "reads nothing" the view would report `[]` instead.
    assert attached.json()["local"]["media"] == ["text"]


def test_what_was_attached_survives_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A binding written by the install flow is the same binding a restart reads back."""
    _fixed_machine(monkeypatch)
    path = tmp_path / "engines.json"
    runtime = _FakeRuntime()
    manager = _manager(path, monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as test:
        test.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        job = _ready(test)
        assert test.post(f"/_local/routing/local/install/{job['job_id']}/attach").status_code == 200
    reopened = _manager(path, monkeypatch)
    view = reopened.routing()
    assert view.local.deployment_mode == "external"
    assert view.local.model == "qwen3:8b"
    assert view.settings.enabled is True


def test_a_runtime_this_install_started_is_attached_as_managed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2059 F24: PPMA launched it, so the card may offer to start it again.

    ``attach_install`` recorded ``external`` for every install, so a runtime PPMA had started was
    described as one the owner runs. The card offers "Start it again" only for ``managed`` when the
    state is ``stopped``, so the one runtime PPMA could restart got no button: the owner had to
    restart PPMA itself or start the service by hand.
    """
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime(digest="sha256:" + "b" * 64)
    runtime.pull("qwen3:4b")
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    job = _ready_job(manager.install_jobs, managed=True)
    view = manager.attach_install(job.job_id)
    assert (view.local.deployment_mode, view.local.model) == ("managed", "qwen3:4b")
    assert manager.routing().local.deployment_mode == "managed"


def test_a_runtime_that_was_already_answering_stays_the_owners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other half: an install that started nothing may not claim the service it found.

    ``managed`` is the card's word for "PPMA has this process", and the record is the proof: no
    handle means nothing to start, so the binding stays ``external`` and the card offers no button.
    """
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime(digest="sha256:" + "b" * 64)
    runtime.pull("qwen3:4b")
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    job = _ready_job(manager.install_jobs, managed=False)
    view = manager.attach_install(job.job_id)
    assert (view.local.deployment_mode, view.local.model) == ("external", "qwen3:4b")


def test_a_job_that_has_not_finished_cannot_be_attached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing binds a download in flight: the phase says the bytes are not proved yet."""
    _fixed_machine(monkeypatch)
    # A slow pull keeps the job mid-walk, which is where the refusal has to happen.
    manager = _manager(
        tmp_path / "engines.json", monkeypatch, install_runtime=_FakeRuntime(pull_seconds=0.5)
    )
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        job = client.post(
            "/_local/routing/local/install",
            json={
                "catalog_id": "qwen3-8b",
                "snapshot_id": "snap-fixed",
                "idempotency_key": "click-1",
            },
        ).json()
        response = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
        assert response.status_code == 422
        assert "nothing to attach yet" in response.json()["detail"]
        assert client.get("/_local/routing").json()["local"]["deployment_mode"] == "none"
        _wait(client, job["job_id"])


def test_the_same_service_spelled_the_other_way_is_not_a_second_one(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """The daemon root and its ``/v1`` mount are one service, so the flow attaches, not refuses.

    The owner may have attached the endpoint as ``…/v1`` — the default this build offers — while
    the install flow records the daemon's own root. Comparing the two spellings as text would tell
    them a second service was attached and send them to disconnect the engine they were keeping.
    """
    client, runtime = install_client
    attached = client.put("/_local/routing/local", json=_attach(base_url=LOCAL_URL).model_dump())
    assert attached.status_code == 200
    job = _ready(client)
    response = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
    assert response.status_code == 200
    body = response.json()
    assert body["local"]["base_url"] == runtime.base_url
    assert body["local"]["model"] == "qwen3:8b"
    assert body["settings"]["enabled"] is True


def test_a_finished_install_whose_model_was_removed_does_not_attach(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """A ready record is a past observation: the store is asked again, and it answers here."""
    client, runtime = install_client
    job = _ready(client)
    runtime.remove("qwen3:8b")
    response = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
    assert response.status_code == 422
    assert "no longer holds" in response.json()["detail"]
    assert client.get("/_local/routing").json()["local"]["deployment_mode"] == "none"


def test_a_model_the_store_replaced_is_not_attached(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """A tag can be pulled again to another manifest, and the choice pinned these bytes."""
    client, runtime = install_client
    job = _ready(client)
    runtime._held = [PulledModel(model="qwen3:8b", digest="sha256:" + "ab" * 32, size_bytes=1)]
    response = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
    assert response.status_code == 422
    assert "different" in response.json()["detail"]


def test_an_install_does_not_repoint_another_local_endpoint(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """Silently moving an engine the owner connected is a change they did not ask for."""
    client, _ = install_client
    assert (
        client.put(
            "/_local/routing/local", json=_attach(base_url="http://127.0.0.1:12345").model_dump()
        ).status_code
        == 200
    )
    job = _ready(client)
    response = client.post(f"/_local/routing/local/install/{job['job_id']}/attach")
    assert response.status_code == 422
    assert "127.0.0.1:12345" in response.json()["detail"]
    # The endpoint the owner chose is still the one in force.
    assert client.get("/_local/routing").json()["local"]["base_url"] == "http://127.0.0.1:12345"


def test_attaching_a_job_this_ppma_never_had_is_a_missing_job(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, _ = install_client
    assert client.post("/_local/routing/local/install/missing/attach").status_code == 404


def test_the_attach_route_needs_the_setup_token(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, _ = install_client
    job = _ready(client)
    del client.headers["X-PPMA-Setup-Token"]
    assert client.post(f"/_local/routing/local/install/{job['job_id']}/attach").status_code == 401


# --- detaching stops the runtime PPMA started, and nothing else ---------------------------


class _Launcher:
    """A ``LocalProcessHost`` that answers the ownership question and records what it is asked.

    ``up`` is whether the process PPMA started is still alive; ``mine`` is whether the process
    carrying that handle's command line is still the one PPMA launched. They differ on purpose:
    stopping asks the second question, restarting asks the first.
    """

    def __init__(
        self, *, mine: bool = True, up: bool = False, failure: Exception | None = None
    ) -> None:
        self.stops: list[ProcessHandle] = []
        self.starts: list[str] = []
        self.windows: list[int | None] = []
        self._mine = mine
        self._up = up
        self._failure = failure
        self._pid = 900

    def available(self) -> str | None:
        return "/opt/bin/ollama"

    def start(self, endpoint: str, *, context_tokens: int | None = None) -> ProcessHandle:
        if self._failure is not None:
            raise self._failure
        self.starts.append(endpoint)
        self.windows.append(context_tokens)
        self._up = True
        self._pid += 1
        return ProcessHandle(
            pid=self._pid,
            endpoint=endpoint,
            command="ollama",
            started_at=datetime(2026, 10, 25, tzinfo=UTC),
        )

    def running(self, handle: ProcessHandle) -> bool:
        return self._up

    def stop(self, handle: ProcessHandle) -> bool:
        if not self._mine:
            return False
        self.stops.append(handle)
        self._up = False
        return True


def _started(
    jobs: InstallJobs, endpoint: str, *, pid: int = 777, context_tokens: int | None = None
) -> ProcessHandle:
    """A walking install record that names a runtime PPMA launched on ``endpoint``."""
    job = jobs.start(
        InstallRequest(
            catalog_id="qwen3-4b-q4",
            model="qwen3:4b",
            digest="sha256:" + "a" * 64,
            snapshot_id="snap-1",
            catalog_revision="rev-1",
            install_volume="/Users/owner",
            idempotency_key="click-1",
            context_tokens=context_tokens,
        )
    )
    handle = ProcessHandle(
        pid=pid,
        endpoint=endpoint,
        command="ollama",
        started_at=datetime(2026, 10, 24, tzinfo=UTC),
    )
    jobs.record_managed(job.job_id, handle)
    return handle


def _ready_job(
    jobs: InstallJobs,
    *,
    model: str = "qwen3:4b",
    context_tokens: int | None = 8192,
    runtime_version: str | None = None,
    managed: bool = True,
    window_measured: int | None = None,
    context_room_measured: int | None = None,
    media: tuple[str, ...] | None = None,
) -> InstallJob:
    """An install record that finished ready, naming a runtime PPMA launched when asked to.

    ``managed=False`` is the reused case (D11): the service was already answering, so this install
    started nothing and its record holds no handle. ``runtime_version`` is written at the phase
    that reads it (E04), so a record for a job that never got that far keeps ``None``.
    ``window_measured`` is what the daemon said it had loaded and ``context_room_measured`` what it
    turned out to charge for a prompt, both written while the job still walked because that is the
    only phase the record accepts them in (R13). ``media`` is the catalogued line the request
    carried, which is what the view answers with when the daemon never said.
    """
    job = jobs.start(
        InstallRequest(
            catalog_id="qwen3-4b-q4",
            model=model,
            digest="sha256:" + "b" * 64,
            snapshot_id="snap-1",
            catalog_revision="rev-1",
            install_volume="/Users/owner",
            idempotency_key=f"click-{model}",
            context_tokens=context_tokens,
            media=media,
        )
    )
    if runtime_version is not None:
        jobs.record_runtime_version(job.job_id, runtime_version)
    if window_measured is not None:
        jobs.record_window_measured(job.job_id, window_measured)
    if context_room_measured is not None:
        jobs.record_context_room_measured(job.job_id, context_room_measured)
    if managed:
        jobs.record_managed(
            job.job_id,
            ProcessHandle(
                pid=4242,
                endpoint="http://127.0.0.1:11434",
                command="ollama",
                started_at=datetime(2026, 10, 24, tzinfo=UTC),
            ),
        )
    while job.phase is not InstallPhase.READY_UNPROFILED:
        job = jobs.advance(job.job_id)
    return job


@pytest.mark.anyio
async def test_detaching_stops_the_runtime_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    launcher = _Launcher()
    manager = _manager(path, monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    handle = _started(manager.install_jobs, "http://127.0.0.1:11434")
    await manager.detach_local()
    assert launcher.stops == [handle]
    assert launcher.starts == []  # detaching stops; it never starts a runtime
    # Forgotten once it is gone: a pid outlives its process and could be reused (D11).
    assert manager.install_jobs.managed_jobs() == ()


@pytest.mark.anyio
async def test_a_runtime_on_another_port_is_someone_elses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    launcher = _Launcher()
    manager = _manager(path, monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11500")
    await manager.detach_local()
    assert launcher.stops == []
    assert launcher.starts == []


@pytest.mark.anyio
async def test_a_process_that_is_no_longer_ppmas_is_left_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    launcher = _Launcher(mine=False)
    manager = _manager(path, monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11434")
    await manager.detach_local()
    assert launcher.stops == []
    assert launcher.starts == []


@pytest.mark.anyio
async def test_detaching_without_a_launcher_still_forgets_the_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch, install_process=None)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11434")
    view = await manager.detach_local()
    assert view.local.deployment_mode == "none"


# --- a restart brings back the runtime PPMA started, and never one it did not --------------


def _managed_pids(jobs: InstallJobs) -> list[int]:
    """The pids the install records still name, newest first: a job with no handle names none."""
    return [job.managed.pid for job in jobs.managed_jobs() if job.managed is not None]


@pytest.mark.anyio
async def test_nothing_saved_restores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = _Launcher()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_process=launcher)
    view = await manager.restore_local()
    assert launcher.starts == []
    assert view.deployment_mode == "none"
    assert view.status == "not_installed"


@pytest.mark.anyio
async def test_a_restart_starts_the_runtime_it_started_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.1: the saved choice comes back with its own service, not only its settings."""
    path = tmp_path / "engines.json"
    launcher = _Launcher()  # the process died with the last server
    manager = _manager(path, monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11434")
    view = await manager.restore_local()
    assert launcher.starts == ["http://127.0.0.1:11434"]
    assert view.status == "untested"  # started is not the same as checked (D13)
    assert view.detail is not None
    assert "again" in view.detail
    # The record names the new pid: the old number may belong to anything by now (D11).
    assert _managed_pids(manager.install_jobs) == [901]


@pytest.mark.anyio
async def test_a_restart_asks_for_the_window_the_install_was_verified_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13: a restart that asked for nothing would hand back a smaller engine than was tested."""
    launcher = _Launcher()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11434", context_tokens=16384)
    await manager.restore_local()
    assert launcher.windows == [16384]


@pytest.mark.anyio
async def test_a_restart_of_a_job_that_named_no_window_invents_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record written before the window was kept does not retroactively gain one (D15)."""
    launcher = _Launcher()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11434")
    await manager.restore_local()
    assert launcher.windows == [None]


def test_the_view_reports_the_window_the_runtime_was_started_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13: the router can only hold an ask against a window somebody actually knows."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", context_tokens=16384)
    assert manager.routing().local.context_tokens == 16384


def test_a_measured_window_below_the_request_is_what_the_router_sees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13, §12: a daemon reading 4K must not be handed the 16K ask it was only asked to take.

    The request is what PPMA wanted; the measurement is what the engine has. Holding asks against
    the request would send a long one to an engine that answers it in half, which is the failure
    the routing rule exists to prevent.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", context_tokens=16384, window_measured=4096)
    assert manager.routing().local.context_tokens == 4096


def test_a_measured_window_above_the_request_does_not_widen_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A daemon that happens to read more than PPMA asked is reported at the asked number.

    The memory fit the install was accepted on was computed at the requested window, and §8 line
    224 forbids treating a model's claimed maximum as the local default: a wider load is a fact
    about one launch, not a licence to route bigger asks at it.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", context_tokens=8192, window_measured=32768)
    assert manager.routing().local.context_tokens == 8192


def test_the_view_reports_the_room_the_engine_really_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R13: a window the daemon loaded is not the room it leaves for a prompt.

    Measured on this build's runtime at about half the window, with the excess cut in the middle and
    answered anyway, so the router has to hold its ask against the room or the local engine answers
    a truncated question as if it were whole (§12).
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(
        manager.install_jobs,
        model="qwen3:4b",
        context_tokens=16384,
        window_measured=4096,
        context_room_measured=2050,
    )
    view = manager.routing().local
    assert view.context_tokens == 4096, "the window is still what the daemon loaded"
    assert view.context_room_tokens == 2050
    assert view.context_room == 2050, "and the room is what the router holds an ask against"


def test_a_room_is_never_wider_than_the_window_the_view_established(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The room was measured against one load; a restart with less cannot read more than that."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(
        manager.install_jobs,
        model="qwen3:4b",
        context_tokens=2048,
        window_measured=4096,
        context_room_measured=2050,
    )
    view = manager.routing().local
    assert view.context_tokens == 2048
    assert view.context_room == 2048, "the smaller of the two facts is the one the engine enforces"


def test_a_reused_runtime_still_reports_its_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unlike the window (D11): a room is what the engine charged, whoever started it."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(
        manager.install_jobs,
        model="qwen3:4b",
        context_tokens=16384,
        managed=False,
        window_measured=4096,
        context_room_measured=2050,
    )
    view = manager.routing().local
    assert view.context_room == 2050


def test_no_room_leaves_the_window_in_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record written before the room was measured holds its ask against the window (D15)."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", context_tokens=16384, window_measured=4096)
    view = manager.routing().local
    assert view.context_room_tokens is None
    assert view.context_room == 4096, "which is what the router did before there was a room"


def test_a_room_is_a_limit_even_where_no_window_was_ever_established(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reused daemon has no window PPMA chose (D11), but it told us what it charged (R13)."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(
        manager.install_jobs,
        model="qwen3:4b",
        context_tokens=16384,
        managed=False,
        context_room_measured=2050,
    )
    view = manager.routing().local
    assert view.context_tokens is None, "PPMA never launched this daemon, so it chose no window"
    assert view.context_room == 2050, "but the engine said what it takes, and that is a room"


def test_a_record_for_another_model_does_not_size_the_bound_one_by_its_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leftover record is a fact about that model, not about the one now bound."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(
        manager.install_jobs,
        model="qwen3:8b",
        context_tokens=16384,
        window_measured=4096,
        context_room_measured=2050,
    )
    assert manager.routing().local.context_room is None


def test_a_reused_runtime_reports_the_window_it_was_measured_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D11 with a measurement: a daemon PPMA never launched still says what it is reading.

    This is the case that used to answer nothing at all. An owner's own Ollama, started without
    ``OLLAMA_CONTEXT_LENGTH``, serves 4K while the catalog advertises 40K, and the router cannot
    hold an ask against a window it was never told — so the install asks.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(
        manager.install_jobs,
        model="qwen3:4b",
        context_tokens=16384,
        managed=False,
        window_measured=4096,
    )
    assert manager.routing().local.context_tokens == 4096


def test_a_reused_runtime_reports_no_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D11: a service that was already answering keeps its own window; PPMA did not choose it."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", context_tokens=16384, managed=False)
    assert manager.routing().local.context_tokens is None


def test_a_record_for_another_model_does_not_size_the_bound_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leftover record is a fact about that model, not about the one now bound."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:8b", context_tokens=16384)
    assert manager.routing().local.context_tokens is None


def test_reattaching_an_older_model_reads_that_models_own_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F21: the bound model's measurements come from its record, not from the newest install.

    Install A, install B, then attach A again — the state an owner reaches by changing their mind
    after a second download. The newest ready record is B's, and it says nothing about A, so
    reading it as A's drops A's measured window, room and build: the router then holds no ask
    against either, which is exactly the over-long prompt §12 says cuts an answer in the middle.
    The card still offers B, because the bytes it may delete are the newest ones on disk.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(
        manager.install_jobs,
        model="qwen3:4b",
        context_tokens=16384,
        window_measured=4096,
        context_room_measured=2050,
        runtime_version="0.32.4",
    )
    _ready_job(manager.install_jobs, model="qwen3:8b", context_tokens=8192)
    view = manager.routing().local
    assert view.model == "qwen3:4b"
    assert view.context_tokens == 4096, "A's own measured window"
    assert view.context_room == 2050, "A's own measured room"
    assert view.runtime_version == "0.32.4", "A's own install build"
    assert view.installed_model == "qwen3:8b", "the card still offers the newest bytes"


def test_reattaching_an_older_model_keeps_its_own_media(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F21: a text-only model reattached after a vision model was installed stays text-only.

    Taking the media classes from the newest record would let a picture-reading claim speak for a
    model that cannot read pictures, so an image ask would be routed here instead of to the API.
    """
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", media=("text",))
    _ready_job(manager.install_jobs, model="qwen3:8b", media=("text", "image"))
    view = manager.routing().local
    assert view.media == ("text",), "the bound model's own classes, not the newer record's"


def test_an_install_that_named_no_window_reports_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record written before the window was kept is not retroactively given one (D15)."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", context_tokens=None)
    assert manager.routing().local.context_tokens is None


def test_the_view_reports_the_build_the_install_was_proved_against(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E04: a profile can only refuse to inherit a score if the build it ran on is named."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", runtime_version="0.32.4")
    assert manager.routing().local.runtime_version == "0.32.4"


def test_a_reused_runtime_still_reports_the_build_it_was_proved_against(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E04, unlike the window (D11): the record saw the daemon whether or not PPMA started it."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b", runtime_version="0.32.4", managed=False)
    assert manager.routing().local.runtime_version == "0.32.4"


def test_a_record_for_another_model_claims_no_build_for_the_bound_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leftover record names the build that model was proved on, not the one bound now."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:8b", runtime_version="0.32.4")
    assert manager.routing().local.runtime_version is None


def test_an_install_that_named_no_build_reports_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record from before the build was kept is not retroactively given one (D15)."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach(model="qwen3:4b"))
    _ready_job(manager.install_jobs, model="qwen3:4b")
    assert manager.routing().local.runtime_version is None


@pytest.mark.anyio
async def test_an_instance_the_owner_runs_is_never_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An attached engine has no handle on any install record, so no restart can own it."""
    launcher = _Launcher()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    view = await manager.restore_local()
    assert launcher.starts == []
    assert view.status == "untested"


@pytest.mark.anyio
async def test_a_runtime_still_running_is_not_started_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = _Launcher(up=True)
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11434")
    view = await manager.restore_local()
    assert launcher.starts == []
    assert _managed_pids(manager.install_jobs) == [777]
    assert view.status == "untested"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure", [OSError("nothing to execute"), ValueError("only a loopback endpoint")]
)
async def test_a_runtime_that_will_not_come_back_says_so(
    failure: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure is reported, never substituted: no other model, no other port, no bypass (D13)."""
    launcher = _Launcher(failure=failure)
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11434")
    view = await manager.restore_local()
    assert launcher.starts == []
    assert view.status == "stopped"
    assert view.detail is not None
    assert "could not start it again" in view.detail
    # The handle stays: the record still names the process the owner can start by hand.
    assert _managed_pids(manager.install_jobs) == [777]


@pytest.mark.anyio
async def test_a_runtime_on_another_port_is_not_restarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = _Launcher()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_process=launcher)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11500")
    await manager.restore_local()
    assert launcher.starts == []


@pytest.mark.anyio
async def test_restoring_without_a_launcher_claims_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host that cannot launch cannot restore; the engine keeps whatever state it had."""
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_process=None)
    manager.attach_local(_attach())
    _started(manager.install_jobs, "http://127.0.0.1:11434")
    view = await manager.restore_local()
    assert view.status == "untested"
    assert _managed_pids(manager.install_jobs) == [777]


def test_starting_the_local_engine_again_is_a_route(client: TestClient) -> None:
    response = client.post("/_local/routing/local/start")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["deployment_mode"] == "none"


def test_starting_the_local_engine_again_needs_the_setup_token(client: TestClient) -> None:
    refused = client.post("/_local/routing/local/start", headers={"X-PPMA-Setup-Token": ""})
    assert refused.status_code == 401


# --- deleting the model PPMA installed (D15, §8.2) ----------------------------------------


def _installed(client: TestClient, runtime: _FakeRuntime) -> str:
    """Run one install to ready and attach it, so deleting has something real to remove."""
    opened = client.post(
        "/_local/routing/local/install",
        json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "del-1"},
    )
    job_id = str(opened.json()["job_id"])
    assert _wait(client, job_id)["phase"] == "ready_unprofiled"
    assert client.post(f"/_local/routing/local/install/{job_id}/attach").status_code == 200
    return job_id


def test_deleting_the_model_leaves_the_owner_on_the_api_engine(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """§8.2/A08: after an uninstall the app answers from the API, and no saved engine is lost."""
    client, runtime = install_client
    # The engines the owner saved before installing anything: the deletion must not touch them,
    # and the second slot stands for the peer/A2A/Worker configuration the doc names (A08).
    saved_api = client.put(
        "/_local/engines/main",
        json={"kind": "openai", "base_url": API_URL.base_url, "model": API_URL.model},
    )
    assert saved_api.status_code == 200
    saved_peer = client.put(
        "/_local/engines/system1",
        json={"kind": "openai", "base_url": "https://peer.example.test/v1", "model": "peer-model"},
    )
    assert saved_peer.status_code == 200
    client.put("/_local/routing", json={"enabled": True, "interactive_deadline_seconds": 12.5})
    job_id = _installed(client, runtime)
    assert client.get("/_local/routing").json()["local"]["model"] == PINNED.model

    response = client.delete("/_local/routing/local/model")
    assert response.status_code == 200
    local = response.json()
    assert local["deployment_mode"] == "none"
    assert local["model"] is None
    assert local["base_url"] is None
    assert local["installed_model"] is None
    assert local["removable"] is False
    assert local["status"] == "not_installed"
    # The daemon was asked to delete exactly the model this install pulled.
    assert all(held.model != PINNED.model for held in runtime.models())
    # The preference and the API engine are not part of the deletion.
    saved = client.get("/_local/routing").json()
    assert saved["settings"]["enabled"] is False
    assert saved["settings"]["interactive_deadline_seconds"] == pytest.approx(12.5)
    assert saved["api_ready"] is True
    engines = client.get("/_local/engines").json()
    assert [view["model"] for view in engines] == [API_URL.model, "peer-model"]
    # The record says where the space went instead of pretending nothing happened.
    assert client.get(f"/_local/routing/local/install/{job_id}").json()["phase"] == "removed"


def test_the_card_names_what_deleting_would_free_before_it_is_deleted(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """PPMA put these bytes here, so the view says so and quotes the manifest's size (§8.2)."""
    client, runtime = install_client
    _installed(client, runtime)
    local = client.get("/_local/routing").json()["local"]
    assert local["installed_model"] == PINNED.model
    assert local["removable"] is True
    assert local["reclaimable_bytes"] == PINNED.download_bytes


def test_a_model_the_owner_already_had_is_never_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D12: the bytes were here before PPMA asked, so removing them would remove their copy."""
    _fixed_machine(monkeypatch)

    class _OwnerHadIt(_FakeRuntime):
        """Already holds the pinned model when the install starts asking."""

        def __init__(self) -> None:
            super().__init__()
            self._held = [PulledModel(model=PINNED.model, digest=PINNED.digest or "", size_bytes=1)]

    runtime = _OwnerHadIt()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        job_id = _installed(client, runtime)
        record = client.get(f"/_local/routing/local/install/{job_id}").json()
        assert record["already_present"] is True
        before = client.get("/_local/routing").json()["local"]
        assert before["removable"] is False

        refused = client.delete("/_local/routing/local/model")
        assert refused.status_code == 409
        assert "not PPMA's to delete" in refused.json()["detail"]
        # Nothing was removed and the engine is still bound: a refusal changes no state.
        assert any(held.model == PINNED.model for held in runtime.models())
        assert client.get("/_local/routing").json()["local"]["model"] == PINNED.model


def test_an_unknown_origin_is_treated_as_not_ours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not knowing may not delete: only a positive "PPMA put these bytes here" may."""
    _fixed_machine(monkeypatch)

    class _Blind(_FakeRuntime):
        """Will not list its store on the first question, then answers normally."""

        blind = True

        def models(self) -> tuple[PulledModel, ...]:
            if self.blind:
                self.blind = False
                raise LocalRuntimeError("the runtime went away", unreachable=True)
            return super().models()

    runtime = _Blind()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        job_id = _installed(client, runtime)
        record = client.get(f"/_local/routing/local/install/{job_id}").json()
        assert record["already_present"] is None
        assert client.get("/_local/routing").json()["local"]["removable"] is False
        refused = client.delete("/_local/routing/local/model")
        assert refused.status_code == 409
        assert any(held.model == PINNED.model for held in runtime.models())


def test_nothing_installed_is_an_answer_not_a_crash(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    client, _runtime = install_client
    response = client.delete("/_local/routing/local/model")
    assert response.status_code == 409
    assert "no installed model" in response.json()["detail"]


def test_deleting_a_model_needs_the_setup_token(
    install_client: tuple[TestClient, _FakeRuntime],
) -> None:
    """An owner-only route: a page from another origin cannot delete a multi-GB download."""
    client, runtime = install_client
    _installed(client, runtime)
    client.headers.pop("X-PPMA-Setup-Token")
    refused = client.delete("/_local/routing/local/model", headers={"X-PPMA-Setup-Token": "wrong"})
    assert refused.status_code == 401
    assert any(held.model == PINNED.model for held in runtime.models())


def test_a_running_install_is_refused_rather_than_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D15: a download is the owner's work, so freeing space never spends it unasked."""
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime(pull_seconds=0.2)
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        # One model is installed and ready; a second install is downloading when the owner asks to
        # free space. Cancelling that download to reclaim the first would destroy their work.
        _installed(client, runtime)
        opened = client.post(
            "/_local/routing/local/install",
            json={"catalog_id": "qwen3-8b", "snapshot_id": "snap-fixed", "idempotency_key": "c-2"},
        )
        job_id = opened.json()["job_id"]
        refused = client.delete("/_local/routing/local/model")
        assert refused.status_code == 409
        assert "cancel it first" in refused.json()["detail"]
        # The download kept going: refusing changed nothing about it.
        assert _wait(client, job_id)["phase"] == "ready_unprofiled"


def test_a_reply_being_written_is_not_deleted_out_from_under_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D15: the delete waits for the local sends already running, then removes the model."""
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        _installed(client, runtime)

        async def scenario() -> bool:
            """Hold one send open while the delete runs, and report whether it waited."""
            manager.local_sends.begin()
            deleting = asyncio.create_task(manager.delete_local_model())
            await asyncio.sleep(0.05)
            waited = not deleting.done()
            manager.local_sends.end()
            await deleting
            return waited

        assert asyncio.run(scenario()) is True
    assert all(held.model != PINNED.model for held in runtime.models())


def test_a_reply_that_outlives_its_own_bound_is_reported_rather_than_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A send still running after the reply bound has broken it: name that and delete nothing."""
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        _installed(client, runtime)
        manager.local_sends.begin()
        monkeypatch.setattr("ppma.bootstrap.engine_runtime.REPLY_DRAIN_SECONDS", 0.0)
        refused = client.delete("/_local/routing/local/model")
        assert refused.status_code == 409
        assert "still being written" in refused.json()["detail"]
        # Nothing was removed, and the record still names the model as installed.
        assert any(held.model == PINNED.model for held in runtime.models())
        assert client.get("/_local/routing").json()["local"]["installed_model"] == PINNED.model


def test_a_delete_that_times_out_puts_the_engine_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delete that removes nothing leaves the owner where they were: bound, and still switched on.

    The release that runs before the wait is what makes the delete safe, but it is not a change the
    owner asked for. Leaving routing off and the binding gone turned "nothing was removed" into a
    move back to the API that no answer mentioned, after a refusal that said it changed nothing.
    """
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        _installed(client, runtime)
        manager.local_sends.begin()
        monkeypatch.setattr("ppma.bootstrap.engine_runtime.REPLY_DRAIN_SECONDS", 0.0)
        refused = client.delete("/_local/routing/local/model")
        assert refused.status_code == 409
        body = client.get("/_local/routing").json()
        assert (body["settings"]["enabled"], body["local"]["model"]) == (True, PINNED.model)
        saved = json.loads((tmp_path / "engines.json").read_text(encoding="utf-8"))
        assert saved["routing"]["enabled"] is True
        assert saved["local"]["binding"]["model"] == PINNED.model


def test_a_delete_the_runtime_refuses_puts_the_engine_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other refusal after the release: the runtime could not remove the files."""

    class _Stuck(_FakeRuntime):
        """Refuses the delete the way a daemon with the model still loaded would."""

        def remove(self, model: str) -> None:
            raise LocalRuntimeError("the store is busy")

    _fixed_machine(monkeypatch)
    runtime = _Stuck()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        _installed(client, runtime)
        refused = client.delete("/_local/routing/local/model")
        assert refused.status_code == 409
        assert "nothing was removed" in refused.json()["detail"]
        body = client.get("/_local/routing").json()
        assert (body["settings"]["enabled"], body["local"]["model"]) == (True, PINNED.model)
        assert any(held.model == PINNED.model for held in runtime.models())


def test_a_save_made_while_the_delete_waits_survives_a_failed_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2034 F16: the restore is a reconciliation, so it may not put a snapshot over a newer save.

    The delete releases the binding, then waits for the replies already writing and for the runtime.
    A save that lands in that window is the owner's newer answer: writing the pre-release snapshot
    back verbatim would delete it from ``engines.json`` and from the card, after an answer that
    only claimed nothing was removed.
    """

    class _SlowStuck(_FakeRuntime):
        """Takes the delete, holds it until the test says so, then refuses it."""

        def __init__(self) -> None:
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()

        def remove(self, model: str) -> None:
            self.entered.set()
            assert self.release.wait(10.0), "the delete was never let go"
            raise LocalRuntimeError("the store is busy")

    _fixed_machine(monkeypatch)
    runtime = _SlowStuck()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        client.put("/_local/routing", json={"enabled": True, "interactive_deadline_seconds": 12.5})
        _installed(client, runtime)

        async def scenario() -> None:
            """Save a new deadline from inside the runtime's window, then let the delete fail."""
            deleting = asyncio.create_task(manager.delete_local_model())
            assert await asyncio.to_thread(runtime.entered.wait, 10.0)
            manager.set_routing(RoutingUpdate(interactive_deadline_seconds=30.0))
            runtime.release.set()
            with pytest.raises(ValueError, match="nothing was removed"):
                await deleting

        asyncio.run(scenario())
        body = client.get("/_local/routing").json()
        # The newer save stands — saved on the released state, which is what the card showed — and
        # the model is still there to bind again, because the runtime refused to remove it.
        assert body["settings"]["interactive_deadline_seconds"] == 30.0
        assert body["settings"]["enabled"] is False
        saved = json.loads((tmp_path / "engines.json").read_text(encoding="utf-8"))
        assert saved["routing"]["interactive_deadline_seconds"] == 30.0
        assert saved["local"]["binding"] is None
        assert any(held.model == PINNED.model for held in runtime.models())


def test_a_cancelled_delete_does_not_rebind_a_model_the_runtime_still_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2034 F17: the worker cannot be recalled, so the answer waits for it rather than guess.

    ``asyncio.to_thread`` does not stop its thread when the awaiting task is cancelled. The request
    is already at the daemon, so only the daemon's own answer says whether the files are gone:
    rebinding at cancellation could point routing at a model that is being deleted, and skipping
    the record would leave the card offering a model the daemon has already removed.
    """

    class _SlowRemove(_FakeRuntime):
        """Removes the model for real, once the test lets the worker go."""

        def __init__(self) -> None:
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()

        def remove(self, model: str) -> None:
            self.entered.set()
            assert self.release.wait(10.0), "the delete was never let go"
            super().remove(model)

    _fixed_machine(monkeypatch)
    runtime = _SlowRemove()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        client.put("/_local/routing", json={"enabled": True})
        job_id = _installed(client, runtime)

        async def scenario() -> None:
            """Cancel the caller while the daemon is working, then let the removal land."""
            deleting = asyncio.create_task(manager.delete_local_model())
            assert await asyncio.to_thread(runtime.entered.wait, 10.0)
            deleting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await deleting
            # The request is out, so nothing may be pointed back at the model yet.
            assert manager.routing().local.model is None
            assert manager.routing().settings.enabled is False
            runtime.release.set()
            record = None
            for _ in range(500):
                record = manager.install_jobs.get(job_id)
                if record is not None and record.phase is InstallPhase.REMOVED:
                    break
                await asyncio.sleep(0.01)
            assert record is not None
            assert record.phase is InstallPhase.REMOVED
            # The stop a successful delete runs is nobody's to await, so give it its turn here
            # rather than letting the loop close over it.
            await asyncio.gather(*manager._pending_stops)

        asyncio.run(scenario())
        assert [held.model for held in runtime.models()] == []
        assert client.get(f"/_local/routing/local/install/{job_id}").json()["phase"] == "removed"
        # The model is gone, so the card must not claim it is bound: it stays as released.
        body = client.get("/_local/routing").json()
        assert body["local"]["model"] is None
        saved = json.loads((tmp_path / "engines.json").read_text(encoding="utf-8"))
        assert saved["local"]["binding"] is None


def test_a_failed_delete_leaves_a_migrated_file_at_todays_policy_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2034 F18: memory and disk have to agree on the version, or the next start un-migrates it.

    The snapshot is the settings loaded before migration, so writing it straight back says "written
    by an older PPMA" while this process has already resolved the migration. The next start reads
    the old version with no dial as "off" and asks for the migration again — a delete that removed
    nothing would have silently switched routing off.
    """

    class _Stuck(_FakeRuntime):
        """Refuses the delete the way a daemon with the model still loaded would."""

        def remove(self, model: str) -> None:
            raise LocalRuntimeError("the store is busy")

    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                # An older build's file: the leftmost dial end meant "local first", and the version
                # it was written at is not this one, so reading it asks for a migration.
                "routing": {
                    "enabled": True,
                    "strictness": 0,
                    "policy_version": "strict-two-end-v0",
                },
            }
        ),
        encoding="utf-8",
    )
    _fixed_machine(monkeypatch)
    runtime = _Stuck()
    manager = _manager(path, monkeypatch, install_runtime=runtime)
    assert manager.routing().migration_required is True
    _walked_install(manager, catalog_id="qwen3-8b", model=PINNED.model, total_bytes=5_000, key="m1")

    with pytest.raises(ValueError, match="nothing was removed"):
        asyncio.run(manager.delete_local_model())

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["routing"]["policy_version"] == POLICY_VERSION
    assert saved["routing"]["enabled"] is True, "the switch comes back as the owner left it"
    reopened = _manager(path, monkeypatch).routing()
    assert (reopened.migration_required, reopened.legacy_policy_version) == (False, None)
    assert reopened.settings.enabled is True


# --- deleting is newest-first, and the model before it comes back (D12, §8.2) ---------------


def _walked_install(
    manager: EngineManager,
    *,
    catalog_id: str,
    model: str,
    total_bytes: int,
    key: str,
) -> str:
    """Open an install and walk it to ready through the store, so two records can coexist.

    The runtime is not involved on purpose: this test is about *which* record the card offers to
    delete, and a real walk of two models would need a daemon answering twice with two different
    digests — which is the install walk's own concern, already covered where it is stepped. Here
    the records are the fact, and only the card's ordering is under test.
    """
    job = manager.install_jobs.start(
        InstallRequest(
            catalog_id=catalog_id,
            model=model,
            digest="sha256:" + "a" * 64,
            snapshot_id="snap-fixed",
            catalog_revision="rev-fixed",
            install_volume="main",
            idempotency_key=key,
            total_bytes=total_bytes,
        )
    )
    # Written before any transfer, because afterwards the store looks the same either way; the
    # delete reads it as its only proof that these bytes are PPMA's (D12).
    manager.install_jobs.record_origin(job.job_id, False)
    walked = job.job_id
    while True:
        record = manager.install_jobs.get(walked)
        assert record is not None
        if record.phase is InstallPhase.READY_UNPROFILED:
            return walked
        manager.install_jobs.advance(walked)


def test_deleting_the_newest_model_offers_the_one_installed_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§8.2/D12: a machine PPMA pulled two models on can reclaim both, one press at a time.

    `removeModelRow` shows one model, so the honest question is not "can the owner delete any
    model" but "do the bytes of the earlier one become reclaimable at all". They do, and only in
    this order: the card offers the newest install, and deleting it makes the one before it the
    offered record. Without that, a second install would silently strand the first on disk.
    """
    runtime = _FakeRuntime()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        # What the daemon would hold after two separate installs, so "the first one survived" is a
        # fact about the store rather than a claim about a mock that never fetched anything.
        runtime.pull("qwen3:8b")
        runtime.pull("llama3.2:3b")
        _walked_install(
            manager, catalog_id="qwen3-8b", model="qwen3:8b", total_bytes=5_000, key="k1"
        )
        _walked_install(
            manager, catalog_id="llama32-3b", model="llama3.2:3b", total_bytes=2_019, key="k2"
        )

        newest = client.get("/_local/routing").json()["local"]
        assert (newest["installed_model"], newest["removable"]) == ("llama3.2:3b", True)
        assert newest["reclaimable_bytes"] == 2_019, "the bytes offered are the ones being deleted"

        first = client.delete("/_local/routing/local/model")
        assert first.status_code == 200
        older = first.json()
        assert (older["installed_model"], older["removable"]) == ("qwen3:8b", True)
        assert older["reclaimable_bytes"] == 5_000, "the older record's own size, not the newer's"
        assert [held.model for held in runtime.models()] == ["qwen3:8b"], "one model was deleted"

        second = client.delete("/_local/routing/local/model")
        assert second.status_code == 200
        emptied = second.json()
        assert (emptied["installed_model"], emptied["removable"]) == (None, False)
        assert runtime.models() == ()

        # Nothing is left to offer, and a third press is answered rather than attempted.
        assert client.get("/_local/routing").json()["local"]["removable"] is False
        refused = client.delete("/_local/routing/local/model")
        assert refused.status_code == 409
        assert "no installed model to delete" in refused.json()["detail"]


# --- a deleted binding stops the next local send (S12, §8.1) -------------------------------


class _CountingAgent:
    """A stand-in engine that answers at once and says how often it was asked."""

    def __init__(self, label: str) -> None:
        self._label = label
        self.calls = 0

    @property
    def name(self) -> str:
        return self._label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.calls += 1
        return AskAnswer(
            text=f"an answer from the {self._label} engine",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter=self._label, model=f"{self._label}-model", at=datetime.now(UTC)
            ),
            usage=Usage(),
        )


def _reply_request() -> AskRequest:
    """One interactive reply, the task routing is bound to (§11)."""
    return AskRequest(
        task="converse.reply",
        instructions="Reply to the owner.",
        question="hello",
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
    )


def test_after_the_model_is_deleted_the_next_reply_never_reaches_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S12/§8.1: a deleted binding stops the next local send, even at a local-first dial."""
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        client.put(
            "/_local/engines/main",
            json={"kind": "openai", "base_url": API_URL.base_url, "model": API_URL.model},
        )
        # The switch is on, so the local engine is the one tried first.
        client.put(
            "/_local/routing",
            json={"enabled": True, "interactive_deadline_seconds": 30},
        )
        _installed(client, runtime)
        assert manager.local_agent is not None, "the install bound a local engine to delete"
        assert manager.routing().settings.enabled is True

        api = _CountingAgent("api")
        local = _CountingAgent("local")

        def router() -> LocalRouterAgent:
            """The same wiring before and after: the stand-in answers only while one is bound."""
            return LocalRouterAgent(
                api,
                lambda: local if manager.local_agent is not None else None,
                state=manager.routing,
                sends=manager.local_sends,
            )

        # With the binding still there the dial's first target is the one that answers, so the
        # stand-in below is reachable and the contrast after the delete is a real one.
        before = asyncio.run(router().ask(_reply_request()))
        assert before.provenance.adapter == "local"
        assert (local.calls, api.calls) == (1, 0)

        client.delete("/_local/routing/local/model")
        assert manager.local_agent is None, "the deleted model is no longer a target"

        after = asyncio.run(router().ask(_reply_request()))
        assert after.provenance.adapter == "api"
        assert local.calls == 1, "nothing was sent to a model that is no longer bound"
        assert api.calls == 1

    assert all(held.model != PINNED.model for held in runtime.models())


def test_revoking_the_api_clearance_costs_no_new_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S02: the withdrawal binds the engine's next ask, checked by the engine itself.

    The paid engine's clearance is checked when an ask reaches it, not by the routing view, so the
    view may still report the engine as ready after the owner withdrew the clearance. With the
    switch off every ask goes to that engine, so this is where the check has to hold: the refusal
    must cost no send at all, and it must not fall back to the local model either (§8.3.2).
    """
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    engine = _CountingAgent("api")
    # The built engine counts the asks that reached it rather than the ones the router tried. No
    # slot is configured yet, so this replaces the stand-in `_manager` set up before any ask.
    monkeypatch.setattr(
        EngineManager, "_build", lambda self, value, secret: engine if value["kind"] else None
    )
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        client.put(
            "/_local/engines/main",
            json={"kind": "openai", "base_url": API_URL.base_url, "model": API_URL.model},
        )
        # The owner cleared the paid engine for every label a reply can carry. The switch is off,
        # so that engine is the only one an ask may reach.
        granted = client.put(
            "/_local/engines/main/trust",
            json={"trust": "approved-cloud", "cleared": sorted(SENSITIVE)},
        )
        assert granted.status_code == 200
        _installed(client, runtime)
        # Attaching the new model opted the switch in, and this test is about the API leg.
        client.put(
            "/_local/routing",
            json={"enabled": False, "interactive_deadline_seconds": 30},
        )
        assert manager.routing().settings.enabled is False
        local = _CountingAgent("local")
        router = LocalRouterAgent(
            manager.agent,
            lambda: local if manager.local_agent is not None else None,
            state=manager.routing,
            sends=manager.local_sends,
        )
        first = asyncio.run(router.ask(_reply_request()))
        assert first.provenance.adapter == "api"
        assert (engine.calls, local.calls) == (1, 0), "with the switch off the API is the only leg"

        # The withdrawal clears nothing; the next ask must not spend a permission the view still
        # reports, and must not need the owner to change the switch as well.
        revoked = client.put("/_local/engines/main/trust", json={"trust": "cloud"})
        assert revoked.status_code == 200
        assert manager.routing().api_ready is True, "the engine is still configured"

        with pytest.raises(NotClearedError):
            asyncio.run(router.ask(_reply_request()))
        assert engine.calls == 1, "a revoked engine received the ask anyway"
        # §8.3.2: off never reaches the local model, not even as a fallback for a refused API.
        assert local.calls == 0

    assert manager.routing().local.trust == "local", "the withdrawal is the paid engine's only"


def test_deleting_the_local_model_leaves_every_other_engine_slot_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§20 A08: uninstalling local returns the install to API-only and touches nothing else.

    Trying the local model must stay reversible. The paid engine the owner configured before #773,
    the worker switches and the remembered per-task choices are not part of a local decision, so a
    delete that rewrote them would make the experiment a one-way door — and an owner who cannot
    undo an install will not try one.
    """
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime()
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        client.put(
            "/_local/engines/main",
            json={"kind": "openai", "base_url": API_URL.base_url, "model": API_URL.model},
        )
        client.put(
            "/_local/routing",
            json={"enabled": True, "interactive_deadline_seconds": 30},
        )
        _installed(client, runtime)
        assert manager.routing().api_ready is True
        before = json.loads(path.read_text(encoding="utf-8"))

        client.delete("/_local/routing/local/model")

    after = json.loads(path.read_text(encoding="utf-8"))
    view = manager.routing()
    assert view.local.deployment_mode == "none", "the local engine is gone"
    assert view.settings.enabled is False, "an install with no local model is API-only"
    assert view.api_ready is True, "the paid engine is still there to answer"
    assert after["slots"] == before["slots"], "no engine slot was rewritten by the delete"
    assert after["dispatch"] == before["dispatch"], "the worker switches are not a local setting"
    assert after["remembered"] == before["remembered"], "no remembered choice was dropped"
    assert after["local"] == {
        "deployment_mode": "none",
        "binding": None,
        "trust": before["local"]["trust"],
        "catalog_selection": None,
    }, "only the local section changed, and it holds no binding and no credential"


def test_turning_routing_off_does_not_pretend_to_withdraw_a_permission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S12: the switch stops the sends; it is not a clearance change and must not read as one."""
    _fixed_machine(monkeypatch)
    runtime = _FakeRuntime()
    manager = _manager(tmp_path / "engines.json", monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        _installed(client, runtime)
        attached = client.get("/_local/routing").json()["local"]
        assert attached["trust"] == "local"
        cleared = attached["cleared"]
        assert cleared, "the install cleared the local engine for the sensitive labels"

        client.put("/_local/routing", json={"enabled": False})
        off = client.get("/_local/routing").json()
        assert off["settings"]["enabled"] is False
        # Off is a routing preference: the engine stays bound and keeps every label it was
        # cleared for, so turning it back on needs no new grant and off is never a revoke.
        assert off["local"]["trust"] == "local"
        assert off["local"]["cleared"] == cleared
        assert manager.local_agent is not None

        api = _CountingAgent("api")
        local = _CountingAgent("local")
        router = LocalRouterAgent(
            api,
            lambda: local if manager.local_agent is not None else None,
            state=manager.routing,
            sends=manager.local_sends,
        )
        answer = asyncio.run(router.ask(_reply_request()))
        assert answer.provenance.adapter == "api"
        assert (local.calls, api.calls) == (0, 1)


def test_native_request_context_is_separate_from_old_install_measurements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_module, "local_context_window", lambda _model: 32768)
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.attach_local(_attach())
    _ready_job(
        manager.install_jobs,
        model="qwen3:4b",
        context_tokens=4096,
        window_measured=4096,
        context_room_measured=2050,
    )
    local = manager.routing().local
    assert local.request_context_tokens == 32768
    assert local.context_tokens == 4096
    assert local.context_room_tokens == 2050
