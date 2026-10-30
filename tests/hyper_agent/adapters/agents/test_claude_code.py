"""Tests for ``ClaudeCodeAgent`` in ``ppma.hyper_agent.adapters.agents.claude_code``.

Every test injects a stub runner; the real CLI is never started (invariant 12).
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents._sandbox import SandboxUnavailable
from ppma.hyper_agent.adapters.agents._subprocess import SystemProxies
from ppma.hyper_agent.adapters.agents.claude_code import (
    SCRUBBED_ENV,
    ClaudeCodeAgent,
    CompletedRun,
    Invocation,
    _provider_environ,
    scrub_env,
)
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskBudget,
    AskRequest,
    Attachment,
    BudgetExhaustedError,
    ContextBlock,
    JsonShape,
    OptionsShape,
    PermanentInferenceError,
    TextShape,
    TransientInferenceError,
    Usage,
    is_transient,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)
SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"enum": ["digest", "noise"]}},
    "required": ["verdict"],
}
JSON_SHAPE = JsonShape(SCHEMA)
ENV = {"PATH": "/usr/bin", "CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "HOME": "/h"}


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _result(
    *,
    structured: Any | None = None,
    text: str = "",
    is_error: bool = False,
    session_id: str = "sess-1",
) -> bytes:
    document = {
        "type": "result",
        "subtype": "success",
        "is_error": is_error,
        "result": text,
        "structured_output": structured,
        "session_id": session_id,
        "total_cost_usd": 0.005,
        "num_turns": 1,
        "usage": {
            "input_tokens": 10,
            "cache_creation_input_tokens": 100,
            "cache_read_input_tokens": 1000,
            "output_tokens": 7,
        },
        "modelUsage": {"claude-sonnet-4-5": {"inputTokens": 1110, "outputTokens": 7}},
    }
    return json.dumps(document).encode("utf-8")


class StubRunner:
    """Replays a sequence of ``CompletedRun`` / exceptions and records every invocation."""

    def __init__(self, outcomes: list[CompletedRun | BaseException]) -> None:
        self.outcomes = outcomes
        self.invocations: list[Invocation] = []

    async def __call__(self, invocation: Invocation) -> CompletedRun:
        self.invocations.append(invocation)
        item = self.outcomes.pop(0)
        if isinstance(item, BaseException):
            raise item
        if invocation.stdout_line is not None:
            for line in item.stdout.splitlines():
                invocation.stdout_line(line)
            # A real stream keeps a diagnostic tail and counts the events it dropped.
            return CompletedRun(item.returncode, b"", item.stderr, item.dropped_events)
        return item


def _ok(stdout: bytes) -> CompletedRun:
    return CompletedRun(0, stdout, b"")


class _Ticking(StubRunner):
    """A stub that moves the clock ``step`` seconds each time the CLI is asked to run."""

    def __init__(
        self, outcomes: list[CompletedRun | BaseException], now: list[datetime], *, step: float
    ) -> None:
        super().__init__(outcomes)
        self.now = now
        self.step = step

    async def __call__(self, invocation: Invocation) -> CompletedRun:
        self.now[0] += timedelta(seconds=self.step)
        return await super().__call__(invocation)


def _agent(runner: StubRunner, **kwargs: Any) -> ClaudeCodeAgent:
    kwargs.setdefault("hidden", ())
    kwargs.setdefault("environ", ENV)
    return ClaudeCodeAgent(clock=_fixed_clock, run=runner, **kwargs)


def _request(
    shape: TextShape | JsonShape | OptionsShape = JSON_SHAPE, **overrides: object
) -> AskRequest:
    fields: dict[str, object] = {
        "task": "ingest.gate",
        "instructions": "SECRET-PREAMBLE",
        "question": "Digest?",
        "shape": shape,
        "context": (ContextBlock("NOW", '"2026-10-16T08:00:00Z"'),),
    }
    fields.update(overrides)
    return AskRequest(**fields)  # type: ignore[arg-type]


# ---------------------------------------------------------------- happy path


def test_json_shape_runs_the_cli_with_the_prompt_on_stdin() -> None:
    runner = StubRunner([_ok(_result(structured={"verdict": "digest"}, text="ignored"))])
    agent = _agent(runner, model="sonnet")
    answer = asyncio.run(agent.ask(_request(budget=AskBudget(max_seconds=30.0))))
    assert answer.json == {"verdict": "digest"}
    assert answer.text is None
    assert answer.calls == 1
    assert answer.calibrated is False
    assert answer.usage == Usage(
        input_tokens=1110,
        output_tokens=7,
        cost_usd=0.005,
        cost_known=True,
        cache_read_tokens=1000,
        cache_write_tokens=100,
    )
    assert answer.provenance.adapter == "claude_code"
    assert answer.provenance.model == "claude-sonnet-4-5"
    assert answer.provenance.request_id == "sess-1"
    assert answer.provenance.at == FIXED_TIME
    assert agent.name == "claude_code"

    (invocation,) = runner.invocations
    argv = list(invocation.argv)
    assert argv[:2] == ["claude", "-p"]
    assert "--bare" not in argv
    for flag in (
        "--no-session-persistence",
        "--strict-mcp-config",
        "--disable-slash-commands",
    ):
        assert flag in argv
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert "--max-budget-usd" not in argv  # An unverified budget never starts a CLI.
    assert "--add-dir" not in argv
    assert invocation.timeout == 30.0
    prompt = invocation.stdin.decode("utf-8")
    assert prompt.startswith("SECRET-PREAMBLE\n\n### NOW\n")
    schema_text = json.dumps(SCHEMA, sort_keys=True)
    expected_tail = f"Answer with JSON matching this schema, and nothing else:\n{schema_text}"
    assert prompt.endswith(expected_tail)
    assert not any(part.startswith("SECRET") for part in argv)


def test_non_claude_model_uses_the_prompt_schema_instead_of_the_cli_flag() -> None:
    """Claude-compatible gateways may reject Claude's native structured-output option."""
    runner = StubRunner([_ok(_result(structured=None, text='{"verdict": "digest"}'))])
    answer = asyncio.run(_agent(runner, model="DeepSeek-V4.1-Flash").ask(_request()))

    assert answer.json == {"verdict": "digest"}
    (invocation,) = runner.invocations
    assert "--json-schema" not in invocation.argv
    schema_text = json.dumps(SCHEMA, sort_keys=True)
    assert invocation.stdin.decode("utf-8").endswith(
        f"Answer with JSON matching this schema, and nothing else:\n{schema_text}"
    )


