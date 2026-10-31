"""Content-free progress survives a mission deadline without retaining model payloads."""

import json

from ppma.hyper_agent.adapters.agents.claude_code import _Transcript
from ppma.hyper_agent.ports.types import ExecutionProgress


def test_an_engine_that_reports_no_observations_says_so() -> None:
    progress = ExecutionProgress()
    assert "phase=not reported by this engine" in progress.diagnostic()
    assert "tool_calls=not reported by this engine" in progress.diagnostic()
    assert "tool_results=not reported by this engine" in progress.diagnostic()
    assert "tool_failures=not reported by this engine" in progress.diagnostic()


def test_a_failed_tool_result_is_counted_without_its_output() -> None:
    """#1466: an observed command failure is evidence; its output stays out of the record."""
    progress = ExecutionProgress()
    transcript = _Transcript(progress)
    transcript.feed(
        json.dumps(
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "t1",
                            "content": "PRIVATE",
                            "is_error": True,
                        },
                    ]
                },
            }
        ).encode()
    )
    transcript.feed(
        json.dumps(
            {
                "type": "user",
                "message": {
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t2", "content": "ok"},
                    ]
                },
            }
        ).encode()
    )
    assert progress.tool_results == 2
    assert progress.tool_failures == 1
    assert "tool_failures=1" in progress.diagnostic()
    assert "PRIVATE" not in progress.diagnostic()


def test_counts_accumulate_across_the_calls_of_one_dispatch() -> None:
    progress = ExecutionProgress()
    first = _Transcript(progress)
    first.feed(b'{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash"}]}}')
    assert progress.tool_calls == 1
    assert progress.phase == "tool"
    # A schema re-ask or retry builds a new transcript: it must keep the earlier evidence.
    second = _Transcript(progress)
    assert progress.tool_calls == 1
    assert progress.phase == "tool"
    second.feed(b'{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash"}]}}')
    assert progress.tool_calls == 2


def test_an_instrumented_engine_before_its_first_event_reports_starting() -> None:
    progress = ExecutionProgress()
    _Transcript(progress)
    assert progress.phase == "starting"
    assert "phase=starting" in progress.diagnostic()
    assert "not reported by this engine" not in progress.diagnostic()


def test_progress_distinguishes_model_waiting_from_tool_execution() -> None:
    progress = ExecutionProgress()
    transcript = _Transcript(progress)
    transcript.feed(b'{"type":"system","subtype":"init"}')
    assert str(progress.phase) == "connected"
    transcript.feed(b'{"type":"system","subtype":"thinking_tokens","text":"PRIVATE"}')
    assert str(progress.phase) == "thinking"
    assert progress.tool_calls == 0
    transcript.feed(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Bash", "input": {"command": "PRIVATE"}},
                    ]
                },
            }
        ).encode()
    )
    assert str(progress.phase) == "tool"
    assert progress.tool_calls == 1
    transcript.feed(
        json.dumps(
            {
                "type": "user",
                "message": {
                    "content": [
                        {"type": "tool_result", "content": "PRIVATE", "is_error": True},
                    ]
                },
            }
        ).encode()
    )
    assert progress.tool_results == 1
    assert "PRIVATE" not in progress.diagnostic()
    transcript.feed(b'{"type":"result","result":"PRIVATE"}')
    assert str(progress.phase) == "result"
