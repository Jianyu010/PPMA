"""Issue #289: offline coverage for engine settings, hot swapping and the local API.

The §20 case this file carries by name: S10 (a key is URL-scoped — it is never handed to another
endpoint, a keychain entry saved for one URL is not used for another, and clearing the key box
deletes the vault entry in both forms, so returning to the old URL later cannot bring the old key
back).
"""

import asyncio
import io
import json
import logging
import shutil
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ppma.api.engine_settings import router_for
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    OptionsShape,
    TextShape,
)
from ppma.hyper_agent.ports.engine_profiles import (
    ProfileActivation,
    ProfileCreate,
    ProvidedCredential,
)
from ppma.hyper_agent.ports.errors import (
    EngineUnavailableError,
    NotClearedError,
    ProviderUnavailableError,
)
from ppma.hyper_agent.ports.settings import (
    DispatchCheckIn,
    EngineUpdate,
    Kind,
    SettingsConflict,
    Slot,
    TokenPrices,
    TrustUpdate,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage


class MemorySecrets:
    """Offline, non-production stand-in for the OS keychain."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, slot: str) -> str | None:
        return self.data.get(slot)

    def set(self, slot: str, secret: str) -> None:
        self.data[slot] = secret

    def delete(self, slot: str) -> None:
        self.data.pop(slot, None)


class ReplyAgent:
    """Predictable local agent; never makes a network or CLI call."""

    def __init__(self, label: str, *, fail: bool = False) -> None:
        self.label = label
        self.fail = fail

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        if self.fail:
            raise RuntimeError("simulated failure")
        return AskAnswer(
            text="OK" if isinstance(request.shape, TextShape) else None,
            json=None,
            options=({"yes": 1.0, "no": 0.0} if isinstance(request.shape, OptionsShape) else None),
            calibrated=False,
            provenance=ModelProvenance(adapter=self.label, model=self.label, at=datetime.now(UTC)),
            usage=Usage(input_tokens=2, output_tokens=1),
        )


class RefusingAgent:
    """An S1 engine that refuses a label: the refusal is preflight, so nothing is sent."""

    @property
    def name(self) -> str:
        return "system1"

    async def ask(self, request: AskRequest) -> AskAnswer:
        raise NotClearedError(
            "The system-1 engine is not cleared for this label",
            engine="system1",
            level="cloud",
            missing=frozenset({"health"}),
            task=request.task,
        )


def _ask(*, s1: bool = False) -> AskRequest:
    return AskRequest(
        task="test",
        instructions="test",
        question="test",
        shape=OptionsShape(("yes", "no")) if s1 else TextShape(),
        budget=AskBudget(max_seconds=1),
        # General information: every engine may see it, whatever its trust (ADR-0033).
        sensitivity=frozenset({"general"}),
    )


def test_missing_main_is_not_silently_replaced_with_fake() -> None:
    switch = RuntimeAgent()
    with pytest.raises(EngineUnavailableError, match="No AI engine"):
        asyncio.run(switch.ask(_ask()))


def test_runtime_switch_and_system1_fallback() -> None:
    switch = RuntimeAgent()
    first = ReplyAgent("main-v1")
    second = ReplyAgent("main-v2")
    system1 = ReplyAgent("system1")
    switch.replace("main", first)
    assert asyncio.run(switch.ask(_ask(s1=True))).provenance.adapter == "main-v1"
    switch.replace("system1", system1)
    assert asyncio.run(switch.ask(_ask(s1=True))).provenance.adapter == "system1"
    switch.replace("main", second)
    assert asyncio.run(switch.ask(_ask())).provenance.adapter == "main-v2"
    switch.replace("system1", None)
    assert asyncio.run(switch.ask(_ask(s1=True))).provenance.adapter == "main-v2"


def test_a_fallback_answer_is_main_and_never_calibrated() -> None:
    """#155: when S1 refuses, main answers; the answer names main and says ``calibrated=False``.

    The core trusts both fields to tell an S1 decision from a fallback one (invariant 10), so a
    fallback that came back looking like a calibrated S1 answer would break the escalation rule.
    """
    switch = RuntimeAgent()
    switch.replace("main", ReplyAgent("main-v1"))
    switch.replace("system1", RefusingAgent())
    answer = asyncio.run(switch.ask(_ask(s1=True)))
    assert answer.provenance.adapter == "main-v1"
    assert answer.calibrated is False
    assert answer.options is not None
    assert answer.text is None


@pytest.mark.anyio
async def test_model_discovery_cannot_clear_generation_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ppma.bootstrap.engine_runtime._model_ready", lambda *args: (True, None))
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://example.test/v1", model="stub")
    )
    manager._record("main", False)
    assert (await manager.refresh_health())[0].status == "failing"

    async def success(selected: Agent) -> tuple[bool, str | None]:
        return True, None

    monkeypatch.setattr(EngineManager, "_connection_probe", staticmethod(success))
    assert (await manager.test("main")).status == "works"
    manager._last_health["main"] = 0
    assert (await manager.refresh_health())[0].status == "works"


def test_secrets_never_enter_settings_file_and_survive_restart(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    manager = EngineManager(path=path, secrets=keychain)
    manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://models.example.test/v1",
            model="test-model",
            api_key="a-test-secret",
        ),
    )
    # The key is stored in the keychain bound to the URL it was saved for (#936).
    assert json.loads(keychain.data["main"]) == {
        "base_url": "https://models.example.test/v1",
        "key": "a-test-secret",
    }
    raw = path.read_text(encoding="utf-8")
    assert "a-test-secret" not in raw
    assert json.loads(raw)["slots"]["main"]["model"] == "test-model"
    reopened = EngineManager(path=path, secrets=keychain)
    assert reopened.views()[0].has_api_key
    assert reopened.views()[0].status == "untested"
    reopened.update("main", EngineUpdate(kind=None, forget=True))
    assert "main" not in keychain.data


def test_endpoint_switch_clears_prior_provider_key(tmp_path: Path) -> None:
    keychain = MemorySecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=keychain)
    manager.update(
        "main",
        EngineUpdate(
            kind="openai", base_url="https://old.example/v1", model="m", api_key="private"
        ),
    )
    changed = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://new.example/v1", model="m")
    )
    assert not changed.has_api_key
    assert "main" not in keychain.data


def test_test_connection_updates_health_without_dialling_real_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager, "_build", lambda value, secret: ReplyAgent("stub") if value["kind"] else None
    )
    manager.update("main", EngineUpdate(kind="claude-code"))
    assert manager.views()[0].status == "untested"
    assert asyncio.run(manager.test("main")).status == "works"
    manager.agent.replace("main", ReplyAgent("failing", fail=True))
    assert asyncio.run(manager.test("main")).status == "failing"


@pytest.mark.anyio
async def test_jiuwenswarm_test_waits_for_agent_card_before_one_bounded_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cold gateway is polled by its Agent Card before the single synthetic SendMessage."""
    from ppma.bootstrap import engine_runtime

    events: list[str] = []
    budgets: list[float] = []

    class OrderedReply(ReplyAgent):
        async def ask(self, request: AskRequest) -> AskAnswer:
            events.append("ask")
            max_seconds = request.budget.max_seconds
            assert max_seconds is not None
            budgets.append(max_seconds)
            return await super().ask(request)

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager, "_build", lambda value, secret: OrderedReply("stub") if value["kind"] else None
    )
    card_results = iter(
        [
            (False, "A2A gateway could not be reached", True),
            (True, "JiuwenSwarm gateway 0.1.0 reachable", False),
        ]
    )

    def card_probe(
        config: dict[str, Any], token: str | None, timeout: float
    ) -> tuple[bool, str | None, bool]:
        events.append("card")
        assert token is None
        return next(card_results)

    monkeypatch.setattr(manager, "_a2a_card_probe", card_probe)
    monkeypatch.setattr(engine_runtime, "A2A_READINESS_INTERVAL", 0.0)
    manager.update(
        "main",
        EngineUpdate(
            kind="jiuwenswarm-a2a",
            base_url="http://127.0.0.1:19100/a2a",
            allow_insecure_http=True,
            a2a_attested=True,
        ),
    )

    result = await manager.test("main")

    assert result.status == "works"
    assert events == ["card", "card", "ask"]
    assert len(budgets) == 1
    assert budgets[0] > 30


@pytest.mark.anyio
async def test_jiuwenswarm_test_does_not_send_an_ask_after_permanent_card_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bad auth/protocol/config is not retried as a cold start and never triggers inference."""
    events: list[str] = []

    class NoAsk(ReplyAgent):
        async def ask(self, request: AskRequest) -> AskAnswer:
            events.append("ask")
            return await super().ask(request)

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: NoAsk("stub"))
    monkeypatch.setattr(
        manager,
        "_a2a_card_probe",
        lambda config, token, timeout: (
            False,
            "A2A gateway refused the request (HTTP 401)",
            False,
        ),
    )
    manager.update(
        "main",
        EngineUpdate(
            kind="jiuwenswarm-a2a",
            base_url="http://127.0.0.1:19100/a2a",
            allow_insecure_http=True,
            a2a_attested=True,
        ),
    )

    result = await manager.test("main")

    assert result.status == "failing"
    assert "HTTP 401" in (result.detail or "")
    assert events == []


@pytest.mark.anyio
async def test_jiuwenswarm_draft_probe_uses_only_its_draft_token_for_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A draft URL/token is tested as entered; it never borrows a saved endpoint's token."""
    tokens: list[str | None] = []
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent("draft"))

    def card_probe(
        config: dict[str, Any], token: str | None, timeout: float
    ) -> tuple[bool, str | None, bool]:
        tokens.append(token)
        return True, "JiuwenSwarm gateway reachable", False

    monkeypatch.setattr(manager, "_a2a_card_probe", card_probe)
    view = await manager.probe(
        "main",
        EngineUpdate(
            kind="jiuwenswarm-a2a",
            base_url="http://127.0.0.1:19100/a2a",
            api_key="draft-token",
            allow_insecure_http=True,
            a2a_attested=True,
        ),
    )

    assert view.status == "works"
    assert tokens == ["draft-token"]
    assert manager.views()[0].status == "not_configured"


@pytest.mark.anyio
async def test_jiuwenswarm_test_stops_when_agent_card_never_becomes_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated transient readiness failures consume one deadline and do not submit a task."""
    from ppma.bootstrap import engine_runtime

    events: list[str] = []

    class NoAsk(ReplyAgent):
        async def ask(self, request: AskRequest) -> AskAnswer:
            events.append("ask")
            return await super().ask(request)

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: NoAsk("stub"))
    monkeypatch.setattr(
        manager,
        "_a2a_card_probe",
        lambda config, token, timeout: (
            False,
            "A2A gateway could not be reached",
            True,
        ),
    )
    monkeypatch.setattr(engine_runtime, "A2A_CONNECTION_TEST_TIMEOUT", 0.01)
    monkeypatch.setattr(engine_runtime, "A2A_READINESS_INTERVAL", 0.001)
    manager.update(
        "main",
        EngineUpdate(
            kind="jiuwenswarm-a2a",
            base_url="http://127.0.0.1:19100/a2a",
            allow_insecure_http=True,
            a2a_attested=True,
        ),
    )

    result = await manager.test("main")

    assert result.status == "failing"
    assert "did not become ready" in (result.detail or "")
    assert events == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("reply", "expected"),
    [("OK", True), ("OK — connection ready", True), ("   ", False)],
)
async def test_connection_test_accepts_real_response_not_only_literal_ok(
    tmp_path: Path, reply: str, expected: bool
) -> None:
    """#536: a usable provider answer need not match the prompt word for word."""

    class FlexibleReply(ReplyAgent):
        async def ask(self, request: AskRequest) -> AskAnswer:
            from dataclasses import replace

            return replace(await super().ask(request), text=reply)

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    assert (await manager._connection_probe(FlexibleReply("cli")))[0] is expected