@pytest.mark.parametrize(
    "model_variable",
    [
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
    ],
)
def test_non_claude_model_from_environment_uses_the_prompt_schema(
    model_variable: str,
) -> None:
    """The effective model can come from the provider environment, not the PPMA form."""
    runner = StubRunner([_ok(_result(structured=None, text='{"verdict": "digest"}'))])

    answer = asyncio.run(
        _agent(runner, environ={**ENV, model_variable: "DeepSeek-V4.1-Flash"}).ask(_request())
    )

    assert answer.json == {"verdict": "digest"}
    (invocation,) = runner.invocations
    assert "--json-schema" not in invocation.argv


def test_gateway_without_a_model_name_uses_the_prompt_schema() -> None:
    """A custom endpoint can select a non-Claude model without exposing its name to PPMA."""
    runner = StubRunner([_ok(_result(structured=None, text='{"verdict": "digest"}'))])

    answer = asyncio.run(
        _agent(runner, environ={**ENV, "ANTHROPIC_BASE_URL": "https://gateway.example"}).ask(
            _request()
        )
    )

    assert answer.json == {"verdict": "digest"}
    (invocation,) = runner.invocations
    assert "--json-schema" not in invocation.argv


@pytest.mark.parametrize("base_url", ["https://api.anthropic.com", "https://api.anthropic.com/v1/"])
def test_official_anthropic_endpoint_keeps_native_schema(base_url: str) -> None:
    runner = StubRunner([_ok(_result(structured={"verdict": "digest"}))])

    answer = asyncio.run(
        _agent(runner, environ={**ENV, "ANTHROPIC_BASE_URL": base_url}).ask(_request())
    )

    assert answer.json == {"verdict": "digest"}
    (invocation,) = runner.invocations
    assert "--json-schema" in invocation.argv


def test_a_result_without_cache_counts_reports_them_unknown_not_zero() -> None:
    # #776: a missing cache key is unreported; input_tokens is still the uncached count.
    document = json.loads(_result(structured={"verdict": "digest"}))
    document["usage"] = {"input_tokens": 10, "cache_read_input_tokens": 0, "output_tokens": 7}
    runner = StubRunner([_ok(json.dumps(document).encode("utf-8"))])
    answer = asyncio.run(_agent(runner).ask(_request()))
    assert answer.usage.input_tokens == 10
    assert answer.usage.cache_read_tokens == 0
    assert answer.usage.cache_write_tokens is None


@pytest.mark.parametrize(("bad", "total"), [("abc", 10), (True, 11), (-5, 10), ("1000", 1010)])
def test_a_malformed_cache_count_is_unknown_not_zero(bad: object, total: int) -> None:
    # input_tokens reads it as leniently as before #776; only the cache count is unknown.
    document = json.loads(_result(structured={"verdict": "digest"}))
    document["usage"] = {"input_tokens": 10, "cache_read_input_tokens": bad, "output_tokens": 7}
    runner = StubRunner([_ok(json.dumps(document).encode("utf-8"))])
    usage = asyncio.run(_agent(runner).ask(_request())).usage
    assert (usage.input_tokens, usage.cache_read_tokens) == (total, None)


def test_the_ask_effort_goes_on_as_effort() -> None:
    # #688: the CLI takes the effort, not an output-token cap.
    runner = StubRunner([_ok(_result(structured={"verdict": "digest"})), _ok(_result(text="x"))])
    agent = _agent(runner)
    asyncio.run(agent.ask(_request(budget=AskBudget(max_tokens=100, effort="low"))))
    asyncio.run(agent.ask(_request(TextShape())))
    first, second = (list(invocation.argv) for invocation in runner.invocations)
    assert first[first.index("--effort") + 1] == "low"
    assert "--effort" not in second
    assert "100" not in first


def test_env_is_scrubbed_and_cwd_is_a_private_temp_dir() -> None:
    runner = StubRunner([_ok(_result(text="fine"))])
    asyncio.run(_agent(runner).ask(_request(TextShape())))
    (invocation,) = runner.invocations
    assert set(SCRUBBED_ENV).isdisjoint(invocation.env)
    assert invocation.env["PATH"] == "/usr/bin"
    assert invocation.env["HOME"] == "/h"
    assert not invocation.cwd.exists()
    assert scrub_env({"CLAUDECODE": "1", "X": "y"}) == {"X": "y"}


