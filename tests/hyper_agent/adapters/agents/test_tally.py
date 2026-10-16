"""Tests for ``TallyAgent``: live calls against cassette hits and misses (PPMA#324)."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.tally import TallyAgent
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore, ReplayMiss
from ppma.hyper_agent.ports import AskAnswer, AskRequest, ContextBlock, JsonShape, Usage

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)


def _request(question: str = "q") -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="i",
        question=question,
        shape=JsonShape({"type": "object"}),
        context=(ContextBlock("NOW", '"t"'),),
    )


class _Costly:
    """A live agent whose every answer costs one call, 10 tokens in, 2 out and $0.01."""

    def __init__(self) -> None:
        self._inner = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=lambda: FIXED_TIME)

    @property
    def name(self) -> str:
        return "costly"

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await self._inner.ask(request)
        return AskAnswer(
            text=answer.text,
            json=answer.json,
            options=answer.options,
            calibrated=answer.calibrated,
            provenance=answer.provenance,
            usage=Usage(input_tokens=10, output_tokens=2, cost_usd=0.01),
        )


def test_live_mode_counts_every_answer_as_live() -> None:
    tally = TallyAgent(_Costly())
    asyncio.run(tally.ask(_request()))
    asyncio.run(tally.ask(_request()))
    snapshot = tally.snapshot()
    assert snapshot["mode"] == "live"
    assert snapshot["cassette"] is None
    assert snapshot["live"] == {
        "asks": 2,
        "calls": 2,
        "input_tokens": 20,
        "output_tokens": 4,
        "cost_usd": 0.02,
    }
    assert snapshot["hits"]["asks"] == 0
    assert snapshot["misses"] == 0
    assert snapshot["tasks"] == {"ingest.gate": {"live": 2, "hits": 0}}
    assert tally.name == "costly"


def test_record_mode_counts_live_calls_and_hits_apart(tmp_path: Path) -> None:
    store = CassetteStore.open(tmp_path / "take.json", mode="record")
    tally = TallyAgent(ReplayAgent(store, _Costly()), mode="record", cassette=store)
    asyncio.run(tally.ask(_request()))
    asyncio.run(tally.ask(_request()))
    asyncio.run(tally.ask(_request("other")))
    snapshot = tally.snapshot()
    assert snapshot["cassette"] == {"path": str(tmp_path / "take.json"), "records": 2}
    assert snapshot["live"]["asks"] == 2
    assert snapshot["hits"] == {
        "asks": 1,
        "calls": 1,
        "input_tokens": 10,
        "output_tokens": 2,
        "cost_usd": 0.01,
    }
    assert snapshot["tasks"] == {"ingest.gate": {"live": 2, "hits": 1}}


def test_replay_mode_counts_hits_and_misses(tmp_path: Path) -> None:
    path = tmp_path / "take.json"
    asyncio.run(ReplayAgent(CassetteStore.open(path, mode="record"), _Costly()).ask(_request()))
    store = CassetteStore.open(path, mode="replay")
    tally = TallyAgent(ReplayAgent(store), mode="replay", cassette=store)
    asyncio.run(tally.ask(_request()))
    with pytest.raises(ReplayMiss):
        asyncio.run(tally.ask(_request("unrecorded")))
    snapshot = tally.snapshot()
    assert snapshot["live"]["asks"] == 0
    assert snapshot["hits"]["asks"] == 1
    assert snapshot["misses"] == 1
