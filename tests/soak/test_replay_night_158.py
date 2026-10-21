"""#158: replay a complete four-app soak night against a second, isolated SQLite Core.

Reuse the production-path soak driver, including file history import, parallel app events,
streamed commands, stand-in outcomes and the inbox. No live network or engine is available
on replay. Compare causal business records, not diagnostic tap cursors or scheduling order.
"""

import itertools
import json
import re
import socket
import ssl
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import ppma.api.imports as imports
import ppma.bootstrap as bootstrap
import ppma.bootstrap.wiring as wiring
import ppma.runtime.observe.liveness as liveness
from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import AskRequest
from tests.api import system_helpers as v0
from tests.soak import driver, scenario
from tests.soak.checks import run_checks

AT = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
FAST = {"stall_seconds": 5.0, "phase_timeout": 90.0, "drain_timeout": 30.0}


class _FixedDatetime(datetime):
    """Pin only the soak's event times, not asyncio's monotonic timers."""

    @classmethod
    def now(cls, tz: Any = None) -> "_FixedDatetime":
        return cls.fromtimestamp(AT.timestamp(), tz=tz or UTC)


def _ids(start: int = 100) -> Any:
    serial = itertools.count(start)
    return lambda: f"01K{next(serial):023d}"


def _scripted_fake(*, clock: Any) -> FakeAgent:
    """Produce a real command/outcome and dispatch without relying on model text."""
    dispatched = False

    def decide(request: AskRequest) -> dict[str, Any]:
        nonlocal dispatched
        about = v0.external_ids(request)[:1]
        if about and not dispatched:
            dispatched = True
            mission = {
                "goal": "Plan a safe follow-up after the logged activities",
                "context": "Use the imported history and current activity",
                "tools": [],
                "about": about,
                "deadline": None,
            }
            return v0.decide([v0.notify(about, target="diet")], dispatch=mission)
        return v0.SILENT_DECIDE

    report = {
        "outcome": "completed",
        "report": "The follow-up is outlined.",
        "evidence": [],
        "proposed": {"commands": [], "plan": None},
        "report_for_worker": "The follow-up is outlined.",
        "handoff_note": "No outstanding action.",
        "handoff_applied": True,
    }
    return FakeAgent(
        {
            # The imported history seeds the initial opportunity. Concurrent new events must
            # not create competing surface mutations solely because of this fixture script.
            "ingest.extract": v0.extract(),
            "ingest.intake": v0.intake(),
            "command.decide": decide,
            "mission.run": report,
        },
        clock=clock,
    )