def test_the_system_proxy_reaches_the_cli_when_ppma_names_none() -> None:
    # #581: the CLI reads no system proxy; without one, a network that needs it answers 403.
    runner = StubRunner([_ok(_result(text="fine"))])
    proxies = SystemProxies(http="http://127.0.0.1:7897", https="http://127.0.0.1:7897")
    asyncio.run(_agent(runner, proxies=lambda: proxies).ask(_request(TextShape())))
    (invocation,) = runner.invocations
    assert invocation.env["HTTPS_PROXY"] == "http://127.0.0.1:7897"
    assert invocation.env["HTTP_PROXY"] == "http://127.0.0.1:7897"


def test_the_owner_token_never_reaches_an_agent_process() -> None:
    # ADR-0030: the owner token reads every space and mints app tokens; no agent may hold it.
    assert scrub_env({"PPMA_OWNER_TOKEN": "secret", "X": "y"}) == {"X": "y"}
    assert scrub_env({"PPMA_BRIDGE_TOKEN": "secret", "X": "y"}) == {"X": "y"}
    assert scrub_env({"ppma_bridge_token": "secret", "X": "y"}) == {"X": "y"}


def test_the_delivery_token_never_reaches_an_agent_process() -> None:
    # ADR-0049: the token pushes a mission branch and opens its PR; only PPMA does that, and a
    # mission agent must not be able to push at all.
    assert scrub_env({"PPMA_GITHUB_TOKEN": "secret", "X": "y"}) == {"X": "y"}
    assert scrub_env({"ppma_github_token": "secret", "X": "y"}) == {"X": "y"}


def test_explicit_cwd_is_kept(tmp_path: Path) -> None:
    runner = StubRunner([_ok(_result(text="fine"))])
    asyncio.run(_agent(runner, cwd=tmp_path).ask(_request(TextShape())))
    assert runner.invocations[0].cwd == tmp_path
    assert tmp_path.exists()


def test_text_and_options_shapes_use_the_result_text() -> None:
    runner = StubRunner([_ok(_result(text="hello")), _ok(_result(text="Ignore."))])
    agent = _agent(runner)
    assert asyncio.run(agent.ask(_request(TextShape()))).text == "hello"
    options = asyncio.run(agent.ask(_request(OptionsShape(("attend", "ignore"))))).options
    assert options == {"attend": 0.0, "ignore": 1.0}
    for invocation in runner.invocations:
        assert "--json-schema" not in invocation.argv


def test_null_structured_output_falls_back_to_the_text_and_reasks_once() -> None:
    runner = StubRunner(
        [
            _ok(_result(structured=None, text="not json")),
            _ok(
                _result(structured=None, text='```json\n{"verdict": "noise"}\n```', session_id="s2")
            ),
        ]
    )
    answer = asyncio.run(_agent(runner).ask(_request()))
    assert answer.json == {"verdict": "noise"}
    assert answer.calls == 2
    assert answer.usage == Usage(
        input_tokens=2220,
        output_tokens=14,
        cost_usd=0.01,
        cost_known=True,
        cache_read_tokens=2000,
        cache_write_tokens=200,
    )
    assert answer.provenance.request_id == "s2"
    second = runner.invocations[1].stdin.decode("utf-8")
    assert "### PREVIOUS ANSWER\nnot json\n\n" in second
    assert "Your previous answer did not match the required shape" in second
    assert second.startswith("SECRET-PREAMBLE")


def test_second_shape_failure_is_permanent() -> None:
    runner = StubRunner([_ok(_result(text="a")), _ok(_result(text="b"))])
    with pytest.raises(AnswerShapeError, match="twice"):
        asyncio.run(_agent(runner).ask(_request()))


# ---------------------------------------------------------------- errors


def test_is_error_is_permanent_and_hides_the_prompt() -> None:
    runner = StubRunner([_ok(_result(text="Not logged in", is_error=True))])
    with pytest.raises(PermanentInferenceError, match="Not logged in") as info:
        asyncio.run(_agent(runner).ask(_request()))
    assert "SECRET-PREAMBLE" not in str(info.value)
    assert not is_transient(info.value)


def test_budget_exhaustion_is_its_own_class_and_reports_the_cli_errors_list() -> None:
    document = json.loads(_result(text="", is_error=True))
    document["subtype"] = "error_max_budget_usd"
    document["errors"] = ["Reached maximum budget ($0.05)"]
    runner = StubRunner([_ok(json.dumps(document).encode("utf-8"))])
    with pytest.raises(BudgetExhaustedError, match=r"Reached maximum budget \(\$0\.05\)"):
        asyncio.run(_agent(runner).ask(_request()))
    document.pop("errors")
    runner = StubRunner([_ok(json.dumps(document).encode("utf-8"))])
    with pytest.raises(BudgetExhaustedError, match="error_max_budget_usd"):
        asyncio.run(_agent(runner).ask(_request()))


def test_non_zero_exit_without_json_is_permanent() -> None:
    runner = StubRunner([CompletedRun(2, b"", b"usage: claude ... unknown flag")])
    with pytest.raises(PermanentInferenceError, match="exited 2 with no JSON result: usage"):
        asyncio.run(_agent(runner).ask(_request()))


def test_non_zero_exit_with_json_is_permanent() -> None:
    runner = StubRunner([CompletedRun(1, _result(text="budget exceeded"), b"")])
    with pytest.raises(PermanentInferenceError, match="exited 1"):
        asyncio.run(_agent(runner).ask(_request()))


def test_unparseable_stdout_is_permanent() -> None:
    runner = StubRunner([_ok(b"garbage")])
    with pytest.raises(PermanentInferenceError, match="no JSON result"):
        asyncio.run(_agent(runner).ask(_request()))


