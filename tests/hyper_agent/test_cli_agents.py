"""Offline Codex and opencode adapters; no actual model requests."""

import asyncio
import json
import os
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from ppma.hyper_agent.adapters.agents._reason import (
    MAX_REASON_CHARS,
    safe_reason,
    stderr_reason,
)
from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun, Invocation
from ppma.hyper_agent.adapters.agents.cli_agents import (
    MAX_CLI_ANSWER_CHARS,
    CliAgent,
    parse_events,
)
from ppma.hyper_agent.ports import AskBudget, AskRequest, PermanentInferenceError, TextShape
from ppma.hyper_agent.ports.errors import ProviderUnavailableError


def _request() -> AskRequest:
    return AskRequest(
        task="unit",
        instructions="test instructions",
        question="Reply with OK.",
        shape=TextShape(),
        budget=AskBudget(max_seconds=3),
    )


def _streamed(call: Invocation, payload: bytes, *, dropped: int = 0) -> CompletedRun:
    """Fake a streaming runner: emit callbacks instead of buffering stdout."""
    assert call.stdout_line is not None
    for line in payload.splitlines():
        call.stdout_line(line)
    return CompletedRun(0, b"", b"", dropped_events=dropped)


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["codex", "opencode"])
async def test_cli_agent_uses_stdin_not_argv_and_scrubs_owner_token(
    kind: Literal["codex", "opencode"], monkeypatch: pytest.MonkeyPatch
) -> None:
    events = (
        [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}},
            {"type": "turn.completed"},
        ]
        if kind == "codex"
        else [{"type": "text", "part": {"type": "text", "text": "OK"}}]
    )
    invocations: list[Invocation] = []

    async def fake_runner(call: Invocation) -> CompletedRun:
        invocations.append(call)
        return _streamed(call, ("\n".join(json.dumps(e) for e in events)).encode())

    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(Path.home() / ".config" / "ppma",),
        run=fake_runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    monkeypatch.setenv("PPMA_OWNER_TOKEN", "secret-must-not-reach-adapter")
    answer = await agent.ask(_request())
    assert answer.text == "OK"
    assert answer.provenance.adapter == kind
    assert len(invocations) == 1
    invocation = invocations[0]
    assert "test instructions" in invocation.stdin.decode()
    assert "test instructions" not in " ".join(invocation.argv)
    assert "PPMA_OWNER_TOKEN" not in invocation.env
    assert ("exec" if kind == "codex" else "run") in invocation.argv
    # Setup and attachment resolution consume part of the overall wall budget.
    assert 0 < invocation.timeout <= 3


@pytest.mark.parametrize("kind", ["codex", "opencode"])
def test_cli_empty_or_invalid_events_fail_closed(kind: Literal["codex", "opencode"]) -> None:
    with pytest.raises(PermanentInferenceError):
        parse_events(kind, b'{"type":"tool"}\n')
    with pytest.raises(PermanentInferenceError):
        parse_events(kind, b"not-json")


@pytest.mark.anyio
async def test_cli_prompt_uses_shared_text_attachment_cap() -> None:
    from dataclasses import replace

    from ppma.hyper_agent.ports import Attachment

    calls: list[Invocation] = []

    async def runner(call: Invocation) -> CompletedRun:
        calls.append(call)
        return _streamed(call, b'{"type":"text","part":{"text":"OK"}}')

    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    oversized = replace(
        _request(), attachments=(Attachment("large.txt", "text/plain", data=b"A" * (300 * 1024)),)
    )
    await agent.ask(oversized)
    assert len(calls) == 1
    assert len(calls[0].stdin) < 16_384
    assert b"300 KiB" not in calls[0].stdin
    assert b"not shown" in calls[0].stdin


@pytest.mark.anyio
async def test_missing_stored_attachment_does_not_spend_a_capped_take_call() -> None:
    """#1085: a stored-file refusal happens before egress, so it must not consume the cap."""
    from dataclasses import replace

    from ppma.hyper_agent.adapters.agents.tally import CallCap, CappedAgent
    from ppma.hyper_agent.ports import Attachment, AttachmentError

    invocations: list[Invocation] = []

    async def runner(call: Invocation) -> CompletedRun:
        invocations.append(call)
        return _streamed(call, b'{"type":"text","part":{"text":"OK"}}')

    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        files=lambda uri: None,
    )
    cap = CallCap(1)
    capped = CappedAgent(agent, cap)
    missing = replace(
        _request(),
        attachments=(Attachment("gone.png", "image/png", uri="files://sha256/" + "0" * 64),),
    )
    with pytest.raises(AttachmentError) as info:
        await capped.ask(missing)
    assert info.value.calls == 0
    assert cap.render() == {"max_calls": 1, "sent": 0, "refused": 0}
    assert invocations == []

    answer = await capped.ask(_request())
    assert answer.text == "OK"
    assert cap.render() == {"max_calls": 1, "sent": 1, "refused": 0}


