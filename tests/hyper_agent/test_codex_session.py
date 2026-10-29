"""Codex Core asks in one resumed session per partition (#1199); no real model requests."""

import asyncio
import json
import logging
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.common.space import ASK_SPACE
from ppma.hyper_agent.adapters.agents import _codex_session, cli_agents
from ppma.hyper_agent.adapters.agents._codex_session import (
    BUSY,
    NEW_ASK,
    NO_SESSION,
    RESUMED,
    CodexSession,
    SessionPolicy,
    SessionStore,
    resumed_turn,
    sections,
    session_key,
)
from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun, Invocation
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent
from ppma.hyper_agent.ports import (
    AskBudget,
    AskRequest,
    Attachment,
    ContextBlock,
    TextShape,
    Usage,
)
from ppma.hyper_agent.ports.errors import BudgetExhaustedError, ProviderUnavailableError

BASE = "[\n" + ",\n".join(f'{{"id": "e{i}", "text": "entry {i}"}}' for i in range(400)) + "\n]"
"""A surface base: long enough that a few new lines are a small part of the prompt."""


def _surface(*log: str) -> str:
    """The stable layout's shape: the base, then a changes list that only grows (#1056)."""
    if not log:
        return BASE
    return BASE + "\n--- changes since ---\n[\n" + ",\n".join(log) + "\n]"


def _request(
    surface: str = BASE,
    *,
    task: str = "ingest.jurisdiction",
    now: str = "2026-10-22T12:00:00+00:00",
    labels: frozenset[str] | None = frozenset({"general"}),
) -> AskRequest:
    return AskRequest(
        task=task,
        instructions="PPMA instructions",
        question="Which verb applies?",
        shape=TextShape(),
        context=(
            ContextBlock("SURFACE_EXTERNAL", surface),
            ContextBlock("NOW", json.dumps({"time": now})),
        ),
        budget=AskBudget(max_seconds=30, effort="low"),
        sensitivity=labels,
    )


class FakeCodex:
    """A codex CLI stand-in: one thread per non-resumed run, running usage totals per thread.

    Every run reports ``input`` tokens of 1 per 4 characters of its stdin plus the thread's
    history, cached except for the new text, as Codex's running totals do."""

    def __init__(self) -> None:
        self.calls: list[Invocation] = []
        self.threads: dict[str, list[int]] = {}
        self.fail_next = False
        self.fail_after_start = False
        self.compact_next = False
        self.unreported_next = False
        self.on_compact: Callable[[], None] | None = None
        self.thread_ids: list[str] = []

    async def __call__(self, call: Invocation) -> CompletedRun:
        self.calls.append(call)
        if self.fail_next:
            self.fail_next = False
            return CompletedRun(1, b"", b"")
        argv = list(call.argv)
        new = len(call.stdin) // 4
        if "resume" in argv:
            thread = argv[argv.index("resume") + 1]
            totals = self.threads[thread]
            history = totals[3]
            if self.compact_next:  # codex summarised the session before this turn
                self.compact_next = False
                history = 10
                if self.on_compact is not None:
                    self.on_compact()
            turn_input, turn_cached = history + new, history
        else:
            thread = (
                self.thread_ids.pop(0) if self.thread_ids else f"thread-{len(self.threads) + 1}"
            )
            totals = self.threads[thread] = [0, 0, 0, 0]
            turn_input, turn_cached = new, 0
        totals[0] += turn_input
        totals[1] += turn_cached
        totals[2] += 3
        totals[3] = turn_input + 3
        events = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}},
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": totals[0],
                    "cached_input_tokens": totals[1],
                    "output_tokens": totals[2],
                },
            },
        ]
        if "--ephemeral" not in argv and "resume" not in argv:
            events.insert(0, {"type": "thread.started", "thread_id": thread})
        if self.unreported_next:  # a usage frame with no input count
            self.unreported_next = False
            events[-1]["usage"] = {"output_tokens": totals[2]}
        assert call.stdout_line is not None
        if self.fail_after_start:
            self.fail_after_start = False
            call.stdout_line(json.dumps(events[0]).encode())
            return CompletedRun(1, b"", b"")
        for event in events:
            call.stdout_line(json.dumps(event).encode())
        return CompletedRun(0, b"", b"")

    def argv(self, index: int) -> Sequence[str]:
        return self.calls[index].argv

    def stdin(self, index: int) -> str:
        return self.calls[index].stdin.decode()


def _agent(
    codex: FakeCodex, tmp_path: Path, *, session: bool = True, policy: SessionPolicy | None = None
) -> CliAgent:
    return CliAgent(
        "codex",
        clock=lambda: datetime.now(UTC),
        hidden=(tmp_path / "hidden",),
        run=codex,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path / "work",
        session=session,
        session_policy=policy,
    )


@pytest.fixture(autouse=True)
def _space() -> Iterator[None]:
    token = ASK_SPACE.set("me")
    yield
    ASK_SPACE.reset(token)


@pytest.fixture(autouse=True)
def codex_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


def _rollout(home: Path, thread: str) -> Path:
    path = home / "sessions" / "2026" / "10" / "22" / f"rollout-2026-10-22T12-00-00-{thread}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n")
    return path


