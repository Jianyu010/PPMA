"""``ClaudeCodeAgent``: the ``ask`` port over the headless Claude Code CLI (``claude -p``).

One call per ask (plus the one re-ask of spec §15). The prompt goes in on **stdin** (prompts
can be 100k+ characters); stdout is the session's transcript, one JSON event per line
(``--output-format stream-json --verbose``), ending with the result object: ``structured_output``
when a native Claude model was given ``--json-schema``, ``result`` (text), ``is_error``,
``session_id``,
``total_cost_usd``, ``usage`` and ``modelUsage``. The transcript is read for the ``Read`` calls
that succeeded, so the answer's provenance names the attachments the model actually opened
(``ModelProvenance.opened``) and an unopened picture is logged as a warning (#370). The child
runs with no tools (``Read`` only when files are attached), no session persistence, no
settings, no MCP servers and no skills, in a private temporary directory, with a host Claude
Code session's variables scrubbed (``CLAUDECODE`` and every ``CLAUDE*`` but the user's own CLI
configuration, #586) so it also works from inside one and never holds the host's messaging
token, and with the macOS system proxy named in its environment when PPMA's names none
(``_subprocess.child_env``; the CLI reads no system proxy, #581). ``--bare`` is deliberately not
passed: it drops the login.
The child runs inside an OS sandbox (``_sandbox.sandboxed``) that hides ``hidden`` (bootstrap passes
PPMA's config dir, which holds the owner token); with no sandbox available the ask fails
permanently rather than run unsandboxed.

A mission's agent (``tools``, #164) gets those CLI tools, pre-approved with ``--allowedTools``
(a headless run cannot ask), and its fixed ``cwd`` as the one added directory; bootstrap gives
it a stricter sandbox (``_sandbox.confined``) that lets it write only there. The default set is
approved in full, and web fetch/search only for a dispatch with no sensitive label (#1466).

The CLI's ``--max-budget-usd`` is not a proven hard pre-egress cap: a provider
can charge for a call before returning ``error_max_budget_usd``. Thus a live ask with
``AskBudget.max_cost_usd`` set is refused before starting the CLI (#157 B3).
An unbudgeted response reporting ``error_max_budget_usd`` remains a typed
``BudgetExhaustedError`` (permanent, ADR-0028 §5). Measured on 2026-10-16:
a gate question with ~1k characters of context takes one call and ~5 s wall on
``haiku``. PPMA reports calls and tokens, never a dollar figure (#367).
``AskBudget.effort`` goes on as ``--effort`` (#688; ``claude -p --effort low`` checked live on CLI
2.1.296, whose help lists low|medium|high|xhigh|max); the CLI takes no output-token cap.

Attachments are resolved first (``_media.resolve_attachments``: a ``data:`` URI becomes inline
bytes); a binary one is then written to the temp dir and named in the prompt, and a picture
comes with the generic request to say what is in it (``_render.PICTURE_INSTRUCTION``).

The subprocess runner is injectable (``run``) so tests use a stub; no test calls the CLI
(invariant 12). ``is_error``, a non-zero exit or unparseable stdout is a
``PermanentInferenceError`` whose message never contains the prompt; a timeout kills the process
and is a ``TransientInferenceError`` (the call policy retries it; the adapter never does).
Every call — the first and the §15 re-ask — takes its own bound from ``AskRequest.deadline`` at
the moment it starts, so a shape repair gets only the remainder and never a fresh one, and a
repair whose deadline has gone starts no process and reports no call (§20 B11).
Stdlib only (invariant 5).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import shutil
import tempfile
import uuid as uuidlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_hard_cost
from ppma.hyper_agent.adapters.agents._media import FileResolver, resolve_attachments
from ppma.hyper_agent.adapters.agents._render import (
    RawAnswer,
    ReAsk,
    answer_with_reask,
    is_picture,
    is_text_attachment,
    render_prompt,
)
from ppma.hyper_agent.adapters.agents._sandbox import Sandboxer, SandboxUnavailable, sandboxed
from ppma.hyper_agent.adapters.agents._subprocess import (
    MAX_STDOUT_LINE,
    SCRUBBED_ENV,
    CompletedRun,
    Invocation,
    LiveInvocation,
    LiveRunner,
    Runner,
    SystemProxies,
    child_env,
    run_live_subprocess,
    run_subprocess,
    scrub_env,
    system_proxies,
)
from ppma.hyper_agent.ports import (
    DEFAULT_ASK_SECONDS,
    SENSITIVE,
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    JsonShape,
    ModelProvenance,
    PermanentInferenceError,
    TransientInferenceError,
    Usage,
)
from ppma.hyper_agent.ports.errors import ProviderUnavailableError
from ppma.hyper_agent.ports.types import ExecutionProgress

if TYPE_CHECKING:
    from ppma.hyper_agent.ports import Agent

__all__ = [
    "SCRUBBED_ENV",
    "ClaudeCodeAgent",
    "CompletedRun",
    "Invocation",
    "Runner",
    "run_subprocess",
    "scrub_env",
]

_LOG = logging.getLogger(__name__)
_STDERR_TAIL = 400
_MAX_NAME = 100
"""Characters of an attachment's name kept in the file written for it."""

