"""Shadow runs wired from the owner's configuration, over the durable record store (#160).

Two thin pieces, so neither side learns the other's vocabulary: ``shadow_policy`` reads the
owner's opt-in from the environment into HyperAgent's ``ShadowPolicy``, and ``ShadowRecords``
turns a ``ShadowRecord`` into a ``ShadowRow`` and back. The store itself (``SqliteShadowLog``)
lives in storage and knows only JSON columns.

Shadowing is **off unless the deployment asks for it**: ``PPMA_SHADOW=1`` is the whole opt-in,
and CI never sets it. The tasks are the two System-1 questions the owner named (``ingest.gate``
and ``command.exit_check``); a typo in ``PPMA_SHADOW_TASKS`` fails the build rather than silently
shadowing nothing.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from ppma.hyper_agent.adapters.agents.shadow import ShadowAgent
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.settings import PURPOSES, Purpose
from ppma.hyper_agent.ports.shadow import (
    OutcomeJoin,
    ShadowedAnswer,
    ShadowPolicy,
    ShadowRecord,
)
from ppma.hyper_agent.ports.tasks import Task
from ppma.hyper_agent.ports.types import Usage
from ppma.storage.adapters.shadow_log import ShadowRow, SqliteShadowLog

Closer = Callable[[], Awaitable[None]]
"""Something build() opened that closes with the stores."""


class PurposeSource(Protocol):
    """Whatever can hand out one configured purpose's engine (``RuntimeAgent``)."""

    def purpose_agent(self, purpose: Purpose) -> Agent:
        """The engine ``purpose`` routes to, as a plain agent."""
        ...

    def has_purpose(self, purpose: Purpose) -> bool:
        """Whether ``purpose`` has its own route; an unset purpose asks the default slot."""
        ...


TRUE = frozenset({"1", "true", "yes", "on"})
"""What ``PPMA_SHADOW`` accepts as on; anything else, unset included, leaves shadowing off."""

DEFAULT_TASKS = (Task.INGEST_GATE.value, Task.COMMAND_EXIT_CHECK.value)
"""The System-1 questions shadow runs exist for (#160): the gate and the exit check."""

DEFAULT_PURPOSE = "chat"
"""Which configured purpose is the S2 shadow engine; unconfigured, the shadow asks ``fallback``."""


def shadow_enabled(environ: Mapping[str, str]) -> bool:
    """Whether this deployment opted into shadow runs at all."""
    return environ.get("PPMA_SHADOW", "").strip().lower() in TRUE


def shadow_policy(environ: Mapping[str, str]) -> ShadowPolicy | None:
    """The owner's shadow policy, or ``None`` when shadow runs are off (the default).

    A malformed value raises: shadowing is optional, so a deployment that asked for it and got
    its configuration wrong should hear about it at start-up, not discover that no record was
    ever written.
    """
    if not shadow_enabled(environ):
        return None
    raw_tasks = environ.get("PPMA_SHADOW_TASKS", ",".join(DEFAULT_TASKS))
    tasks = frozenset(part.strip() for part in raw_tasks.split(",") if part.strip())
    for task in tasks:
        Task(task)  # a typo in a shadowed task is a configuration error, not a no-op
    return ShadowPolicy(
        tasks=tasks,
        sample_rate=_number(environ, "PPMA_SHADOW_RATE", 1.0),
        daily_cap_usd=_number(environ, "PPMA_SHADOW_CAP_USD", 1.0),
        per_ask_usd=_number(environ, "PPMA_SHADOW_PER_ASK_USD", 0.05),
        ask_seconds=_number(environ, "PPMA_SHADOW_SECONDS", 120.0),
    )


def shadow_purpose(environ: Mapping[str, str]) -> Purpose:
    """The purpose that names the S2 shadow engine; a name outside ``PURPOSES`` is an error."""
    raw = environ.get("PPMA_SHADOW_PURPOSE", DEFAULT_PURPOSE).strip() or DEFAULT_PURPOSE
    if raw not in PURPOSES:
        raise ValueError(f"PPMA_SHADOW_PURPOSE must be one of {', '.join(PURPOSES)}, got {raw!r}")
    return raw