@pytest.mark.anyio
async def test_cli_verified_result_is_not_overwritten_by_auth_status_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The login-status command is weaker evidence than actual CLI inference (#536)."""
    from ppma.bootstrap import engine_runtime

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager,
        "_build",
        lambda value, secret: ReplyAgent(value["kind"]) if value["kind"] else None,
    )
    calls: list[str] = []

    def auth_status(kind: str, hidden: Path) -> tuple[bool, str | None]:
        calls.append(kind)
        return False, "CLI login check unavailable or timed out"

    monkeypatch.setattr(engine_runtime, "_cli_ready", auth_status)
    monkeypatch.setattr(engine_runtime, "HEALTH_INTERVAL", 0.0)
    manager.update("main", EngineUpdate(kind="claude-code"))
    assert (await manager.refresh_health())[0].status == "failing"
    assert calls == ["claude-code"]
    assert (await manager.test("main")).status == "works"
    assert (await manager.refresh_health())[0].status == "works"
    assert calls == ["claude-code", "claude-code"], "the poll stays live but cannot erase success"

    # A real failure remains visible; an uncertain login failure cannot clear it.
    manager.agent.replace("main", ReplyAgent("broken", fail=True))
    with pytest.raises(RuntimeError, match="simulated failure"):
        await manager.agent.ask(_ask())
    assert (await manager.refresh_health())[0].status == "failing"
    assert manager.views()[0].detail == "The last model request failed"
    assert calls == ["claude-code"] * 3

    # A successful login probe can restore readiness after a failed real ask.
    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda kind, hidden: (True, None))
    assert (await manager.refresh_health())[0].status == "works"
    # Even verified success yields to definitive executable removal.
    manager.agent.replace("main", ReplyAgent("recovered"))
    assert (await manager.test("main")).status == "works"
    monkeypatch.setattr(
        engine_runtime, "_cli_ready", lambda kind, hidden: (False, "claude CLI is not installed")
    )
    assert (await manager.refresh_health())[0].status == "failing"

    # Hot swapping discards the old evidence; the next CLI gets its own probe.
    monkeypatch.setattr(engine_runtime, "_cli_ready", auth_status)
    manager.update("main", EngineUpdate(kind="codex"))
    assert manager.views()[0].status == "untested"
    assert (await manager.refresh_health())[0].status == "failing"
    assert calls == ["claude-code", "claude-code", "claude-code", "codex"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "failure"),
    [
        ("claude-code", "claude is not logged in"),
        ("codex", "codex is not logged in"),
        ("opencode", "No authenticated opencode provider"),
    ],
)
async def test_explicit_cli_logout_revokes_previous_success_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: Kind, failure: str
) -> None:
    """A completed CLI answer cannot keep the health badge green after logout (#376)."""
    from ppma.bootstrap import engine_runtime

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager,
        "_build",
        lambda value, secret: ReplyAgent(value["kind"]) if value["kind"] else None,
    )
    monkeypatch.setattr(engine_runtime, "HEALTH_INTERVAL", 0.0)
    manager.update("main", EngineUpdate(kind=kind))
    assert (await manager.test("main")).status == "works"

    # Unlike an inconclusive probe timeout, auth revocation is definitive.
    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda current, hidden: (False, failure))
    disconnected = (await manager.refresh_health())[0]
    assert disconnected.status == "failing"
    assert disconnected.detail == failure

    # A restored login is detected automatically without another paid inference.
    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda current, hidden: (True, None))
    recovered = (await manager.refresh_health())[0]
    assert recovered.status == "works"
    assert recovered.detail is None


@pytest.mark.parametrize(
    ("kind", "returncode", "stdout", "stderr", "expected"),
    [
        (
            "claude-code",
            1,
            b'{"loggedIn":false}',
            b"",
            (False, "claude is not logged in"),
        ),
        (
            "claude-code",
            1,
            b"",
            b"Temporary CLI auth status error",
            (False, "CLI login check unavailable or failed"),
        ),
        ("codex", 1, b"", b"Not logged in\n", (False, "codex is not logged in")),
        ("codex", 0, b"Not logged in\n", b"", (False, "codex is not logged in")),
        (
            "codex",
            0,
            b"Error: Not logged in - run codex login",
            b"",
            (False, "codex is not logged in"),
        ),
        (
            "codex",
            1,
            b"",
            b"Error checking login status: unreadable config",
            (False, "CLI login check unavailable or failed"),
        ),
        (
            "opencode",
            0,
            b"No credentials",
            b"",
            (False, "No authenticated opencode provider"),
        ),
        (
            "opencode",
            1,
            b"",
            b"Transient auth subprocess failure",
            (False, "CLI login check unavailable or failed"),
        ),
        ("codex", 0, b"Logged in using ChatGPT", b"", (True, None)),
        ("opencode", 0, b"10 credentials", b"", (True, None)),
        ("opencode", 0, b"100 credentials", b"", (True, None)),
        (
            "opencode",
            0,
            b"Credentials file\n\xe2\x80\x94 0 credentials\n",
            b"",
            (False, "No authenticated opencode provider"),
        ),
        ("opencode", 0, b"\xe2\x80\x94 10 credentials", b"", (True, None)),
        (
            "opencode",
            1,
            b"error: no credentials file found",
            b"",
            (False, "CLI login check unavailable or failed"),
        ),
        (
            "opencode",
            1,
            b"0 credentials",
            b"",
            (False, "No authenticated opencode provider"),
        ),
        (
            "codex",
            1,
            b"Error checking if not logged in",
            b"",
            (False, "CLI login check unavailable or failed"),
        ),
        ("codex", 1, b"NOT LOGGED IN!\n", b"", (False, "codex is not logged in")),
        (
            "claude-code",
            0,
            b"",
            b'{"loggedIn":false}\n',
            (False, "claude is not logged in"),
        ),
        (
            "claude-code",
            1,
            b'warning: refreshed\n{"loggedIn":false}\n',
            b"",
            (False, "claude is not logged in"),
        ),
        ("opencode", 0, b"", b"", (False, "CLI login check unavailable or failed")),
    ],
)
def test_cli_login_status_only_claims_logout_from_explicit_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    returncode: int,
    stdout: bytes,
    stderr: bytes,
    expected: tuple[bool, str | None],
) -> None:
    """A CLI crash/non-zero exit is weaker than a prior verified model answer."""
    import shutil
    import subprocess

    from ppma.bootstrap import engine_runtime

    monkeypatch.setattr(shutil, "which", lambda executable: "/usr/bin/stub")
    monkeypatch.setattr(engine_runtime, "sandboxed", lambda argv, hidden, *, environ: tuple(argv))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, returncode, stdout, stderr),
    )
    assert engine_runtime._cli_ready(kind, tmp_path) == expected


@pytest.mark.parametrize(
    ("kind", "platform", "sandbox", "windows_warning"),
    [
        ("claude-code", "win32", None, True),
        ("codex", "win32", "strict", True),
        ("opencode", "win32", None, True),
        ("codex", "win32", "off", False),
        ("codex", "linux", None, False),
        ("openai", "win32", None, False),
    ],
)
def test_windows_cli_failure_detail_is_scoped_to_unisolated_cli_policy(
    kind: str, platform: str, sandbox: str | None, windows_warning: bool
) -> None:
    from ppma.bootstrap.engine_runtime import _connection_failure_detail

    detail = _connection_failure_detail(kind, platform, sandbox)
    assert ("Windows CLI isolation is unavailable" in detail) is windows_warning
    if windows_warning:
        assert "for this session" in detail


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["claude-code", "codex", "opencode"])
async def test_windows_cli_health_poll_reports_isolation_not_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    """F11: live polling explains Windows fail-closed without a Test click."""
    from types import SimpleNamespace

    from ppma.bootstrap import engine_runtime

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent(value["kind"]))
    monkeypatch.setattr(engine_runtime, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(engine_runtime, "HEALTH_INTERVAL", 0.0)
    monkeypatch.setattr(
        engine_runtime,
        "_cli_ready",
        lambda name, hidden: (False, "CLI login check unavailable or timed out"),
    )
    monkeypatch.delenv("PPMA_AGENT_SANDBOX", raising=False)
    manager.update("main", EngineUpdate(kind=kind))

    blocked = (await manager.refresh_health())[0]
    assert blocked.status == "failing"
    assert blocked.detail is not None
    assert "Windows CLI isolation is unavailable" in blocked.detail
    assert "Allow unisolated CLI for this session" in blocked.detail

    # Opt-in affects only messaging when the CLI readiness itself still fails.
    monkeypatch.setenv("PPMA_AGENT_SANDBOX", "off")
    unisolated = (await manager.refresh_health())[0]
    assert unisolated.detail == "CLI login check unavailable or timed out"

    # Definite missing executables are never obscured by the sandbox explanation.
    monkeypatch.delenv("PPMA_AGENT_SANDBOX")
    monkeypatch.setattr(
        engine_runtime, "_cli_ready", lambda name, hidden: (False, "CLI is not installed")
    )
    missing = (await manager.refresh_health())[0]
    assert missing.detail == "CLI is not installed"

    # Unexpected probe errors are not sandbox refusals; never suggest weakening isolation.
    def broken_probe(name: str, hidden: Path) -> tuple[bool, str | None]:
        raise RuntimeError("unexpected readiness failure")

    monkeypatch.setattr(engine_runtime, "_cli_ready", broken_probe)
    unexpected = (await manager.refresh_health())[0]
    assert unexpected.status == "failing"
    assert unexpected.detail == "Readiness probe failed"


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["claude-code", "codex", "opencode"])
async def test_inconclusive_cli_status_failure_preserves_verified_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: Kind
) -> None:
    """A status-command failure cannot override a previously successful real ask."""
    from ppma.bootstrap import engine_runtime

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent(value["kind"]))
    monkeypatch.setattr(engine_runtime, "HEALTH_INTERVAL", 0.0)
    manager.update("main", EngineUpdate(kind=kind))
    assert (await manager.test("main")).status == "works"
    monkeypatch.setattr(
        engine_runtime,
        "_cli_ready",
        lambda current, hidden: (False, "CLI login check unavailable or failed"),
    )
    assert (await manager.refresh_health())[0].status == "works"


@pytest.mark.anyio
async def test_in_flight_cli_readiness_cannot_undo_concurrent_successful_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from ppma.bootstrap import engine_runtime

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent("working"))
    manager.update("main", EngineUpdate(kind="claude-code"))
    entered, release = threading.Event(), threading.Event()

    def slow_auth(kind: str, hidden: Path) -> tuple[bool, str | None]:
        entered.set()
        assert release.wait(3)
        return False, "stale login result"

    monkeypatch.setattr(engine_runtime, "_cli_ready", slow_auth)
    refresh = asyncio.create_task(manager.refresh_health())
    assert await asyncio.to_thread(entered.wait, 3)
    assert (await manager.test("main")).status == "works"
    release.set()
    await refresh
    view = manager.views()[0]
    assert view.status == "works"
    assert view.detail is None