def test_an_unchanged_block_is_named_and_a_grown_one_sends_only_its_new_lines() -> None:
    before = _request(_surface('{"id": "e1", "text": "changed"}'))
    after = _request(
        _surface('{"id": "e1", "text": "changed"}', '{"id": "e2", "text": "new"}'),
        now="2026-10-22T12:05:00+00:00",
    )
    turn = resumed_turn(after, sections(before))
    assert turn.text.startswith(NEW_ASK)
    assert "### INSTRUCTIONS: unchanged" in turn.text
    # The changes list's closing bracket and last comma moved: two lines are rewritten.
    assert (
        "### SURFACE_EXTERNAL (continues: the previous version without its last 2 lines, "
        "then these lines)\n" in turn.text
    )
    assert '{"id": "e2", "text": "new"}\n]' in turn.text
    assert '"entry 3"' not in turn.text  # the base is not sent again
    assert '### NOW\n{"time": "2026-10-22T12:05:00+00:00"}' in turn.text
    assert turn.text.endswith("Answer in plain text.")
    assert turn.new_chars < len(BASE) // 4


def test_a_rewritten_block_is_sent_whole_and_a_missing_one_is_left_out() -> None:
    before = _request()
    after = replace(
        _request("[]"), context=(ContextBlock("SURFACE_EXTERNAL", "[]"),), question="Other?"
    )
    turn = resumed_turn(after, sections(before))
    assert "### SURFACE_EXTERNAL\n[]" in turn.text
    assert "### NOW: not part of this ask" in turn.text
    assert "### QUESTION\nOther?" in turn.text


def test_a_session_charges_each_turn_only_its_own_tokens() -> None:
    session = CodexSession("t", {}, base_tokens=100, last_tokens=100, used_at=0.0)
    first = session.charge(Usage(input_tokens=100, output_tokens=3, cache_read_tokens=10))
    second = session.charge(Usage(input_tokens=230, output_tokens=7, cache_read_tokens=120))
    assert (first.input_tokens, first.cache_read_tokens, first.output_tokens) == (100, 10, 3)
    assert (second.input_tokens, second.cache_read_tokens, second.output_tokens) == (130, 110, 4)
    assert session.last_tokens == 130
    unknown = session.charge(Usage(input_tokens=300, output_tokens=8, cache_read_tokens=None))
    assert unknown.cache_read_tokens is None


@pytest.mark.anyio
async def test_the_next_ask_of_a_task_resumes_its_session_with_only_the_changes(
    tmp_path: Path,
) -> None:
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    first = await agent.ask(_request(_surface('{"id": "e1", "text": "a"}')))
    assert "--ephemeral" not in codex.argv(0)
    assert "resume" not in codex.argv(0)
    assert "PPMA instructions" in codex.stdin(0)
    assert '"entry 3"' in codex.stdin(0)

    second = await agent.ask(
        _request(_surface('{"id": "e1", "text": "a"}', '{"id": "e2", "text": "b"}'))
    )
    argv = list(codex.argv(1))
    assert argv[argv.index("resume") + 1] == "thread-1"
    assert argv[-1] == "-"
    assert "--ephemeral" not in argv
    assert "--sandbox" in argv
    assert argv[argv.index("--disable") + 1] == "plugins"
    assert codex.stdin(1).startswith(NEW_ASK)
    assert '"entry 3"' not in codex.stdin(1)
    assert '{"id": "e2", "text": "b"}' in codex.stdin(1)
    # Each ask is charged its own turn, not Codex's running totals.
    assert first.usage.input_tokens == len(codex.calls[0].stdin) // 4
    turn_tokens = second.usage.input_tokens
    assert second.usage.cache_read_tokens == turn_tokens - len(codex.calls[1].stdin) // 4
    assert second.usage.cache_read_tokens > 0.8 * turn_tokens


@pytest.mark.anyio
async def test_tasks_and_sensitivity_labels_never_share_a_session(tmp_path: Path) -> None:
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    await agent.ask(_request(task="command.decide"))
    await agent.ask(_request(labels=frozenset({"general", "health"})))
    await agent.ask(_request())
    assert ["resume" in call.argv for call in codex.calls] == [False, False, False, True]


def test_a_session_key_names_the_sections_the_ask_renders() -> None:
    """The signature is section names, not content: the shapes are what a session remembers."""
    full = session_key("me", Path("/work"), None, _request(task="command.decide"))
    menu = session_key("me", Path("/work"), None, _menu_request(task="command.decide"))
    assert full.representation == ("INSTRUCTIONS", "NOW", "SURFACE_EXTERNAL")
    assert menu.representation == (
        "INSTRUCTIONS",
        "NOW",
        "SURFACE_DETAILS_EXTERNAL",
        "SURFACE_MENU_EXTERNAL",
    )
    assert full != menu


@pytest.mark.anyio
async def test_a_menu_ask_after_a_full_surface_ask_starts_its_own_session(tmp_path: Path) -> None:
    """§8.2: the first menu ask must not be handed the full surface's history (#1979)."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    full = await agent.ask(_request(task="command.decide"))
    menu = await agent.ask(_menu_request(task="command.decide"))
    assert "resume" not in codex.argv(1)
    assert "PPMA instructions" in codex.stdin(1)
    # The new session carries no stale full surface: not one line of the base it replaced.
    assert BASE not in codex.stdin(1)
    # It pays for the menu, not for what it replaced: no history is charged back.
    assert menu.usage.cache_read_tokens == 0
    assert menu.usage.input_tokens == len(codex.calls[1].stdin) // 4
    assert menu.usage.input_tokens < full.usage.input_tokens // 10
    # Representations hold their own slots, so neither ask takes the other's warm cwd (#1402).
    assert codex.calls[0].cwd != codex.calls[1].cwd


@pytest.mark.anyio
async def test_a_representation_that_stays_the_same_keeps_its_session(tmp_path: Path) -> None:
    """§8.2: a compatible menu version is reused, not cold-started on every ask."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request(task="command.decide"))
    await agent.ask(_menu_request(task="command.decide"))
    await agent.ask(_menu_request(task="command.decide", now="2026-10-22T12:01:00+00:00"))
    assert ["resume" in call.argv for call in codex.calls] == [False, False, True]


