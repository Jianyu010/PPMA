"""Offline end-to-end process boundary for a local System-1 agent (#165).

The fake HTTP S1 server is in a separate OS process, not a background thread
in PPMA's process. No GPU, credentials, vendor SDKs, or outbound requests.
This tests failure and manual re-attachment, not a production supervisor.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import (
    AskBudget,
    AskRequest,
    EngineTrust,
    OptionsShape,
    TrustLevel,
)

_SERVER = """
from pathlib import Path
from time import sleep
import sys
from tests.hyper_agent.conformance.fake_http_engine import EngineReply, fake_http_engine
with fake_http_engine([EngineReply(content='yes')]) as engine:
    Path(sys.argv[1]).write_text(engine.base_url, encoding='utf-8')
    while True:
        sleep(1)
"""


@contextmanager
def _external_s1(endpoint_file: Path) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    """Bounded startup/shutdown of a loopback fake server in another process."""
    child = subprocess.Popen(
        [sys.executable, "-c", _SERVER, str(endpoint_file)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = monotonic() + 10.0
        while not endpoint_file.exists():
            assert child.poll() is None, "the fake local S1 process exited during startup"
            assert monotonic() < deadline, "the fake local S1 process did not become ready"
            sleep(0.025)
        address = endpoint_file.read_text(encoding="utf-8")
        assert address.startswith("http://127.0.0.1:"), "fake server must bind loopback"
        yield child, address
    finally:
        if child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=3.0)


def _request() -> AskRequest:
    """The health-labelled, closed-option request meant for S1."""
    return AskRequest(
        task="ingest.gate",
        instructions="Classify the request.",
        question="Choose yes or no.",
        shape=OptionsShape(("yes", "no")),
        budget=AskBudget(max_seconds=1.0),
        sensitivity=frozenset({"health"}),
    )


def _local_s1(address: str) -> ClearedAgent:
    """Use the production socket-backed client behind an explicit local trust pin."""
    agent = OpenAIAgent(
        LLMClient(base_url=address, model="fake-conformance-model"),
        clock=lambda: datetime.now(UTC),
    )
    return ClearedAgent(agent, EngineTrust.of(TrustLevel.LOCAL))


def test_killed_external_s1_falls_back_and_manual_reattach_recovers(tmp_path: Path) -> None:
    """A killed model process cannot strand the request; Main stays usable."""
    runtime = RuntimeAgent()
    main = FakeAgent({"ingest.gate": "no"})
    runtime.replace("main", ClearedAgent(main, EngineTrust.of(TrustLevel.LOCAL)))

    with _external_s1(tmp_path / "first-endpoint") as (child, address):
        runtime.replace("system1", _local_s1(address))
        first = asyncio.run(runtime.ask(_request()))
        assert first.options == {"yes": 1.0, "no": 0.0}
        assert first.provenance.adapter == "openai"
        assert first.calls == 1

        child.terminate()
        child.wait(timeout=3.0)
        fallback = asyncio.run(runtime.ask(_request()))
        assert fallback.options == {"yes": 0.0, "no": 1.0}
        assert fallback.provenance.adapter == "fake"
        assert fallback.calls == 2, "one failed HTTP attempt and one Main answer"
        assert main.requests == [_request()]

    with _external_s1(tmp_path / "second-endpoint") as (_child, new_address):
        runtime.replace("system1", _local_s1(new_address))
        recovered = asyncio.run(runtime.ask(_request()))
        assert recovered.options == {"yes": 1.0, "no": 0.0}
        assert recovered.provenance.adapter == "openai"
        assert recovered.calls == 1