def test_local_settings_api_and_browser_origin_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager, "_build", lambda value, secret: ReplyAgent("stub") if value["kind"] else None
    )
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)) as client:
        assert client.get("/_local/engines").status_code == 401
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        initial = client.get("/_local/engines")
        assert initial.status_code == 200
        assert initial.json()[0]["status"] == "not_configured"
        denied = client.put(
            "/_local/engines/main",
            json={"kind": "claude-code"},
            headers={"origin": "https://evil.example"},
        )
        assert denied.status_code == 403
        updated = client.put("/_local/engines/main", json={"kind": "claude-code"})
        assert updated.status_code == 200
        assert updated.json()["status"] == "untested"
        checked = client.post("/_local/engines/main/test")
        assert checked.status_code == 200
        assert checked.json()["status"] == "works"
        saved = client.put(
            "/_local/engines/main",
            json={
                "kind": "openai",
                "base_url": "https://models.example.test/v1",
                "model": "m",
                "api_key": "private-password",
            },
        )
        assert saved.status_code == 200
        assert saved.json()["has_api_key"] is True
        assert "private-password" not in saved.text
        assert "private-password" not in client.get("/_local/engines").text


def test_setup_token_is_owner_only_and_stable(tmp_path: Path) -> None:
    from os import name, stat

    one = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    two = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    assert one.setup_token == two.setup_token
    assert len(one.setup_token) >= 32
    if name == "posix":
        assert stat(tmp_path / "setup-token").st_mode & 0o077 == 0


def test_local_profile_starts_without_configured_engine(tmp_path: Path) -> None:
    from ppma.bootstrap import build

    settings_file = tmp_path / "engine-settings.json"
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings_file,
    )
    token = (tmp_path / "setup-token").read_text(encoding="ascii").strip()
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)) as client:
        response = client.get("/_local/engines", headers={"X-PPMA-Setup-Token": token})
        assert response.status_code == 200
        assert response.json()[0]["status"] == "not_configured"


def test_insecure_remote_http_requires_explicit_consent(tmp_path: Path) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    with pytest.raises(ValueError, match="HTTPS"):
        manager.update(
            "main",
            EngineUpdate(kind="openai", base_url="http://models.example", model="m"),
        )
    with pytest.raises(ValueError, match="System-1"):
        manager.update("system1", EngineUpdate(kind="claude-code"))


@pytest.mark.anyio
async def test_live_health_poll_detects_failure_and_recovery_without_erasing_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ppma.bootstrap import engine_runtime

    keychain = MemorySecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=keychain)
    monkeypatch.setattr(
        manager,
        "_build",
        lambda value, secret: ReplyAgent(value["model"]) if value["kind"] else None,
    )
    results = iter([(True, None), (False, "unreachable"), (True, None)])
    calls: list[tuple[str, str, str | None]] = []

    def fake_models(url: str, model: str, key: str | None) -> tuple[bool, str | None]:
        calls.append((url, model, key))
        return next(results)

    monkeypatch.setattr(engine_runtime, "_model_ready", fake_models)
    monkeypatch.setattr(engine_runtime, "HEALTH_INTERVAL", 0.0)
    manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://models.test/v1",
            model="test",
            api_key="private-test-key",
        ),
    )
    statuses = [(await manager.refresh_health())[0].status for _ in range(3)]
    assert statuses == ["works", "failing", "works"]
    assert len(calls) == 3
    assert all(key == "private-test-key" for _, _, key in calls)
    assert json.loads(keychain.data["main"]) == {
        "base_url": "https://models.test/v1",
        "key": "private-test-key",
    }
    assert manager.views()[0].model == "test"


@pytest.mark.anyio
async def test_manager_hot_swaps_providers_on_the_same_core_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager,
        "_build",
        lambda value, secret: (
            ReplyAgent(value.get("model") or value["kind"]) if value["kind"] else None
        ),
    )
    stable = manager.agent
    manager.update(
        "main",
        EngineUpdate(
            kind="openai", base_url="https://models.test/v1", model="first", api_key="test-key"
        ),
    )
    first = await stable.ask(_ask())
    manager.update("main", EngineUpdate(kind="codex", model="second"))
    second = await stable.ask(_ask())
    assert manager.agent is stable
    assert first.provenance.adapter == "first"
    assert second.provenance.adapter == "second"
    assert manager.views()[0].kind == "codex"


def test_cli_kinds_are_accepted_by_config_and_excluded_from_system1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager,
        "_build",
        lambda value, secret: ReplyAgent(value["kind"]) if value["kind"] else None,
    )
    cli_kinds: tuple[Kind, ...] = ("codex", "opencode")
    for kind in cli_kinds:
        saved = manager.update("main", EngineUpdate(kind=kind))
        assert saved.kind == kind
        assert not saved.has_api_key
    with pytest.raises(ValueError, match="System-1"):
        manager.update("system1", EngineUpdate(kind="codex"))


@pytest.mark.parametrize("kind", ["claude-code", "codex", "opencode"])
def test_a_cli_main_cannot_be_given_an_api_url(tmp_path: Path, kind: Kind) -> None:
    """#773 E03: a CLI answers through its own login, so PPMA never gives it an API URL.

    The CLI backends are the mains that most look like an API — they answer converse asks and
    take a model name — so "a CLI is not an LLM API" has to hold at the write path, not only in
    a UI string (§7).
    """
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    with pytest.raises(ValueError, match="local login"):
        manager.update("main", EngineUpdate(kind=kind, base_url="https://api.example.test/v1"))
    # The refused save leaves the slot unconfigured rather than half-configured.
    assert manager.views()[0].kind is None


@pytest.mark.parametrize("kind", ["claude-code", "codex", "opencode"])
def test_a_cli_main_cannot_be_given_an_api_key(tmp_path: Path, kind: Kind) -> None:
    """#773 E03: a CLI holds no stored secret here, so a saved key is refused, not silently kept."""
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    with pytest.raises(ValueError, match="local login"):
        manager.update("main", EngineUpdate(kind=kind, api_key="sk-not-a-real-key"))
    assert manager.views()[0].kind is None


@pytest.mark.parametrize("kind", ["claude-code", "codex", "opencode"])
def test_cli_model_choice_survives_restart_and_reaches_invocation(
    tmp_path: Path, kind: Kind
) -> None:
    """#677: the GUI's CLI model is actually passed to the headless process."""
    from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
    from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent

    path = tmp_path / "engines.json"
    manager = EngineManager(path=path, secrets=MemorySecrets())
    selected = "economical-test-model"
    view = manager.update("main", EngineUpdate(kind=kind, model=f"  {selected}  "))
    assert view.model == selected
    assert json.loads(path.read_text())["slots"]["main"]["model"] == selected

    restored = EngineManager(path=path, secrets=MemorySecrets())
    assert restored.views()[0].model == selected
    agent = restored._build({"kind": kind, "model": selected}, None)
    if isinstance(agent, ClaudeCodeAgent):
        argv = agent._argv(_ask(), tmp_path, with_files=False)
    else:
        assert isinstance(agent, CliAgent)
        argv = agent._argv(_ask())
    assert argv[argv.index("--model") + 1] == selected

    cleared = restored.update("main", EngineUpdate(kind=kind, model="  "))
    assert cleared.model is None
    assert json.loads(path.read_text())["slots"]["main"]["model"] is None


@pytest.mark.anyio
async def test_old_health_result_cannot_overwrite_a_new_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from ppma.bootstrap import engine_runtime

    keychain = MemorySecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=keychain)
    monkeypatch.setattr(
        manager,
        "_build",
        lambda value, secret: ReplyAgent(value["kind"]) if value["kind"] else None,
    )
    entered = threading.Event()
    release = threading.Event()

    def stale_probe(url: str, model: str, key: str | None) -> tuple[bool, str | None]:
        entered.set()
        assert release.wait(3)
        return (False, "old gateway disconnected")

    monkeypatch.setattr(engine_runtime, "_model_ready", stale_probe)
    manager.update(
        "main",
        EngineUpdate(
            kind="openai", base_url="https://old.test/v1", model="old", api_key="test-key"
        ),
    )
    pending = asyncio.create_task(manager.refresh_health())
    assert await asyncio.to_thread(entered.wait, 3)
    manager.update("main", EngineUpdate(kind="codex"))
    release.set()
    await pending
    current = manager.views()[0]
    assert current.kind == "codex"
    assert current.status == "untested"
    assert current.detail is None


def test_runtime_agent_system1_snapshot_survives_replacement() -> None:
    """An OptionsShape ask must not read a slot again after deciding it exists."""
    switch = RuntimeAgent()
    switch.replace("main", ReplyAgent("main"))
    switch.replace("system1", ReplyAgent("s1"))
    assert asyncio.run(switch.ask(_ask(s1=True))).provenance.adapter == "s1"
    switch.replace("system1", None)
    assert asyncio.run(switch.ask(_ask(s1=True))).provenance.adapter == "main"


def test_local_guard_handles_non_ascii_token_as_unauthorized(tmp_path: Path) -> None:
    from fastapi import HTTPException, Request

    from ppma.api.engine_settings import local_only

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "headers": [(b"host", b"127.0.0.1:8765"), (b"x-ppma-setup-token", b"\xe9")],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8765),
            "path": "/_local/engines",
            "root_path": "",
        }
    )
    with pytest.raises(HTTPException) as exc:
        local_only(request, manager.setup_token)
    assert exc.value.status_code == 401


def test_keychain_is_namespaced_by_settings_installation(tmp_path: Path) -> None:
    from ppma.bootstrap.engine_runtime import OSKeychain

    left = OSKeychain(tmp_path / "one" / "engines.json")
    right = OSKeychain(tmp_path / "two" / "engines.json")
    same = OSKeychain(tmp_path / "one" / "engines.json")
    assert left._service != right._service
    assert left._service == same._service
    assert "one" not in left._service


@pytest.mark.anyio
async def test_slow_keychain_writer_does_not_block_async_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    entered = threading.Event()
    release = threading.Event()

    class SlowSecrets(MemorySecrets):
        def set(self, slot: str, secret: str) -> None:
            entered.set()
            assert release.wait(3)
            super().set(slot, secret)

    secrets = SlowSecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=secrets)
    monkeypatch.setattr(
        manager, "_build", lambda value, secret: ReplyAgent("ready") if value["kind"] else None
    )
    writer = asyncio.create_task(
        asyncio.to_thread(
            manager.update,
            "main",
            EngineUpdate(
                kind="openai",
                base_url="https://model.example/v1",
                model="m",
                api_key="secret",
            ),
        )
    )
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        observed = await asyncio.wait_for(manager.refresh_health(), 0.5)
        assert observed[0].status == "not_configured"
    finally:
        release.set()
    await writer
    assert manager.views()[0].kind == "openai"