INLINE_TEXT = 256 * 1024
"""Bytes of attachment text one prompt carries inline, in total; past it a text file is Read."""

_WEB_TOOL_APPROVALS = ("WebFetch", "WebSearch")
"""The approvals that let a mission move data on the owner's behalf, not just inside the
workspace. They are withheld from a dispatch that carries a sensitive label (below)."""

_NATIVE_DEFAULT_TOOLS = (
    "Bash",
    "PowerShell",
    "Read",
    "Write",
    "Edit",
    "MultiEdit",
    "Glob",
    "Grep",
    "NotebookRead",
    "NotebookEdit",
    "BashOutput",
    "KillShell",
    "Task",
    "Agent",
    "TodoWrite",
    "TaskCreate",
    "TaskUpdate",
    "TaskGet",
    "TaskList",
    "TaskStop",
    "Skill",
    "AskUserQuestion",
    "ToolSearch",
    "WebFetch",
    "WebSearch",
)
"""Every native tool the CLI's default preset can expose, as named approvals (#1466).

``--tools default`` selects the CLI's tools, but a headless run cannot ask for permission, so
a tool missing here is denied: the list must cover the whole preset, not a subset. It follows
the CLI's current built-in tool names (CLI 2.1.314) plus the legacy names older versions
still accept (``NotebookRead``, ``BashOutput``, ``KillShell``, ``MultiEdit``); an approval the
installed version does not know is ignored. ``Bash`` covers ``PowerShell`` on every version
that has it. Neither ``default`` nor ``*`` is a valid all-tools allow rule. Managed deny rules
and the outer mission sandbox still apply. Host MCP servers, hooks and settings are
deliberately not inherited.
"""

_NATIVE_TOOL_APPROVALS = tuple(
    tool for tool in _NATIVE_DEFAULT_TOOLS if tool not in _WEB_TOOL_APPROVALS
)
"""The same approvals without web tools: the subset a sensitive dispatch gets (#1466 F1)."""


def _native_approvals(sensitivity: frozenset[str] | None) -> tuple[str, ...]:
    """The headless approvals for one ask (#1466 F1).

    Web tools are the one capability that moves mission data off the machine on the mission's
    own initiative, so they are approved only for a dispatch stamped with no sensitive label.
    An unstamped request (``None``) counts as every sensitive label, as it does for engine
    clearance: fail closed (ADR-0033). Shell, file and notebook tools stay approved either
    way, because a sensitive task still needs to execute its own workspace code; their writes
    stay inside the confined sandbox, while their network remains the engine's own.
    """
    if sensitivity is not None and not (sensitivity & SENSITIVE):
        return _NATIVE_DEFAULT_TOOLS
    return _NATIVE_TOOL_APPROVALS