@pytest.mark.anyio
async def test_each_representation_keeps_its_own_session_rather_than_the_latest(
    tmp_path: Path,
) -> None:
    """Full, menu, full, menu: each leg resumes the session of its own representation.

    ID15's "switch back to the old view and re-open the menu": the menu re-opened after the
    rollback is the menu session that was kept, and not the full one it came after."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request(task="command.decide"))
    await agent.ask(_menu_request(task="command.decide"))
    await agent.ask(_request(task="command.decide", now="2026-10-22T12:02:00+00:00"))
    await agent.ask(_menu_request(task="command.decide", now="2026-10-22T12:03:00+00:00"))
    assert "resume" not in codex.argv(1)  # the menu opens a session of its own
    rollback, reopened = codex.argv(2), codex.argv(3)
    assert rollback[rollback.index("resume") + 1] == "thread-1"  # back to the full session
    assert reopened[reopened.index("resume") + 1] == "thread-2"  # and the menu's, re-opened


@pytest.mark.anyio
async def test_a_surface_flush_starts_a_new_session_and_deletes_the_old_one(
    tmp_path: Path, codex_home: Path
) -> None:
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    old = _rollout(codex_home, "thread-1")
    rebased = BASE.replace("entry", "rebased entry")
    await agent.ask(_request(rebased))
    assert "resume" not in codex.argv(1)
    assert "PPMA instructions" in codex.stdin(1)
    assert not old.exists()
    await agent.ask(_request(rebased))
    argv = list(codex.argv(2))
    assert argv[argv.index("resume") + 1] == "thread-2"


@pytest.mark.anyio
async def test_a_failed_resumed_turn_retires_the_session(tmp_path: Path, codex_home: Path) -> None:
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    old = _rollout(codex_home, "thread-1")
    codex.fail_next = True
    with pytest.raises(ProviderUnavailableError):
        await agent.ask(_request())
    assert not old.exists()
    await agent.ask(_request())
    assert "resume" not in codex.argv(2)


@pytest.mark.anyio
async def test_an_idle_or_grown_session_is_not_resumed(tmp_path: Path) -> None:
    codex = FakeCodex()
    idle = _agent(codex, tmp_path, policy=SessionPolicy(idle_seconds=0.0))
    await idle.ask(_request())
    await idle.ask(_request())
    assert "resume" not in codex.argv(1)

    codex = FakeCodex()
    short = _agent(codex, tmp_path, policy=SessionPolicy(max_turns=2))
    for _ in range(3):
        await short.ask(_request())
    assert ["resume" in call.argv for call in codex.calls] == [False, True, False]

    codex = FakeCodex()
    tight = _agent(codex, tmp_path, policy=SessionPolicy(growth_ratio=0.0))
    for _ in range(3):
        await tight.ask(_request())
    # The first resumed turn already carries the whole history: past a zero growth bound.
    assert ["resume" in call.argv for call in codex.calls] == [False, True, False]


@pytest.mark.anyio
async def test_fresh_mode_attachments_and_missions_stay_ephemeral(tmp_path: Path) -> None:
    codex = FakeCodex()
    fresh = _agent(codex, tmp_path, session=False)
    await fresh.ask(_request())
    await fresh.ask(_request())
    assert all("--ephemeral" in call.argv for call in codex.calls)

    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    picture = Attachment(name="note.txt", mime_type="text/plain", data=b"hello")
    await agent.ask(replace(_request(), attachments=(picture,)))
    assert "--ephemeral" in codex.argv(0)

    mission = CliAgent(
        "codex",
        clock=lambda: datetime.now(UTC),
        hidden=(tmp_path / "hidden",),
        run=codex,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        cwd=tmp_path,
        workspace=True,
        session=True,
    )
    await mission.ask(_request())
    assert "--ephemeral" in codex.argv(1)


def test_forgetting_a_session_deletes_only_its_rollout(codex_home: Path) -> None:
    mine = _rollout(codex_home, "thread-a")
    other = _rollout(codex_home, "thread-b")
    _codex_session.opened("thread-a")
    _codex_session.forget("thread-a")
    assert not mine.exists()
    assert other.exists()
    _codex_session.forget("*")  # a pattern is never a session id
    assert other.exists()


@pytest.mark.anyio
async def test_spaces_never_share_a_session_and_an_unknown_space_uses_none(
    tmp_path: Path,
) -> None:
    """Review F1: the partition names the space; outside a handled trigger there is none."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    other = ASK_SPACE.set("another")
    try:
        await agent.ask(_request())
    finally:
        ASK_SPACE.reset(other)
    await agent.ask(_request())
    assert ["resume" in call.argv for call in codex.calls] == [False, False, True]
    third = list(codex.argv(2))
    assert third[third.index("resume") + 1] == "thread-1"

    unknown = ASK_SPACE.set(None)
    try:
        await agent.ask(_request())
    finally:
        ASK_SPACE.reset(unknown)
    assert "--ephemeral" in codex.argv(3)


