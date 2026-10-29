"""``run_live_subprocess``: a child whose input stays open for messages that arrive later (#279).

The stand-in CLI is a Python script that answers the messages it read with one ``result`` naming
each — the shape the real CLI's streaming mode produces. No test starts the real CLI (invariant
12).
"""

import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import LiveInvocation, run_live_subprocess
from ppma.hyper_agent.adapters.harnesses._live import LiveChannel

# Reads its prompt, says it is listening, then answers both messages once the second one is in.
# The first answer cannot come before the second message is written, so nothing here depends on
# the mailbox briefly accepting a message while its reader is between reads.
_FAKE_CLI = """
import json, sys
first = sys.stdin.readline()
sys.stdout.write('{"type": "ready"}\\n')
sys.stdout.flush()
second = sys.stdin.readline()
for line in (first, second):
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

# Answers the one message it read, then sits there: the session is decided while the child lives.
_ANSWERS_THEN_RESTS = """
import json, sys, time
line = sys.stdin.readline()
if line.strip():
    document = json.loads(line)
    result = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "the answer",
        "session_id": "sess-1",
        "user_message_uuid": document["uuid"],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    sys.stdout.write(json.dumps(result) + "\\n")
    sys.stdout.flush()
time.sleep(120)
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


def _env() -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "SYSTEMROOT": Path(sys.executable).anchor}


def _named_events(encode: _Encoder, results: list[str]) -> Callable[[bytes], bool]:
    """An ``on_line`` that keeps the session open until the newest message is answered."""

    def on_line(line: bytes) -> bool:
        event = json.loads(line)
        if event["type"] == "ready":
            return True
        results.append(str(event["result"]))
        return bool(event["user_message_uuid"] != encode.sent[-1])

    return on_line


@pytest.mark.anyio
async def test_a_message_written_while_the_session_runs_is_answered_by_the_same_child(
    tmp_path: Path,
) -> None:
    channel = LiveChannel()
    encode = _Encoder()
    results: list[str] = []
    ready = asyncio.Event()
    named = _named_events(encode, results)

    def on_line(line: bytes) -> bool:
        keep = named(line)
        if json.loads(line)["type"] == "ready":
            ready.set()
        return keep

    call = LiveInvocation(
        argv=(sys.executable, "-c", _FAKE_CLI),
        message=encode("first"),
        timeout=30.0,
        env=_env(),
        cwd=tmp_path,
        inbox=channel,
        encode=encode,
        on_line=on_line,
    )
    running = asyncio.create_task(run_live_subprocess(call))
    await asyncio.wait_for(ready.wait(), 20)

    assert channel.deliver("second") is True
    run = await asyncio.wait_for(running, 30)

    assert results == ["first", "second"]
    assert encode.sent == ["u1", "u2"]
    assert run.returncode == 0


@pytest.mark.anyio
async def test_an_input_the_last_session_took_is_written_into_the_next_one(
    tmp_path: Path,
) -> None:
    """A retried ask starts a new session; the input the last one took must run there too."""
    channel = LiveChannel()
    encode = _Encoder()
    results: list[str] = []

    call = LiveInvocation(
        argv=(sys.executable, "-c", _FAKE_CLI),
        message=encode("first"),
        timeout=30.0,
        env=_env(),
        cwd=tmp_path,
        inbox=channel,
        encode=encode,
        on_line=_named_events(encode, results),
        replay=("the instruction the last session took",),
    )
    run = await asyncio.wait_for(run_live_subprocess(call), 30)

    assert results == ["first", "the instruction the last session took"]
    assert encode.sent == ["u1", "u2"]
    assert run.returncode == 0


