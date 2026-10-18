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


def parse_events(kind: CliKind, stdout: bytes) -> tuple[str, str | None]:
    """Accept only agent message / text JSONL events, never tool stdout."""
    parts: list[str] = []
    request_id: str | None = None
    completed = False
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            raise PermanentInferenceError(f"{kind}: invalid JSONL response") from None
        if not isinstance(event, dict):
            raise PermanentInferenceError(f"{kind}: invalid event")
        if event.get("type") in {"turn.failed", "error", "session.error"}:
            raise PermanentInferenceError(f"{kind}: provider reported failure")
        if kind == "codex":
            if event.get("type") == "turn.completed":
                completed = True
            if event.get("type") == "item.completed":
                item = event.get("item")
                if isinstance(item, dict) and item.get("type") == "agent_message":
                    text = item.get("text")
                    if isinstance(text, str):
                        parts.append(text)
                    request_id = str(item["id"]) if item.get("id") else request_id
        else:
            if event.get("type") == "text":
                part = event.get("part")
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
            request_id = str(event["sessionID"]) if event.get("sessionID") else request_id
    if not parts or (kind == "codex" and not completed):
        raise PermanentInferenceError(f"{kind}: no completed model answer")
    return "".join(parts), request_id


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

    def _argv(self) -> tuple[str, ...]:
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
                argv = self._sandbox(self._argv(), self._hidden, environ=os.environ)
            except SandboxUnavailable as exc:
                raise PermanentInferenceError(f"{self.kind}: {exc}") from exc
            prompt = render_prompt(request)

            async def call(reask: ReAsk | None) -> RawAnswer:
                text = prompt
                if reask is not None:
                    text += f"\n\n### PREVIOUS ANSWER\n{reask.previous}\n\n{reask.text}"
                invocation = Invocation(
                    argv=argv,
                    stdin=text.encode(),
                    timeout=remaining(),
                    env=child_env(os.environ),
                    cwd=workdir,
                )
                try:
                    result: CompletedRun = await self._run(invocation)
                except TimeoutError as exc:
                    raise TransientInferenceError(f"{self.kind}: timeout") from exc
                except OSError as exc:
                    raise PermanentInferenceError(f"{self.kind}: CLI unavailable") from exc
                if result.returncode:
                    raise PermanentInferenceError(f"{self.kind}: CLI exited {result.returncode}")
                answer, request_id = parse_events(self.kind, result.stdout)
                return RawAnswer(
                    text=answer,
                    usage=Usage(input_tokens=0, output_tokens=0),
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