def test_timeout_is_transient() -> None:
    runner = StubRunner([TimeoutError()])
    with pytest.raises(TransientInferenceError, match="timed out after 120s") as info:
        asyncio.run(_agent(runner).ask(_request()))
    assert is_transient(info.value)


def test_missing_command_is_permanent() -> None:
    runner = StubRunner([FileNotFoundError("claude")])
    with pytest.raises(PermanentInferenceError, match="could not start 'claude'"):
        asyncio.run(_agent(runner).ask(_request()))


def test_deadline_bounds_the_timeout_and_a_passed_deadline_is_permanent() -> None:
    runner = StubRunner([_ok(_result(text="x"))])
    soon = FIXED_TIME + timedelta(seconds=5)
    asyncio.run(_agent(runner, timeout=60.0).ask(_request(TextShape(), deadline=soon)))
    assert runner.invocations[0].timeout == 5.0
    with pytest.raises(PermanentInferenceError, match="deadline has already passed"):
        asyncio.run(
            _agent(StubRunner([]), timeout=60.0).ask(
                _request(TextShape(), deadline=FIXED_TIME - timedelta(seconds=1))
            )
        )


def test_a_shape_repair_gets_only_the_remainder_of_the_deadline() -> None:
    # §20 B11: the bound runs from entry to the end of the reply; a repair starts no fresh one.
    now = [FIXED_TIME]

    def clock() -> datetime:
        return now[0]

    runner = _Ticking(
        [_ok(_result(text="not json")), _ok(_result(structured={"verdict": "digest"}))],
        now,
        step=1,
    )
    agent = ClaudeCodeAgent(clock=clock, run=runner, timeout=60.0, hidden=(), environ=ENV)
    asyncio.run(agent.ask(_request(deadline=FIXED_TIME + timedelta(seconds=3))))
    assert [invocation.timeout for invocation in runner.invocations] == [3.0, 2.0]


def test_a_repair_whose_deadline_has_gone_starts_no_second_process() -> None:
    now = [FIXED_TIME]

    def clock() -> datetime:
        return now[0]

    runner = _Ticking(
        [_ok(_result(text="not json")), _ok(_result(structured={"verdict": "digest"}))],
        now,
        step=2,
    )
    agent = ClaudeCodeAgent(clock=clock, run=runner, timeout=60.0, hidden=(), environ=ENV)
    with pytest.raises(PermanentInferenceError, match="deadline has already passed") as info:
        asyncio.run(agent.ask(_request(deadline=FIXED_TIME + timedelta(seconds=1))))
    assert len(runner.invocations) == 1
    assert info.value.calls == 1  # the first process only: the repair started none


def test_a_deadline_that_has_gone_before_entry_reports_no_call() -> None:
    runner = StubRunner([])
    with pytest.raises(PermanentInferenceError, match="deadline has already passed") as info:
        asyncio.run(
            _agent(runner, timeout=60.0).ask(
                _request(TextShape(), deadline=FIXED_TIME - timedelta(seconds=1))
            )
        )
    assert runner.invocations == []
    assert info.value.calls == 0  # no process was started, so no egress to report


# ---------------------------------------------------------------- attachments