@pytest.mark.anyio
async def test_the_mailbox_refuses_an_input_once_the_answer_has_decided_the_session(
    tmp_path: Path,
) -> None:
    """The answer ends the session; an input accepted after it would never be read.

    The pump is still waiting inside ``take`` when the last result arrives, so acceptance has to
    end with the answer rather than with the child being reaped.
    """
    channel = LiveChannel()
    answered = asyncio.Event()

    def on_line(line: bytes) -> bool:
        answered.set()
        return False

    call = LiveInvocation(
        argv=(sys.executable, "-c", _ANSWERS_THEN_RESTS),
        message=_Encoder()("first"),
        timeout=5.0,
        env=_env(),
        cwd=tmp_path,
        inbox=channel,
        encode=_Encoder(),
        on_line=on_line,
    )
    running = asyncio.create_task(run_live_subprocess(call))
    await asyncio.wait_for(answered.wait(), 20)

    assert channel.deliver("too late") is False, "no engine will read this"

    await asyncio.wait_for(running, 30)


@pytest.mark.anyio
async def test_an_answer_that_arrived_before_the_timeout_is_kept(tmp_path: Path) -> None:
    """The ask's bound covers the answer, not the child's lingering after it has answered."""
    channel = LiveChannel()
    answered = asyncio.Event()

    def on_line(line: bytes) -> bool:
        answered.set()
        return False

    call = LiveInvocation(
        argv=(sys.executable, "-c", _ANSWERS_THEN_RESTS),
        message=_Encoder()("first"),
        timeout=2.0,
        env=_env(),
        cwd=tmp_path,
        inbox=channel,
        encode=_Encoder(),
        on_line=on_line,
    )

    run = await asyncio.wait_for(run_live_subprocess(call), 40)

    assert answered.is_set(), "the child answered within the bound"
    assert json.loads(run.stdout.decode("utf-8").splitlines()[0])["result"] == "the answer"
    assert run.returncode == 0, "the session answered; the child we killed after it did not fail"


@pytest.mark.anyio
async def test_a_session_cut_short_by_its_bound_leaves_no_task_behind(tmp_path: Path) -> None:
    """The bound ends an unanswered session mid-wait; its completion waiter must end with it."""
    channel = LiveChannel()

    call = LiveInvocation(
        argv=(
            sys.executable,
            "-c",
            "import sys, time\nsys.stdin.readline()\ntime.sleep(120)\n",
        ),
        message=_Encoder()("first"),
        timeout=1.0,
        env=_env(),
        cwd=tmp_path,
        inbox=channel,
        encode=_Encoder(),
        on_line=lambda line: True,
    )

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(run_live_subprocess(call), 40)

    stranded = [
        task
        for task in asyncio.all_tasks()
        if task.get_name() == "mission-live-answer" and not task.done()
    ]
    assert stranded == []


@pytest.mark.anyio
async def test_a_child_that_exits_without_answering_closes_the_mailbox(tmp_path: Path) -> None:
    """Nothing reads the mailbox once the session is over, whatever ended it (#1910)."""
    channel = LiveChannel()

    call = LiveInvocation(
        argv=(sys.executable, "-c", "import sys; sys.stdout.write('bye\\n'); sys.exit(3)"),
        message=_Encoder()("first"),
        timeout=30.0,
        env=_env(),
        cwd=tmp_path,
        inbox=channel,
        encode=_Encoder(),
        on_line=lambda line: True,  # no result decides this session
    )

    await asyncio.wait_for(run_live_subprocess(call), 30)

    assert channel.closed, "no reader survives the session, so nothing may be accepted"


@pytest.mark.anyio
async def test_a_child_that_exits_before_an_answer_returns_what_it_wrote(tmp_path: Path) -> None:
    channel = LiveChannel()

    call = LiveInvocation(
        argv=(sys.executable, "-c", "import sys; sys.stdout.write('bye\\n'); sys.exit(3)"),
        message=b'{"type":"user"}',
        timeout=30.0,
        env=_env(),
        cwd=tmp_path,
        inbox=channel,
        encode=lambda text: text.encode("utf-8"),
        on_line=lambda line: True,
    )

    run = await asyncio.wait_for(run_live_subprocess(call), 30)

    assert run.returncode == 3