def test_failed_keychain_persist_never_swaps_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent("next"))

    def failing_write(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(manager, "_persist", failing_write)
    with pytest.raises(OSError, match="disk full"):
        manager.update(
            "main",
            EngineUpdate(
                kind="openai", base_url="https://example.test/v1", model="m", api_key="secret"
            ),
        )
    assert manager.views()[0].kind is None
    assert manager.agent.selected("main") is None


def test_separate_bounded_health_timeouts() -> None:
    from ppma.bootstrap.engine_runtime import (
        HEALTH_CLI_TIMEOUT,
        HEALTH_HTTP_TIMEOUT,
        HEALTH_INTERVAL,
    )

    assert HEALTH_HTTP_TIMEOUT > HEALTH_INTERVAL
    assert HEALTH_CLI_TIMEOUT > HEALTH_HTTP_TIMEOUT


def test_keychain_delete_uses_installation_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting one installation's key must not leave it behind or touch another."""
    from ppma.bootstrap.engine_runtime import OSKeychain

    class FakeProvider:
        def __init__(self) -> None:
            self.data: dict[tuple[str, str], str] = {}

        def get_password(self, service: str, account: str) -> str | None:
            return self.data.get((service, account))

        def set_password(self, service: str, account: str, value: str) -> None:
            self.data[(service, account)] = value

        def delete_password(self, service: str, account: str) -> None:
            del self.data[(service, account)]

    provider = FakeProvider()
    left = OSKeychain(tmp_path / "left" / "engines.json")
    right = OSKeychain(tmp_path / "right" / "engines.json")
    monkeypatch.setattr(left, "_provider", lambda: provider)
    monkeypatch.setattr(right, "_provider", lambda: provider)
    left.set("main", "left-secret")
    right.set("main", "right-secret")
    left.delete("main")
    assert left.get("main") is None
    assert right.get("main") == "right-secret"


def test_owner_proof_verifies_attached_ppma_without_exposing_token(tmp_path: Path) -> None:
    """The desktop can authenticate an attached server without giving it a key."""
    import hashlib
    import hmac

    from ppma.api.engine_settings import owner_proof_router

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    app = FastAPI()
    app.include_router(owner_proof_router(setup_token=manager.setup_token))
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    challenge = "ad" * 32
    expected = hmac.new(
        manager.setup_token.encode("utf-8"),
        bytes.fromhex(challenge),
        hashlib.sha256,
    ).hexdigest()

    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)) as client:
        response = client.get("/_local/engines/owner-proof", params={"challenge": challenge})
        assert response.status_code == 200
        assert response.json() == {"proof": expected}
        assert response.headers["cache-control"] == "no-store"
        assert manager.setup_token not in response.text
        # Proof must never authorize unrelated settings requests.
        assert client.get("/_local/engines").status_code == 401
        assert (
            client.get("/_local/engines/owner-proof", params={"challenge": "short"}).status_code
            == 422
        )
        assert (
            client.get(
                "/_local/engines/owner-proof",
                params={"challenge": challenge},
                headers={"origin": "https://untrusted.example"},
            ).status_code
            == 403
        )
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("192.0.2.44", 12345)) as remote:
        assert (
            remote.get("/_local/engines/owner-proof", params={"challenge": challenge}).status_code
            == 403
        )


@pytest.mark.anyio
async def test_unsaved_probe_uses_draft_key_without_persisting_or_hot_swapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#476: testing typed values must not change the active model or OS vault."""
    secrets = MemorySecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=secrets)
    seen: list[tuple[str, str | None]] = []

    def build(value: dict[str, object], key: str | None) -> ReplyAgent:
        seen.append((str(value["base_url"]), key))
        return ReplyAgent("draft")

    monkeypatch.setattr(manager, "_build", build)
    saved = manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://saved.example/v1",
            model="old",
            api_key="old-secret",
        ),
    )
    selected = manager.agent.selected("main")
    saved_file = manager.path.read_bytes()
    result = await manager.probe(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://new.example/v1",
            model="new",
            api_key="new-secret",
        ),
    )
    assert result.status == "works"
    assert result.base_url == "https://new.example/v1"
    assert result.has_api_key
    assert result.model == "new"
    assert "new-secret" not in result.model_dump_json()
    assert seen[-1] == ("https://new.example/v1", "new-secret")
    assert json.loads(secrets.data["main"]) == {
        "base_url": "https://saved.example/v1",
        "key": "old-secret",
    }
    assert manager.path.read_bytes() == saved_file
    assert manager.agent.selected("main") is selected
    assert manager.views()[0] == saved


@pytest.mark.anyio
async def test_unsaved_probe_does_not_forward_key_to_changed_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = MemorySecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=secrets)
    seen: list[str | None] = []

    def build(value: dict[str, object], key: str | None) -> ReplyAgent:
        seen.append(key)
        return ReplyAgent("ready")

    monkeypatch.setattr(manager, "_build", build)
    manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://first.example/v1",
            model="first",
            api_key="first-private",
        ),
    )
    same = await manager.probe(
        "main",
        EngineUpdate(kind="openai", base_url="https://first.example/v1", model="second"),
    )
    blank = await manager.probe(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://first.example/v1",
            model="second",
            api_key="",
        ),
    )
    changed = await manager.probe(
        "main",
        EngineUpdate(kind="openai", base_url="https://second.example/v1", model="second"),
    )
    assert same.has_api_key
    assert blank.has_api_key
    assert not changed.has_api_key
    assert seen == ["first-private", "first-private", "first-private", None]
    assert json.loads(secrets.data["main"]) == {
        "base_url": "https://first.example/v1",
        "key": "first-private",
    }
    assert manager.views()[0].model == "first"


@pytest.mark.anyio
async def test_unsaved_probe_rejects_invalid_settings_without_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    calls = 0

    def build(value: dict[str, object], key: str | None) -> ReplyAgent:
        nonlocal calls
        calls += 1
        return ReplyAgent("draft")

    monkeypatch.setattr(manager, "_build", build)
    with pytest.raises(ValueError, match="HTTPS"):
        await manager.probe(
            "main",
            EngineUpdate(
                kind="openai",
                base_url="http://remote.example/v1",
                model="m",
                api_key="secret",
            ),
        )
    with pytest.raises(ValueError, match="Select a model"):
        await manager.probe("main", EngineUpdate(kind=None))
    with pytest.raises(ValueError, match="System-1"):
        await manager.probe("system1", EngineUpdate(kind="codex"))
    assert calls == 0
    assert not manager.path.exists()


def test_unsaved_probe_api_is_owner_only_and_never_leaks_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent("draft"))
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    payload = {
        "kind": "openai",
        "base_url": "https://probe.example/v1",
        "model": "draft-model",
        "api_key": "synthetic-credential",
    }
    path = "/_local/engines/main/probe"
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 123)) as client:
        assert client.post(path, json=payload).status_code == 401
        client.headers["X-PPMA-Setup-Token"] = manager.setup_token
        assert (
            client.post(path, json=payload, headers={"origin": "https://evil.test"}).status_code
            == 403
        )
        result = client.post(path, json=payload)
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["status"] == "works"
        assert result.json()["has_api_key"]
        assert "synthetic-credential" not in result.text
        assert "synthetic-credential" not in str(manager.views())
        assert client.get("/_local/engines").json()[0]["kind"] is None
        assert not manager.path.exists()


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (b"anthropic/claude-sonnet\nopenai/gpt-6\n", ["anthropic/claude-sonnet", "openai/gpt-6"]),
        (b"openai/gpt-6\nopenai/gpt-6\nerror: secret=ignore\n", ["openai/gpt-6"]),
        (b"\x1b[31mred\nmalformed\n", []),
        (b"x" * 65_537, []),
    ],
    ids=["valid-models", "duplicate-and-diagnostic", "ansi-malformed", "oversized-output"],
)
def test_cli_model_discovery_only_parses_bounded_opencode_model_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output: bytes,
    expected: list[str],
) -> None:
    """#677: never display arbitrary diagnostics as selectable models."""
    from ppma.bootstrap import engine_runtime

    commands: list[tuple[str, ...]] = []

    class StubProcess:
        def __init__(self, argv: tuple[str, ...], **kwargs: object) -> None:
            commands.append(tuple(argv))
            processes.append(self)
            self.terminated = False
            assert kwargs["stdin"] == subprocess.DEVNULL
            assert kwargs["stdout"] == subprocess.PIPE
            assert kwargs["stderr"] == subprocess.DEVNULL
            self.stdout = io.BytesIO(output)
            self.returncode = 0

        def wait(self, timeout: float) -> int:
            assert timeout == engine_runtime.HEALTH_CLI_TIMEOUT
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True

    processes: list[StubProcess] = []
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/opencode")
    monkeypatch.setattr(engine_runtime, "sandboxed", lambda cmd, hidden, **kw: tuple(cmd))
    monkeypatch.setattr(engine_runtime, "windows_cli_argv", lambda argv: tuple(argv))
    monkeypatch.setattr(subprocess, "Popen", StubProcess)
    models, detail = engine_runtime._cli_models("opencode", tmp_path)
    assert models == expected
    assert len(commands) == 1
    assert commands[0] == ("opencode", "models")
    assert processes[0].terminated == (len(output) > 65_536)
    assert "private" not in detail


def test_cli_model_discovery_never_guesses_unlisted_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither Claude nor Codex starts a model session to discover choices."""
    from ppma.bootstrap import engine_runtime

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("model inference must not run"),
    )
    for kind in ("claude-code", "codex", "openai"):
        models, detail = engine_runtime._cli_models(kind, tmp_path)
        assert models == []
        assert "noninteractive" in detail


def test_cli_model_discovery_fails_closed_without_sandbox_or_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ppma.bootstrap import engine_runtime
    from ppma.hyper_agent.adapters.agents._sandbox import SandboxUnavailable

    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/opencode")

    def refuse(*args: object, **kwargs: object) -> tuple[str, ...]:
        raise SandboxUnavailable("refuse")

    monkeypatch.setattr(engine_runtime, "sandboxed", refuse)
    assert engine_runtime._cli_models("opencode", tmp_path)[0] == []

    monkeypatch.setattr(engine_runtime, "sandboxed", lambda cmd, hidden, **kw: tuple(cmd))

    class HungProcess:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.stdout = io.BytesIO(b"")
            self.returncode: int | None = None
            self.stopped = False

        def wait(self, timeout: float | None = None) -> int:
            if not self.stopped:
                raise subprocess.TimeoutExpired(cmd="opencode", timeout=5)
            return -15

        def terminate(self) -> None:
            self.stopped = True

    monkeypatch.setattr(subprocess, "Popen", HungProcess)
    models, detail = engine_runtime._cli_models("opencode", tmp_path)
    assert models == []
    assert "timed out" in detail


def test_model_discovery_route_is_owner_only_and_non_mutating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local model enumeration must not alter engine settings or auth pins."""
    from ppma.bootstrap import engine_runtime

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        engine_runtime,
        "_cli_models",
        lambda kind, hidden: (["anthropic/claude-sonnet"], "CLI models only"),
    )
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)) as client:
        route = "/_local/engines/models?kind=opencode"
        assert client.get(route).status_code == 401
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        assert client.get(route, headers={"origin": "https://evil.invalid"}).status_code == 403
        response = client.get(route)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {
            "models": ["anthropic/claude-sonnet"],
            "detail": "CLI models only",
        }
        assert client.get("/_local/engines/models?kind=unknown").status_code == 422
        assert manager.views()[0].kind is None