@pytest.mark.anyio
async def test_cli_reask_uses_remaining_budget_not_the_original_timeout() -> None:
    from dataclasses import replace

    from ppma.hyper_agent.ports import JsonShape

    calls: list[Invocation] = []

    async def runner(call: Invocation) -> CompletedRun:
        calls.append(call)
        if len(calls) == 1:
            # Simulate the first completion consuming part of the total budget.
            await asyncio.sleep(0.1)
            response = "invalid"
        else:
            response = '{"ok":true}'
        return _streamed(call, json.dumps({"type": "text", "part": {"text": response}}).encode())

    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    question = replace(
        _request(),
        shape=JsonShape(
            {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
        ),
    )
    answer = await agent.ask(question)
    assert answer.calls == 2
    assert len(calls) == 2
    assert calls[1].timeout < calls[0].timeout
    assert calls[1].timeout <= 3.0


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["codex", "opencode"])
async def test_cli_streaming_keeps_answer_without_tool_stdout(
    kind: Literal["codex", "opencode"],
) -> None:
    async def runner(call: Invocation) -> CompletedRun:
        assert call.stdout_line is not None
        for _ in range(8):
            call.stdout_line(json.dumps({"type": "tool.stdout", "data": "x" * 131072}).encode())
        if kind == "codex":
            call.stdout_line(
                b'{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}'
            )
            call.stdout_line(b'{"type":"turn.completed"}')
        else:
            call.stdout_line(b'{"type":"text","part":{"text":"OK"}}')
        return CompletedRun(0, b"", b"")

    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    assert (await agent.ask(_request())).text == "OK"


@pytest.mark.anyio
async def test_cli_dropped_events_fail_closed_even_when_answer_present() -> None:
    async def runner(call: Invocation) -> CompletedRun:
        return _streamed(call, b'{"type":"text","part":{"text":"OK"}}', dropped=1)

    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    with pytest.raises(PermanentInferenceError, match="incomplete JSONL stream"):
        await agent.ask(_request())


@pytest.mark.anyio
async def test_cli_streaming_rejects_malformed_jsonl() -> None:
    async def runner(call: Invocation) -> CompletedRun:
        return _streamed(call, b"not JSONL")

    agent = CliAgent(
        "codex",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    with pytest.raises(PermanentInferenceError, match="invalid JSONL"):
        await agent.ask(_request())


def test_cli_rejects_oversized_answer_and_missing_codex_completion() -> None:
    oversized = json.dumps(
        {"type": "text", "part": {"text": "x" * (MAX_CLI_ANSWER_CHARS + 1)}}
    ).encode()
    with pytest.raises(PermanentInferenceError, match="exceeds size limit"):
        parse_events("opencode", oversized)
    incomplete = b'{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}'
    with pytest.raises(PermanentInferenceError, match="no completed model answer"):
        parse_events("codex", incomplete)


@pytest.mark.anyio
async def test_cli_callback_error_remains_fatal_if_runner_swallows_it() -> None:
    async def runner(call: Invocation) -> CompletedRun:
        assert call.stdout_line is not None
        # Custom runners are allowed, but must never turn bad JSONL into success.
        for line in (b"not JSONL", b'{"type":"text","part":{"text":"OK"}}'):
            with suppress(PermanentInferenceError):
                call.stdout_line(line)
        return CompletedRun(0, b"", b"")

    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    with pytest.raises(PermanentInferenceError, match="invalid JSONL"):
        await agent.ask(_request())


@pytest.mark.parametrize("kind", ["codex", "opencode"])
def test_cli_untyped_diagnostic_frames_do_not_break_a_valid_answer(
    kind: Literal["codex", "opencode"],
) -> None:
    """Ignore benign untyped frames without losing malformed-type rejection."""
    ending = (
        b'{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}'
        b'\n{"type":"turn.completed"}'
        if kind == "codex"
        else b'{"type":"text","part":{"text":"OK"}}'
    )
    assert parse_events(kind, b'{}\n{"type":null}\n' + ending)[0] == "OK"


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["codex", "opencode"])
@pytest.mark.parametrize(
    ("malformed", "expected_error"),
    [
        (b'{"type":[]}', "invalid event"),
        (
            b'{"type":"tool.stdout","payload":' + b"[" * 10_000 + b"0" + b"]" * 10_000 + b"}",
            "invalid JSONL response",
        ),
    ],
)
async def test_cli_malformed_event_after_completion_remains_fatal_if_runner_swallows(
    kind: Literal["codex", "opencode"], malformed: bytes, expected_error: str
) -> None:
    """Decoder errors cannot turn a completed answer into a false success."""

    async def runner(call: Invocation) -> CompletedRun:
        assert call.stdout_line is not None
        if kind == "codex":
            call.stdout_line(
                b'{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}'
            )
            call.stdout_line(b'{"type":"turn.completed"}')
        else:
            call.stdout_line(b'{"type":"text","part":{"text":"OK"}}')
        # Mimic an injected runner that accidentally discards a callback failure.
        with suppress(Exception):
            call.stdout_line(malformed)
        return CompletedRun(0, b"", b"")

    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    with pytest.raises(PermanentInferenceError, match=expected_error):
        await agent.ask(_request())