_PROVIDER_SETTINGS_ENV = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
    }
)
"""Provider settings safe to copy without enabling Claude Code hooks, tools or MCP servers."""

_PROVIDER_MODEL_ENV = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
)
"""Provider variables that can select the CLI's effective model without ``--model``."""

_ANTHROPIC_ENDPOINTS = frozenset({"https://api.anthropic.com", "https://api.anthropic.com/v1"})
"""Official API roots where Claude Code's native structured output remains available."""


def _provider_environ(environ: Mapping[str, str]) -> dict[str, str]:
    """Add provider variables from the user's Claude settings to the process environment.

    ``--setting-sources ""`` keeps executable hooks and other user configuration out of PPMA's
    headless run.  Compatible gateways commonly keep their endpoint, token and model aliases in
    the ``env`` object of that same file, so copy only those named provider values.  Explicit
    process environment values win, and malformed or oversized settings fail closed.
    """
    merged = dict(environ)
    try:
        configured = environ.get("CLAUDE_CONFIG_DIR")
        if configured:
            config_dir = Path(configured)
        else:
            home = environ.get("HOME") or environ.get("USERPROFILE")
            config_dir = (Path(home) if home else Path.home()) / ".claude"
        settings = config_dir / "settings.json"
        if settings.stat().st_size > 1024 * 1024:
            return merged
        document = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError, RuntimeError):
        return merged
    values = document.get("env") if isinstance(document, dict) else None
    if not isinstance(values, dict):
        return merged
    for key in _PROVIDER_SETTINGS_ENV:
        value = values.get(key)
        if key not in merged and isinstance(value, str):
            merged[key] = value
    return merged


def _custom_provider_endpoint(environ: Mapping[str, str]) -> bool:
    """Whether the configured endpoint is not Anthropic's own API root."""
    value = environ.get("ANTHROPIC_BASE_URL")
    if value is None:
        return False
    return value.strip().rstrip("/").casefold() not in _ANTHROPIC_ENDPOINTS


def _native_json_schema(
    model: str | None,
    environment_models: Sequence[str] = (),
    *,
    gateway_configured: bool = False,
) -> bool:
    """Use Claude Code's native schema flag only for Anthropic model families.

    Compatible gateways can accept Claude's text protocol while rejecting the CLI's native
    structured-output option.  The rendered prompt already carries the schema and PPMA validates
    the returned JSON, including its one bounded re-ask, so other model families use that portable
    path instead.
    """
    if model is None and environment_models:
        # The CLI chooses among these aliases according to its own default/model tier.  PPMA does
        # not need to reproduce that choice: native structured output is safe only when every
        # possible effective model is an Anthropic family.
        return all(_native_json_schema(candidate) for candidate in environment_models)
    if model is None:
        # With a custom endpoint and no model name, the gateway chooses the family. Prefer the
        # portable prompt-schema path because native structured output cannot be established.
        return not gateway_configured
    folded = model.casefold()
    return any(family in folded for family in ("claude", "haiku", "sonnet", "opus"))


