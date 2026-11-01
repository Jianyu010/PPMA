"""Ollama over loopback, tested without a socket (#773 §8.4).

The client is the part of the managed install that touches the owner's own machine, so its rules
are checked here against a recording stand-in: no proxy is ever consulted, a pull is streamed and
bounded, and what the daemon says it resolved is what the caller can verify.
"""

from __future__ import annotations

import http.client
import importlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from ppma.hyper_agent.adapters.agents.ollama_runtime import (
    MAX_LINE_BYTES,
    OllamaRuntime,
)
from ppma.hyper_agent.ports.local_benchmark import SyntheticAsk, SyntheticCheck
from ppma.hyper_agent.ports.local_runtime import (
    PROBE_PROMPT,
    LocalRuntimeError,
    PullProgress,
)
from ppma.runtime.local_benchmark import TEXT_TOKENS


class FakeResponse:
    """A response the client reads: a status, a stream of lines, and a body."""

    def __init__(
        self, status: int = 200, *, lines: list[bytes] | None = None, body: bytes = b"{}"
    ) -> None:
        self.status = status
        self._lines = list(lines or [])
        self._body = body
        self.closed = False
        self.limits: list[int] = []
        """Every bound the reader passed to ``readline``, so a test can see it was bounded."""

    def readline(self, limit: int = -1) -> bytes:
        self.limits.append(limit)
        line = self._lines.pop(0) if self._lines else b""
        return line[:limit] if 0 <= limit < len(line) else line

    def read(self, amount: int = -1) -> bytes:
        return self._body

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    """A connection that records the request it was given and answers with a prepared response."""

    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, str, bytes | None]] = []
        self.closed = False

    def request(
        self,
        method: str,
        url: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.calls.append((method, url, body))

    def getresponse(self) -> FakeResponse:
        return self.response

    def close(self) -> None:
        self.closed = True


def _runtime(
    *responses: FakeResponse,
    base_url: str = "http://127.0.0.1:11434",
    clock: Callable[[], float] | None = None,
) -> tuple[OllamaRuntime, list[FakeConnection]]:
    """A client whose connections are handed out in order; every one is recorded."""
    pending = list(responses)
    opened: list[FakeConnection] = []

    def connect(host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        connection = FakeConnection(pending.pop(0))
        opened.append(connection)
        return cast("http.client.HTTPConnection", connection)

    return OllamaRuntime(base_url, connect=connect, clock=clock or (lambda: 0.0)), opened


def _clock(*readings: float) -> Callable[[], float]:
    """A clock that answers each reading in turn, so a measured interval is exact."""
    pending = list(readings)
    return lambda: pending.pop(0)


def _json_response(payload: dict[str, object]) -> FakeResponse:
    return FakeResponse(body=json.dumps(payload).encode())


def _events(*payloads: dict[str, object]) -> FakeResponse:
    return FakeResponse(lines=[json.dumps(item).encode() + b"\n" for item in payloads])


@pytest.mark.parametrize(
    "base_url",
    [
        "http://example.com:11434",
        "https://127.0.0.1:11434",
        "http://0.0.0.0:11434",
        "http://192.168.1.5:11434",
    ],
)
def test_a_local_runtime_must_be_a_loopback_http_endpoint(base_url: str) -> None:
    """Any other address is somebody else's machine, which is not a local model (§12)."""
    with pytest.raises(ValueError, match="loopback"):
        OllamaRuntime(base_url)


def test_a_runtime_names_the_provider_and_endpoint_a_binding_records() -> None:
    """A binding is a provider, an endpoint and a model (§8.1), so the runtime supplies two."""
    runtime = OllamaRuntime("http://127.0.0.1:11434/")
    assert runtime.provider == "ollama"
    # Trimmed, not rebuilt from host and port: the binding records the endpoint it verified on.
    assert runtime.base_url == "http://127.0.0.1:11434"


def test_the_version_is_read_from_the_daemon() -> None:
    runtime, opened = _runtime(_json_response({"version": "0.12.3"}))
    assert runtime.version() == "0.12.3"
    assert opened[0].calls == [("GET", "/api/version", None)]
    assert opened[0].closed


def test_a_daemon_that_will_not_name_its_version_is_not_usable() -> None:
    runtime, _ = _runtime(_json_response({"version": "  "}))
    with pytest.raises(LocalRuntimeError, match="version"):
        runtime.version()


def test_the_model_list_reports_those_with_a_digest() -> None:
    """The digest is the whole point: it is what a pinned choice is compared against."""
    runtime, _ = _runtime(
        _json_response(
            {
                "models": [
                    {"model": "qwen3:4b", "digest": "sha256:abc", "size": 3300000000},
                    {"model": "no-digest", "size": 1},
                    "not a record",
                    {"model": "qwen3:2b", "digest": "sha256:def", "size": -1},
                ]
            }
        )
    )
    models = runtime.models()
    assert [(model.model, model.digest, model.size_bytes) for model in models] == [
        ("qwen3:4b", "sha256:abc", 3300000000),
        ("qwen3:2b", "sha256:def", 0),
    ]


def test_a_daemon_that_answers_no_list_is_an_error_not_an_empty_store() -> None:
    """An empty store and "I could not tell you" must not read the same: one hides a deletion."""
    runtime, _ = _runtime(_json_response({"not": "a list"}))
    with pytest.raises(LocalRuntimeError, match="list its models"):
        runtime.models()


def test_a_vision_model_is_reported_as_reading_pictures_and_text() -> None:
    """§20 R13: the daemon's own capability list, translated into PPMA's media classes."""
    runtime, opened = _runtime(_json_response({"capabilities": ["completion", "tools", "vision"]}))
    assert runtime.read_media("qwen3:4b") == ("text", "image")
    assert opened[0].calls == [("POST", "/api/show", b'{"model": "qwen3:4b"}')]
    assert opened[0].closed


def test_a_model_without_vision_is_reported_as_reading_text_only() -> None:
    """A text-only model listed as vision in the catalog was being sent files it cannot open."""
    runtime, _ = _runtime(_json_response({"capabilities": ["completion", "tools"]}))
    assert runtime.read_media("qwen3:4b") == ("text",)


def test_a_daemon_that_says_nothing_about_capabilities_leaves_media_unknown() -> None:
    """``None`` is "did not say", never "reads nothing": an old daemon narrows nothing (§20 R13)."""
    runtime, _ = _runtime(_json_response({"model_info": {"general.architecture": "qwen3"}}))
    assert runtime.read_media("qwen3:4b") is None


def test_a_model_that_cannot_answer_a_chat_turn_is_not_given_a_media_answer() -> None:
    """An embedding-only model's list says nothing about chat media, so PPMA does not state one."""
    runtime, _ = _runtime(_json_response({"capabilities": ["embedding"]}))
    assert runtime.read_media("nomic:embed") is None


def test_a_blank_tag_is_refused_before_anything_is_asked() -> None:
    runtime, opened = _runtime()
    with pytest.raises(ValueError, match="blank"):
        runtime.read_media("  ")
    assert opened == []


def test_the_window_a_loaded_model_is_served_with_is_read_from_the_daemon() -> None:
    """§20 R13: what a load was started with, which the catalog's advertised window is not."""
    runtime, opened = _runtime(
        _json_response(
            {
                "models": [
                    {"model": "qwen3:8b", "context_length": 32768},
                    {"model": "qwen3:4b", "context_length": 4096},
                ]
            }
        )
    )
    assert runtime.running_window("qwen3:4b") == 4096, "the entry for this model, not the first"
    assert opened[0].calls == [("GET", "/api/ps", None)]
    assert opened[0].closed


def test_a_window_question_for_a_bare_tag_matches_what_the_daemon_loaded() -> None:
    """Ollama spells a model named without a tag as ``:latest``; raw comparison would miss it."""
    runtime, _ = _runtime(
        _json_response({"models": [{"model": "qwen3:latest", "context_length": 8192}]})
    )
    assert runtime.running_window("qwen3") == 8192


def test_a_daemon_that_names_the_load_only_by_name_is_still_understood() -> None:
    """``/api/ps`` carries both spellings; reading only one would report "did not say"."""
    runtime, _ = _runtime(
        _json_response({"models": [{"name": "qwen3:4b", "context_length": 2048}]})
    )
    assert runtime.running_window("qwen3:4b") == 2048


def test_nothing_loaded_is_not_a_window_of_zero() -> None:
    """A model loaded later reads whatever it is started with; "not loaded" must not narrow."""
    runtime, _ = _runtime(_json_response({"models": []}))
    assert runtime.running_window("qwen3:4b") is None


def test_a_loaded_model_that_is_not_this_one_leaves_the_window_unknown() -> None:
    """Another model's load says nothing about this model's, so nothing is borrowed from it."""
    runtime, _ = _runtime(
        _json_response({"models": [{"model": "qwen3:8b", "context_length": 32768}]})
    )
    assert runtime.running_window("qwen3:4b") is None


@pytest.mark.parametrize(
    "loaded",
    [
        {"model": "qwen3:4b"},
        {"model": "qwen3:4b", "context_length": 0},
        {"model": "qwen3:4b", "context_length": -1},
        {"model": "qwen3:4b", "context_length": "4096"},
        {"model": "qwen3:4b", "context_length": True},
    ],
)
def test_a_loaded_model_without_a_usable_window_says_nothing(loaded: dict[str, object]) -> None:
    """``None`` is "did not say": an entry with no window is not an engine that reads nothing."""
    runtime, _ = _runtime(_json_response({"models": [loaded]}))
    assert runtime.running_window("qwen3:4b") is None


def test_a_refused_window_question_raises_so_the_caller_can_swallow_it() -> None:
    """The install probe is allowed to ignore this; it has to be an exception, not a zero."""
    runtime, _ = _runtime(FakeResponse(status=500, body=b'{"error": "no such endpoint"}'))
    with pytest.raises(LocalRuntimeError, match="HTTP 500"):
        runtime.running_window("qwen3:4b")


def test_a_window_question_with_a_blank_tag_opens_no_socket() -> None:
    runtime, opened = _runtime()
    with pytest.raises(ValueError, match="blank"):
        runtime.running_window("  ")
    assert opened == []


def _probe_body(opened: list[FakeConnection], index: int = 0) -> dict[str, object]:
    """The body of the synthetic call the client sent, decoded."""
    method, path, body = opened[index].calls[0]
    assert (method, path) == ("POST", "/api/generate")
    assert body is not None
    decoded = json.loads(body)
    assert isinstance(decoded, dict)
    return decoded


def test_the_room_a_window_leaves_is_measured_by_asking_for_more_than_it() -> None:
    """§20 R13: half of a 4096 window, which is what this runtime was measured to charge."""
    runtime, opened = _runtime(_json_response({"prompt_eval_count": 2050, "response": "a"}))
    assert runtime.context_room("qwen3:0.6b", 4096) == 2050
    body = _probe_body(opened)
    assert body["model"] == "qwen3:0.6b"
    assert body["stream"] is False
    assert body["think"] is False, "a model left to deliberate would spend the probe's budget"
    assert body["options"] == {"num_predict": 1}
    prompt = body["prompt"]
    assert isinstance(prompt, str)
    assert len(prompt) >= 4096 * 8, "the probe has to be too big for any room below the window"
    assert opened[0].closed


def test_an_overstated_window_is_corrected_by_what_the_runtime_charged() -> None:
    """The §12 case: a daemon at its 4K default under a catalogued 40K cuts to its own room."""
    runtime, opened = _runtime(_json_response({"prompt_eval_count": 2050, "response": "a"}))
    assert runtime.context_room("qwen3:0.6b", 40000) == 2050
    prompt = _probe_body(opened)["prompt"]
    assert isinstance(prompt, str)
    assert len(prompt) >= 40000 * 8, "sized from the window the caller believed it had"


@pytest.mark.parametrize("counted", [4096, 4097, 8192])
def test_a_prompt_that_came_back_whole_establishes_no_room(counted: int) -> None:
    """A count at or above the window means nothing was hidden, so there is no room to report."""
    runtime, _ = _runtime(_json_response({"prompt_eval_count": counted, "response": "a"}))
    assert runtime.context_room("qwen3:0.6b", 4096) is None


@pytest.mark.parametrize(
    "answer",
    [
        {"response": "a"},
        {"prompt_eval_count": 0, "response": "a"},
        {"prompt_eval_count": -3, "response": "a"},
        {"prompt_eval_count": "2050", "response": "a"},
        {"prompt_eval_count": True, "response": "a"},
    ],
)
def test_a_room_the_daemon_did_not_give_is_not_established(answer: dict[str, object]) -> None:
    """``None`` is "not measured", never a room of zero and never a room inferred from nothing."""
    runtime, _ = _runtime(_json_response(answer))
    assert runtime.context_room("qwen3:0.6b", 4096) is None


def test_a_room_probe_the_daemon_refuses_in_its_body_raises() -> None:
    """A 200 that carries ``error`` is a refusal with a reason, and the reason is worth logging."""
    runtime, _ = _runtime(_json_response({"error": "input length exceeds available context"}))
    with pytest.raises(LocalRuntimeError, match="exceeds available context"):
        runtime.context_room("qwen3:0.6b", 4096)


def test_a_refused_room_probe_raises_so_the_caller_can_swallow_it() -> None:
    """The install probe ignores this, but a daemon that answered HTTP 500 is not a measurement."""
    runtime, _ = _runtime(FakeResponse(status=500, body=b'{"error": "too long"}'))
    with pytest.raises(LocalRuntimeError, match="HTTP 500"):
        runtime.context_room("qwen3:0.6b", 4096)


@pytest.mark.parametrize("window", [0, -1])
def test_a_room_probe_for_a_window_that_is_not_a_window_opens_no_socket(window: int) -> None:
    runtime, opened = _runtime()
    with pytest.raises(ValueError, match="window"):
        runtime.context_room("qwen3:0.6b", window)
    assert opened == []


def test_a_room_probe_with_a_blank_tag_opens_no_socket() -> None:
    runtime, opened = _runtime()
    with pytest.raises(ValueError, match="blank"):
        runtime.context_room("  ", 4096)
    assert opened == []


def test_a_pull_streams_progress_and_answers_what_the_tag_resolved_to() -> None:
    runtime, opened = _runtime(
        _events(
            {"status": "pulling manifest"},
            {"status": "pulling", "digest": "sha256:blob", "completed": 10, "total": 100},
            {"status": "pulling", "digest": "sha256:blob", "completed": 100, "total": 100},
            {"status": "success"},
            {"status": "this line is after success and must not be read"},
        ),
        _json_response({"models": [{"model": "qwen3:4b", "digest": "sha256:abc", "size": 100}]}),
    )
    seen: list[PullProgress] = []
    pulled = runtime.pull("qwen3:4b", on_progress=seen.append)
    assert pulled.digest == "sha256:abc"
    assert pulled.size_bytes == 100
    # The status line carries no byte count, and is reported as unknown rather than as zero.
    assert [(item.status, item.completed_bytes, item.total_bytes) for item in seen] == [
        ("pulling manifest", None, None),
        ("pulling", 10, 100),
        ("pulling", 100, 100),
    ]
    assert opened[0].calls == [
        ("POST", "/api/pull", json.dumps({"model": "qwen3:4b", "stream": True}).encode())
    ]
    assert opened[0].closed


def test_a_pull_that_the_daemon_reports_as_failed_raises_that_reason() -> None:
    runtime, _ = _runtime(_events({"error": "manifest unknown"}))
    with pytest.raises(LocalRuntimeError, match="manifest unknown") as caught:
        runtime.pull("qwen3:4b")
    # The daemon answered properly; retrying the same pull will not help.
    assert caught.value.transient is False


def test_a_refused_pull_is_worth_retrying() -> None:
    runtime, _ = _runtime(FakeResponse(status=503))
    with pytest.raises(LocalRuntimeError) as caught:
        runtime.pull("qwen3:4b")
    assert caught.value.transient is True


def test_an_unreachable_daemon_is_transient_so_the_job_can_wait() -> None:
    def refusing(host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        return cast("http.client.HTTPConnection", _Raising())

    runtime = OllamaRuntime(connect=refusing)
    with pytest.raises(LocalRuntimeError) as caught:
        runtime.models()
    assert caught.value.transient is True
    assert "not reachable" in str(caught.value)


class _Raising:
    """A connection that cannot even be opened: the daemon is not listening."""

    def request(self, *args: object, **kwargs: object) -> None:
        raise ConnectionRefusedError("nobody home")

    def getresponse(self) -> FakeResponse:
        raise AssertionError("no response without a request")

    def close(self) -> None:
        return None


def test_an_oversized_progress_line_is_refused_instead_of_buffered() -> None:
    response = FakeResponse(lines=[b"x" * (MAX_LINE_BYTES + 1)])
    runtime, _ = _runtime(response)
    with pytest.raises(LocalRuntimeError, match="oversized"):
        runtime.pull("qwen3:4b")
    assert response.limits == [MAX_LINE_BYTES + 1], "the line was read with the cap, not after it"


def test_the_progress_reader_never_asks_for_an_unbounded_line() -> None:
    """#2023: a daemon that never emits a newline cannot make the reader allocate its whole line."""
    response = FakeResponse(lines=[b"y" * (MAX_LINE_BYTES * 8)])
    runtime, _ = _runtime(response)
    with pytest.raises(LocalRuntimeError, match="oversized"):
        runtime.pull("qwen3:4b")
    assert response.limits == [MAX_LINE_BYTES + 1], "one capped read, then the refusal"
    assert response.limits[0] > 0, "an unbounded read would be -1 and allocate everything"


def test_an_ordinary_progress_line_is_read_with_the_same_cap() -> None:
    response = FakeResponse(lines=[b'{"status":"pulling manifest"}\n', b'{"status":"success"}\n'])
    runtime, _ = _runtime(
        response,
        _json_response({"models": [{"model": "qwen3:4b", "digest": "sha256:abc", "size": 100}]}),
    )
    runtime.pull("qwen3:4b")
    assert response.limits == [MAX_LINE_BYTES + 1, MAX_LINE_BYTES + 1]


def test_a_progress_line_that_is_not_json_is_refused() -> None:
    runtime, _ = _runtime(FakeResponse(lines=[b"<html>not json</html>\n"]))
    with pytest.raises(LocalRuntimeError, match="not JSON"):
        runtime.pull("qwen3:4b")


def test_a_pull_that_finished_without_the_model_is_not_an_install() -> None:
    """Success in the stream is the daemon's claim; the store is what the caller can check."""
    runtime, _ = _runtime(_events({"status": "success"}), _json_response({"models": []}))
    with pytest.raises(LocalRuntimeError, match="does not list the model"):
        runtime.pull("qwen3:4b")


def test_a_tag_without_an_explicit_latest_matches_the_spelling_the_daemon_uses() -> None:
    runtime, _ = _runtime(
        _events({"status": "success"}),
        _json_response({"models": [{"model": "qwen3:latest", "digest": "sha256:abc", "size": 5}]}),
    )
    assert runtime.pull("qwen3").digest == "sha256:abc"


def test_a_blank_tag_is_refused_before_any_request() -> None:
    runtime, opened = _runtime()
    with pytest.raises(ValueError, match="blank"):
        runtime.pull("   ")
    assert opened == []


def test_removing_a_model_asks_the_daemon_to_delete_that_one() -> None:
    runtime, opened = _runtime(_json_response({"status": "success"}))
    runtime.remove("qwen3:4b")
    assert opened[0].calls == [
        ("DELETE", "/api/delete", json.dumps({"model": "qwen3:4b"}).encode())
    ]


def test_a_delete_that_worked_is_not_read_as_a_failure_because_it_has_no_body() -> None:
    """A real delete answers HTTP 200 and no body at all, so success is the status alone."""
    runtime, opened = _runtime(FakeResponse(200, body=b""))
    runtime.remove("qwen3:4b")
    assert opened[0].closed is True


def test_a_delete_the_daemon_refused_quotes_the_reason_it_gave() -> None:
    """A delete that did not happen must never look like one that did (§8.2, D15)."""
    runtime, _ = _runtime(
        FakeResponse(404, body=json.dumps({"error": "model 'qwen3:4b' not found"}).encode())
    )
    with pytest.raises(LocalRuntimeError) as refused:
        runtime.remove("qwen3:4b")
    assert "model 'qwen3:4b' not found" in str(refused.value)
    assert refused.value.transient is True


TEXT_ASK = SyntheticAsk(check=SyntheticCheck.TEXT, prompt=PROBE_PROMPT, max_tokens=16)


def test_the_check_asks_one_capped_synthetic_question() -> None:
    """What the install asks is fixed by the flow, so no owner text can reach a probe (§8.4)."""
    runtime, opened = _runtime(_json_response({"response": "ready"}), clock=_clock(10.0, 12.5))
    answer = runtime.measure("qwen3:4b", TEXT_ASK)
    assert answer.text == "ready"
    assert opened[0].calls == [
        (
            "POST",
            "/api/generate",
            json.dumps(
                {
                    "model": "qwen3:4b",
                    "prompt": PROBE_PROMPT,
                    "stream": False,
                    "think": False,
                    "options": {"num_predict": 16},
                }
            ).encode(),
        )
    ]
    assert opened[0].closed


def test_the_check_reports_the_time_it_measured_not_the_daemons() -> None:
    """The owner waits for the first answer, so the number is PPMA's own wall clock (§8.4)."""
    runtime, _ = _runtime(
        _json_response({"response": "ready", "total_duration": 7_000_000}),
        clock=_clock(100.0, 102.5),
    )
    assert runtime.measure("qwen3:4b", TEXT_ASK).seconds == pytest.approx(2.5)


def test_a_clock_that_went_backwards_cannot_report_negative_time() -> None:
    runtime, _ = _runtime(_json_response({"response": "ready"}), clock=_clock(5.0, 4.0))
    assert runtime.measure("qwen3:4b", TEXT_ASK).seconds == 0.0


def test_a_blank_answer_is_answered_rather_than_judged_here() -> None:
    """Whether a blank answer fails the install is the flow's call, not the client's (§8.4)."""
    runtime, _ = _runtime(_json_response({"response": ""}), clock=_clock(0.0, 1.0))
    assert runtime.measure("qwen3:4b", TEXT_ASK).text == ""


def test_a_missing_answer_field_is_an_empty_answer_not_a_crash() -> None:
    runtime, _ = _runtime(_json_response({"done": True}), clock=_clock(0.0, 1.0))
    assert runtime.measure("qwen3:4b", TEXT_ASK).text == ""


def test_the_counts_the_daemon_reports_are_kept_as_its_own_account() -> None:
    """Measured on llama3.2:3b: 32 prompt tokens, 2 answer tokens, 1.0 s loading the weights.

    They are the runtime's numbers, so a check can compare an answer with its cap — and a daemon
    that reports none of them leaves the field ``None`` rather than a zero this build made up.
    """
    runtime, _ = _runtime(
        _json_response(
            {
                "response": "ready",
                "prompt_eval_count": 32,
                "eval_count": 2,
                "load_duration": 1_009_649_167,
                "done_reason": "stop",
            }
        ),
        clock=_clock(0.0, 1.1),
    )
    answer = runtime.measure("qwen3:4b", TEXT_ASK)
    assert answer.prompt_tokens == 32
    assert answer.output_tokens == 2
    assert answer.load_seconds == pytest.approx(1.0096, abs=1e-4)
    assert answer.stopped_at_token_cap is False


def test_a_daemon_that_says_the_answer_was_cut_is_believed_about_the_cut() -> None:
    """Measured on qwen3:4b: 16 of 16 tokens and done_reason "length" on a one-word question."""
    runtime, _ = _runtime(
        _json_response({"response": "Hmm, the user", "eval_count": 16, "done_reason": "length"}),
        clock=_clock(0.0, 4.7),
    )
    answer = runtime.measure("qwen3:4b", TEXT_ASK)
    assert answer.stopped_at_token_cap is True
    assert answer.output_tokens == 16


def test_a_json_check_is_asked_for_in_the_way_the_daemon_can_enforce() -> None:
    """A typed question needs a JSON object, so the request carries the format, not a wish."""
    runtime, opened = _runtime(
        _json_response({"response": '{"status": "ok"}', "done_reason": "stop"}),
        clock=_clock(0.0, 0.4),
    )
    ask = SyntheticAsk(
        check=SyntheticCheck.JSON, prompt="Output only: {}", max_tokens=64, json_object=True
    )
    assert runtime.measure("qwen3:4b", ask).text == '{"status": "ok"}'
    _method, _path, sent = opened[0].calls[0]
    assert sent is not None
    body = json.loads(sent)
    assert body["format"] == "json"
    assert body["options"]["num_predict"] == 64


def test_a_prose_check_does_not_ask_the_daemon_for_a_json_format() -> None:
    """The format switch is per check: a long-input answer may be prose and is still an answer."""
    runtime, opened = _runtime(_json_response({"response": "70"}), clock=_clock(0.0, 1.0))
    runtime.measure("qwen3:4b", TEXT_ASK)
    _method, _path, sent = opened[0].calls[0]
    assert sent is not None
    assert "format" not in json.loads(sent)


def test_the_check_asks_a_reasoning_model_to_answer_rather_than_deliberate() -> None:
    """Measured on qwen3:8b: with 16 tokens it reasoned to the cap and answered nothing.

    The first probe of the one candidate this build pins therefore failed the install with
    "benchmark-failed" and the answer was empty. Asking for the answer returns "ready".
    """
    runtime, opened = _runtime(_json_response({"response": "ready"}), clock=_clock(0.0, 1.0))
    runtime.measure("qwen3:8b", TEXT_ASK)
    _method, _path, sent = opened[0].calls[0]
    assert sent is not None
    body = json.loads(sent)
    assert body["think"] is False
    assert body["options"]["num_predict"] == TEXT_TOKENS


def test_a_runtime_that_ignored_that_request_is_named_rather_than_counted_as_silence() -> None:
    """An empty answer produced by reasoning is a different fact from an empty answer.

    The owner can act on the first (the runtime is older than the flag); "the model answered
    nothing" would send them looking at the model instead.
    """
    runtime, _ = _runtime(
        _json_response({"response": "", "thinking": "Okay, the user wants one word…"}),
        clock=_clock(0.0, 1.0),
    )
    with pytest.raises(LocalRuntimeError, match="reasoned instead of answering"):
        runtime.measure("qwen3:8b", TEXT_ASK)


def test_a_daemon_that_reports_an_error_in_the_body_fails_the_check() -> None:
    runtime, _ = _runtime(_json_response({"error": "model not found"}), clock=_clock(0.0, 1.0))
    with pytest.raises(LocalRuntimeError, match="model not found"):
        runtime.measure("qwen3:4b", TEXT_ASK)


def test_a_refusal_quotes_the_daemons_own_reason_rather_than_a_bare_status() -> None:
    """A 500 that names memory is how a shortage shows up; "HTTP 500" alone hides that."""
    runtime, _ = _runtime(
        FakeResponse(500, body=json.dumps({"error": "out of memory"}).encode()),
        clock=_clock(0.0, 1.0),
    )
    with pytest.raises(LocalRuntimeError, match="HTTP 500: out of memory"):
        runtime.measure("qwen3:4b", TEXT_ASK)


def test_a_refusal_without_a_reason_says_only_the_status() -> None:
    runtime, _ = _runtime(FakeResponse(500, body=b"<html>boom</html>"), clock=_clock(0.0, 1.0))
    with pytest.raises(LocalRuntimeError, match=r"answered HTTP 500$"):
        runtime.measure("qwen3:4b", TEXT_ASK)


def test_a_service_that_stopped_answering_is_marked_as_unreachable() -> None:
    """The one failure about the connection itself, which is how a killed model looks outside."""

    class _Gone(http.client.HTTPConnection):
        def request(self, *args: object, **kwargs: object) -> None:
            raise ConnectionResetError(54, "Connection reset by peer")

    runtime = OllamaRuntime(connect=lambda host, port, timeout: _Gone(host, port))
    with pytest.raises(LocalRuntimeError, match="not reachable") as refusal:
        runtime.measure("qwen3:4b", TEXT_ASK)
    assert refusal.value.unreachable is True


def test_a_blank_tag_is_refused_before_the_check() -> None:
    runtime, opened = _runtime()
    with pytest.raises(ValueError, match="blank"):
        runtime.measure("  ", TEXT_ASK)
    assert opened == []


def test_the_client_never_consults_an_environment_proxy() -> None:
    """§12: a proxy between the owner and their own machine is the failure this avoids.

    Checked at the source, because a later "simplification" to ``urllib.request`` would silently
    reintroduce ``HTTP_PROXY`` handling that no behavioural test would catch on a machine without
    a proxy set.
    """
    module = importlib.import_module("ppma.hyper_agent.adapters.agents.ollama_runtime")
    source = Path(cast("str", module.__file__)).read_text(encoding="utf-8")
    assert "urllib.request" not in source
    assert "ProxyHandler" not in source
    assert "getproxies" not in source
    assert "http.client.HTTPConnection(" in source


def test_f7_models_and_read_media_record_detected_tier() -> None:
    from ppma.hyper_agent.adapters.harnesses.roster import (
        clear_detected_tiers,
        get_detected_tier,
    )
    from ppma.hyper_agent.ports.types import EngineIdentity

    clear_detected_tiers()
    runtime, _ = _runtime(
        FakeResponse(
            body=json.dumps(
                {
                    "models": [
                        {
                            "model": "qwen2.5-coder:32b",
                            "digest": "sha256:123456789012",
                            "size": 1000,
                            "details": {"parameter_size": "32B"},
                        }
                    ]
                }
            ).encode("utf-8")
        )
    )
    models = runtime.models()
    assert len(models) == 1
    assert get_detected_tier(EngineIdentity(provider="ollama", model="qwen2.5-coder:32b")) == 1

    runtime_show, _ = _runtime(
        FakeResponse(
            body=json.dumps(
                {
                    "capabilities": ["completion"],
                    "details": {"parameter_size": "70B"},
                }
            ).encode("utf-8")
        )
    )
    runtime_show.read_media("llama3:70b")
    assert get_detected_tier(EngineIdentity(provider="ollama", model="llama3:70b")) == 2
    clear_detected_tiers()