def test_tool_heavy_jsonl_does_not_count_as_answer_fragments() -> None:
    from ppma.hyper_agent.adapters.agents.cli_agents import _EventCollector

    events = _EventCollector("opencode")
    for _ in range(100_001):
        events.feed(b'{"type":"tool.stdout","data":"ignored"}')
    events.feed(b'{"type":"text","part":{"text":"OK"}}')
    assert events.result() == ("OK", None)


def _budgeted(effort: Literal["low", "medium", "high"] | None) -> AskRequest:
    return AskRequest(
        task="unit",
        instructions="i",
        question="q",
        shape=TextShape(),
        budget=AskBudget(max_seconds=3, max_tokens=100, effort=effort),
    )


def test_codex_takes_the_ask_effort_over_the_users_config() -> None:
    # #688: the owner's ~/.codex/config.toml said xhigh for every one of PPMA's asks.
    agent = CliAgent("codex", clock=lambda: datetime.now(UTC), hidden=())
    argv = agent._argv(_budgeted("low"))
    assert argv[argv.index("-c") + 1] == 'model_reasoning_effort="low"'
    assert argv[-1] == "-"
    assert "-c" not in agent._argv(_budgeted(None))


def test_opencode_ignores_the_effort_it_cannot_take() -> None:
    agent = CliAgent("opencode", clock=lambda: datetime.now(UTC), hidden=())
    assert agent._argv(_budgeted("low")) == agent._argv(_budgeted(None))


# ------------------------------------------------- a Core ask's stable workdir (#951)


def _answering_runner(invocations: list[Invocation], kind: Literal["codex", "opencode"]):  # type: ignore[no-untyped-def]
    events = (
        [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}},
            {"type": "turn.completed"},
        ]
        if kind == "codex"
        else [{"type": "text", "part": {"type": "text", "text": "OK"}}]
    )

    async def runner(call: Invocation) -> CompletedRun:
        invocations.append(call)
        return _streamed(call, ("\n".join(json.dumps(e) for e in events)).encode())

    return runner


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["codex", "opencode"])
async def test_cli_core_asks_share_one_stable_workdir(
    kind: Literal["codex", "opencode"], tmp_path: Path
) -> None:
    """Codex puts cwd in its environment prefix: a fresh dir per ask defeats the prompt cache."""
    invocations: list[Invocation] = []
    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=_answering_runner(invocations, kind),
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path,
    )
    await agent.ask(_request())
    await agent.ask(_request())
    assert len(invocations) == 2
    assert invocations[0].cwd == invocations[1].cwd
    assert invocations[0].cwd.exists()
    assert invocations[0].cwd.parent == tmp_path


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["codex", "opencode"])
async def test_cli_core_workdir_is_emptied_and_kept_between_asks(
    kind: Literal["codex", "opencode"], tmp_path: Path
) -> None:
    """A leftover from an interrupted run is cleared, and the dir outlives the ask."""
    invocations: list[Invocation] = []
    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=_answering_runner(invocations, kind),
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path,
    )
    workdir = agent._core_workdir()
    (workdir / "leftover.txt").write_text("stale", encoding="utf-8")
    await agent.ask(_request())
    assert not (workdir / "leftover.txt").exists()
    assert workdir.exists(), "the stable workdir is shared, not removed per ask"


def test_cli_core_workdir_is_distinct_per_kind_and_model(tmp_path: Path) -> None:
    first = CliAgent("codex", clock=lambda: datetime.now(UTC), hidden=(), workdir_root=tmp_path)
    other = CliAgent("opencode", clock=lambda: datetime.now(UTC), hidden=(), workdir_root=tmp_path)
    model = CliAgent(
        "codex",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        model="gpt-5/codex",
        workdir_root=tmp_path,
    )
    assert first._core_workdir() != other._core_workdir()
    assert first._core_workdir() != model._core_workdir()