def test_cli_model_discovery_bounded_kill_and_incomplete_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#700 review: neither a stubborn child nor a stuck reader can hang or return partial IDs."""
    from ppma.bootstrap import engine_runtime

    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/opencode")
    monkeypatch.setattr(engine_runtime, "sandboxed", lambda cmd, hidden, **kw: tuple(cmd))
    monkeypatch.setattr(engine_runtime, "windows_cli_argv", lambda argv: tuple(argv))

    deadlines: list[float] = []

    class StubbornProcess:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.stdout = io.BytesIO(b"")
            self.returncode: int | None = None
            self.terminated = False
            self.killed = False

        def wait(self, timeout: float) -> int:
            deadlines.append(timeout)
            raise subprocess.TimeoutExpired("opencode", timeout)

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True

    processes: list[StubbornProcess] = []

    def spawn(*args: object, **kwargs: object) -> StubbornProcess:
        process = StubbornProcess(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", spawn)
    models, detail = engine_runtime._cli_models("opencode", tmp_path)
    assert models == []
    assert "timed out" in detail
    assert processes[0].terminated
    assert processes[0].killed
    assert deadlines == [engine_runtime.HEALTH_CLI_TIMEOUT, 1, 1]

    class FinishedProcess:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.stdout = io.BytesIO(b"openai/gpt-6\\n")
            self.returncode = 0

        def wait(self, timeout: float) -> int:
            return 0

    class StalledReader:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.joins: list[float] = []

        def start(self) -> None:
            return

        def join(self, timeout: float) -> None:
            self.joins.append(timeout)

        def is_alive(self) -> bool:
            return True

    monkeypatch.setattr(subprocess, "Popen", FinishedProcess)
    monkeypatch.setattr(threading, "Thread", StalledReader)
    models, detail = engine_runtime._cli_models("opencode", tmp_path)
    assert models == []
    assert "incomplete" in detail


@pytest.mark.anyio
async def test_health_slots_probe_concurrently_without_waiting_for_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow main probe must not hold up the independent System-1 probe."""
    import threading

    from ppma.bootstrap import engine_runtime

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent(value["model"]))
    main_entered = threading.Event()
    release_main = threading.Event()
    system1_finished = threading.Event()

    def probe(url: str, model: str, key: str | None) -> tuple[bool, str | None]:
        if model == "main-model":
            main_entered.set()
            if not release_main.wait(3):
                return False, "main timed out"
        else:
            system1_finished.set()
        return True, None

    monkeypatch.setattr(engine_runtime, "_model_ready", probe)
    configured_slots: tuple[tuple[Slot, str], ...] = (
        ("main", "main-model"),
        ("system1", "fast-model"),
    )
    for slot, model in configured_slots:
        manager.update(
            slot,
            EngineUpdate(kind="openai", base_url="https://models.test/v1", model=model),
        )

    pending = asyncio.create_task(manager.refresh_health())
    try:
        assert await asyncio.to_thread(main_entered.wait, 3)
        assert await asyncio.to_thread(system1_finished.wait, 1)
        assert not pending.done()
    finally:
        release_main.set()
        await pending
    assert all(view.status == "works" for view in manager.views())


@pytest.mark.anyio
async def test_parallel_health_keeps_new_cli_success_after_stale_auth_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An in-flight CLI login check must not erase a newer real response (#376, #418)."""
    from ppma.bootstrap import engine_runtime

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager, "_build", lambda value, secret: ReplyAgent(value["kind"] or "unused")
    )
    manager.update("main", EngineUpdate(kind="claude-code"))
    manager.update(
        "system1",
        EngineUpdate(kind="openai", base_url="https://models.test/v1", model="fast"),
    )
    entered, release, system1_finished = (
        threading.Event(),
        threading.Event(),
        threading.Event(),
    )

    def stale_auth(kind: str, hidden: Path) -> tuple[bool, str | None]:
        entered.set()
        if not release.wait(3):
            return False, "timed out"
        return False, "CLI login check unavailable or failed"

    def fast_probe(url: str, model: str, key: str | None) -> tuple[bool, str | None]:
        system1_finished.set()
        return True, None

    monkeypatch.setattr(engine_runtime, "_cli_ready", stale_auth)
    monkeypatch.setattr(engine_runtime, "_model_ready", fast_probe)
    pending = asyncio.create_task(manager.refresh_health())
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        assert await asyncio.to_thread(system1_finished.wait, 1)
        assert (await manager.test("main")).status == "works"
    finally:
        release.set()
        await asyncio.wait_for(pending, 5)
    assert manager.views()[0].status == "works"
    assert manager.views()[0].detail is None
    assert manager.views()[1].status == "works"


@pytest.mark.anyio
async def test_connection_test_retries_a_rate_limit_like_any_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#852: one 429 during Test connection does not leave the slot failing."""
    from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
    from ppma.hyper_agent.ports.errors import TransientInferenceError

    class RateLimitedOnce(ReplyAgent):
        async def ask(self, request: AskRequest) -> AskAnswer:
            if not self.fail:
                self.fail = True
                raise TransientInferenceError("HTTP 429")
            self.fail = False
            return await super().ask(request)

    async def no_wait(delay: float) -> None:
        return None

    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager,
        "_build",
        lambda value, secret: RateLimitedOnce(value["kind"]) if value["kind"] else None,
    )

    def retry(inner: Agent) -> Agent:
        return CallPolicyAgent(inner, clock=lambda: datetime.now(UTC), sleep=no_wait)

    def capped(inner: Agent) -> Agent:
        raise AssertionError("an owner's connection test does not draw from the call cap")

    manager.agent.wrap_calls(capped, retry=retry)
    manager.update("main", EngineUpdate(kind="claude-code"))
    assert (await manager.test("main")).status == "works"
    assert (await manager.probe("main", EngineUpdate(kind="claude-code"))).status == "works"


def test_switching_backends_remembers_each_backends_settings_and_key(tmp_path: Path) -> None:
    """#904: switching the backend and back offers the last saved settings again."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    manager = EngineManager(path=path, secrets=keychain)
    api = EngineUpdate(
        kind="openai", base_url="https://api.example/v1", model="m", api_key="a-test-secret"
    )
    manager.update("main", api)
    manager.update("main", EngineUpdate(kind="claude-code", model="opus"))
    view = manager.views()[0]
    # The CLI backend leaves the API key in the keychain for its URL; the view says so.
    assert json.loads(keychain.data["main"]) == {
        "base_url": "https://api.example/v1",
        "key": "a-test-secret",
    }
    assert not view.has_api_key
    assert view.remembered["openai"].base_url == "https://api.example/v1"
    assert view.remembered["openai"].model == "m"
    assert view.remembered["openai"].has_api_key
    assert view.remembered["claude-code"].model == "opus"
    assert "a-test-secret" not in path.read_text(encoding="utf-8")

    # A restart keeps both, and switching back with no new key uses the kept one.
    reopened = EngineManager(path=path, secrets=keychain)
    assert reopened.views()[0].remembered["openai"].has_api_key
    back = reopened.update(
        "main", EngineUpdate(kind="openai", base_url="https://api.example/v1", model="m")
    )
    assert back.has_api_key
    assert json.loads(keychain.data["main"]) == {
        "base_url": "https://api.example/v1",
        "key": "a-test-secret",
    }
    assert back.remembered["claude-code"].model == "opus"


def test_remembered_key_never_follows_the_slot_to_another_url(tmp_path: Path) -> None:
    keychain = MemorySecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=keychain)
    manager.update(
        "main",
        EngineUpdate(kind="openai", base_url="https://a.example/v1", model="m", api_key="k"),
    )
    manager.update("main", EngineUpdate(kind="codex"))
    assert manager._saved_probe_key("main", "https://a.example/v1") == "k"
    assert manager._saved_probe_key("main", "https://b.example/v1") is None
    moved = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://b.example/v1", model="m")
    )
    assert not moved.has_api_key
    assert "main" not in keychain.data


@pytest.mark.anyio
async def test_a_key_bound_in_the_keychain_to_another_url_is_never_handed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#936: the keychain entry, not engines.json, says which URL a key was saved for."""
    from ppma.bootstrap import engine_runtime

    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    keychain.data["main"] = json.dumps(
        {"base_url": "https://elsewhere.example/v1", "key": "private-key"}
    )
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {"kind": "openai", "base_url": "https://api.example/v1", "model": "m"}
                },
            }
        ),
        encoding="utf-8",
    )
    built: list[str | None] = []

    def build(self: EngineManager, value: dict[str, object], secret: str | None) -> Agent | None:
        built.append(secret)
        return ReplyAgent("stub") if value["kind"] else None

    probed: list[str | None] = []

    def fake_models(url: str, model: str, key: str | None) -> tuple[bool, str | None]:
        probed.append(key)
        return True, None

    monkeypatch.setattr(EngineManager, "_build", build)
    monkeypatch.setattr(engine_runtime, "_model_ready", fake_models)
    manager = EngineManager(path=path, secrets=keychain)
    # Built on load without the key; the health probe dials without it too.
    assert built == [None]
    assert not manager.views()[0].has_api_key
    assert (await manager.refresh_health())[0].status == "works"
    assert probed == [None]
    # A draft probe for the file's URL reuses nothing, and reports no key.
    draft = await manager.probe(
        "main", EngineUpdate(kind="openai", base_url="https://api.example/v1", model="m")
    )
    assert not draft.has_api_key
    assert built[-1] is None
    assert manager._saved_probe_key("main", "https://api.example/v1") is None
    # The mismatched entry itself is left alone for the owner to re-save.
    assert json.loads(keychain.data["main"])["key"] == "private-key"


def test_a_remembered_key_bound_to_another_url_is_never_handed_out(
    tmp_path: Path,
) -> None:
    """#936: a remembered backend's has_api_key hint honours the keychain binding too."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    keychain.data["main"] = json.dumps(
        {"base_url": "https://elsewhere.example/v1", "key": "private-key"}
    )
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": "codex"}},
                "remembered": {
                    "main": {"openai": {"base_url": "https://api.example/v1", "model": "m"}}
                },
            }
        ),
        encoding="utf-8",
    )
    manager = EngineManager(path=path, secrets=keychain)
    view = manager.views()[0]
    assert view.kind == "codex"
    assert not view.has_api_key
    assert not view.remembered["openai"].has_api_key
    assert manager._saved_probe_key("main", "https://api.example/v1") is None


def test_a_plain_keychain_entry_is_bound_to_the_files_url_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#936: a pre-bound-format entry keeps working and is rewritten bound to the file's URL."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    keychain.data["main"] = "legacy-plain-key"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {"kind": "openai", "base_url": "https://api.example/v1", "model": "m"}
                },
            }
        ),
        encoding="utf-8",
    )
    built: list[str | None] = []

    def build(self: EngineManager, value: dict[str, object], secret: str | None) -> Agent | None:
        built.append(secret)
        return ReplyAgent("stub") if value["kind"] else None

    monkeypatch.setattr(EngineManager, "_build", build)
    manager = EngineManager(path=path, secrets=keychain)
    assert built == ["legacy-plain-key"]
    assert manager.views()[0].has_api_key
    bound = {"base_url": "https://api.example/v1", "key": "legacy-plain-key"}
    assert json.loads(keychain.data["main"]) == bound

    # The rewrite is once: a reopen keeps the bound entry working, unchanged.
    reopened = EngineManager(path=path, secrets=keychain)
    assert built[-1] == "legacy-plain-key"
    assert reopened.views()[0].has_api_key
    assert json.loads(keychain.data["main"]) == bound

    # A later hand edit of the file's URL no longer rebinds the key.
    data = json.loads(path.read_text(encoding="utf-8"))
    data["slots"]["main"]["base_url"] = "https://other.example/v1"
    path.write_text(json.dumps(data), encoding="utf-8")
    moved = EngineManager(path=path, secrets=keychain)
    assert built[-1] is None
    assert not moved.views()[0].has_api_key
    assert json.loads(keychain.data["main"]) == bound


def test_a_plain_remembered_key_is_bound_to_the_remembered_url_once(
    tmp_path: Path,
) -> None:
    """#936: a CLI slot's plain entry migrates bound to its remembered openai URL."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    keychain.data["main"] = "legacy-plain-key"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": "codex"}},
                "remembered": {
                    "main": {"openai": {"base_url": "https://api.example/v1", "model": "m"}}
                },
            }
        ),
        encoding="utf-8",
    )
    manager = EngineManager(path=path, secrets=keychain)
    view = manager.views()[0]
    assert view.remembered["openai"].has_api_key
    assert json.loads(keychain.data["main"]) == {
        "base_url": "https://api.example/v1",
        "key": "legacy-plain-key",
    }
    assert manager._saved_probe_key("main", "https://api.example/v1") == "legacy-plain-key"