class ClaudeCodeAgent:
    """Headless Claude Code as an ``Agent``; see the module docstring."""

    max_calls_per_attempt: int = 2

    def __init__(
        self,
        *,
        hidden: Sequence[Path],
        model: str | None = None,
        command: str = "claude",
        clock: Callable[[], datetime],
        timeout: float | None = None,
        cwd: Path | None = None,
        run: Runner = run_subprocess,
        run_live: LiveRunner = run_live_subprocess,
        environ: Mapping[str, str] | None = None,
        files: FileResolver | None = None,
        sandbox: Sandboxer = sandboxed,
        tools: Sequence[str] = (),
        proxies: Callable[[], SystemProxies] = system_proxies,
    ) -> None:
        self._model = model
        self._command = command
        self._clock = clock
        self._timeout = timeout
        self._cwd = cwd
        self._run = run
        self._run_live = run_live
        self._environ = environ
        self._files = files
        self._hidden = tuple(hidden)
        self._sandbox = sandbox
        self._tools = tuple(tools)
        self._proxies = proxies

    @property
    def hidden(self) -> tuple[Path, ...]:
        """The paths the child process cannot read."""
        return self._hidden

    @property
    def name(self) -> str:
        """The adapter id."""
        return "claude_code"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Run ``claude -p`` for the request; re-ask once on a shape failure."""
        # The CLI's --max-budget-usd is a postflight signal, not a pre-egress
        # ceiling. Fail before sandbox setup or any subprocess creation. A tool-using
        # `claude -p` makes an unbounded number of internal paid calls per ask, so even a
        # held attempt ceiling does not bound the bill (#157 review F6).
        refuse_unverified_hard_cost(request, bounded_attempt=False)
        request = await asyncio.to_thread(resolve_attachments, request, self._files)
        # Refuse a deadline that has already gone before a temp dir, an attachment or a sandbox
        # is made for an answer that can no longer arrive. Each call below then takes its own
        # bound from that same deadline, so a shape repair is never handed a fresh one (§20 B11).
        self._limit(request)
        if request.progress is not None and request.progress.phase is None:
            # The ask passed this engine's preflight: it is starting even while attachments,
            # settings and argv are still being prepared, before any transcript exists (F7).
            request.progress.phase = "starting"
        workdir = self._cwd if self._cwd is not None else Path(tempfile.mkdtemp(prefix="ppma-ask-"))
        try:
            # File writes are blocking I/O; they run in a worker thread (AGENTS.md §7).
            files = await asyncio.to_thread(_write_binary_attachments, request, workdir)
            prompt = render_prompt(request, files=files)
            base_environ = self._environ if self._environ is not None else os.environ
            environ = await asyncio.to_thread(_provider_environ, base_environ)
            try:
                argv = self._sandbox(
                    self._argv(
                        request,
                        workdir,
                        with_files=bool(files),
                        live=request.live is not None,
                        environment_models=tuple(
                            environ[key] for key in _PROVIDER_MODEL_ENV if key in environ
                        ),
                        gateway_configured=_custom_provider_endpoint(environ),
                    ),
                    self._hidden,
                    environ=environ,
                )
            except SandboxUnavailable as exc:
                raise PermanentInferenceError(f"claude code task={request.task}: {exc}") from exc
            env = child_env(environ, system_proxies=self._proxies)
            opened: set[int] = set()  # over both calls: a re-ask need not open the file again

            async def call(reask: ReAsk | None) -> RawAnswer:
                text = prompt
                if reask is not None:
                    text = f"{prompt}\n\n### PREVIOUS ANSWER\n{reask.previous}\n\n{reask.text}"
                if request.live is not None:
                    return await live_call(text, replay=reask is None)
                transcript = _Transcript(request.progress)
                invocation = Invocation(
                    argv=argv,
                    stdin=text.encode("utf-8"),
                    timeout=self._limit(request),
                    env=env,
                    cwd=workdir,
                    stdout_line=transcript.feed,
                )
                run = await self._invoke(invocation, request.task)
                raw, read = self._parse(run, transcript if transcript.lines else None)
                opened.update(index for index, path in files.items() if path in read)
                return raw

            async def live_call(text: str, *, replay: bool) -> RawAnswer:
                """One streaming session: the input stays open for what arrives while it runs.

                ``replay`` carries what an earlier session of this ask took and never ran. It is
                true for a retry, which starts from the same request; false for a re-ask, whose
                session already ran that input and whose answer is being corrected, so replaying
                it would answer the wrong turn.
                """
                assert request.live is not None
                session = _LiveSession(request.progress)
                invocation = LiveInvocation(
                    argv=argv,
                    message=session.message(text),
                    timeout=self._limit(request),
                    env=env,
                    cwd=workdir,
                    inbox=request.live,
                    encode=session.message,
                    on_line=session.feed,
                    replay=request.live.taken() if replay else (),
                )
                run = await self._invoke_live(invocation, request.task)
                raw, read = self._parse(
                    run, session.transcript if session.transcript.lines else None
                )
                opened.update(index for index, path in files.items() if path in read)
                return raw

            answer = await answer_with_reask(request, call)
            return _with_opened(request, answer, files, opened)
        finally:
            if self._cwd is None:
                await asyncio.to_thread(shutil.rmtree, workdir, ignore_errors=True)

    def _limit(self, request: AskRequest) -> float:
        limit = self._timeout if self._timeout is not None else request.budget.max_seconds
        if limit is None:  # an ask that leaves the wall bound to the deployment
            limit = DEFAULT_ASK_SECONDS
        if request.deadline is not None:
            remaining = (request.deadline - self._clock()).total_seconds()
            if remaining <= 0:
                error = PermanentInferenceError(
                    f"claude code task={request.task}: the deadline has already passed"
                )
                error.calls = 0  # No process was started, at entry or for a shape re-ask.
                raise error
            limit = min(limit, remaining)
        return limit

    def _argv(
        self,
        request: AskRequest,
        workdir: Path,
        *,
        with_files: bool,
        live: bool = False,
        environment_models: Sequence[str] = (),
        gateway_configured: bool = False,
    ) -> tuple[str, ...]:
        tools = ",".join(self._tools) if self._tools else ("Read" if with_files else "")
        argv = [
            self._command,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--no-session-persistence",
            "--tools",
            tools,
            "--strict-mcp-config",
            "--setting-sources",
            "",
            "--disable-slash-commands",
        ]
        if live:  # the session's input stays open for the mission's live input (#279)
            argv += ["--input-format", "stream-json"]
        if self._tools:
            approvals = (
                ",".join(_native_approvals(request.sensitivity))
                if "default" in self._tools
                else tools
            )
            argv += ["--allowedTools", approvals, "--add-dir", str(workdir)]
        elif with_files:
            argv += ["--add-dir", str(workdir)]
        if isinstance(request.shape, JsonShape) and _native_json_schema(
            self._model, environment_models, gateway_configured=gateway_configured
        ):
            argv += ["--json-schema", json.dumps(dict(request.shape.schema), sort_keys=True)]
        if self._model is not None:
            argv += ["--model", self._model]
        if request.budget.effort is not None:
            argv += ["--effort", request.budget.effort]
        return tuple(argv)

    async def _invoke(self, invocation: Invocation, task: str) -> CompletedRun:
        try:
            run = await self._run(invocation)
        except TimeoutError as exc:
            raise TransientInferenceError(
                f"claude code task={task} timed out after {invocation.timeout:g}s"
            ) from exc
        except OSError as exc:
            raise ProviderUnavailableError(
                f"claude code task={task} could not start {self._command!r}: {type(exc).__name__}"
            ) from exc
        return self._classified(run, task)

    async def _invoke_live(self, invocation: LiveInvocation, task: str) -> CompletedRun:
        """A streaming session: the same failures and the same warnings as a plain run."""
        try:
            run = await self._run_live(invocation)
        except TimeoutError as exc:
            raise TransientInferenceError(
                f"claude code task={task} timed out after {invocation.timeout:g}s"
            ) from exc
        except OSError as exc:
            raise ProviderUnavailableError(
                f"claude code task={task} could not start {self._command!r}: {type(exc).__name__}"
            ) from exc
        return self._classified(run, task)

    def _classified(self, run: CompletedRun, task: str) -> CompletedRun:
        """``run`` unchanged, with the one warning a bounded stream owes a dropped event."""
        if run.dropped_events:
            _LOG.warning(
                "claude code task=%s dropped %d event(s) past the %d MiB stdout cap",
                task,
                run.dropped_events,
                MAX_STDOUT_LINE // (1024 * 1024),
            )
        return run

    def _parse(
        self, run: CompletedRun, transcript: _Transcript | None = None
    ) -> tuple[RawAnswer, frozenset[str]]:
        """The answer, and the paths the model read with a ``Read`` call that succeeded."""
        result, read = (
            _transcript(run.stdout)
            if transcript is None
            else (transcript.result, transcript.opened)
        )
        if result is None:
            # A stream can still carry the result as one pretty-printed document, which no
            # single line parses as; the buffered path has always tolerated that, so this one
            # must too (#372). The retained tail is where such a document survives, and if it
            # is too long to have survived, nothing here parsed it anyway.
            result = _whole_document(run.stdout)
        if result is None:
            tail = run.stderr.decode("utf-8", errors="replace").strip()[-_STDERR_TAIL:]
            error_type = (
                ProviderUnavailableError if run.returncode != 0 else PermanentInferenceError
            )
            raise error_type(
                f"claude code exited {run.returncode} with no JSON result"
                + (f": {tail}" if tail else "")
            )
        if result.get("subtype") == "error_max_budget_usd":
            raise BudgetExhaustedError(
                f"claude code exited {run.returncode}: the ask's --max-budget-usd cap was reached:"
                f" {_error_detail(result)[:_STDERR_TAIL]}"
            )
        if run.returncode != 0 or result.get("is_error"):
            raise ProviderUnavailableError(
                f"claude code exited {run.returncode} (is_error={bool(result.get('is_error'))}):"
                f" {_error_detail(result)[:_STDERR_TAIL]}"
            )
        text = result.get("result")
        session = result.get("session_id")
        raw = RawAnswer(
            text=text if isinstance(text, str) else "",
            usage=_usage(result),
            provenance=ModelProvenance(
                adapter="claude_code",
                model=_model_name(result.get("modelUsage")),
                at=self._clock(),
                request_id=session if isinstance(session, str) else None,
            ),
            structured=result.get("structured_output"),
        )
        return raw, read


def _transcript(stdout: bytes) -> tuple[Mapping[str, Any] | None, frozenset[str]]:
    """Read a ``stream-json`` transcript: the last ``result`` event, and the paths of the
    ``Read`` calls whose result was not an error. A single JSON object is taken as the result.

    Lines are parsed one at a time and only tool ids, paths and error flags are kept: a ``Read``
    result echoes the file it read, so no parsed event outlives its line.
    """
    transcript = _Transcript()
    for line in stdout.splitlines():
        transcript.feed(line)
    result = transcript.result
    if result is None:  # one result document over several lines (pretty-printed)
        result = _whole_document(stdout)
    return result, transcript.opened


def _whole_document(stdout: bytes) -> Mapping[str, Any] | None:
    """The result of a transcript that is one JSON document over several lines, not events."""
    try:
        whole = json.loads(stdout)
    except ValueError:
        return None
    return whole if isinstance(whole, Mapping) and _is_result(whole) else None


class _Transcript:
    """Consume events immediately; retain only the final answer and Read metadata."""

    def __init__(self, progress: ExecutionProgress | None = None) -> None:
        self._progress = progress
        if progress is not None:
            # Seed only an unknown: a re-ask or retry is a later physical call of the same
            # dispatch, so its transcript must not erase what the earlier call observed (#F4).
            if progress.tool_calls is None:
                progress.tool_calls = 0
            if progress.tool_results is None:
                progress.tool_results = 0
            if progress.tool_failures is None:
                progress.tool_failures = 0
            if progress.phase is None:
                # Direct construction outside ask(): still this engine, still no event yet.
                progress.phase = "starting"
        self.result: Mapping[str, Any] | None = None
        self.reads: dict[str, str] = {}
        self.failed: set[str] = set()
        self.lines = 0

    @property
    def opened(self) -> frozenset[str]:
        return frozenset(path for tool_id, path in self.reads.items() if tool_id not in self.failed)

    def feed(self, line: bytes) -> None:
        """Consume one event (``stdout_line``'s shape: it reports nothing back)."""
        self.consume(line)

    def consume(self, line: bytes) -> Mapping[str, Any] | None:
        """Consume one event; return it when it is the run's result."""
        self.lines += 1
        if not line.strip():
            return None
        try:
            event = json.loads(line)
        except ValueError:
            return None
        if not isinstance(event, Mapping):
            return None
        if self._progress is not None:
            progress = self._progress
            kind = event.get("type")
            if kind == "system" and event.get("subtype") == "init":
                progress.phase = "connected"
            elif kind == "system" and event.get("subtype") == "thinking_tokens":
                progress.phase = "thinking"
            elif kind == "assistant":
                progress.phase = "assistant"
            for block in _content_blocks(event):
                if block.get("type") == "tool_use":
                    progress.tool_calls = (progress.tool_calls or 0) + 1
                    progress.phase = "tool"
                elif block.get("type") == "tool_result":
                    progress.tool_results = (progress.tool_results or 0) + 1
                    if block.get("is_error"):
                        progress.tool_failures = (progress.tool_failures or 0) + 1
        if _is_result(event):
            if self._progress is not None:
                self._progress.phase = "result"
            self.result = event
            return event
        for block in _content_blocks(event):
            if block.get("type") == "tool_use" and block.get("name") == "Read":
                tool_input = block.get("input")
                path = tool_input.get("file_path") if isinstance(tool_input, Mapping) else None
                if isinstance(block.get("id"), str) and isinstance(path, str):
                    self.reads[block["id"]] = path
            elif block.get("type") == "tool_result" and block.get("is_error"):
                self.failed.add(str(block.get("tool_use_id")))
        return None


class _LiveSession:
    """One streaming session: the user messages written into it and the transcript read back.

    The CLI names the user message each ``result`` answers (``user_message_uuid``: the id the
    client wrote it under), and a message written while a turn runs is folded into that turn or
    queued behind it. The session is therefore over only when the answer names the newest
    message written; one naming an earlier message means ours has not run yet. A CLI that does
    not name the message cannot promise that, so the ask ends on its first answer, as before.

    Measured on 2026-10-28 with CLI 2.1.312: a message written one second into a running turn is
    queued behind it, and the session then answers the two messages in order, each ``result``
    naming its own ``uuid`` (two results, one process, one session). So an input that arrives
    mid-turn leaves the session open, and the answer the mission keeps is the turn it ended.
    """

    def __init__(self, progress: ExecutionProgress | None = None) -> None:
        self.transcript = _Transcript(progress)
        self._sent: list[str] = []

    def message(self, text: str) -> bytes:
        """The next user message, encoded as the one line ``--input-format stream-json`` reads."""
        ident = str(uuidlib.uuid4())
        self._sent.append(ident)
        document = {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
            "parent_tool_use_id": None,
            "uuid": ident,
        }
        return json.dumps(document).encode("utf-8") + b"\n"

    def feed(self, line: bytes) -> bool:
        """Read one event; ``False`` when the newest message written has been answered."""
        result = self.transcript.consume(line)
        if result is None:
            return True
        answered = result.get("user_message_uuid")
        return isinstance(answered, str) and answered in self._sent and answered != self._sent[-1]


def _is_result(event: Mapping[str, Any]) -> bool:
    kind = event.get("type")
    return kind == "result" or (kind is None and "result" in event)


def _content_blocks(event: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, Mapping) else None
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, Mapping)]