@pytest.mark.anyio
async def test_a_failed_first_turn_deletes_the_session_codex_named(
    tmp_path: Path, codex_home: Path
) -> None:
    """Review F2: the id is noted when codex names it, so a turn failing later is cleaned."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    rollout = _rollout(codex_home, "thread-1")
    codex.fail_after_start = True
    with pytest.raises(ProviderUnavailableError):
        await agent.ask(_request())
    assert not rollout.exists()
    assert len(agent._sessions or ()) == 0


@pytest.mark.anyio
async def test_a_session_id_with_glob_characters_is_never_used(
    tmp_path: Path, codex_home: Path
) -> None:
    """Review F3: an id that is not a plain session id opens no session and deletes nothing."""
    codex = FakeCodex()
    codex.thread_ids = ["?"]
    agent = _agent(codex, tmp_path)
    owners = _rollout(codex_home, "a")
    await agent.ask(_request())
    _codex_session.forget("?")
    _codex_session.forget("[a]")
    assert owners.exists()
    await agent.ask(_request())
    assert "resume" not in codex.argv(1)


@pytest.mark.anyio
async def test_a_replaced_agent_retires_its_sessions_and_any_returned_later(
    tmp_path: Path, codex_home: Path
) -> None:
    """Review F4: retiring the store deletes its sessions, and a session an in-flight ask
    hands back afterwards is deleted instead of kept."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    first = _rollout(codex_home, "thread-1")
    agent.retire_sessions()
    assert not first.exists()
    late = _rollout(codex_home, "thread-2")
    await agent.ask(_request())
    assert not late.exists()
    assert len(agent._sessions or ()) == 0


def _models(home: Path, *, model: str = "gpt-6-luna", window: int = 872000) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(f'model = "{model}"\n')
    listed = {"models": [{"slug": model, "context_window": 272000, "max_context_window": window}]}
    (home / "models_cache.json").write_text(json.dumps(listed))


def test_a_models_largest_window_comes_from_codexs_own_list(codex_home: Path) -> None:
    assert _codex_session.max_context_window("gpt-6-luna") is None  # no list: Codex defaults
    _models(codex_home)
    assert _codex_session.max_context_window("gpt-6-luna") == 872000
    assert _codex_session.max_context_window(None) == 872000  # the configured model
    assert _codex_session.max_context_window("other") is None
    (codex_home / "models_cache.json").write_text("{not json")
    assert _codex_session.max_context_window("gpt-6-luna") is None


@pytest.mark.anyio
async def test_a_session_runs_with_the_largest_window_and_no_compaction_below_it(
    tmp_path: Path, codex_home: Path
) -> None:
    """#1199: codex compacted a 390k-token session at its default 272k window; a session runs
    with the model's largest window instead, and an ephemeral ask keeps Codex's defaults."""
    _models(codex_home)
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    await agent.ask(_request())
    for index in (0, 1):
        argv = list(codex.argv(index))
        assert "model_context_window=872000" in argv
        assert "model_auto_compact_token_limit=872000" in argv
    fresh = _agent(FakeCodex(), tmp_path, session=False)
    assert "model_context_window=872000" not in fresh._argv(_request())


@pytest.mark.anyio
async def test_a_compacted_session_is_retired_and_the_ask_answered_fresh(
    tmp_path: Path, codex_home: Path
) -> None:
    """#1199: a resumed turn whose input shrank rested on a summary of the session, so its
    answer is not used: the session retires and the ask runs again in a fresh one."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    old = _rollout(codex_home, "thread-1")
    codex.compact_next = True
    answer = await agent.ask(_request())
    assert ["resume" in call.argv for call in codex.calls] == [False, True, False]
    assert not old.exists()
    assert answer.calls == 2
    compacted = len(codex.calls[1].stdin) // 4 + 10
    assert answer.usage.input_tokens == compacted + len(codex.calls[2].stdin) // 4
    await agent.ask(_request())
    third = list(codex.argv(3))
    assert third[third.index("resume") + 1] == "thread-2"


@pytest.mark.anyio
async def test_an_unknown_window_is_looked_up_again(tmp_path: Path, codex_home: Path) -> None:
    """Review F1: codex may write its model list after the first ask; only a found window is
    kept, so a later session gets it."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    assert "model_context_window=872000" not in codex.argv(0)
    _models(codex_home)
    await agent.ask(_request(task="command.decide"))
    assert "model_context_window=872000" in codex.argv(1)


def test_a_blank_model_reads_the_configured_one(codex_home: Path) -> None:
    """Review F4: ``--model`` is left out for a blank model, so the window is config.toml's."""
    _models(codex_home)
    assert _codex_session.max_context_window("") == 872000
    (codex_home / "config.toml").write_text('model = "  "\n')
    assert _codex_session.max_context_window("") is None