# ------------------------------------------------------------------ a mission's workspace (#855)


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (
            "codex",
            (
                "codex",
                "exec",
                "--json",
                "--ephemeral",
                "--sandbox",
                "workspace-write",
                "--skip-git-repo-check",
                "--model",
                "cfg-model",
                "-c",
                'model_reasoning_effort="high"',
                "-",
            ),
        ),
        (
            "opencode",
            ("opencode", "run", "--format", "json", "--agent", "build", "--model", "cfg-model"),
        ),
    ],
)
def test_cli_workspace_argv_edits_files_in_the_workspace(
    kind: Literal["codex", "opencode"], expected: tuple[str, ...]
) -> None:
    agent = CliAgent(
        kind, clock=lambda: datetime.now(UTC), hidden=(), model="cfg-model", workspace=True
    )
    assert agent._argv(_budgeted("high")) == expected


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (
            "codex",
            (
                "codex",
                "exec",
                "--json",
                "--ephemeral",
                "--sandbox",
                "read-only",
                "--skip-git-repo-check",
                "--disable",
                "plugins",
                "-",
            ),
        ),
        ("opencode", ("opencode", "run", "--format", "json", "--agent", "plan")),
    ],
)
def test_cli_argv_without_workspace_stays_read_only(
    kind: Literal["codex", "opencode"], expected: tuple[str, ...]
) -> None:
    agent = CliAgent(kind, clock=lambda: datetime.now(UTC), hidden=())
    assert agent._argv(_budgeted(None)) == expected


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["codex", "opencode"])
async def test_cli_workspace_run_uses_the_given_cwd_and_keeps_it(
    kind: Literal["codex", "opencode"], tmp_path: Path
) -> None:
    """A mission's dispatch runs in its workspace: the CLI works there and PPMA never removes it."""
    events = (
        [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}},
            {"type": "turn.completed"},
        ]
        if kind == "codex"
        else [{"type": "text", "part": {"type": "text", "text": "OK"}}]
    )
    invocations: list[Invocation] = []

    async def fake_runner(call: Invocation) -> CompletedRun:
        invocations.append(call)
        return _streamed(call, ("\n".join(json.dumps(e) for e in events)).encode())

    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=fake_runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        cwd=tmp_path,
        workspace=True,
    )
    assert (await agent.ask(_request())).text == "OK"
    assert invocations[0].cwd == tmp_path
    assert tmp_path.exists(), "the workspace belongs to the mission, not to the ask"


_CODEX_ANSWER = {"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}}
_OPENCODE_ANSWER = {"type": "text", "part": {"type": "text", "text": "OK"}}


def _step(**tokens: object) -> dict[str, object]:
    return {"type": "step_finish", "part": {"tokens": tokens}}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "events", "expected"),
    [
        (
            "codex",
            [
                _CODEX_ANSWER,
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 900, "cached_input_tokens": 600, "output_tokens": 5},
                },
            ],
            (900, 5, 600, None),
        ),
        (
            "opencode",
            [
                _OPENCODE_ANSWER,
                _step(input=10, output=4, reasoning=1, cache={"read": 70, "write": 30}),
                _step(input=2, output=3, reasoning=0, cache={"read": 5, "write": 0}),
            ],
            (117, 8, 75, 30),
        ),
        (  # one step without cache stats: the run's cache counts are unknown, not partial
            "opencode",
            [
                _OPENCODE_ANSWER,
                _step(input=10, output=4, cache={"read": 70, "write": 30}),
                _step(input=2, output=3),
            ],
            (112, 7, None, None),
        ),
        (  # a step without its input count: the total is partial, so the cache is unknown
            "opencode",
            [_OPENCODE_ANSWER, _step(output=4, cache={"read": 70, "write": 30})],
            (100, 4, None, None),
        ),
        (  # a malformed count is unknown, not a zero
            "codex",
            [
                _CODEX_ANSWER,
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 9, "cached_input_tokens": True, "output_tokens": 1},
                },
            ],
            (9, 1, None, None),
        ),
        ("codex", [_CODEX_ANSWER, {"type": "turn.completed"}], (0, 0, None, None)),
        ("opencode", [_OPENCODE_ANSWER], (0, 0, None, None)),
    ],
)
async def test_cli_usage_comes_from_completed_events_when_reported(
    kind: Literal["codex", "opencode"],
    events: list[dict[str, object]],
    expected: tuple[int, int, int | None, int | None],
) -> None:
    # #776: the cache counts are parts of input_tokens; unreported ones stay unknown, not zero.
    async def fake_runner(call: Invocation) -> CompletedRun:
        return _streamed(call, ("\n".join(json.dumps(e) for e in events)).encode())

    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(Path.home() / ".config" / "ppma",),
        run=fake_runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    usage = (await agent.ask(_request())).usage
    assert (
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read_tokens,
        usage.cache_write_tokens,
    ) == expected


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX owner bits only")
def test_a_stable_workdir_root_someone_else_could_enter_is_not_used(tmp_path: Path) -> None:
    """#951 review: a shared-temp name another user could own or enter is never trusted."""
    from ppma.hyper_agent.adapters.agents.cli_agents import _ours

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    private.chmod(0o700)
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    link = tmp_path / "link"
    link.symlink_to(private)
    assert _ours(private)
    assert not _ours(shared)
    assert not _ours(link)
    assert not _ours(tmp_path / "missing")


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX uid path only")
def test_a_file_at_the_stable_root_falls_back_instead_of_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#959 review F1/F4: a non-directory at the root name falls back, once per process."""
    from ppma.hyper_agent.adapters.agents import cli_agents

    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(cli_agents, "_fallback_root", None)
    (tmp_path / f"ppma-cli-{os.getuid()}").write_text("not a dir", encoding="utf-8")
    first = cli_agents._default_workdir_root()
    assert first.is_dir()
    assert first.parent == tmp_path
    assert first.name != f"ppma-cli-{os.getuid()}"
    assert cli_agents._default_workdir_root() == first, "one fallback per process, not per agent"