def _with_opened(
    request: AskRequest, answer: AskAnswer, files: Mapping[int, str], opened: set[int]
) -> AskAnswer:
    """Record the opened attachments in the provenance; warn about each unopened picture."""
    names = tuple(request.attachments[index].name for index in sorted(opened))
    for index in sorted(files):
        attachment = request.attachments[index]
        if index not in opened and is_picture(attachment):
            _LOG.warning(
                "claude code task=%s did not open the attached picture %s",
                request.task,
                attachment.name,
            )
    if files:
        _LOG.info(
            "claude code task=%s opened %d of %d attached files",
            request.task,
            len(names),
            len(files),
        )
    return replace(answer, provenance=replace(answer.provenance, opened=names))


def _error_detail(result: Mapping[str, Any]) -> str:
    """What the CLI says went wrong: ``result`` text, else ``errors``, else the ``subtype``."""
    text = result.get("result")
    if isinstance(text, str) and text.strip():
        return text.strip()
    errors = result.get("errors")
    if isinstance(errors, list) and errors:
        return "; ".join(str(item) for item in errors)
    subtype = result.get("subtype")
    return str(subtype) if isinstance(subtype, str) and subtype else "no detail"


def _write_binary_attachments(request: AskRequest, workdir: Path) -> dict[int, str]:
    """Write inline binary attachments into ``workdir``; return position → path for the prompt
    (by position: two attachments may carry the same name and must stay two files)."""
    files: dict[int, str] = {}
    inline_left = INLINE_TEXT  # one budget for all inline text; the rest is read from files
    for index, attachment in enumerate(request.attachments):
        size = len(attachment.data or b"")
        small_text = is_text_attachment(attachment) and size <= inline_left
        if attachment.data is None:
            continue
        if small_text:
            inline_left -= size
            continue
        # ASCII only: the OS limit is in bytes, so one character must be one byte.
        safe = "".join(
            c if (c.isascii() and c.isalnum()) or c in "._-" else "_" for c in attachment.name
        )
        safe = safe or "file"
        if len(safe) > _MAX_NAME:  # keep the extension; a file name has a length limit
            stem, dot, ext = safe.rpartition(".")
            ext = ext[:16] if dot and stem else ""
            safe = safe[: _MAX_NAME - len(ext) - 1].rstrip(".") + (f".{ext}" if ext else "")
        path = workdir / f"{index}-{safe}"
        path.write_bytes(attachment.data)
        files[index] = str(path)
    return files