@pytest.mark.anyio
async def test_an_unreported_input_count_is_not_a_compaction(tmp_path: Path) -> None:
    """Review F2, F5: a resumed turn with no input count keeps its answer and is not taken for a
    compaction; the session retires, since its running totals can no longer be followed, and
    the asks after it run in a new session with correct per-turn usage."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    codex.unreported_next = True
    kept = await agent.ask(_request())
    assert kept.text == "OK"
    assert kept.usage.output_tokens == 3  # this turn's share, not the session's running total
    answers = [await agent.ask(_request()) for _ in range(3)]
    assert ["resume" in call.argv for call in codex.calls] == [False, True, False, True, True]
    assert len(codex.calls) == 5  # no ask was answered twice
    for answer, call in zip(answers[1:], codex.calls[3:], strict=True):
        assert answer.usage.cache_read_tokens is not None
        assert answer.usage.input_tokens - answer.usage.cache_read_tokens == len(call.stdin) // 4


@pytest.mark.anyio
async def test_a_compaction_with_no_time_left_keeps_its_answer(
    tmp_path: Path, codex_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Review F3: with the ask's time spent, the compacted turn's answer stands rather than a
    failure; the session still retires. No fresh start is logged for it (#1381 F1)."""
    caplog.set_level(logging.INFO, logger=cli_agents.__name__)
    now = [datetime(2026, 10, 22, 12, tzinfo=UTC)]
    codex = FakeCodex()
    agent = CliAgent(
        "codex",
        clock=lambda: now[0],
        hidden=(tmp_path / "hidden",),
        run=codex,
        sandbox=lambda argv, hidden, *, environ: tuple(argv),
        workdir_root=tmp_path / "work",
        session=True,
    )
    request = replace(_request(), deadline=now[0] + timedelta(seconds=20))
    await agent.ask(request)
    old = _rollout(codex_home, "thread-1")
    codex.compact_next = True

    def spend() -> None:
        now[0] += timedelta(seconds=30)

    codex.on_compact = spend
    answer = await agent.ask(request)
    assert answer.text == "OK"
    assert ["resume" in call.argv for call in codex.calls] == [False, True]
    assert not old.exists()
    assert len(agent._sessions or ()) == 0
    assert [why for _, _, why in _starts(caplog)] == ["none", "resumed"]


@pytest.mark.anyio
async def test_a_fresh_turn_without_an_input_count_opens_no_session(
    tmp_path: Path, codex_home: Path
) -> None:
    """Review F7: a session whose first size is unknown is not kept."""
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    rollout = _rollout(codex_home, "thread-1")
    codex.unreported_next = True
    await agent.ask(_request())
    assert not rollout.exists()
    await agent.ask(_request())
    assert ["resume" in call.argv for call in codex.calls] == [False, False]


def test_a_prompt_is_split_at_line_ends_and_joins_back() -> None:
    text = "".join(f"line {i:03d}\n" for i in range(50)) + "x" * 25
    parts = _codex_session.split_prompt(text, 30)
    assert "".join(parts) == text
    assert all(len(part) <= 30 for part in parts)
    assert all(part.endswith("\n") for part in parts[:-2])  # whole lines, until the long one
    assert _codex_session.split_prompt("short") == ["short"]


@pytest.mark.anyio
async def test_a_prompt_over_codexs_limit_is_refused_as_the_requests_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1261: codex refuses a turn over 1,048,576 characters; outside a session the ask fails as
    a request error naming the limit, before any run, never as an engine outage."""
    monkeypatch.setattr(cli_agents, "MAX_INPUT_CHARS", 2000)
    codex = FakeCodex()
    agent = _agent(codex, tmp_path, session=False)
    with pytest.raises(BudgetExhaustedError, match="at most 2,000"):
        await agent.ask(_request())
    assert codex.calls == []


@pytest.mark.anyio
async def test_a_session_sends_a_prompt_over_the_limit_as_parts_then_resumes_small(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1261: a fresh session's over-long prompt goes as parts under the limit, the last one
    carrying the question; the next ask resumes with only what changed."""
    monkeypatch.setattr(cli_agents, "MAX_INPUT_CHARS", 6000)
    monkeypatch.setattr(_codex_session, "PART_CHARS", 5000)
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    answer = await agent.ask(_request())
    count = len(codex.calls)
    assert count >= 3
    assert "resume" not in codex.argv(0)
    assert all("resume" in codex.argv(i) for i in range(1, count))
    assert all(len(call.stdin.decode()) <= 6000 for call in codex.calls)
    assert codex.stdin(0).startswith(f"### PART 1 OF {count}\n")
    assert "reply with exactly OK" in codex.stdin(0)
    assert codex.stdin(count - 1).startswith(f"### PART {count} OF {count}\n")
    assert "### QUESTION\nWhich verb applies?" in codex.stdin(count - 1)
    assert answer.calls == count
    assert answer.usage.input_tokens == codex.threads["thread-1"][0]  # every part, once

    await agent.ask(_request(now="2026-10-22T12:05:00+00:00"))
    assert "resume" in codex.argv(count)
    assert codex.stdin(count).startswith(_codex_session.NEW_ASK)
    assert len(codex.calls) == count + 1


class _SplitAt(FakeCodex):
    """A fake that flags the run with index ``at`` (from 0): no input count, or compacted."""

    def __init__(self, at: int, *, compact: bool) -> None:
        super().__init__()
        self.at = at
        self.compact = compact

    async def __call__(self, call: Invocation) -> CompletedRun:
        if len(self.calls) == self.at:
            if self.compact:
                self.compact_next = True
            else:
                self.unreported_next = True
        return await super().__call__(call)