def _canon(value: Any) -> Any:
    """Only recorded/replayed engine provenance differs by contract (#987)."""
    if isinstance(value, dict):
        return {key: _canon(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canon(item) for item in value]
    if isinstance(value, str):
        # Normalize only a complete adapter provenance token, never business prose.
        return re.sub(r"^(?:record|replay):(?=[A-Za-z0-9_-]+$)", "cassette:", value)
    return value


def _bag(rows: list[dict[str, Any]], *, tap: bool = False) -> Counter[str]:
    """Concurrent siblings may reorder; preserve their IDs and all causal references."""
    return Counter(
        json.dumps(
            _canon(
                {key: value for key, value in row.items() if not tap or key not in {"cursor", "at"}}
            ),
            sort_keys=True,
            ensure_ascii=False,
        )
        for row in rows
    )


def _no_egress(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("a replay attempted live network, provider, CLI or sandbox egress")


@pytest.mark.anyio
@pytest.mark.parametrize("policy", ["s1", "s2"])
async def test_four_app_soak_history_parallel_dispatch_outcomes_replay_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    """Two independent default-path SQLite takes reproduce the entire nightly story."""
    original_wire = bootstrap._wire

    def wire(*args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("clock", lambda: AT)
        return original_wire(*args, **kwargs)

    monkeypatch.setattr(bootstrap, "_wire", wire)
    monkeypatch.setattr(bootstrap, "_utcnow", lambda: AT)
    monkeypatch.setattr(imports, "_now", lambda: AT)
    monkeypatch.setattr(driver, "datetime", _FixedDatetime)

    cassette = tmp_path / "night.cassette.json"
    config: dict[str, Any] = {
        "replay_policy": policy,
        "replay_engine_version": "soak-fake-engine-v1" if policy == "s1" else None,
        "agent_clear": ("health", "financial", "personal"),
    }

    async def take(directory: str, *, inference: str, agent: str) -> tuple[Any, ...]:
        ids = _ids()
        monkeypatch.setattr(bootstrap, "new_ulid", ids)
        monkeypatch.setattr(imports, "new_ulid", ids)
        # Transport observations use their own ULID factory; pin it separately so the
        # same app stream lifecycle has the same identity without consuming Core IDs.
        monkeypatch.setattr(liveness, "new_ulid", _ids(10_000))
        app = build(
            "default",
            data_dir=tmp_path / directory,
            agent=agent,
            inference=inference,
            cassette=cassette,
            synthetic=inference == "record",
            **config,
        )
        async with app.router.lifespan_context(app):
            observed = await driver.play(app, **FAST)
            messages = [
                m.model_dump(mode="json") for m in await v0.ledger_messages(app, scenario.SPACE)
            ]
            surface = await v0.records(app, "surface/entries/", scenario.SPACE)
            decisions = await v0.records(app, "decisions/", scenario.SPACE)
            dispatches = await v0.records(app, "dispatches/", scenario.SPACE)
            tally: dict[str, Any] = app.state.local.inference.__self__.snapshot()
        return observed, messages, surface, decisions, dispatches, tally

    monkeypatch.setattr(wiring, "FakeAgent", _scripted_fake)
    recorded = await take("record", inference="record", agent="fake")
    record_observed = recorded[0]
    assert not [check for check in run_checks(record_observed) if not check.ok]
    assert set(record_observed.phases) == {"history", "operations"}
    assert recorded[5]["live"]["asks"] > 0
    assert cassette.is_file()
    kinds = [entry.get("kind") for entry in record_observed.ledger]
    types = [entry.get("type") for entry in record_observed.ledger]
    assert {
        "import.started",
        "import.finished",
        "diet.meal_logged",
        "mail.message_sent",
        "workout.session_logged",
    } <= set(types)
    assert "dispatch" in kinds, "the night must exercise real mission dispatch and its result"
    commands = {
        entry["command_id"] for entry in record_observed.ledger if entry["kind"] == "command"
    }
    outcomes = {
        entry["command_id"] for entry in record_observed.ledger if entry["kind"] == "outcome"
    }
    assert commands, "the night must issue streamed commands"
    assert commands <= outcomes, "all streamed commands must receive outcomes"
    assert recorded[4], "dispatch state must be committed, not just proposed"

    # The replay has neither a live agent nor any path to a real network socket.
    for name in (
        "FakeAgent",
        "OpenAIAgent",
        "ClaudeCodeAgent",
        "CliAgent",
        "check_agent_sandbox",
    ):
        monkeypatch.setattr(wiring, name, _no_egress)
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, _no_egress)
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, _no_egress)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", _no_egress)
    replayed = await take(
        "replay", inference="replay", agent="fake" if policy == "s1" else "openai"
    )
    replay_observed = replayed[0]
    assert not [check for check in run_checks(replay_observed) if not check.ok]
    assert set(replay_observed.phases) == {"history", "operations"}
    assert replayed[5]["live"]["asks"] == 0
    assert replayed[5]["hits"]["asks"] > 0
    assert _bag(record_observed.ledger, tap=True) == _bag(replay_observed.ledger, tap=True)
    assert _bag(recorded[1]) == _bag(replayed[1]), "durable message ledger diverged"
    for label, rec, rep in zip(
        ("surface", "decisions", "dispatches"), recorded[2:5], replayed[2:5], strict=True
    ):
        assert _canon(rec) == _canon(rep), f"{label} state diverged between isolated cores"