def test_stable_workdir_works_without_posix_uid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows callers must get one private fallback, not AttributeError from os.getuid."""
    from ppma.hyper_agent.adapters.agents import cli_agents

    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(cli_agents, "_fallback_root", None)
    first = cli_agents._default_workdir_root()
    assert first.is_dir()
    assert cli_agents._default_workdir_root() == first
    assert not cli_agents._ours(first), "do not infer Windows ACLs from POSIX mode bits"


def test_a_symlink_at_the_workdir_is_never_followed(tmp_path: Path) -> None:
    """#959 review F2: emptying a planted link must not delete the link target's contents."""
    from ppma.hyper_agent.adapters.agents.cli_agents import _empty_dir

    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("precious", encoding="utf-8")
    workdir = tmp_path / "codex-default"
    workdir.symlink_to(victim)
    _empty_dir(workdir)
    assert (victim / "keep.txt").exists()
    assert workdir.is_dir()
    assert not workdir.is_symlink()


@pytest.mark.anyio
async def test_concurrent_core_asks_get_independent_stable_slots(tmp_path: Path) -> None:
    """F8: parallel Core asks stay parallel, without sharing cwd scratch files."""
    import anyio

    from ppma.hyper_agent.adapters.agents import cli_agents

    first_entered = anyio.Event()
    second_entered = anyio.Event()
    paths: list[Path] = []
    events = (
        b'{"type":"item.completed","item":{"type":"agent_message","text":"OK"}}\n'
        b'{"type":"turn.completed"}'
    )

    async def runner(call: Invocation) -> CompletedRun:
        marker = call.cwd / "scratch.txt"
        assert not marker.exists(), "Core invocation must begin with a clean cwd"
        marker.write_text(str(len(paths)), encoding="utf-8")
        paths.append(call.cwd)
        if len(paths) == 1:
            first_entered.set()
            with anyio.fail_after(2):
                await second_entered.wait()
            assert marker.exists(), "concurrent call must not clear the first cwd"
        elif len(paths) == 2:
            assert paths[0] != paths[1], "concurrent calls must use distinct stable slots"
            second_entered.set()
        return _streamed(call, events)

    agent = CliAgent(
        "codex",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path,
    )
    async with anyio.create_task_group() as group:
        group.start_soon(agent.ask, _request())
        with anyio.fail_after(2):
            await first_entered.wait()
        group.start_soon(agent.ask, _request())
    assert len(paths) == 2
    assert paths[0] != paths[1]
    assert not cli_agents._core_slots, "no slot table entries after both calls finish"

    # Sequential calls reuse slot zero for a stable provider environment prefix.
    await agent.ask(_request())
    assert paths[2] == paths[0]
    assert not cli_agents._core_slots