def _count(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _reported(usage: Mapping[str, Any], key: str) -> int | None:
    """A count the CLI reported, or ``None`` when absent or malformed (unknown, not zero)."""
    value = usage.get(key)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _usage(result: Mapping[str, Any]) -> Usage:
    raw = result.get("usage")
    usage = raw if isinstance(raw, Mapping) else {}
    cost = result.get("total_cost_usd")
    # Only explicit finite nonnegative JSON numbers are observed spend.
    # Missing/malformed costs must not look like observed free calls.
    cost_known = False
    cost_usd = 0.0
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        try:
            candidate = float(cost)
        except OverflowError:
            pass
        else:
            if math.isfinite(candidate) and candidate >= 0:
                cost_known = True
                cost_usd = candidate
    cache_write = _reported(usage, "cache_creation_input_tokens")
    cache_read = _reported(usage, "cache_read_input_tokens")
    # The CLI reports uncached input apart from the cache; input_tokens counts all three, read
    # as leniently as before #776 even when a malformed cache count is reported unknown.
    return Usage(
        input_tokens=_count(usage.get("input_tokens"))
        + _count(usage.get("cache_creation_input_tokens"))
        + _count(usage.get("cache_read_input_tokens")),
        output_tokens=_count(usage.get("output_tokens")),
        cost_usd=cost_usd,
        cost_known=cost_known,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
    )


def _model_name(model_usage: Any) -> str | None:
    if not isinstance(model_usage, Mapping) or not model_usage:
        return None
    names = [name for name in model_usage if isinstance(name, str)]
    return "+".join(sorted(names)) if names else None


if TYPE_CHECKING:
    _check_agent: Agent = ClaudeCodeAgent(clock=datetime.now, hidden=())