@dataclass(frozen=True, slots=True)
class Shadowing:
    """What ``with_shadow`` built: the agent the Core asks, what closes it, the outcome joiner."""

    agent: Agent
    closers: tuple[Closer, ...] = ()
    join: OutcomeJoin | None = None
    """Told each command outcome under each name its questions may carry (#160); ``None`` off."""


def with_shadow(
    agent: Agent,
    *,
    fallback: Agent,
    runtime: PurposeSource | None,
    store: Path | None,
    environ: Mapping[str, str],
    clock: Callable[[], datetime],
) -> Shadowing:
    """``agent`` behind a shadow edge when the owner opted in, with what must close with it.

    Returns the agent unchanged, nothing to close and no joiner when shadowing is off: CI, and
    every deployment that did not set ``PPMA_SHADOW``, opens no store and wraps nothing. The
    shadow engine is the named purpose's engine when that purpose has its own route, and
    ``fallback`` (the agent every ask already goes through) when it does not — a purpose the owner
    never pinned must not turn every shadow into an ``EngineUnavailableError`` (#1770 F2).
    """
    policy = shadow_policy(environ)
    if policy is None:
        return Shadowing(agent)
    log = SqliteShadowLog(store)
    records = ShadowRecords(log)
    purpose = shadow_purpose(environ)
    engine: Agent = fallback
    if runtime is not None and runtime.has_purpose(purpose):
        engine = runtime.purpose_agent(purpose)
    shadowed = ShadowAgent(agent, engine, records, policy=policy, clock=clock)
    # The agent drains its shadows before the log closes, so shutdown truncates no record.
    return Shadowing(shadowed, (shadowed.aclose, log.close), records.attach_outcomes)


def _number(environ: Mapping[str, str], name: str, fallback: float) -> float:
    raw = environ.get(name, "").strip()
    if not raw:
        return fallback
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


class ShadowRecords:
    """A ``ShadowLog`` over storage's durable rows."""

    def __init__(self, log: SqliteShadowLog) -> None:
        self._log = log

    async def append(self, record: ShadowRecord) -> None:
        """Store ``record``, replacing a record with the same id."""
        await self._log.put(
            ShadowRow(
                id=record.id,
                task=record.task,
                at=record.at,
                s1=_dump(record.s1),
                s2=_dump(record.s2),
                outcome=None if record.outcome is None else dict(record.outcome),
                correlation=record.correlation,
            )
        )

    async def attach_outcome(self, record_id: str, outcome: Mapping[str, Any]) -> bool:
        """Join ``outcome`` to the record ``record_id``; ``False`` when there is none."""
        return await self._log.attach_outcome(record_id, dict(outcome))

    async def attach_outcomes(self, correlation: str, outcome: Mapping[str, Any]) -> int:
        """Join ``outcome`` to every record of the subject ``correlation`` names."""
        return await self._log.attach_outcomes(correlation, dict(outcome))

    async def recent(self, limit: int = 20) -> tuple[ShadowRecord, ...]:
        """The newest records, newest first."""
        return tuple(_record(row) for row in await self._log.recent(limit))


def _dump(answer: ShadowedAnswer | None) -> dict[str, Any]:
    if answer is None:
        return {}
    return {
        "adapter": answer.adapter,
        "at": answer.at.isoformat(),
        "text": answer.text,
        "json": answer.json,
        "options": None if answer.options is None else dict(answer.options),
        "calibrated": answer.calibrated,
        "abstained": answer.abstained,
        "calls": answer.calls,
        "usage": None if answer.usage is None else dataclasses.asdict(answer.usage),
        "failure": answer.failure,
    }


def _load(raw: dict[str, Any]) -> ShadowedAnswer | None:
    if not raw:
        return None
    usage = raw.get("usage")
    return ShadowedAnswer(
        adapter=raw["adapter"],
        at=datetime.fromisoformat(raw["at"]),
        text=raw["text"],
        json=raw["json"],
        options=None if raw["options"] is None else dict(raw["options"]),
        calibrated=raw["calibrated"],
        abstained=raw["abstained"],
        calls=raw["calls"],
        usage=None if usage is None else Usage(**usage),
        failure=raw["failure"],
    )


def _record(row: ShadowRow) -> ShadowRecord:
    return ShadowRecord(
        id=row.id,
        task=row.task,
        at=row.at,
        s1=_load(row.s1),
        s2=_load(row.s2),
        outcome=row.outcome,
        correlation=row.correlation,
    )