def test_a_plain_entry_no_load_can_bind_is_dropped_on_load(tmp_path: Path) -> None:
    """#936: a plain entry is dropped when no openai URL can ever bind it."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    keychain.data["main"] = "legacy-plain-key"
    keychain.data["system1"] = json.dumps(
        {"base_url": "https://kept.example/v1", "key": "bound-key"}
    )
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": "codex"}, "system1": {"kind": None}},
            }
        ),
        encoding="utf-8",
    )
    manager = EngineManager(path=path, secrets=keychain)
    # The CLI slot names no openai URL, current or remembered, so no load can ever
    # bind its plain entry: it is dropped instead of waiting in the vault for
    # whatever URL a later save names.
    assert "main" not in keychain.data
    assert not manager.views()[0].has_api_key
    # A bound entry stays the owner's, as on every other load.
    assert json.loads(keychain.data["system1"]) == {
        "base_url": "https://kept.example/v1",
        "key": "bound-key",
    }


def test_a_blank_key_save_deletes_a_plain_entry_instead_of_binding_it_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#936: a plain entry no load has bound must not reach a newly saved URL."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    manager = EngineManager(path=path, secrets=keychain)
    manager.update("main", EngineUpdate(kind="codex"))
    keychain.data["main"] = "legacy-plain-key"
    saved = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://new.example/v1", model="m")
    )
    assert not saved.has_api_key
    assert "main" not in keychain.data
    built: list[str | None] = []

    def build(self: EngineManager, value: dict[str, object], secret: str | None) -> Agent | None:
        built.append(secret)
        return ReplyAgent("stub") if value["kind"] else None

    monkeypatch.setattr(EngineManager, "_build", build)
    reopened = EngineManager(path=path, secrets=keychain)
    assert built == [None]
    assert not reopened.views()[0].has_api_key


def test_a_blank_key_save_deletes_a_bound_entry_so_a_later_return_cannot_resurrect_it(
    tmp_path: Path,
) -> None:
    """#936, §20 S10: a blank save clears the vault whatever form the entry has.

    A plain entry and a bound entry must behave the same way here, which is what
    ``test_a_blank_key_save_deletes_a_plain_entry_instead_of_binding_it_later`` pins for the
    plain form. The bound form is the dangerous one: keeping it would be invisible until the
    owner returned to the URL the key was saved for, and the key would come back by itself.
    """
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    manager = EngineManager(path=path, secrets=keychain)
    saved = manager.update(
        "main",
        EngineUpdate(kind="openai", base_url="https://a.example/v1", model="m", api_key="k"),
    )
    assert saved.has_api_key
    assert json.loads(keychain.data["main"]) == {"base_url": "https://a.example/v1", "key": "k"}

    # The owner moves the slot and submits an empty key box: the bound entry goes with it.
    blank = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://b.example/v1", model="m", api_key="")
    )
    assert not blank.has_api_key
    assert "main" not in keychain.data

    # Returning to the URL the key was saved for hands nothing out and rebinds nothing.
    back = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://a.example/v1", model="m")
    )
    assert not back.has_api_key
    assert "main" not in keychain.data
    assert manager._saved_probe_key("main", "https://a.example/v1") is None


def test_a_cli_switch_keeps_the_key_and_the_blank_save_that_follows_still_clears_it(
    tmp_path: Path,
) -> None:
    """#936, §20 S10: the remembered form clears the same way the slot's own entry does.

    A slot switched to a CLI kind keeps the API settings it last had in the file's ``remembered``
    section together with the key (#904, #1344), so a detour through a CLI never costs the owner
    the credential they saved. The bound-entry test beside the plain one pins the blank save while
    the keyed backend is the slot's own; here it is only remembered, and
    that is a different read: ``keyed`` is built out of ``self._remembered`` rather than out of the
    slot, and the switch that got there took the vault-skipping branch. Both halves are pinned
    below.
    """
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    manager = EngineManager(path=path, secrets=keychain)
    manager.update(
        "main",
        EngineUpdate(kind="openai", base_url="https://a.example/v1", model="m", api_key="k"),
    )
    assert manager._saved_probe_key("main", "https://a.example/v1") == "k"

    # A CLI backend leaves the key where it is: no keychain access at all, so the owner's API
    # settings survive the switch and the remembered endpoint still answers for its own URL.
    manager.update("main", EngineUpdate(kind="codex"))
    assert json.loads(keychain.data["main"]) == {"base_url": "https://a.example/v1", "key": "k"}
    assert manager._saved_probe_key("main", "https://a.example/v1") == "k"

    # Returning to that backend and submitting an empty key box deletes the entry, although the
    # slot itself no longer named the URL when the save began.
    blank = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://a.example/v1", model="m", api_key="")
    )
    assert not blank.has_api_key
    assert "main" not in keychain.data

    # ... and a later return to the remembered URL hands nothing out and rebinds nothing.
    back = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://a.example/v1", model="m")
    )
    assert not back.has_api_key
    assert "main" not in keychain.data
    assert manager._saved_probe_key("main", "https://a.example/v1") is None


def test_a_disconnect_without_an_openai_backend_deletes_a_plain_entry(
    tmp_path: Path,
) -> None:
    """#936: a Disconnect must not leave a plain entry in the vault."""
    keychain = MemorySecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=keychain)
    manager.update("main", EngineUpdate(kind="codex"))
    keychain.data["main"] = "legacy-plain-key"
    manager.update("main", EngineUpdate(kind=None))
    assert "main" not in keychain.data


@pytest.mark.parametrize(
    "entry",
    [
        '{"base_url": "https://api.example/v1"}',
        '{"base_url": "https://api.example/v1", "key": ""}',
        '{"base_url": "https://api.example/v1", "key": 5}',
        '{"key": "private-key"}',
        '{"base_url": "", "key": "private-key"}',
        '{"base_url": 7, "key": "private-key"}',
    ],
)
def test_a_malformed_bound_entry_is_no_key_and_is_left_as_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """#936: a JSON object that is not the bound shape is malformed, never a legacy key."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    keychain.data["main"] = entry
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {
                        "kind": "openai",
                        "base_url": "https://api.example/v1",
                        "model": "m",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    built: list[str | None] = []

    def build(self: EngineManager, value: dict[str, object], secret: str | None) -> Agent | None:
        built.append(secret)
        return ReplyAgent("stub") if value["kind"] else None

    monkeypatch.setattr(EngineManager, "_build", build)
    manager = EngineManager(path=path, secrets=keychain)
    # The JSON text is never handed out as a bearer token, and is never bound
    # and rewritten: the entry fails closed and stays as the owner left it.
    assert built == [None]
    assert not manager.views()[0].has_api_key
    assert keychain.data["main"] == entry
    assert manager._saved_probe_key("main", "https://api.example/v1") is None


def test_a_json_non_object_entry_is_still_a_plain_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#936: only a JSON object that fails the shape check is malformed, not any JSON."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    keychain.data["main"] = "12345"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {
                        "kind": "openai",
                        "base_url": "https://api.example/v1",
                        "model": "m",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    built: list[str | None] = []

    def build(self: EngineManager, value: dict[str, object], secret: str | None) -> Agent | None:
        built.append(secret)
        return ReplyAgent("stub") if value["kind"] else None

    monkeypatch.setattr(EngineManager, "_build", build)
    manager = EngineManager(path=path, secrets=keychain)
    assert built == ["12345"]
    assert manager.views()[0].has_api_key
    assert json.loads(keychain.data["main"]) == {
        "base_url": "https://api.example/v1",
        "key": "12345",
    }


def test_a_refused_migration_rewrite_still_hands_out_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#936: the once-only binding rewrite is best-effort; a refused write fails no slot."""

    class RefusingRewrites(MemorySecrets):
        """Reads work; the first bound-form rewrite is refused, later ones succeed."""

        def __init__(self) -> None:
            super().__init__()
            self.refused = False

        def set(self, slot: str, secret: str) -> None:
            if not self.refused:
                self.refused = True
                raise RuntimeError("OS keychain refused the credential")
            super().set(slot, secret)

    path = tmp_path / "engines.json"
    keychain = RefusingRewrites()
    keychain.data["main"] = "legacy-plain-key"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {
                        "kind": "openai",
                        "base_url": "https://api.example/v1",
                        "model": "m",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    built: list[str | None] = []

    def build(self: EngineManager, value: dict[str, object], secret: str | None) -> Agent | None:
        built.append(secret)
        return ReplyAgent("stub") if value["kind"] else None

    monkeypatch.setattr(EngineManager, "_build", build)
    with caplog.at_level(logging.WARNING, logger="ppma.bootstrap.engine_runtime"):
        manager = EngineManager(path=path, secrets=keychain)
    # The key was read: the engine is built with it and the slot is not failed.
    assert built == ["legacy-plain-key"]
    assert manager.views()[0].has_api_key
    assert manager.views()[0].status == "untested"
    assert "retrying on the next load" in caplog.text
    # The entry is still plain; the next load retries the rewrite, same URL.
    assert keychain.data["main"] == "legacy-plain-key"
    EngineManager(path=path, secrets=keychain)
    assert built[-1] == "legacy-plain-key"
    assert json.loads(keychain.data["main"]) == {
        "base_url": "https://api.example/v1",
        "key": "legacy-plain-key",
    }


def test_forgetting_the_model_forgets_every_backend_and_the_key(tmp_path: Path) -> None:
    keychain = MemorySecrets()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=keychain)
    manager.update(
        "main",
        EngineUpdate(kind="openai", base_url="https://a.example/v1", model="m", api_key="k"),
    )
    manager.update("main", EngineUpdate(kind="opencode", model="x/y"))
    removed = manager.update("main", EngineUpdate(kind=None, forget=True))
    assert removed.remembered == {}
    assert "main" not in keychain.data


