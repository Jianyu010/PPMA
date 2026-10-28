"""``run_live_subprocess``: a child whose input stays open for messages that arrive later (#279).

The stand-in CLI is a Python script that answers each user message with one ``result`` naming
it — the shape the real CLI's streaming mode produces. No test starts the real CLI (invariant
12).
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import LiveInvocation, run_live_subprocess
from ppma.hyper_agent.adapters.harnesses._live import LiveChannel

_FAKE_CLI = """
import json, sys
for line in sys.stdin:
    if not line.strip():
        continue
    document = json.loads(line)
    result = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": document["message"]["content"][0]["text"],
        "session_id": "sess-1",
        "user_message_uuid": document["uuid"],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    sys.stdout.write(json.dumps(result) + "\\n")
    sys.stdout.flush()
"""


class _Encoder:
    """Writes user messages the way the adapter does; remembers the newest id."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def __call__(self, text: str) -> bytes:
        ident = f"u{len(self.sent) + 1}"
        self.sent.append(ident)
        document = {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
            "parent_tool_use_id": None,
            "uuid": ident,
        }
        return json.dumps(document).encode("utf-8") + b"\n"


@pytest.mark.anyio
async def test_a_message_written_while_the_session_runs_is_answered_by_the_same_child(
    tmp_path: Path,
) -> None:
    channel = LiveChannel()
    encode = _Encoder()
    results: list[str] = []
    first_answer = asyncio.Event()

    def on_line(line: bytes) -> bool:
        event = json.loads(line)
        results.append(str(event["result"]))
        if len(results) == 1:
            first_answer.set()
        return bool(event["user_message_uuid"] != encode.sent[-1])

    call = LiveInvocation(
        argv=(sys.executable, "-c", _FAKE_CLI),
        message=encode("first"),
        timeout=30.0,
        env={"PATH": "/usr/bin:/bin", "SYSTEMROOT": Path(sys.executable).anchor},
        cwd=tmp_path,
        inbox=channel,
        encode=encode,
        on_line=on_line,
    )
    running = asyncio.create_task(run_live_subprocess(call))
    await asyncio.wait_for(first_answer.wait(), 20)

    assert channel.deliver("second") is True
    run = await asyncio.wait_for(running, 30)

    assert results == ["first", "second"]
    assert encode.sent == ["u1", "u2"]
    assert run.returncode == 0


@pytest.mark.anyio
async def test_a_child_that_exits_before_an_answer_returns_what_it_wrote(tmp_path: Path) -> None:
    channel = LiveChannel()

    call = LiveInvocation(
        argv=(sys.executable, "-c", "import sys; sys.stdout.write('bye\\n'); sys.exit(3)"),
        message=b'{"type":"user"}',
        timeout=30.0,
        env={"PATH": "/usr/bin:/bin", "SYSTEMROOT": Path(sys.executable).anchor},
        cwd=tmp_path,
        inbox=channel,
        encode=lambda text: text.encode("utf-8"),
        on_line=lambda line: True,
    )

    run = await asyncio.wait_for(run_live_subprocess(call), 30)

    assert run.returncode == 3