@pytest.mark.anyio
async def test_cancel_during_threaded_clear_does_not_reuse_busy_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F7/F8: a cancelled clearing thread owns its slot until it has really stopped."""
    import threading

    from ppma.hyper_agent.adapters.agents import cli_agents

    clearing_started = threading.Event()
    finish_clearing = threading.Event()
    real_clear = cli_agents._empty_dir

    def blocked_clear(path: Path) -> None:
        if "-slot-" not in path.name:
            clearing_started.set()
            assert finish_clearing.wait(timeout=5)
        real_clear(path)

    monkeypatch.setattr(cli_agents, "_empty_dir", blocked_clear)
    calls: list[Invocation] = []
    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=_answering_runner(calls, "opencode"),
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path,
    )
    first = asyncio.create_task(agent.ask(_request()))
    try:
        assert await asyncio.to_thread(clearing_started.wait, 2), "the clear did not start"
        first.cancel()
        # A second ask may proceed using slot 1 while slot 0 is still cleaning.
        second = await asyncio.wait_for(agent.ask(_request()), timeout=2)
        assert second.text == "OK"
        assert not first.done(), "the cancelled clear must retain its slot"
        assert "-slot-1" in calls[0].cwd.name
    finally:
        finish_clearing.set()
    with pytest.raises(asyncio.CancelledError):
        await first
    await agent.ask(_request())
    assert calls[-1].cwd == agent._core_path(), "released slot zero must be reused"
    assert not cli_agents._core_slots


@pytest.mark.anyio
async def test_cancelled_stuck_cleanup_quarantines_slot_and_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F11: cancellation returns within a bounded grace, but cannot reuse a busy cwd."""
    import threading

    from ppma.hyper_agent.adapters.agents import cli_agents

    entered = threading.Event()
    released = threading.Event()
    original = cli_agents._empty_dir

    def slow_clear(path: Path) -> None:
        if "-slot-" not in path.name:
            entered.set()
            assert released.wait(timeout=5)
        original(path)

    monkeypatch.setattr(cli_agents, "_empty_dir", slow_clear)
    monkeypatch.setattr(cli_agents, "CANCEL_CLEANUP_GRACE_SECONDS", 0.05)
    calls: list[Invocation] = []
    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=_answering_runner(calls, "opencode"),
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path,
    )
    first = asyncio.create_task(agent.ask(_request()))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(first, timeout=1)
        assert cli_agents._core_slots.get(agent._core_path()) == {0}
        assert (await agent.ask(_request())).text == "OK"
        assert "-slot-1" in calls[0].cwd.name
    finally:
        released.set()

    # The completion callback, not the cancelled caller, frees slot zero.
    for _ in range(100):
        if not cli_agents._core_slots:
            break
        await asyncio.sleep(0.01)
    assert not cli_agents._core_slots
    await agent.ask(_request())
    assert calls[-1].cwd == agent._core_path()