def test_a_disconnect_keeps_every_backend_and_the_key(tmp_path: Path) -> None:
    """#1344: removing the model only stops using it; reconnecting needs no retyping."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    url = "https://a.example/v1"
    manager = EngineManager(path=path, secrets=keychain)
    manager.update("main", EngineUpdate(kind="openai", base_url=url, model="m", api_key="k"))
    manager.update("main", EngineUpdate(kind="opencode", model="x/y"))
    removed = manager.update("main", EngineUpdate(kind=None))
    assert removed.kind is None
    assert removed.status == "not_configured"
    assert set(removed.remembered) == {"openai", "opencode"}
    assert removed.remembered["openai"].has_api_key
    assert json.loads(keychain.data["main"]) == {"base_url": url, "key": "k"}
    # A restart keeps it too, and reconnecting with a blank key field uses the saved key.
    reopened = EngineManager(path=path, secrets=keychain)
    assert reopened.views()[0].remembered["openai"].has_api_key
    view = reopened.update("main", EngineUpdate(kind="openai", base_url=url, model="m"))
    assert view.has_api_key
    assert view.status == "untested"


def test_a_disconnect_on_an_unreadable_vault_keeps_a_remembered_key(tmp_path: Path) -> None:
    """#1344: a Disconnect that keeps the key never touches the vault, so a locked one is fine;
    a Forget on it still fails rather than leave the key behind (#936)."""

    class Unreadable(MemorySecrets):
        def get(self, slot: str) -> str | None:
            raise RuntimeError("OS keychain is locked")

    keychain = MemorySecrets()
    path = tmp_path / "engines.json"
    url = "https://a.example/v1"
    EngineManager(path=path, secrets=keychain).update(
        "main", EngineUpdate(kind="openai", base_url=url, model="m", api_key="k")
    )
    locked = Unreadable()
    locked.data = dict(keychain.data)
    manager = EngineManager(path=path, secrets=locked)
    assert manager.update("main", EngineUpdate(kind=None)).kind is None
    assert "main" in locked.data
    with pytest.raises(RuntimeError):
        manager.update("main", EngineUpdate(kind=None, forget=True))
    assert "main" in locked.data


def test_only_removing_the_model_can_forget(tmp_path: Path) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    with pytest.raises(ValueError, match="Only removing the model"):
        manager.update("main", EngineUpdate(kind="opencode", model="x/y", forget=True))


def test_malformed_remembered_entry_is_dropped_not_fatal(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": "codex", "model": "gpt"}},
                "remembered": {
                    "main": {
                        "openai": {"base_url": "ftp://bad", "model": "m"},
                        "claude-code": {"model": "opus", "api_key": "never"},
                        "opencode": {"model": "x/y"},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    view = EngineManager(path=path, secrets=MemorySecrets()).views()[0]
    assert view.status == "untested"
    assert set(view.remembered) == {"codex", "opencode"}


def test_the_probes_read_a_plain_key_kept_after_a_refused_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#936 review F4: a key the built engine got after a refused rewrite is the probes' too."""

    class NoRewrites(MemorySecrets):
        """Reads work; every write is refused, and counted."""

        def __init__(self) -> None:
            super().__init__()
            self.writes = 0

        def set(self, slot: str, secret: str) -> None:
            self.writes += 1
            raise RuntimeError("OS keychain refused the credential")

    path = tmp_path / "engines.json"
    keychain = NoRewrites()
    keychain.data["main"] = "legacy-plain-key"
    url = "https://api.example/v1"
    path.write_text(
        json.dumps(
            {"version": 1, "slots": {"main": {"kind": "openai", "base_url": url, "model": "m"}}}
        ),
        encoding="utf-8",
    )
    manager = EngineManager(path=path, secrets=keychain)
    assert keychain.writes == 1  # the load's one rewrite attempt
    assert manager._saved_probe_key("main", url) == "legacy-plain-key"
    assert manager._saved_probe_key("main", "https://other.example/v1") is None
    probed: list[str | None] = []

    def ready(base_url: str, model: str, secret: str | None) -> tuple[bool, str | None]:
        probed.append(secret)
        return True, None

    monkeypatch.setattr("ppma.bootstrap.engine_runtime._model_ready", ready)
    asyncio.run(manager._probe_slot("main"))
    assert probed == ["legacy-plain-key"]
    # Review F7/F9: the probes read only; the rewrite is the load's, never a probe's.
    assert keychain.writes == 1
    assert keychain.data["main"] == "legacy-plain-key"


def test_a_disconnect_on_an_unreadable_vault_still_removes_the_credential(
    tmp_path: Path,
) -> None:
    """#936 review F5/F8: a vault that cannot be read does not block a Disconnect with no openai
    backend, and the credential still goes, bound or plain; one it cannot remove fails it."""

    class Unreadable(MemorySecrets):
        def get(self, slot: str) -> str | None:
            raise RuntimeError("OS keychain is locked")

    keychain = Unreadable()
    manager = EngineManager(path=tmp_path / "engines.json", secrets=keychain)
    manager.update("main", EngineUpdate(kind="codex"))
    keychain.data["main"] = json.dumps({"base_url": "https://api.example/v1", "key": "k"})
    assert manager.update("main", EngineUpdate(kind=None)).kind is None
    assert "main" not in keychain.data

    class Locked(Unreadable):
        def delete(self, slot: str) -> None:
            raise RuntimeError("OS keychain is locked")

    manager = EngineManager(path=tmp_path / "other.json", secrets=Locked())
    manager.update("main", EngineUpdate(kind="codex"))
    with pytest.raises(RuntimeError):
        manager.update("main", EngineUpdate(kind=None))


def test_a_disconnected_slot_binds_a_plain_key_to_its_remembered_url(tmp_path: Path) -> None:
    """#936 review F6: a remembered openai URL can bind a plain entry, so it is not dropped."""
    path = tmp_path / "engines.json"
    keychain = MemorySecrets()
    keychain.data["main"] = "legacy-plain-key"
    url = "https://api.example/v1"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}},
                "remembered": {"main": {"openai": {"base_url": url, "model": "m"}}},
            }
        ),
        encoding="utf-8",
    )
    EngineManager(path=path, secrets=keychain)
    assert json.loads(keychain.data["main"]) == {"base_url": url, "key": "legacy-plain-key"}


def _codex_inner(manager: EngineManager) -> CliAgent:
    selected = manager.agent.selected("main")
    inner = selected.inner if isinstance(selected, ClearedAgent) else selected
    assert isinstance(inner, CliAgent)
    return inner


def test_codex_session_mode_belongs_to_the_codex_backend(tmp_path: Path) -> None:
    """#1199: codex resumes one session per task unless the owner picks fresh; the choice is
    codex's own, kept across switching the slot to another backend and back, and a restart."""
    path = tmp_path / "engines.json"
    manager = EngineManager(path=path, secrets=MemorySecrets())
    view = manager.update("main", EngineUpdate(kind="codex", model="gpt-6-luna"))
    assert view.session == "same"
    assert _codex_inner(manager)._sessions is not None

    view = manager.update("main", EngineUpdate(kind="codex", model="gpt-6-luna", session="fresh"))
    assert view.session == "fresh"
    assert _codex_inner(manager)._sessions is None

    view = manager.update("main", EngineUpdate(kind="claude-code", model="opus"))
    assert view.session is None
    assert view.remembered["codex"].session == "fresh"
    with pytest.raises(ValueError, match="Only the codex backend"):
        manager.update("main", EngineUpdate(kind="claude-code", session="same"))

    reopened = EngineManager(path=path, secrets=MemorySecrets())
    assert reopened.views()[0].remembered["codex"].session == "fresh"
    back = reopened.update("main", EngineUpdate(kind="codex", model="gpt-6-luna", session="fresh"))
    assert back.session == "fresh"
    assert json.loads(path.read_text(encoding="utf-8"))["slots"]["main"]["session"] == "fresh"


def test_saving_codex_again_retires_the_replaced_agents_sessions(tmp_path: Path) -> None:
    """#1199 review F4: a Save replaces the agent and retires its sessions at once; a draft
    probe's agent opens none."""
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="codex", model="gpt-6-luna"))
    first = _codex_inner(manager)
    manager.update("main", EngineUpdate(kind="codex", model="gpt-6-luna-mini"))
    assert first._sessions is not None
    assert first._sessions._closed
    assert not _codex_inner(manager)._sessions._closed  # type: ignore[union-attr]  # same mode
    built: list[object] = []
    real_build = manager._build

    def spy(value: dict[str, object], secret: str | None) -> object:
        agent = real_build(value, secret)
        built.append(agent)
        return agent

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(manager, "_build", spy)
        patch.setattr(EngineManager, "_connection_probe", staticmethod(_never_probe))
        asyncio.run(manager.probe("main", EngineUpdate(kind="codex", model="gpt-6-luna")))
    assert len(built) == 1
    assert isinstance(built[0], CliAgent)
    assert built[0]._sessions is None


async def _never_probe(selected: object) -> tuple[bool, str | None]:
    return False, None


class _LimitedAgent(ReplyAgent):
    """A CLI engine whose provider refuses every turn and says why (#1345)."""

    limited = True

    async def ask(self, request: AskRequest) -> AskAnswer:
        if not self.limited:
            return await super().ask(request)
        error = ProviderUnavailableError("codex: provider reported failure: usage limit")
        error.reason = "You've hit your usage limit. Try again at 9:00."
        raise error


@pytest.mark.anyio
async def test_failing_cli_engine_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#1345: a failed ask and Test show the CLI's own reason, not a generic disconnect."""
    from ppma.bootstrap import engine_runtime

    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda kind, hidden: (True, None))
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager, "_build", lambda value, secret: _LimitedAgent("codex") if value["kind"] else None
    )
    manager.update("main", EngineUpdate(kind="codex"))
    expected = "codex reported: You've hit your usage limit. Try again at 9:00."

    with caplog.at_level(logging.WARNING), pytest.raises(EngineUnavailableError) as raised:
        await manager.agent.ask(_ask())
    assert raised.value.reason == "You've hit your usage limit. Try again at 9:00."
    view = manager.views()[0]
    assert (view.status, view.detail) == ("failing", expected)
    assert "You've hit your usage limit" in caplog.text

    tested = await manager.test("main")
    assert (tested.status, tested.detail) == ("failing", expected)
    probed = await manager.probe("main", EngineUpdate(kind="codex", model="other"))
    assert (probed.status, probed.detail) == ("failing", expected)


@pytest.mark.anyio
async def test_failing_engine_without_a_reason_keeps_the_generic_detail(tmp_path: Path) -> None:
    """#1345: with no reason from the engine, the detail stays what it was."""
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    manager._record("main", False)
    assert manager.views()[0].detail == "The last model request failed"