@pytest.mark.anyio
@pytest.mark.parametrize("compact", [False, True])
async def test_a_split_keeps_its_answer_but_not_a_session_it_cannot_follow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codex_home: Path, compact: bool
) -> None:
    """#1261 review F1, F2: a part with no input count, or one whose input shrank (codex
    compacted between the parts), keeps the ask's answer; the session is not kept, so the next
    ask starts fresh instead of resuming from a summary or unknown totals."""
    monkeypatch.setattr(cli_agents, "MAX_INPUT_CHARS", 6000)
    monkeypatch.setattr(_codex_session, "PART_CHARS", 5000)
    codex = _SplitAt(1, compact=compact)
    agent = _agent(codex, tmp_path)
    rollout = _rollout(codex_home, "thread-1")
    answer = await agent.ask(_request())
    parts = len(codex.calls)
    assert answer.text == "OK"
    assert answer.calls == parts
    assert answer.usage.output_tokens == 3 * parts  # each part's own output, once
    # Codex's running input total, once, however many parts came after the flagged one (F3).
    assert answer.usage.input_tokens == codex.threads["thread-1"][0]
    assert not rollout.exists()
    assert len(agent._sessions or ()) == 0
    await agent.ask(_request())
    assert "resume" not in codex.argv(parts)


def test_a_compaction_followed_by_a_large_turn_is_still_caught() -> None:
    """#1261 review F2: 300k-token session, ~1M-character next part. Kept whole, it holds
    ~550k; compacted to ~110k first, it holds ~360k: more than before, yet a compaction."""
    part = "x" * 1_000_000
    assert _codex_session.compacted(360_000, 300_000, part)
    assert not _codex_session.compacted(550_000, 300_000, part)
    assert not _codex_session.compacted(300_400, 300_000, "small change")
    assert _codex_session.compacted(110_000, 300_000, "small change")


@pytest.mark.anyio
async def test_a_split_without_a_session_is_the_requests_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1261 review F4: with no session to send the parts in, the over-long prompt fails as a
    request error naming the limit, never as an engine outage."""
    monkeypatch.setattr(cli_agents, "MAX_INPUT_CHARS", 6000)
    monkeypatch.setattr(_codex_session, "PART_CHARS", 5000)
    codex = FakeCodex()
    codex.thread_ids = ["?"]  # not a usable session id
    agent = _agent(codex, tmp_path)
    with pytest.raises(BudgetExhaustedError, match="named no session"):
        await agent.ask(_request())
    assert len(codex.calls) == 1


def _starts(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, str]]:
    """``(task, start, reason)`` of every ``codex session`` log line, in order (#1380)."""
    found = []
    for message in caplog.messages:
        if message.startswith("codex session "):
            fields = dict(part.split("=", 1) for part in message.split()[2:])
            found.append((fields["task"], fields["start"], fields["reason"]))
    return found


@pytest.mark.anyio
async def test_every_ask_logs_whether_it_resumed_and_why_not(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#1380: each restart is attributed to the rule that caused it."""
    caplog.set_level(logging.INFO, logger=cli_agents.__name__)
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    await agent.ask(_request(_surface('{"id": "e1", "text": "a"}')))
    await agent.ask(_request(BASE.replace("entry", "rebased entry")))
    codex.compact_next = True
    await agent.ask(_request(BASE.replace("entry", "rebased entry")))
    j = "ingest.jurisdiction"
    assert _starts(caplog) == [
        (j, "fresh", "none"),
        (j, "resume", "resumed"),
        (j, "fresh", "delta"),
        (j, "resume", "resumed"),
        (j, "fresh", "compacted"),
    ]
    assert "entry" not in caplog.text, "names only, never prompt text"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("policy", "reason"),
    [
        (SessionPolicy(idle_seconds=0.0), "idle"),
        (SessionPolicy(max_turns=1), "max_turns"),
        (SessionPolicy(growth_ratio=0.0), "growth"),
    ],
)
async def test_an_expired_session_logs_its_expiry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, policy: SessionPolicy, reason: str
) -> None:
    caplog.set_level(logging.INFO, logger=cli_agents.__name__)
    codex = FakeCodex()
    agent = _agent(codex, tmp_path, policy=policy)
    for _ in range(3):
        await agent.ask(_request())
    starts = [(start, why) for _, start, why in _starts(caplog)]
    assert starts[0] == ("fresh", "none")
    assert ("fresh", reason) in starts[1:]


@pytest.mark.anyio
async def test_a_turn_too_long_for_codex_logs_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A resumed turn whose new lines are a small share of the prompt but over one turn's limit
    starts fresh (split) and says so."""
    caplog.set_level(logging.INFO, logger=cli_agents.__name__)
    monkeypatch.setattr(cli_agents, "MAX_INPUT_CHARS", 6000)
    monkeypatch.setattr(_codex_session, "PART_CHARS", 5000)
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    tail = [f'{{"id": "n{i}", "text": "new {i}"}}' for i in range(250)]
    await agent.ask(_request(_surface(*tail)))
    assert [why for _, _, why in _starts(caplog)] == ["none", "too_large"]


def test_a_partition_another_ask_holds_is_busy_until_released(tmp_path: Path) -> None:
    """#1380: a concurrent ask of the same partition starts fresh because the session is out."""
    store = SessionStore()
    key = session_key("me", tmp_path, None, _request())
    session = CodexSession(thread_id="t1", shown={}, base_tokens=10, last_tokens=10, used_at=0.0)
    store.keep(key, session)

    first = store.take(key, 1.0)
    second = store.take(key, 1.0)
    assert first == (session, RESUMED)
    assert second == (None, BUSY)
    store.release(key)
    store.keep(key, session)
    store.release(key)
    assert store.take(key, 1.0) == (session, RESUMED)
    store.release(key)
    assert store.take(key, 1.0) == (None, NO_SESSION)
    store.release(key)


