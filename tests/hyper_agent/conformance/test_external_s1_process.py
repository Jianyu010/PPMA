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
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import (
    AskAnswer,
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
    endpoint = Path(sys.argv[1])
    staged = endpoint.with_suffix(".tmp")
    staged.write_text(engine.base_url, encoding="utf-8")
    staged.replace(endpoint)
    while True:
        sleep(1)
"""


def _stop_child(child: subprocess.Popen[bytes]) -> None:
    """Bounded stop with kill-and-reap if graceful termination does not finish."""
    if child.poll() is None:
        child.terminate()
    try:
        child.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        child.kill()
        # SIGKILL has been requested. A second timeout must not mask the
        # test's original failure or hang the CI worker indefinitely.
        with suppress(subprocess.TimeoutExpired):
            child.wait(timeout=3.0)


@contextmanager
def _external_s1(endpoint_file: Path) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    """Bounded startup/shutdown of a loopback fake server in another process."""
    child = subprocess.Popen(
        [sys.executable, "-c", _SERVER, str(endpoint_file)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=Path(__file__).resolve().parents[3],
    )
    try:
        deadline = monotonic() + 10.0
        while not endpoint_file.exists():
            if child.poll() is not None:
                raise RuntimeError("the fake local S1 process exited during startup")
            if monotonic() >= deadline:
                raise TimeoutError("the fake local S1 process did not become ready")
            sleep(0.025)
        address = endpoint_file.read_text(encoding="utf-8")
        assert address.startswith("http://127.0.0.1:"), "fake server must bind loopback"
        yield child, address
    finally:
        _stop_child(child)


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

        async def fail_over() -> tuple[AskAnswer, AskAnswer]:
            first_answer = await runtime.ask(_request())
            await asyncio.to_thread(_stop_child, child)
            fallback_answer = await runtime.ask(_request())
            return first_answer, fallback_answer

        first, fallback = asyncio.run(fail_over())
        assert first.options == {"yes": 1.0, "no": 0.0}
        assert first.provenance.adapter == "openai"
        assert first.calls == 1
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