def test_binary_attachments_are_written_and_named_with_read_access() -> None:
    seen: dict[str, Any] = {}

    class _Peeking(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            seen["files"] = sorted(p.name for p in invocation.cwd.iterdir())
            seen["bytes"] = next(invocation.cwd.iterdir()).read_bytes()
            return await super().__call__(invocation)

    runner = _Peeking([_ok(_result(text="seen"))])
    request = _request(
        TextShape(),
        attachments=(
            Attachment("scan one.png", "image/png", data=b"\x89PNG"),
            Attachment("note.txt", "text/plain", data=b"inline"),
        ),
    )
    asyncio.run(_agent(runner).ask(request))
    (invocation,) = runner.invocations
    argv = list(invocation.argv)
    assert argv[argv.index("--tools") + 1] == "Read"
    assert Path(argv[argv.index("--add-dir") + 1]) == invocation.cwd
    assert seen["files"] == ["0-scan_one.png"]
    assert seen["bytes"] == b"\x89PNG"
    prompt = invocation.stdin.decode("utf-8")
    assert f"read the file at {invocation.cwd / '0-scan_one.png'}" in prompt
    assert "- note.txt (text/plain):\n```\ninline\n```" in prompt
    assert not invocation.cwd.exists()


def test_data_uri_attachments_are_resolved_before_the_prompt_is_built() -> None:
    seen: dict[str, Any] = {}

    class _Peeking(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            seen["bytes"] = next(invocation.cwd.iterdir()).read_bytes()
            return await super().__call__(invocation)

    runner = _Peeking([_ok(_result(text="seen"))])
    request = _request(
        TextShape(),
        attachments=(
            Attachment("scan.png", "", uri="data:image/png;base64,iVBORw0KGgo="),
            Attachment("note.txt", "text/plain", uri="data:,inline%20text"),
        ),
    )
    asyncio.run(_agent(runner).ask(request))
    (invocation,) = runner.invocations
    argv = list(invocation.argv)
    assert argv[argv.index("--tools") + 1] == "Read"
    assert seen["bytes"] == b"\x89PNG\r\n\x1a\n"
    prompt = invocation.stdin.decode("utf-8")
    assert f"- scan.png (image/png), 8 bytes: read the file at {invocation.cwd / '0-scan.png'}" in (
        prompt
    )
    assert "- note.txt (text/plain):\n```\ninline text\n```" in prompt
    assert "data:" not in prompt


def test_malformed_data_uri_is_permanent_and_never_starts_the_cli() -> None:
    runner = StubRunner([_ok(_result(text="never"))])
    request = _request(
        TextShape(), attachments=(Attachment("scan.png", "image/png", uri="data:image/png"),)
    )
    with pytest.raises(PermanentInferenceError, match=r"scan\.png"):
        asyncio.run(_agent(runner).ask(request))
    assert runner.invocations == []


def test_imported_files_reach_the_agent_as_files_it_reads(tmp_path: Path) -> None:
    """#354: a ``files://`` attachment (an imported photo, PDF, JSON) is read from the file store
    and handed over like inline bytes: binaries as files with Read access, JSON as text, a large
    text file as a file to read."""
    from ppma.storage.adapters.files import DiskFileStore, uri_of

    store = DiskFileStore(tmp_path / "files")
    png = asyncio.run(store.put("me", b"\x89PNG photo", mime_type="image/png"))
    pdf = asyncio.run(store.put("me", b"%PDF-1.7 pages", mime_type="application/pdf"))
    data = asyncio.run(store.put("me", b'{"runs": [5, 10]}', mime_type="application/json"))
    big = asyncio.run(store.put("me", b"x" * (300 * 1024), mime_type="text/plain"))
    seen: dict[str, bytes] = {}

    class _Peeking(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            seen.update({p.name: p.read_bytes() for p in invocation.cwd.iterdir()})
            return await super().__call__(invocation)

    runner = _Peeking([_ok(_result(text="seen"))])
    request = _request(
        TextShape(),
        attachments=(
            Attachment("lunch.png", "image/png", uri=uri_of(png.file_id)),
            Attachment("statement.pdf", "application/pdf", uri=uri_of(pdf.file_id)),
            Attachment("runs.json", "application/json", uri=uri_of(data.file_id)),
            Attachment("diary.txt", "text/plain", uri=uri_of(big.file_id)),
        ),
    )
    asyncio.run(_agent(runner, files=store.resolve).ask(request))
    (invocation,) = runner.invocations
    prompt = invocation.stdin.decode("utf-8")
    assert seen["0-lunch.png"] == b"\x89PNG photo"
    assert seen["1-statement.pdf"] == b"%PDF-1.7 pages"
    assert seen["3-diary.txt"] == b"x" * (300 * 1024), "a big text file is a file to read"
    assert f"read the file at {invocation.cwd / '0-lunch.png'}" in prompt
    assert f"read the file at {invocation.cwd / '1-statement.pdf'}" in prompt
    assert '- runs.json (application/json):\n```\n{"runs": [5, 10]}\n```' in prompt
    assert "files://" not in prompt
    argv = list(invocation.argv)
    assert argv[argv.index("--tools") + 1] == "Read"


def test_a_stored_file_that_is_gone_is_a_permanent_failure(tmp_path: Path) -> None:
    from ppma.storage.adapters.files import DiskFileStore

    store = DiskFileStore(tmp_path / "files")
    request = _request(
        TextShape(),
        attachments=(Attachment("x.png", "image/png", uri="files://sha256/" + "0" * 64),),
    )
    runner = StubRunner([])
    with pytest.raises(PermanentInferenceError, match=r"x\.png") as info:
        asyncio.run(_agent(runner, files=store.resolve).ask(request))
    assert info.value.calls == 0
    assert runner.invocations == []


def test_the_child_runs_inside_the_sandbox_hiding_the_given_paths(tmp_path: Path) -> None:
    seen: list[tuple[tuple[str, ...], tuple[Path, ...]]] = []

    def sandbox(argv: tuple[str, ...], hidden: Any, *, environ: Any) -> tuple[str, ...]:
        seen.append((argv, tuple(hidden)))
        return ("jail", *argv)

    runner = StubRunner([_ok(_result(text="fine"))])
    agent = _agent(runner, hidden=(tmp_path,), sandbox=sandbox)
    asyncio.run(agent.ask(_request(TextShape())))
    (invocation,) = runner.invocations
    assert invocation.argv[0] == "jail"
    assert seen[0][1] == (tmp_path,)


def test_no_sandbox_is_a_permanent_failure_and_runs_nothing(tmp_path: Path) -> None:
    def sandbox(argv: tuple[str, ...], hidden: Any, *, environ: Any) -> tuple[str, ...]:
        raise SandboxUnavailable("no sandbox here")

    runner = StubRunner([_ok(_result(text="fine"))])
    agent = _agent(runner, hidden=(tmp_path,), sandbox=sandbox)
    with pytest.raises(PermanentInferenceError, match="no sandbox"):
        asyncio.run(agent.ask(_request(TextShape())))
    assert runner.invocations == []


def test_the_paths_to_hide_must_be_named() -> None:
    # No silent default: a caller states what the child may not read (fail closed).
    with pytest.raises(TypeError, match="hidden"):
        ClaudeCodeAgent(clock=_fixed_clock)  # type: ignore[call-arg]


def test_inline_text_shares_one_budget_and_the_rest_is_read_from_files() -> None:
    from ppma.hyper_agent.adapters.agents.claude_code import INLINE_TEXT

    seen: dict[str, bytes] = {}

    class _Peeking(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            seen.update({p.name: p.read_bytes() for p in invocation.cwd.iterdir()})
            return await super().__call__(invocation)

    part = b"y" * (INLINE_TEXT // 2 + 1)
    runner = _Peeking([_ok(_result(text="seen"))])
    request = _request(
        TextShape(),
        attachments=(
            Attachment("one.json", "application/json", data=part),
            Attachment("two.json", "application/json", data=part),
        ),
    )
    asyncio.run(_agent(runner).ask(request))
    assert list(seen) == ["1-two.json"], "the second would exceed the budget: a file to read"


# ---------------------------------------------------------------- what the agent opened (#370)


def _stream(*events: dict[str, Any], result: bytes) -> bytes:
    """A ``stream-json`` transcript: one JSON event per line, the result object last."""
    lines = [json.dumps(event).encode("utf-8") for event in events]
    return b"\n".join([*lines, result]) + b"\n"


def _read(tool_id: str, path: str) -> dict[str, Any]:
    return {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "tool_use", "id": tool_id, "name": "Read", "input": {"file_path": path}}
            ]
        },
    }


def _tool_result(tool_id: str, *, is_error: bool = False) -> dict[str, Any]:
    block: dict[str, Any] = {"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}
    if is_error:
        block["is_error"] = True
    return {"type": "user", "message": {"content": [block]}}


def _photo_request() -> AskRequest:
    return _request(
        TextShape(),
        attachments=(
            Attachment("lunch.jpg", "image/jpeg", data=b"\xff\xd8photo"),
            Attachment("menu.pdf", "application/pdf", data=b"%PDF"),
        ),
    )


def test_the_cli_streams_its_transcript_so_tool_use_is_visible() -> None:
    runner = StubRunner([_ok(_result(text="seen"))])
    asyncio.run(_agent(runner).ask(_request(TextShape())))
    argv = list(runner.invocations[0].argv)
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--verbose" in argv


def test_streamed_events_supply_the_answer_not_the_diagnostic_tail() -> None:
    class Streaming(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            assert invocation.stdout_line is not None
            photo = str(invocation.cwd / "0-lunch.jpg")
            for line in _stream(
                _read("t1", photo), _tool_result("t1"), result=_result(text="seen")
            ).splitlines():
                invocation.stdout_line(line)
            # A tail may contain a different complete result. It must never be parsed again.
            return CompletedRun(0, _result(text="wrong"), b"")

    answer = asyncio.run(_agent(Streaming([])).ask(_photo_request()))
    assert answer.text == "seen"
    assert answer.provenance.opened == ("lunch.jpg",)
    assert answer.usage.input_tokens == 1110


def test_an_event_past_the_stdout_cap_does_not_fail_the_ask(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#514 review: a dropped oversized event is a warning, not the end of an answer — the
    #372 rule the other adapters keep (an oversized body never fails the whole ask)."""
    runner = StubRunner([CompletedRun(0, _stream(result=_result(text="seen")), b"", 1)])
    with caplog.at_level("WARNING", logger="ppma.hyper_agent.adapters.agents.claude_code"):
        answer = asyncio.run(_agent(runner).ask(_request(TextShape())))
    assert answer.text == "seen"
    assert "dropped 1 event(s) past the 32 MiB stdout cap" in caplog.text


def test_a_streamed_pretty_printed_result_is_still_read() -> None:
    """#514 review: a runner whose result is one JSON document over several lines still
    answers, as the buffered path always did. Only the retained tail holds it."""
    document = json.dumps(json.loads(_result(text="ok")), indent=2).encode("utf-8")

    class _Pretty(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            assert invocation.stdout_line is not None
            for line in document.splitlines():
                invocation.stdout_line(line)
            return CompletedRun(0, document, b"")

    answer = asyncio.run(_agent(_Pretty([])).ask(_request(TextShape())))
    assert answer.text == "ok"


def test_the_provenance_names_the_attachments_the_agent_opened() -> None:
    """#370: "never opened" and "opened but not recognised" must never look the same again."""

    class _Reading(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            photo = str(invocation.cwd / "0-lunch.jpg")
            menu = str(invocation.cwd / "1-menu.pdf")
            self.outcomes = [
                _ok(
                    _stream(
                        {"type": "system", "subtype": "init"},
                        _read("t1", photo),
                        _tool_result("t1"),
                        _read("t2", menu),
                        _tool_result("t2", is_error=True),
                        result=_result(text="a plate of salmon"),
                    )
                )
            ]
            return await super().__call__(invocation)

    runner = _Reading([])
    answer = asyncio.run(_agent(runner).ask(_photo_request()))
    assert answer.text == "a plate of salmon"
    assert answer.provenance.opened == ("lunch.jpg",)
    assert answer.usage == Usage(
        input_tokens=1110,
        output_tokens=7,
        cost_usd=0.005,
        cost_known=True,
        cache_read_tokens=1000,
        cache_write_tokens=100,
    )


def test_an_unopened_picture_is_logged_and_recorded(caplog: pytest.LogCaptureFixture) -> None:
    runner = StubRunner([_ok(_stream({"type": "system"}, result=_result(text="no idea")))])
    with caplog.at_level("WARNING", logger="ppma.hyper_agent.adapters.agents.claude_code"):
        answer = asyncio.run(_agent(runner).ask(_photo_request()))
    assert answer.provenance.opened == ()
    assert "did not open the attached picture lunch.jpg" in caplog.text


def test_a_picture_opened_on_the_first_call_counts_after_a_reask() -> None:
    class _Reading(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            if not self.invocations:
                photo = str(invocation.cwd / "0-lunch.jpg")
                self.outcomes = [
                    _ok(_stream(_read("t1", photo), _tool_result("t1"), result=_result(text="x"))),
                    _ok(_result(structured={"verdict": "digest"})),
                ]
            return await super().__call__(invocation)

    request = _request(attachments=(Attachment("lunch.jpg", "image/jpeg", data=b"\xff\xd8"),))
    answer = asyncio.run(_agent(_Reading([])).ask(request))
    assert answer.calls == 2
    assert answer.provenance.opened == ("lunch.jpg",)


def test_no_attachments_means_nothing_to_open() -> None:
    runner = StubRunner([_ok(_result(text="seen"))])
    answer = asyncio.run(_agent(runner).ask(_request(TextShape())))
    assert answer.provenance.opened == ()


def test_a_stream_with_no_result_line_is_permanent() -> None:
    runner = StubRunner([CompletedRun(0, _stream({"type": "system"}, result=b""), b"oops")])
    with pytest.raises(PermanentInferenceError, match="no JSON result"):
        asyncio.run(_agent(runner).ask(_request(TextShape())))


def test_a_long_attachment_name_still_makes_a_valid_file_name() -> None:
    """#370 review: a very long name must not become a file name the OS refuses."""
    seen: dict[str, Any] = {}

    class _Peeking(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            seen["files"] = [p.name for p in invocation.cwd.iterdir()]
            return await super().__call__(invocation)

    request = _request(
        TextShape(), attachments=(Attachment("x" * 5000 + ".png", "image/png", data=b"\x89PNG"),)
    )
    asyncio.run(_agent(_Peeking([_ok(_result(text="seen"))])).ask(request))
    (name,) = seen["files"]
    assert len(name) <= 120
    assert name.startswith("0-x")
    assert name.endswith(".png")


def test_a_long_non_ascii_name_still_makes_a_valid_file_name() -> None:
    """#372 review: the file-name limit is in bytes; the written name is ASCII, so the cap holds."""
    seen: dict[str, Any] = {}

    class _Peeking(StubRunner):
        async def __call__(self, invocation: Invocation) -> CompletedRun:
            seen["files"] = [p.name for p in invocation.cwd.iterdir()]
            return await super().__call__(invocation)

    request = _request(
        TextShape(), attachments=(Attachment("午餐" * 200 + ".jpg", "image/jpeg", data=b"\xff"),)
    )
    asyncio.run(_agent(_Peeking([_ok(_result(text="seen"))])).ask(request))
    (name,) = seen["files"]
    assert len(name.encode("utf-8")) <= 120
    assert name.endswith(".jpg")


def test_the_transcript_keeps_no_tool_result_content() -> None:
    """#372 review: a Read result echoes the file; parsing keeps ids, names and errors only."""
    from ppma.hyper_agent.adapters.agents import claude_code

    big = {"type": "tool_result", "tool_use_id": "t1", "content": "A" * 100_000}
    stdout = b"not json\n" + _stream(  # a stray line is skipped
        _read("t1", "/w/0-x.jpg"),
        {"type": "user", "message": {"content": [big]}},
        result=_result(text="ok"),
    )
    result, opened = claude_code._transcript(stdout)
    assert result is not None
    assert result["result"] == "ok"
    assert opened == frozenset({"/w/0-x.jpg"})


def test_a_single_result_object_over_several_lines_is_still_read() -> None:
    """#372 review: a pretty-printed result (one JSON document over several lines) is read."""
    from ppma.hyper_agent.adapters.agents import claude_code

    document = json.loads(_result(text="ok"))
    result, opened = claude_code._transcript(json.dumps(document, indent=2).encode())
    assert result is not None
    assert result["result"] == "ok"
    assert opened == frozenset()


def test_a_mission_agent_gets_its_tools_pre_approved_in_its_workspace(tmp_path: Path) -> None:
    """#164: a tool-using mission agent; a headless run cannot ask for permission."""
    runner = StubRunner([_ok(_result(text="fine"))])
    agent = _agent(runner, cwd=tmp_path, tools=("Read", "Write"))
    asyncio.run(agent.ask(_request(TextShape())))
    argv = list(runner.invocations[0].argv)
    assert argv[argv.index("--tools") + 1] == "Read,Write"
    assert argv[argv.index("--allowedTools") + 1] == "Read,Write"
    assert argv[argv.index("--add-dir") + 1] == str(tmp_path)
    assert runner.invocations[0].cwd == tmp_path


def test_native_mission_tools_can_execute_without_a_repository(tmp_path: Path) -> None:
    """#1466: native tools are available and executable in an empty mission workspace."""
    from ppma.hyper_agent.adapters.agents.claude_code import _NATIVE_DEFAULT_TOOLS

    runner = StubRunner([_ok(_result(text="fine"))])
    agent = _agent(runner, cwd=tmp_path, tools=("default",))
    asyncio.run(agent.ask(_request(TextShape(), sensitivity=frozenset({"general"}))))
    argv = list(runner.invocations[0].argv)
    assert argv[argv.index("--tools") + 1] == "default"
    approvals = set(argv[argv.index("--allowedTools") + 1].split(","))
    # #1466 F2: the approvals must cover the whole default preset, not a small subset.
    assert approvals == set(_NATIVE_DEFAULT_TOOLS)
    assert {"Bash", "PowerShell", "Read", "Edit", "Write", "WebFetch", "WebSearch"} <= approvals
    assert "default" not in approvals  # A tool preset is not a permission rule.
    assert "*" not in approvals  # CLI allow rules do not support an unanchored wildcard.
    assert "--strict-mcp-config" in argv
    assert "--dangerously-skip-permissions" not in argv
    assert runner.invocations[0].cwd == tmp_path


def test_web_tools_are_withheld_from_a_sensitive_dispatch(tmp_path: Path) -> None:
    """#1466 F1: web egress is approved only for a dispatch with no sensitive label.

    An unstamped request counts as sensitive, as it does for engine clearance.
    """
    for labels in (frozenset({"health"}), frozenset({"general", "personal"}), None):
        runner = StubRunner([_ok(_result(text="fine"))])
        agent = _agent(runner, cwd=tmp_path, tools=("default",))
        asyncio.run(agent.ask(_request(TextShape(), sensitivity=labels)))
        argv = list(runner.invocations[0].argv)
        approvals = set(argv[argv.index("--allowedTools") + 1].split(","))
        assert "WebFetch" not in approvals
        assert "WebSearch" not in approvals
        # A sensitive task still runs its own workspace code.
        assert {"Bash", "Read", "Write", "NotebookEdit"} <= approvals


def test_a_host_sessions_variables_never_reach_an_agent_process() -> None:
    # #586: a sidecar started from a Claude Code session inherits its variables, among them a
    # messaging token for the host and a flag saying a host refreshes auth.
    host = {
        "CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/host.sock",
        "CLAUDE_CODE_MESSAGING_TOKEN": "secret",
        "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH": "1",
        "CLAUDE_CODE_OAUTH_SCOPES": "user:inference",
        "CLAUDE_CODE_HOST_SESSION_ID": "h",
        "CLAUDE_CODE_SESSION_ID": "s",
        "CLAUDE_CODE_CHILD_SESSION": "1",
        "CLAUDE_AGENT_SDK_VERSION": "0.9",
        "CLAUDE_PID": "42",
        "CLAUDE_EFFORT": "low",
        "AI_AGENT": "claude-code",
        "MCP_CONNECTION_NONBLOCKING": "true",
        "MCP_SERVER_CONNECTION_BATCH_SIZE": "8",
        "X": "y",
    }
    assert scrub_env(host) == {"X": "y"}


def test_the_users_own_cli_configuration_is_kept() -> None:
    kept = {
        "CLAUDE_CONFIG_DIR": "/h/.claude-work",
        "CLAUDE_CODE_OAUTH_TOKEN": "user-token",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "ANTHROPIC_BASE_URL": "https://gateway.example",
        "MCP_TIMEOUT": "5000",
    }
    assert scrub_env(kept) == kept


@pytest.mark.parametrize(
    ("explicit_model", "expected_model"),
    [(None, "gateway-model"), ("explicit-model", "explicit-model")],
)
def test_provider_env_is_loaded_without_enabling_other_claude_settings(
    tmp_path: Path, explicit_model: str | None, expected_model: str
) -> None:
    config = tmp_path / ".claude"
    config.mkdir()
    (config / "settings.json").write_text(
        json.dumps(
            {
                "env": {
                    "ANTHROPIC_BASE_URL": "https://gateway.example",
                    "ANTHROPIC_AUTH_TOKEN": "settings-token",
                    "ANTHROPIC_MODEL": "gateway-model",
                    "PPMA_OWNER_TOKEN": "must-not-leave-ppma",
                    "CLAUDE_CODE_MESSAGING_TOKEN": "must-not-load-host-session",
                },
                "hooks": {"PreToolUse": [{"command": "must-not-run"}]},
            }
        ),
        encoding="utf-8",
    )
    runner = StubRunner([_ok(_result(structured={"verdict": "digest"}))])

    environ = {"HOME": str(tmp_path)}
    if explicit_model is not None:
        environ["ANTHROPIC_MODEL"] = explicit_model
    asyncio.run(_agent(runner, environ=environ).ask(_request()))

    (invocation,) = runner.invocations
    assert invocation.env["ANTHROPIC_BASE_URL"] == "https://gateway.example"
    assert invocation.env["ANTHROPIC_AUTH_TOKEN"] == "settings-token"
    assert invocation.env["ANTHROPIC_MODEL"] == expected_model
    assert "PPMA_OWNER_TOKEN" not in invocation.env
    assert "CLAUDE_CODE_MESSAGING_TOKEN" not in invocation.env
    assert invocation.argv[invocation.argv.index("--setting-sources") + 1] == ""
    assert "--json-schema" not in invocation.argv


def test_deeply_nested_provider_settings_fail_closed(tmp_path: Path) -> None:
    config = tmp_path / ".claude"
    config.mkdir()
    (config / "settings.json").write_text("[" * 1100 + "0" + "]" * 1100, encoding="utf-8")
    environ = {"HOME": str(tmp_path), "PATH": "safe"}

    assert _provider_environ(environ) == environ


@pytest.mark.parametrize(
    ("raw", "known", "amount"),
    [
        (0, True, 0.0),
        (0.015, True, 0.015),
        (None, False, 0.0),
        ("0.02", False, 0.0),
        (-0.01, False, 0.0),
        (True, False, 0.0),
        (float("nan"), False, 0.0),
        (float("inf"), False, 0.0),
        (10**400, False, 0.0),
    ],
)
def test_claude_cost_provenance_does_not_turn_missing_cost_into_free_call(
    raw: object, known: bool, amount: float
) -> None:
    from ppma.hyper_agent.adapters.agents.claude_code import _usage

    usage = _usage({"total_cost_usd": raw, "usage": {"input_tokens": 7}})
    assert usage.input_tokens == 7
    assert usage.cost_usd == amount
    assert usage.cost_known is known


def test_claude_cost_provenance_is_unknown_when_absent() -> None:
    from ppma.hyper_agent.adapters.agents.claude_code import _usage

    usage = _usage({"usage": {"output_tokens": 2}})
    assert usage.output_tokens == 2
    assert usage.cost_usd == 0.0
    assert not usage.cost_known
