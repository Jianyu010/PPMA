"""Codex and opencode headless Agent.ask adapters; prompts never go on argv."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Literal

from ppma.hyper_agent.adapters.agents._media import FileResolver, resolve_attachments
from ppma.hyper_agent.adapters.agents._render import (
    RawAnswer,
    ReAsk,
    answer_with_reask,
    render_prompt,
)
from ppma.hyper_agent.adapters.agents._sandbox import Sandboxer, SandboxUnavailable, sandboxed
from ppma.hyper_agent.adapters.agents._subprocess import (
    MAX_STDOUT_LINE,
    CompletedRun,
    Invocation,
    Runner,
    child_env,
    run_subprocess,
)
from ppma.hyper_agent.adapters.agents.openai_compat import _within_text_budget
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    ModelProvenance,
    PermanentInferenceError,
    TransientInferenceError,
    Usage,
)

CliKind = Literal["codex", "opencode"]


MAX_CLI_ANSWER_CHARS = 1024 * 1024
MAX_CLI_ANSWER_EVENTS = 100_000


class _EventCollector:
    """Incremental bounded JSONL parser. Tool stdout is never retained."""

    def __init__(self, kind: CliKind) -> None:
        self.kind = kind
        self.parts: list[str] = []
        self.size = 0
        self.count = 0
        self.request_id: str | None = None
        self.completed = False
        self.error: PermanentInferenceError | None = None
        self.cache_read: int | None = None
        self.cache_write: int | None = None

    def feed(self, line: bytes) -> None:
        # Remember failures even when an injected runner incorrectly swallows
        # an exception raised by the stdout callback.
        if self.error is not None:
            raise self.error
        try:
            self._parse_line(line)
        except PermanentInferenceError as exc:
            self.error = exc
            raise

    def _parse_line(self, line: bytes) -> None:
        if not line.strip():
            return
        if len(line) > MAX_STDOUT_LINE:
            raise PermanentInferenceError(f"{self.kind}: JSONL event exceeds stream limit")
        try:
            event = json.loads(line)
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise PermanentInferenceError(f"{self.kind}: invalid JSONL response") from None
        if not isinstance(event, dict):
            raise PermanentInferenceError(f"{self.kind}: invalid event")
        event_type = event.get("type")
        # Untyped diagnostic frames were previously ignored; non-null malformed
        # types must still fail closed rather than raising TypeError in dispatch.
        if event_type is not None and not isinstance(event_type, str):
            raise PermanentInferenceError(f"{self.kind}: invalid event")
        if event_type in {"turn.failed", "error", "session.error"}:
            raise PermanentInferenceError(f"{self.kind}: provider reported failure")
        if self.kind == "codex":
            if event_type == "turn.completed":
                self.completed = True
                usage = event.get("usage")
                if isinstance(usage, dict):
                    # Codex reports cache reads only, never writes (#776).
                    self.cache_read = _plus(self.cache_read, usage.get("cached_input_tokens"))
            if event_type == "item.completed":
                item = event.get("item")
                if isinstance(item, dict) and item.get("type") == "agent_message":
                    answer = item.get("text")
                    if not isinstance(answer, str):
                        raise PermanentInferenceError("codex: malformed agent answer event")
                    self._add(answer)
                    self.request_id = str(item["id"]) if item.get("id") else self.request_id
        else:
            if event_type == "text":
                part = event.get("part")
                if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                    raise PermanentInferenceError("opencode: malformed text event")
                self._add(part["text"])
            if event_type == "step_finish":
                self._step_cache(event.get("part"))
            self.request_id = str(event["sessionID"]) if event.get("sessionID") else self.request_id

    def _step_cache(self, part: object) -> None:
        """Sum the prompt-cache counts an opencode step reports, when it reports them (#776)."""
        tokens = part.get("tokens") if isinstance(part, dict) else None
        cache = tokens.get("cache") if isinstance(tokens, dict) else None
        if isinstance(cache, dict):
            self.cache_read = _plus(self.cache_read, cache.get("read"))
            self.cache_write = _plus(self.cache_write, cache.get("write"))

    def usage(self) -> Usage:
        """Cache counts only: the CLIs' prompt-token totals are not read yet (#776)."""
        return Usage(cache_read_tokens=self.cache_read, cache_write_tokens=self.cache_write)

    def _add(self, text: str) -> None:
        self.count += 1
        if self.count > MAX_CLI_ANSWER_EVENTS:
            raise PermanentInferenceError(f"{self.kind}: too many answer events")
        self.size += len(text)
        if self.size > MAX_CLI_ANSWER_CHARS:
            raise PermanentInferenceError(f"{self.kind}: model answer exceeds size limit")
        self.parts.append(text)

    def result(self, *, dropped_events: int = 0) -> tuple[str, str | None]:
        if self.error is not None:
            raise self.error
        # A dropped line could have contained an answer event. Do not claim a
        # complete answer when stream truncation makes that unverifiable.
        if dropped_events:
            raise PermanentInferenceError(f"{self.kind}: incomplete JSONL stream")
        if not self.parts or (self.kind == "codex" and not self.completed):
            raise PermanentInferenceError(f"{self.kind}: no completed model answer")
        return "".join(self.parts), self.request_id


def _plus(total: int | None, value: object) -> int | None:
    """Add one reported nonnegative integer count; a missing or malformed one changes nothing."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return total
    return (total or 0) + value


def parse_events(kind: CliKind, stdout: bytes) -> tuple[str, str | None]:
    """Parse an in-memory fixture; live runners feed events incrementally."""
    events = _EventCollector(kind)
    for line in stdout.splitlines():
        events.feed(line)
    return events.result()


class CliAgent:
    """A sandboxed, one-shot non-interactive CLI model provider."""

    def __init__(
        self,
        kind: CliKind,
        *,
        clock: Callable[[], datetime],
        hidden: Sequence[Path],
        model: str | None = None,
        files: FileResolver | None = None,
        command: str | None = None,
        run: Runner = run_subprocess,
        sandbox: Sandboxer = sandboxed,
    ) -> None:
        self.kind = kind
        self._clock = clock
        self._hidden = tuple(hidden)
        self._model = model
        self._files = files
        self._command = command or kind
        self._run = run
        self._sandbox = sandbox

    @property
    def name(self) -> str:
        return self.kind

    def _argv(self, request: AskRequest) -> tuple[str, ...]:
        """The CLI's argv. Codex takes the ask's ``effort`` as ``model_reasoning_effort`` (over
        the user's own ``config.toml``, #688); opencode run has no such flag and ignores it.
        Neither CLI takes an output-token cap."""
        if self.kind == "codex":
            args = [
                self._command,
                "exec",
                "--json",
                "--ephemeral",
                "--sandbox",
                "read-only",
                "--skip-git-repo-check",
            ]
        else:
            args = [self._command, "run", "--format", "json", "--agent", "plan"]
        if self._model:
            args += ["--model", self._model]
        if self.kind == "codex" and request.budget.effort is not None:
            args += ["-c", f'model_reasoning_effort="{request.budget.effort}"']
        if self.kind == "codex":
            args.append("-")
        return tuple(args)

    async def ask(self, request: AskRequest) -> AskAnswer:
        started = time.monotonic()
        request = _within_text_budget(
            await asyncio.to_thread(resolve_attachments, request, self._files)
        )

        def remaining() -> float:
            left = request.budget.max_seconds - (time.monotonic() - started)
            if request.deadline is not None:
                left = min(left, (request.deadline - self._clock()).total_seconds())
            if left <= 0:
                raise TransientInferenceError(f"{self.kind}: request time budget exhausted")
            return left

        remaining()
        workdir = Path(tempfile.mkdtemp(prefix="ppma-cli-"))
        try:
            try:
                argv = self._sandbox(self._argv(request), self._hidden, environ=os.environ)
            except SandboxUnavailable as exc:
                raise PermanentInferenceError(f"{self.kind}: {exc}") from exc
            prompt = render_prompt(request)

            async def call(reask: ReAsk | None) -> RawAnswer:
                text = prompt
                if reask is not None:
                    text += f"\n\n### PREVIOUS ANSWER\n{reask.previous}\n\n{reask.text}"
                events = _EventCollector(self.kind)
                invocation = Invocation(
                    argv=argv,
                    stdin=text.encode(),
                    timeout=remaining(),
                    env=child_env(os.environ),
                    cwd=workdir,
                    stdout_line=events.feed,
                )
                try:
                    result: CompletedRun = await self._run(invocation)
                except TimeoutError as exc:
                    raise TransientInferenceError(f"{self.kind}: timeout") from exc
                except OSError as exc:
                    raise PermanentInferenceError(f"{self.kind}: CLI unavailable") from exc
                if result.returncode:
                    raise PermanentInferenceError(f"{self.kind}: CLI exited {result.returncode}")
                answer, request_id = events.result(dropped_events=result.dropped_events)
                return RawAnswer(
                    text=answer,
                    usage=events.usage(),
                    provenance=ModelProvenance(
                        adapter=self.kind,
                        model=self._model,
                        at=self._clock(),
                        request_id=request_id,
                    ),
                )

            return await answer_with_reask(request, call)
        finally:
            await asyncio.to_thread(shutil.rmtree, workdir, ignore_errors=True)