@pytest.mark.anyio
async def test_login_probe_keeps_a_failure_the_cli_explained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1354: a logged-in CLI does not clear a usage-limit failure; a successful ask does."""
    from ppma.bootstrap import engine_runtime

    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda kind, hidden: (True, None))
    monkeypatch.setattr(engine_runtime, "HEALTH_INTERVAL", 0.0)
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    agent = _LimitedAgent("codex")
    monkeypatch.setattr(manager, "_build", lambda value, secret: agent if value["kind"] else None)
    manager.update("main", EngineUpdate(kind="codex"))
    expected = "codex reported: You've hit your usage limit. Try again at 9:00."

    with pytest.raises(EngineUnavailableError):
        await manager.agent.ask(_ask())
    probed = (await manager.refresh_health())[0]
    assert (probed.status, probed.detail) == ("failing", expected)

    agent.limited = False
    await manager.agent.ask(_ask())
    recovered = (await manager.refresh_health())[0]
    assert (recovered.status, recovered.detail) == ("works", None)


@pytest.mark.anyio
async def test_login_probe_recovers_a_failure_without_a_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1354 keeps #536: a failure the CLI did not explain recovers on a logged-in probe."""
    from ppma.bootstrap import engine_runtime

    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda kind, hidden: (True, None))
    monkeypatch.setattr(engine_runtime, "HEALTH_INTERVAL", 0.0)
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager, "_build", lambda value, secret: ReplyAgent("codex") if value["kind"] else None
    )
    manager.update("main", EngineUpdate(kind="codex"))
    manager._record("main", False)
    assert manager.views()[0].status == "failing"

    recovered = (await manager.refresh_health())[0]
    assert (recovered.status, recovered.detail) == ("works", None)


@pytest.mark.anyio
async def test_logout_replaces_an_explained_failure_and_a_login_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1354 F1: after a logout replaces the CLI's reason, logging back in recovers (#376)."""
    from ppma.bootstrap import engine_runtime

    monkeypatch.setattr(engine_runtime, "HEALTH_INTERVAL", 0.0)
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager, "_build", lambda value, secret: _LimitedAgent("codex") if value["kind"] else None
    )
    manager.update("main", EngineUpdate(kind="codex"))
    with pytest.raises(EngineUnavailableError):
        await manager.agent.ask(_ask())

    logout = "codex is not logged in"
    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda kind, hidden: (False, logout))
    out = (await manager.refresh_health())[0]
    assert (out.status, out.detail) == ("failing", logout)

    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda kind, hidden: (True, None))
    back = (await manager.refresh_health())[0]
    assert (back.status, back.detail) == ("works", None)


def test_a_disconnect_keeps_the_slots_dispatch_check_in_and_a_forget_drops_it(
    tmp_path: Path,
) -> None:
    """#1350: reconnecting after a Disconnect brings the slot back checked in."""
    path = tmp_path / "engines.json"
    url = "https://a.example/v1"
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=url, model="m", api_key="k"))
    manager.set_dispatch("main", DispatchCheckIn(checked_in=True))
    manager.update("main", EngineUpdate(kind=None))
    # Not configured: the roster hides the slot, but keeps its check-in.
    assert "main" not in {view.id for view in manager.dispatch_agents()}
    reopened = EngineManager(path=path, secrets=manager._secrets)
    reopened.update("main", EngineUpdate(kind="openai", base_url=url, model="m"))
    roster = {view.id: view for view in reopened.dispatch_agents()}
    assert roster["main"].checked_in
    reopened.update("main", EngineUpdate(kind=None, forget=True))
    reopened.update("main", EngineUpdate(kind="openai", base_url=url, model="m", api_key="k"))
    roster = {view.id: view for view in reopened.dispatch_agents()}
    assert not roster["main"].checked_in


def test_a_cli_backend_still_drops_the_slots_dispatch_check_in(tmp_path: Path) -> None:
    """A slot's check-in names its URL engine: switching to a CLI kind drops it (#855)."""
    url = "https://a.example/v1"
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=url, model="m", api_key="k"))
    manager.set_dispatch("main", DispatchCheckIn(checked_in=True))
    manager.update("main", EngineUpdate(kind="opencode", model="x/y"))
    manager.update("main", EngineUpdate(kind="openai", base_url=url, model="m"))
    roster = {view.id: view for view in manager.dispatch_agents()}
    assert not roster["main"].checked_in


def test_a_same_process_reconnect_keeps_a_plain_key_the_load_could_not_rewrite(
    tmp_path: Path,
) -> None:
    """#1350: a refused bound-form rewrite leaves a plain entry; a Disconnect and a
    reconnect to the same remembered URL with a blank key field must keep it."""

    class RefusingSets(MemorySecrets):
        """A read-only keychain: reads work, every write is refused."""

        def set(self, slot: str, secret: str) -> None:
            raise RuntimeError("OS keychain refused the credential")

    url = "https://api.example/v1"
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": "openai", "base_url": url, "model": "m"}},
            }
        ),
        encoding="utf-8",
    )
    keychain = RefusingSets()
    keychain.data["main"] = "legacy-plain-key"
    manager = EngineManager(path=path, secrets=keychain)
    assert keychain.data["main"] == "legacy-plain-key"
    manager.update("main", EngineUpdate(kind=None))
    view = manager.update("main", EngineUpdate(kind="openai", base_url=url, model="m"))
    assert view.has_api_key
    assert keychain.data["main"] == "legacy-plain-key"
    # A reconnect to another URL still never inherits it (#936).
    manager.update("main", EngineUpdate(kind=None))
    other = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://other.example/v1", model="m")
    )
    assert not other.has_api_key
    assert "main" not in keychain.data


def test_a_slot_keeps_the_prices_the_owner_typed(tmp_path: Path) -> None:
    """#1861: the three numbers survive a save, a restart, and an explicit zero."""
    path = tmp_path / "engines.json"
    manager = EngineManager(path=path, secrets=MemorySecrets())
    url = "https://models.example.test/v1"
    view = manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url=url,
            model="priced-model",
            prices=TokenPrices(
                input_usd_per_million=1.25,
                output_usd_per_million=10.0,
                cache_read_usd_per_million=0,
            ),
        ),
    )
    assert view.prices is not None
    assert view.prices.input_usd_per_million == 1.25
    assert view.prices.output_usd_per_million == 10.0
    # A typed 0 is a real price ("this endpoint is free"), never "not priced".
    assert view.prices.cache_read_usd_per_million == 0

    reopened = EngineManager(path=path, secrets=MemorySecrets())
    assert reopened.views()[0].prices == view.prices

    # A save that names no prices clears them: a save replaces the slot's settings.
    cleared = reopened.update(
        "main", EngineUpdate(kind="openai", base_url=url, model="priced-model")
    )
    assert cleared.prices is None


def test_prices_ride_along_when_the_slot_switches_backend(tmp_path: Path) -> None:
    """#1861: a remembered backend offers its prices again, like the rest of its settings."""
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://models.example.test/v1",
            model="priced-model",
            prices=TokenPrices(output_usd_per_million=2),
        ),
    )
    view = manager.update("main", EngineUpdate(kind="claude-code"))
    remembered = view.remembered["openai"]
    assert remembered.prices is not None
    assert remembered.prices.output_usd_per_million == 2


def test_an_unconfigured_slot_refuses_prices(tmp_path: Path) -> None:
    """#1861: prices belong to a configured backend, not to an empty slot."""
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    with pytest.raises(ValueError, match="API settings"):
        manager.update("main", EngineUpdate(kind=None, prices=TokenPrices(input_usd_per_million=1)))


def test_a_negative_price_is_refused() -> None:
    """#1861: a price is never negative; the field refuses it before a save."""
    with pytest.raises(ValidationError):
        TokenPrices(input_usd_per_million=-1)


def test_unreadable_prices_in_the_file_read_as_not_priced(tmp_path: Path) -> None:
    """#1861: a hand-edited price this build cannot read never fails the settings read."""
    path = tmp_path / "engines.json"
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://models.example.test/v1",
            model="m",
            prices=TokenPrices(input_usd_per_million=1),
        ),
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    document["slots"]["main"]["prices"] = {"input_usd_per_million": "a lot"}
    path.write_text(json.dumps(document), encoding="utf-8")
    assert EngineManager(path=path, secrets=MemorySecrets()).views()[0].prices is None


def test_a_priced_slot_can_still_save_its_trust(tmp_path: Path) -> None:
    """#1861 F1: a price model must never reach the JSON writer a trust save uses."""
    path = tmp_path / "engines.json"
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://models.example.test/v1",
            model="m",
            prices=TokenPrices(input_usd_per_million=1.25),
        ),
    )
    view = manager.set_trust("main", TrustUpdate(trust="local"))
    assert view.trust == "local"
    # The write is JSON-shaped, so the pin lands in the file and the prices survive it.
    stored = json.loads(path.read_text(encoding="utf-8"))["slots"]["main"]
    assert stored["trust"] == "local"
    assert stored["prices"] == {"input_usd_per_million": 1.25}
    assert EngineManager(path=path, secrets=MemorySecrets()).views()[0].prices is not None


def test_a_saved_connection_at_the_same_endpoint_keeps_the_prices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1861 F2: activation has no price boxes, so it must not drop what the slot already priced."""
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent("stub"))
    url = "https://models.example.test/v1"
    manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url=url,
            model="m",
            prices=TokenPrices(input_usd_per_million=2, output_usd_per_million=8),
        ),
    )
    profile = manager.create_profile(
        ProfileCreate(
            name="Work",
            base_url=url,
            model="m",
            credential=ProvidedCredential(kind="provided", api_key="key-1"),
        )
    )
    view = manager.activate_profile(
        "main",
        ProfileActivation(
            profile_id=profile.id,
            expected_profile_revision=profile.revision,
            expected_slot_revision=manager.views()[0].settings_revision,
        ),
    )
    assert view.prices is not None
    assert view.prices.output_usd_per_million == 8
    assert view.remembered["openai"].prices is not None
    assert view.remembered["openai"].prices.output_usd_per_million == 8


def test_a_price_only_save_moves_the_settings_revision(tmp_path: Path) -> None:
    """#1861 F3: a save that only changes prices is still a settings change to another window."""
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    url = "https://models.example.test/v1"
    first = manager.update("main", EngineUpdate(kind="openai", base_url=url, model="m"))
    priced = manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url=url,
            model="m",
            prices=TokenPrices(input_usd_per_million=3),
        ),
    )
    assert priced.settings_revision > first.settings_revision
    # A save based on the pre-price revision is refused rather than silently clearing them.
    with pytest.raises(SettingsConflict):
        manager.update(
            "main",
            EngineUpdate(
                kind="openai", base_url=url, model="m", expected_revision=first.settings_revision
            ),
        )


def test_activating_the_endpoint_a_remembered_api_backend_still_prices_keeps_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1861 F5: the prices for an endpoint survive while the slot runs another kind."""
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(manager, "_build", lambda value, secret: ReplyAgent("stub"))
    url = "https://models.example.test/v1"
    manager.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url=url,
            model="m",
            prices=TokenPrices(input_usd_per_million=4),
        ),
    )
    # The slot now runs a CLI; the openai backend it remembers still holds the prices.
    manager.update("main", EngineUpdate(kind="claude-code"))
    profile = manager.create_profile(
        ProfileCreate(
            name="Work",
            base_url=url,
            model="m",
            credential=ProvidedCredential(kind="provided", api_key="key-1"),
        )
    )
    view = manager.activate_profile(
        "main",
        ProfileActivation(
            profile_id=profile.id,
            expected_profile_revision=profile.revision,
            expected_slot_revision=manager.views()[0].settings_revision,
        ),
    )
    assert view.prices is not None
    assert view.prices.input_usd_per_million == 4