@pytest.mark.anyio
async def test_cancelled_clear_failure_preserves_cancelled_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F14: a filesystem error during cancelled cleanup cannot replace cancellation."""
    import threading

    from ppma.hyper_agent.adapters.agents import cli_agents

    entered = threading.Event()
    fail_clear = threading.Event()

    def failing_clear(_path: Path) -> None:
        entered.set()
        assert fail_clear.wait(timeout=5)
        raise PermissionError("injected workdir cleanup error")

    monkeypatch.setattr(cli_agents, "_empty_dir", failing_clear)
    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=_answering_runner([], "opencode"),
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path,
    )
    task = asyncio.create_task(agent.ask(_request()))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)  # enter the cancellation handler before cleanup fails
    finally:
        fail_clear.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        if not cli_agents._core_slots:
            break
        await asyncio.sleep(0.01)
    assert not cli_agents._core_slots


def test_concurrent_core_slot_claims_are_thread_safe(tmp_path: Path) -> None:
    """F12: different event loops/threads cannot claim the same cwd slot."""
    from concurrent.futures import ThreadPoolExecutor

    from ppma.hyper_agent.adapters.agents import cli_agents

    base = tmp_path / "stable"
    with ThreadPoolExecutor(max_workers=12) as pool:
        claims = list(pool.map(lambda _: cli_agents._acquire_core_slot(base), range(64)))
    assert len({cwd for cwd, _index in claims}) == len(claims)
    for _cwd, index in claims:
        cli_agents._release_core_slot(base, index)
    assert base not in cli_agents._core_slots


@pytest.mark.anyio
async def test_concurrent_core_asks_do_not_queue_behind_slow_provider(tmp_path: Path) -> None:
    """F8: one slow Core ask does not make a short-budget parallel ask fail pre-egress."""
    from dataclasses import replace

    entered = asyncio.Event()
    release = asyncio.Event()
    calls: list[Invocation] = []

    async def runner(call: Invocation) -> CompletedRun:
        calls.append(call)
        if len(calls) == 1:
            entered.set()
            await release.wait()
        return _streamed(call, b'{"type":"text","part":{"text":"OK"}}')

    agent = CliAgent(
        "opencode",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path,
    )
    first = asyncio.create_task(agent.ask(_request()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        short = replace(_request(), budget=AskBudget(max_seconds=1))
        assert (await agent.ask(short)).text == "OK"
        assert len(calls) == 2
        assert calls[0].cwd != calls[1].cwd
    finally:
        release.set()
    assert (await first).text == "OK"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO regression")
def test_fifo_leftover_is_unlinked_without_blocking(tmp_path: Path) -> None:
    """F6: cleanup must not recurse through FIFO/socket entries."""
    from ppma.hyper_agent.adapters.agents.cli_agents import _empty_dir

    workdir = tmp_path / "work"
    workdir.mkdir()
    fifo = workdir / "orphan.pipe"
    os.mkfifo(fifo)
    _empty_dir(workdir)
    assert list(workdir.iterdir()) == []


def test_normalized_model_names_cannot_share_a_workdir(tmp_path: Path) -> None:
    def agent(model: str) -> CliAgent:
        return CliAgent(
            "codex",
            clock=lambda: datetime.now(UTC),
            hidden=(),
            model=model,
            workdir_root=tmp_path,
        )

    assert agent("model/a")._core_path() != agent("model_a")._core_path()


def test_two_ppma_instances_never_share_a_core_workdir(tmp_path: Path) -> None:
    """#959 review F3: instances with different data dirs (hidden paths) get their own dir."""

    def agent(data_dir: str) -> CliAgent:
        return CliAgent(
            "codex",
            clock=lambda: datetime.now(UTC),
            hidden=(tmp_path / data_dir,),
            workdir_root=tmp_path,
        )

    assert agent("a")._core_path() != agent("b")._core_path()
    assert agent("a")._core_path() == agent("a")._core_path(), "stable across restarts"


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX uid path only")
def test_concurrent_first_asks_share_one_fallback_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#959 review F5: threads racing into the fallback create one root, not several."""
    from concurrent.futures import ThreadPoolExecutor

    from ppma.hyper_agent.adapters.agents import cli_agents

    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(cli_agents, "_fallback_root", None)
    (tmp_path / f"ppma-cli-{os.getuid()}").write_text("not a dir", encoding="utf-8")
    with ThreadPoolExecutor(8) as pool:
        roots = set(pool.map(lambda _: cli_agents._default_workdir_root(), range(32)))
    assert len(roots) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "event"),
    [
        (
            "codex",
            {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}},
        ),
        ("codex", {"type": "error", "message": "You've hit your usage limit."}),
        (
            "opencode",
            {"type": "error", "error": {"data": {"message": "You've hit your usage limit."}}},
        ),
    ],
)
async def test_cli_failure_keeps_the_cli_reason(
    kind: Literal["codex", "opencode"], event: dict[str, object]
) -> None:
    """#1345: a CLI's failure event says why; the error keeps it for the owner and the log."""

    async def fake_runner(call: Invocation) -> CompletedRun:
        return _streamed(call, json.dumps(event).encode())

    agent = CliAgent(
        kind,
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=fake_runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    with pytest.raises(ProviderUnavailableError) as raised:
        await agent.ask(_request())
    assert raised.value.reason == "You've hit your usage limit."


@pytest.mark.anyio
async def test_cli_failure_reason_is_redacted_and_bounded() -> None:
    """#1345: a provider error may echo a credential; the reason never carries one."""
    # Assembled at run time, so no credential-shaped literal sits in the source (gitleaks).
    fake_key = "-".join(("sk", "live", "1234567890abcdef"))
    message = f"401 Unauthorized: Bearer abc.def api_key={fake_key} " + "x " * 400

    async def fake_runner(call: Invocation) -> CompletedRun:
        line = {"type": "turn.failed", "error": {"message": message}}
        return _streamed(call, json.dumps(line).encode())

    agent = CliAgent(
        "codex",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=fake_runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    with pytest.raises(ProviderUnavailableError) as raised:
        await agent.ask(_request())
    reason = raised.value.reason
    assert reason is not None
    assert "abc.def" not in reason
    assert "sk-live" not in reason
    assert reason.startswith("401 Unauthorized: Bearer [redacted] api_key=[redacted]")
    assert len(reason) <= MAX_REASON_CHARS
    assert "sk-live" not in str(raised.value)


@pytest.mark.anyio
async def test_cli_nonzero_exit_reason_is_its_last_stderr_line() -> None:
    """#1345: a CLI that exits without a failure event explains itself on stderr."""

    async def fake_runner(call: Invocation) -> CompletedRun:
        return CompletedRun(1, b"", b"warming up\nError: not logged in\n\n")

    agent = CliAgent(
        "codex",
        clock=lambda: datetime.now(UTC),
        hidden=(),
        run=fake_runner,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
    )
    with pytest.raises(ProviderUnavailableError) as raised:
        await agent.ask(_request())
    assert raised.value.reason == "Error: not logged in"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"api_key":"abc123"}', '{"api_key":[redacted]}'),
        ('SECRET="hunter2" ok', "SECRET=[redacted] ok"),
        ("token='abc123'", "token=[redacted]"),
        ("GITHUB_TOKEN=short1 x", "GITHUB_TOKEN=[redacted] x"),
        ("password: hunter2, next", "password: [redacted], next"),
        ("GET /v1?key=abc123 failed", "GET /v1?key=[redacted] failed"),
        ('{"key":"abc123"}', '{"key":[redacted]}'),
        ("access_key=AKIAEXAMPLE1 x", "access_key=[redacted] x"),
        ("x-api-key: abc", "x-api-key: [redacted]"),
        ("input_tokens=13750 max_tokens: 5", "input_tokens=13750 max_tokens: 5"),
    ],
)
def test_reason_redacts_quoted_and_prefixed_credentials(text: str, expected: str) -> None:
    """#1345 review F1, F4: quoted, JSON-style, prefixed and any *key pairs are redacted."""
    assert safe_reason(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("\x1b[31mError:\x1b[0m not logged in", "Error: not logged in"),
        ("\x1b]0;codex\x07usage limit reached", "usage limit reached"),
        ("\x1b]8;;https://example.com\x1b\\docs\x1b]8;;\x1b\\ here", "docs here"),
        ("bad\x00\x08 model\x7f\x9b", "bad model"),
        ("\x1b[0m", None),
        ("\x1b[2K\r\x1b[1A", None),
    ],
)
def test_reason_strips_terminal_escapes_and_controls(text: str, expected: str | None) -> None:
    """#1353: colours, titles, links and control characters never reach the owner."""
    assert safe_reason(text) == expected