def _starts_with_slot(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, str, str]]:
    """``(task, start, reason, slot)`` of every ``codex session`` line (#1399)."""
    found = []
    for message in caplog.messages:
        if message.startswith("codex session "):
            fields = dict(part.split("=", 1) for part in message.split()[2:])
            found.append((fields["task"], fields["start"], fields["reason"], fields["slot"]))
    return found


@pytest.mark.anyio
async def test_another_tasks_ask_on_its_slot_never_pushes_a_task_off_its_warm_session(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#1399: slots were shared by every task, so a gate or extract ask holding slot 0 sent the
    next decide to slot 1, where it had no session (a fresh full-surface start). Each task now
    has its own slots."""
    caplog.set_level(logging.INFO, logger=cli_agents.__name__)
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    decide = "command.decide"
    await agent.ask(_request(task=decide))
    other = agent._core_path(agent._partition("me", _request()))
    _, held = cli_agents._acquire_core_slot(other)  # a jurisdiction ask in flight
    try:
        await agent.ask(_request(task=decide))
    finally:
        cli_agents._release_core_slot(other, held)
    assert held == 0
    own = agent._core_path(agent._partition("me", _request(task=decide)))
    assert codex.calls[0].cwd == codex.calls[1].cwd == own
    assert "resume" in codex.argv(1)
    assert _starts_with_slot(caplog) == [
        (decide, "fresh", "none", "0"),
        (decide, "resume", "resumed", "0"),
    ]


@pytest.mark.anyio
async def test_an_overlap_with_an_ask_of_the_same_task_logs_busy_and_its_slot(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#1382 F2: a second ask of a task while the first holds its slot 0 runs on slot 1 with no
    session there; that is an overlap (``busy``), not ``none``."""
    caplog.set_level(logging.INFO, logger=cli_agents.__name__)
    codex = FakeCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    own = agent._core_path(agent._partition("me", _request()))
    _, held = cli_agents._acquire_core_slot(own)
    try:
        await agent.ask(_request())
    finally:
        cli_agents._release_core_slot(own, held)
    await agent.ask(_request())
    assert [(start, why, slot) for _, start, why, slot in _starts_with_slot(caplog)] == [
        ("fresh", "none", "0"),
        ("fresh", "busy", "1"),
        ("resume", "resumed", "0"),
    ]
    assert codex.calls[1].cwd.name.endswith("-slot-1")


def test_a_zero_idle_bound_expires_even_when_the_clock_did_not_advance() -> None:
    """``idle_seconds=0`` means "never resume" (#466).

    ``time.monotonic()`` ticks at ~15.6 ms on Windows, so two asks can read the same instant: a
    strict bound would call that pair not idle and resume the session anyway.
    """
    session = CodexSession(thread_id="t1", shown={}, base_tokens=1, last_tokens=1, used_at=5.0)
    assert session.idle(SessionPolicy(idle_seconds=0.0), 5.0) is True
    assert session.idle(SessionPolicy(idle_seconds=0.0), 5.001) is True
    assert session.idle(SessionPolicy(idle_seconds=0.5), 5.0) is False


def test_a_session_swept_as_idle_by_another_partition_reports_idle(tmp_path: Path) -> None:
    """#1382 F3: another partition's ``take`` retires idle sessions; their next ask says why."""
    store = SessionStore(SessionPolicy(idle_seconds=10.0))
    first = session_key("me", tmp_path, None, _request())
    second = session_key("me", tmp_path, None, _request(task="command.decide"))
    for key, thread in ((first, "t1"), (second, "t2")):
        store.keep(
            key, CodexSession(thread_id=thread, shown={}, base_tokens=1, last_tokens=1, used_at=0)
        )
        store.release(key)
    assert store.take(second, 100.0)[1] == "idle"  # its own expiry; sweeps ``first`` too
    store.release(second)
    assert store.take(first, 100.0) == (None, "idle")
    store.release(first)
    assert store.take(first, 101.0) == (None, NO_SESSION)
    store.release(first)


class HeldCodex(FakeCodex):
    """A ``FakeCodex`` whose next run, once armed, waits in flight until ``go`` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.hold_next = False
        self.entered = asyncio.Event()
        self.go = asyncio.Event()

    async def __call__(self, call: Invocation) -> CompletedRun:
        if self.hold_next:
            self.hold_next = False
            self.entered.set()
            await self.go.wait()
        return await super().__call__(call)


async def _ask_while_another_is_in_flight(
    agent: CliAgent, codex: HeldCodex, space: str | None, other: AskRequest
) -> None:
    """Ask ``_request()`` in ``me`` while ``other`` of ``space`` holds its own slot."""
    codex.hold_next = True
    token = ASK_SPACE.set(space)
    try:
        held = asyncio.create_task(agent.ask(other))
    finally:
        ASK_SPACE.reset(token)
    await codex.entered.wait()
    try:
        await agent.ask(_request())
    finally:
        codex.go.set()
        await held


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("space", "other"),
    [
        pytest.param("another", _request(), id="another-space"),
        pytest.param("me", _request(labels=frozenset({"health"})), id="other-labels"),
        pytest.param("me", replace(_request(), budget=AskBudget(max_seconds=30)), id="effort"),
        pytest.param(None, _request(), id="no-space"),
    ],
)
async def test_an_ask_of_another_partition_never_pushes_a_task_off_its_warm_slot(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    space: str | None,
    other: AskRequest,
) -> None:
    """#1402: slots were per task, but a partition is also split by space, effort and labels, and
    an ask with no space opens no session. Any of those in flight took the task's slot 0 and sent
    the next ask of the warm partition to slot 1, with no session there (``busy``)."""
    caplog.set_level(logging.INFO, logger=cli_agents.__name__)
    codex = HeldCodex()
    agent = _agent(codex, tmp_path)
    await agent.ask(_request())
    await _ask_while_another_is_in_flight(agent, codex, space, other)
    warm = [
        (start, why, slot)
        for task, start, why, slot in _starts_with_slot(caplog)
        if task == "ingest.jurisdiction"
    ]
    assert warm[0] == ("fresh", "none", "0")
    assert ("resume", "resumed", "0") in warm[1:]
    # The held ask is recorded last: it reaches ``FakeCodex`` once released.
    warm_cwd, again_cwd, other_cwd = (call.cwd for call in codex.calls)
    assert warm_cwd == again_cwd
    assert other_cwd != warm_cwd, "the other ask ran in its own slots"


MENU = (
    '{"menu": {"visible_total": 400, "details_shown": 1}, '
    '"entries": [{"id": "e399", "preview": "entry 399"}]}'
)
"""A menu block's shape: the Core's own label and JSON, not a render of the real surface."""

DETAILS = '{"entries": [{"id": "e399", "text": "entry 399"}]}'
"""The details block that follows a menu block, carrying exactly the ids it expanded."""


def _menu_request(
    *,
    menu: str = MENU,
    details: str = DETAILS,
    task: str = "ingest.jurisdiction",
    now: str = "2026-10-22T12:00:00+00:00",
) -> AskRequest:
    """The same ask in the menu representation, whose two blocks replace the full surface's one.

    The labels are the Core's (``SURFACE_MENU_EXTERNAL`` and ``SURFACE_DETAILS_EXTERNAL`` beside
    ``NOW``); what a session partitions on is the block set, so the text is that shape rather than
    a render of it (#1767 A18/ID15)."""
    return AskRequest(
        task=task,
        instructions="PPMA instructions",
        question="Which verb applies?",
        shape=TextShape(),
        context=(
            ContextBlock("SURFACE_MENU_EXTERNAL", menu),
            ContextBlock("SURFACE_DETAILS_EXTERNAL", details),
            ContextBlock("NOW", json.dumps({"time": now})),
        ),
        budget=AskBudget(max_seconds=30, effort="low"),
        sensitivity=frozenset({"general"}),
    )


@pytest.mark.anyio
async def test_a_representation_switch_retires_the_session_and_a_repeat_reuses_it(
    tmp_path: Path,
) -> None:
    """#1767 A18/ID15: no incompatible session is reused, and one representation keeps its own.

    Menu, menu, full, full. The repeat of one representation resumes the session it opened and
    re-sends only what changed, so a compatible version is not cold-started on every ask - handoff
    §8.2 requires that consecutive asks of one compatible menu version keep their session. The
    switch to the other representation starts a session of its own, and that session holds none of
    the other representation's blocks.

    This case drove the direction that already held. The other one - the full surface giving way to
    the menu - resumed the old session and charged the first menu ask the whole surface (#1979:
    3 929 input tokens against the full ask's 3 694), which is why r211 recorded it as a defect
    rather than asserting it. The fix is the representation signature in ``SessionKey``: the pair
    are two partitions now, and the direction this case cannot drive is pinned by
    ``test_a_menu_ask_after_a_full_surface_ask_starts_its_own_session``, the round trip back by
    ``test_each_representation_keeps_its_own_session_rather_than_the_latest``.

    The growth bound is lifted because it, not the representation, is what would otherwise retire
    the menu session here: that session's base is a few hundred tokens, so a second ask doubles it
    and ``GROWTH`` fires on its own.
    """
    codex = FakeCodex()
    agent = _agent(codex, tmp_path, policy=SessionPolicy(growth_ratio=100.0))
    change = '{"id": "e1", "text": "a"}'

    await agent.ask(_menu_request())
    assert "resume" not in codex.argv(0)
    assert '"entry 250"' not in codex.stdin(0), "a menu ask is not the full surface"

    await agent.ask(_menu_request())
    argv = list(codex.argv(1))
    assert argv[argv.index("resume") + 1] == "thread-1", (
        "a compatible menu version was cold-started instead of resumed"
    )
    assert codex.stdin(1).startswith(NEW_ASK)
    assert "### SURFACE_MENU_EXTERNAL: unchanged" in codex.stdin(1)
    assert MENU not in codex.stdin(1), "the resumed ask re-sent the menu's text"

    await agent.ask(_request(_surface(change)))
    assert "resume" not in codex.argv(2), "the full surface continued the menu's session"
    assert "SURFACE_MENU_EXTERNAL" not in codex.stdin(2), (
        "the menu's block was carried into the full surface's new session"
    )
    assert '"entry 250"' in codex.stdin(2)

    await agent.ask(_request(_surface(change)))
    argv = list(codex.argv(3))
    assert argv[argv.index("resume") + 1] == "thread-2"
    assert '"entry 250"' not in codex.stdin(3), "a resumed ask re-sent the whole surface"