def test_reason_skips_a_stderr_line_that_is_only_escapes() -> None:
    """#1353: a trailing colour reset is not the reason; the line above it is."""
    assert stderr_reason(b"Error: not logged in\n\x1b[0m\n") == "Error: not logged in"


@pytest.mark.parametrize("scheme", ["token", "Digest", "Bearer", "Basic", "AWS4-HMAC-SHA256"])
def test_reason_redacts_any_authorization_scheme(scheme: str) -> None:
    """#1355: the value of every Authorization scheme is redacted; the scheme is kept."""
    secret = "abc" + "123" + "def"  # built at run time: no credential literal in the source
    for text in (
        f"Authorization: {scheme} {secret} rejected",
        f'{{"Authorization": "{scheme} {secret}"}}',
        f"proxy-authorization={scheme} {secret}",
    ):
        reason = safe_reason(text)
        assert reason is not None
        assert secret not in reason, text


def test_reason_redacts_a_schemeless_authorization_value() -> None:
    """#1355: a header carrying a bare value loses the value too."""
    secret = "abc" + "123"
    assert safe_reason(f"Authorization: {secret}") == "Authorization: [redacted]"
    assert safe_reason(f"Authorization: token {secret}") == "Authorization: token [redacted]"


def test_reason_scans_a_huge_unbroken_run_quickly() -> None:
    """#1345 review F5: a long token-like run neither stalls redaction nor reaches the owner."""
    started = time.monotonic()
    reason = safe_reason("a" * 200_000 + "=x")
    assert time.monotonic() - started < 1.0
    assert reason == "[redacted]"


def test_reason_redacts_every_parameter_of_an_authorization_header() -> None:
    """#1362: a multi-parameter scheme loses every value, not just the first token."""
    # Built at run time: no credential-shaped literal in the source (gitleaks).
    consumer, signature = "a" + "1", "b+c" + "/d="
    key_id, sig = "k" + "9", "s" + "8"
    for text, secrets in (
        (
            f'Authorization: OAuth oauth_consumer_key="{consumer}", '
            f'oauth_signature="{signature}" input_tokens=13750',
            (consumer, signature),
        ),
        (f'Authorization: Signature keyId="{key_id}",signature="{sig}"', (key_id, sig)),
        (f"Authorization: Digest username=u, response={sig}", ("username=u", sig)),
    ):
        reason = safe_reason(text)
        assert reason is not None
        for secret in secrets:
            assert secret not in reason, (text, reason)
    assert safe_reason(f'Authorization: Signature keyId="{key_id}",signature="{sig}"') == (
        "Authorization: Signature [redacted]"
    )


def test_reason_authorization_redaction_stops_at_the_header_value_end() -> None:
    """#1362: the line, an enclosing quote or the next header ends the redacted value."""
    sig = "s" + "8"
    assert (
        safe_reason(f"Authorization: Digest response={sig}\ninput_tokens=13750")
        == "Authorization: Digest [redacted] input_tokens=13750"
    )
    assert (
        safe_reason(f"Authorization: Digest response={sig} Content-Type: text/plain")
        == "Authorization: Digest [redacted] Content-Type: text/plain"
    )
    assert (
        safe_reason(f'{{"msg": "Authorization: Digest response={sig}", "input_tokens": 13750}}')
        == '{"msg": "Authorization: Digest [redacted]", "input_tokens": 13750}'
    )


def test_reason_redacts_a_schemeless_authorization_value_with_spaces() -> None:
    """#1362: a value with spaces and no known scheme keeps no word of it."""
    first, second = "abc" + "123", "def" + "456"
    assert safe_reason(f"Authorization: {first} {second}") == "Authorization: [redacted]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("\x1b]0;t\x9cError: x", "Error: x"),
        ("\x1bcError: x", "Error: x"),
        ("\x1b7Error:\x1b8 x", "Error: x"),
        ("\x1b=\x1b>Error: x", "Error: x"),
        ("\x1b(BError: x", "Error: x"),
    ],
)
def test_reason_strips_c1_terminated_osc_and_two_byte_escapes(text: str, expected: str) -> None:
    """#1363: an OSC ended by C1 ST and Fp/Fs/nF escapes leave nothing behind."""
    assert safe_reason(text) == expected
