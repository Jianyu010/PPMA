"""Codex and opencode headless Agent.ask adapters; prompts never go on argv."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from ppma.common.space import ASK_SPACE
from ppma.hyper_agent.adapters.agents._codex_appserver import (
    LiveAnswer,
    LiveRunner,
    LiveTurn,
    run_live_turn,
)
from ppma.hyper_agent.adapters.agents._codex_session import (
    BUSY,
    COMPACTED,
    DELTA,
    MAX_INPUT_CHARS,
    NO_SESSION,
    RESUMED,
    TOO_LARGE,
    CodexSession,
    SessionKey,
    SessionPolicy,
    SessionStore,
    compacted,
    forget,
    max_context_window,
    opened,
    part_turn,
    resumable,
    resumed_turn,
    sections,
    session_key,
    split_prompt,
    valid_thread_id,
)
from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_hard_cost
from ppma.hyper_agent.adapters.agents._media import FileResolver, resolve_attachments
from ppma.hyper_agent.adapters.agents._reason import event_reason, stderr_reason
from ppma.hyper_agent.adapters.agents._render import (
    RawAnswer,
    ReAsk,
    add_usage,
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
    DEFAULT_ASK_SECONDS,
    AskAnswer,
    AskRequest,
    ModelProvenance,
    PermanentInferenceError,
    TransientInferenceError,
    Usage,
)
from ppma.hyper_agent.ports.ask import LiveInputSource
from ppma.hyper_agent.ports.errors import BudgetExhaustedError, ProviderUnavailableError

CliKind = Literal["codex", "opencode"]


logger = logging.getLogger(__name__)

MAX_CLI_ANSWER_CHARS = 1024 * 1024
MAX_CLI_ANSWER_EVENTS = 100_000


class _EventCollector:
    """Incremental bounded JSONL parser. Tool stdout is never retained."""

    def __init__(self, kind: CliKind, on_thread: Callable[[str], None] | None = None) -> None:
        self.kind = kind
        self._on_thread = on_thread
        self.parts: list[str] = []
        self.size = 0
        self.count = 0
        self.request_id: str | None = None
        self.thread_id: str | None = None
        self.completed = False
        self.error: PermanentInferenceError | None = None
        self.input = _Count()
        self.output = _Count()
        self.cache_read = _Count()
        self.cache_write = _Count()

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
            # The CLI's own words say why (a usage limit, a timeout): kept, redacted (#1345).
            reason = event_reason(event)
            error = ProviderUnavailableError(
                f"{self.kind}: provider reported failure" + (f": {reason}" if reason else "")
            )
            error.reason = reason
            raise error
        if self.kind == "codex":
            if event_type == "thread.started" and valid_thread_id(event.get("thread_id")):
                # Named as soon as codex announces it, so a turn that fails later can still
                # have its session file deleted (review F2).
                self.thread_id = event["thread_id"]
                if self._on_thread is not None:
                    self._on_thread(event["thread_id"])
            if event_type == "turn.completed":
                self.completed = True
                self._turn_usage(event.get("usage"))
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
                self._step_usage(event.get("part"))
            self.request_id = str(event["sessionID"]) if event.get("sessionID") else self.request_id

    def _turn_usage(self, usage: object) -> None:
        """Codex's turn totals: ``input_tokens`` already holds the cached part; no writes (#776)."""
        usage = usage if isinstance(usage, dict) else {}
        self.input.add(usage.get("input_tokens"))
        self.output.add(usage.get("output_tokens"))
        self.cache_read.add(usage.get("cached_input_tokens"))

    def _step_usage(self, part: object) -> None:
        """One opencode step: its ``input`` excludes the cache, so the cache is added (#776)."""
        tokens = part.get("tokens") if isinstance(part, dict) else None
        tokens = tokens if isinstance(tokens, dict) else {}
        cache = tokens.get("cache")
        cache = cache if isinstance(cache, dict) else {}
        self.input.add(tokens.get("input"))
        self.input.add(cache.get("read"))
        self.input.add(cache.get("write"))
        self.output.add(tokens.get("output"))
        self.output.add(tokens.get("reasoning"))
        self.cache_read.add(cache.get("read"))
        self.cache_write.add(cache.get("write"))

    def usage(self) -> Usage:
        """The reported tokens; a cache count is unknown unless every report carried it (#776).

        ``input_tokens`` is a plain count (a missing report adds 0, as in every adapter), so a
        cache count is also unknown when the input total is incomplete: a known cache count
        always comes with a complete total to divide it by.
        """
        complete = self.input.known() is not None
        return Usage(
            input_tokens=self.input.total,
            output_tokens=self.output.total,
            cache_read_tokens=self.cache_read.known() if complete else None,
            cache_write_tokens=self.cache_write.known() if complete else None,
        )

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


class _Count:
    """A token count summed over a run's usage reports; any missing or malformed one is noted."""

    def __init__(self) -> None:
        self.total = 0
        self.seen = False
        self.missing = False

    def add(self, value: object) -> None:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            self.total += value
            self.seen = True
        else:
            self.missing = True

    def known(self) -> int | None:
        """The sum, or ``None`` when no report or not every report carried the count."""
        return self.total if self.seen and not self.missing else None


def parse_events(kind: CliKind, stdout: bytes) -> tuple[str, str | None]:
    """Parse an in-memory fixture; live runners feed events incrementally."""
    events = _EventCollector(kind)
    for line in stdout.splitlines():
        events.feed(line)
    return events.result()


def _workdir_slug(text: str) -> str:
    """A filesystem-safe name for a model id; an empty one reads as ``default``."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("._-")
    return safe or "default"


def _default_workdir_root() -> Path:
    """The base of the Core asks' stable working directories (#951).

    Codex puts its environment context (``cwd`` among it) before PPMA's prompt, so a random
    directory per ask starts the provider's prompt cache at zero. The directory must lie
    outside every hidden path — the config dir (the owner token) and the data dir are mounted
    empty over the child — because the agent has to read its own ``cwd``.
    """
    global _fallback_root
    # Windows does not provide os.getuid() or a reliable POSIX permission check.
    # Use the private per-process fallback there rather than trust a predictable path.
    if hasattr(os, "getuid"):
        root = Path(tempfile.gettempdir()) / f"ppma-cli-{os.getuid()}"
        with contextlib.suppress(OSError):  # pre-created file or untrusted dir: fallback
            root.mkdir(mode=0o700, exist_ok=True)
        if _ours(root):
            return root
    with _fallback_lock:  # asks reach here on worker threads: one fallback per process (F5)
        if _fallback_root is None:  # removed at exit
            _fallback_root = Path(tempfile.mkdtemp(prefix="ppma-cli-"))
            atexit.register(shutil.rmtree, _fallback_root, ignore_errors=True)
        return _fallback_root


_fallback_root: Path | None = None
"""The private root used when the stable one is not ours (review F4: one per process)."""

_fallback_lock = threading.Lock()

_core_slots: dict[Path, set[int]] = {}
"""In-use stable cwd slots for concurrent Core asks; remove idle entries (#951)."""

_core_slots_lock = threading.Lock()
"""Protects the slot table across event loops/threads (F12), never across awaits."""

CANCEL_CLEANUP_GRACE_SECONDS = 5.0
"""Maximum cancellation delay before an unfinished cleanup owns its slot asynchronously."""


def _acquire_core_slot(base: Path) -> tuple[Path, int]:
    """Claim the lowest unused stable cwd slot synchronously, before any await.

    Overlapping asks never see each other's cwd files, yet neither queues behind
    a model call. Later non-overlapping asks reuse slot 0 and its stable prompt
    prefix. The map tracks active asks only, so it cannot grow with old models.
    """
    with _core_slots_lock:
        slots = _core_slots.setdefault(base, set())
        index = 0
        while index in slots:
            index += 1
        slots.add(index)
    return (base if index == 0 else base.with_name(f"{base.name}-slot-{index}")), index


def _release_core_slot(base: Path, index: int) -> None:
    """Release a slot only after cleanup or CLI execution has really finished."""
    with _core_slots_lock:
        slots = _core_slots[base]
        slots.remove(index)
        if not slots:
            del _core_slots[base]


def _instance_tag(hidden: Sequence[Path]) -> str:
    """A short tag for one PPMA instance: its hidden paths include its own data dir.

    One process holds a data dir at a time (``ppma.lock``), so two PPMA processes of one user
    never share a working directory, while one instance keeps its directory across restarts."""
    joined = "\n".join(sorted(str(path) for path in hidden))
    return hashlib.sha256(joined.encode()).hexdigest()[:8]


def _ours(path: Path) -> bool:
    """Whether ``path`` is a real directory this user owns that no one else may enter.

    A shared temp dir lets another user create the name first; such a directory (or a
    symlink) is never used, and the caller falls back to a private ``mkdtemp``."""
    if not hasattr(os, "getuid"):
        return False
    try:
        info = path.lstat()
    except OSError:
        return False
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
    )


def _empty_dir(path: Path) -> None:
    """Create ``path`` if needed and remove whatever it holds (without following symlinks).

    A symlink or non-directory at ``path`` itself is removed first, so a link planted there is
    never followed into another directory's contents (review F2)."""
    with contextlib.suppress(FileNotFoundError):
        if not stat.S_ISDIR(path.lstat().st_mode):
            path.unlink()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    for child in path.iterdir():
        # Only real directories may be traversed. FIFOs/sockets/devices must be unlinked
        # directly: passing them to rmtree can leave them behind or block (#959 F6).
        if stat.S_ISDIR(child.lstat().st_mode):
            shutil.rmtree(child)
        else:
            child.unlink(missing_ok=True)


class CliAgent:
    """A sandboxed, one-shot non-interactive CLI model provider."""

    max_calls_per_attempt: int = 2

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
        cwd: Path | None = None,
        workspace: bool = False,
        workdir_root: Path | None = None,
        session: bool = False,
        session_policy: SessionPolicy | None = None,
        live_run: LiveRunner = run_live_turn,
    ) -> None:
        self.kind = kind
        self._clock = clock
        self._hidden = tuple(hidden)
        self._model = model
        self._files = files
        self._command = command or kind
        self._run = run
        self._sandbox = sandbox
        self._cwd = cwd
        self._workspace = workspace
        self._workdir_root = workdir_root
        # #1199: codex Core asks resume one session per partition, so the cache key holds.
        self._sessions = (
            SessionStore(session_policy) if session and kind == "codex" and not workspace else None
        )
        self._window: int | None = None
        """The model's largest context window for sessions, once found (``None``: not yet)."""
        self._live_run = live_run
        """How a live mission ask runs its session: the app-server client, or a stub in tests."""

    @property
    def name(self) -> str:
        return self.kind

    def _argv(
        self,
        request: AskRequest,
        *,
        keep: bool = False,
        resume: str | None = None,
        window: int | None = None,
    ) -> tuple[str, ...]:
        """The CLI's argv. Codex takes the ask's ``effort`` as ``model_reasoning_effort`` (over
        the user's own ``config.toml``, #688); opencode run has no such flag and ignores it.
        Neither CLI takes an output-token cap. With ``workspace`` set (a mission's dispatch,
        #855) the CLI may edit files in its working directory: codex runs
        ``--sandbox workspace-write`` instead of read-only, opencode under its ``build`` agent
        instead of ``plan``. ``keep`` lets codex write the session so a later ask can resume it,
        and ``resume`` names the session this ask continues (#1199). A Core ask runs without
        the owner's codex plugins (#1199). ``window`` is the context window a session runs with,
        with no compaction below it, so codex never summarises a session (#1199)."""
        if self.kind == "codex":
            args = [
                self._command,
                "exec",
                "--json",
                *(() if keep or resume else ("--ephemeral",)),
                "--sandbox",
                "workspace-write" if self._workspace else "read-only",
                "--skip-git-repo-check",
            ]
        else:
            args = [
                self._command,
                "run",
                "--format",
                "json",
                "--agent",
                "build" if self._workspace else "plan",
            ]
        if self._model:
            args += ["--model", self._model]
        if self.kind == "codex" and request.budget.effort is not None:
            args += ["-c", f'model_reasoning_effort="{request.budget.effort}"']
        if self.kind == "codex" and not self._workspace:
            # A Core ask needs none of the owner's plugins, and their skills list differs run
            # to run: on resume it rewrote the prompt's start, so nothing was cached (#1199).
            args += ["--disable", "plugins"]
        if self.kind == "codex" and (keep or resume) and window is not None:
            args += [
                "-c",
                f"model_context_window={window}",
                "-c",
                f"model_auto_compact_token_limit={window}",
            ]
        if self.kind == "codex":
            if resume is not None:
                args += ["resume", resume]
            args.append("-")
        return tuple(args)

    def _core_workdir(self) -> Path:
        """The one stable, empty working directory of every Core ask for this kind and model.

        A fresh ``mkdtemp`` per ask made codex's environment prefix (which carries ``cwd``)
        differ every time, so the provider's prompt cache could never reach #804's ordering
        (#951). The directory is never removed; a leftover from an interrupted run is cleared
        first. Isolation is unchanged: the sandbox still hides the owner token and the data
        dir, and this path lies outside both so the read-only child can start in it.
        """
        workdir = self._core_path()
        _empty_dir(workdir)
        return workdir

    def _core_path(self, partition: str | None = None) -> Path:
        """Where this kind and model's Core asks run (the root is chosen once per agent).

        ``partition`` (``_partition``) gives a session partition its own base (#1399, #1402): a
        codex session belongs to its cwd slot, and slots are taken lowest-free, so with a shared
        base any other ask on slot 0 pushed this partition's next ask to a slot with no session,
        a fresh full-surface start."""
        if self._workdir_root is None:
            self._workdir_root = _default_workdir_root()
        model_id = self._model or ""
        # The readable slug alone collides for names such as "model/a" and "model_a".
        digest = hashlib.sha256(model_id.encode()).hexdigest()[:10]
        name = f"{self.kind}-{_workdir_slug(model_id)[:48]}-{digest}-{_instance_tag(self._hidden)}"
        if partition is not None:
            name = f"{name}-{partition}"
        return self._workdir_root / name

    def _partition(self, space: str, request: AskRequest) -> str:
        """The base-name suffix of the session partition ``request`` of ``space`` belongs to.

        It is the whole ``SessionKey`` minus its workdir (the model is already in the base):
        asks of one task in another space, at another effort or with other labels hold other
        sessions, so on a shared base they pushed each other off their warm slots (#1402). Its
        representation is one of those fields (#1979): a session remembers the sections it was
        built on, so the full surface and a menu of the same task are different sessions and each
        needs its own slot - otherwise they take each other's warm cwd and every switch pays a
        fresh full-surface start."""
        labels = None if request.sensitivity is None else sorted(request.sensitivity)
        representation = sorted(sections(request))
        key = json.dumps([space, request.task, request.budget.effort, labels, representation])
        digest = hashlib.sha256(key.encode()).hexdigest()[:10]
        return f"{_workdir_slug(request.task)[:40]}-{digest}"

    async def ask(self, request: AskRequest) -> AskAnswer:
        # Codex/OpenCode can issue an unbounded number of internal paid calls, and report no
        # cost, so a held attempt ceiling bounds nothing. No verified hard ceiling exists;
        # refuse before cwd claims or spawning.
        refuse_unverified_hard_cost(request, bounded_attempt=False)
        started = time.monotonic()
        request = _within_text_budget(
            await asyncio.to_thread(resolve_attachments, request, self._files)
        )

        def remaining() -> float:
            budget = request.budget.max_seconds
            if budget is None:  # an ask that leaves the wall bound to the deployment
                budget = DEFAULT_ASK_SECONDS
            left = budget - (time.monotonic() - started)
            if request.deadline is not None:
                left = min(left, (request.deadline - self._clock()).total_seconds())
            if left <= 0:
                raise TransientInferenceError(f"{self.kind}: request time budget exhausted")
            return left

        remaining()
        # Missions retain their own workspace. Core asks use stable *independent*
        # directories when concurrent, instead of serializing provider calls (F8).
        # The slot claim is protected by a short threading lock, so even
        # different event loops never claim the same cwd. Slot zero stays stable.
        space = ASK_SPACE.get()
        partition = None
        if self._cwd is not None:
            workdir = self._cwd
            base = None
            index = None
        else:
            # A session-mode codex ask keeps to its partition's own slots (#1399, #1402); an
            # ask with no space opens no session, so it never takes a partition's slot.
            if self._sessions is not None and space is not None and resumable(request):
                partition = self._partition(space, request)
            base = await asyncio.to_thread(self._core_path, partition)
            workdir, index = _acquire_core_slot(base)
        deferred_release = False
        try:
            if base is not None:
                # A cancelled asyncio.to_thread await cannot stop its worker.
                # Keep the directory slot claimed until cleanup actually ends,
                # even when the cancellation grace period expires (F7/F11).
                clearing = asyncio.create_task(asyncio.to_thread(_empty_dir, workdir))
                try:
                    await asyncio.shield(clearing)
                except asyncio.CancelledError:
                    assert index is not None
                    slot_base, slot_index = base, index
                    deferred_release = True

                    def release_after_clear(task: asyncio.Task[None]) -> None:
                        with contextlib.suppress(Exception, asyncio.CancelledError):
                            task.result()
                        _release_core_slot(slot_base, slot_index)

                    clearing.add_done_callback(release_after_clear)
                    # A hung cleanup retains its slot for the done callback,
                    # but must not block cancellation forever (F11).
                    # Cancellation must remain Cancellation even if cleanup
                    # subsequently fails with an OSError or another exception (F14).
                    with contextlib.suppress(Exception, asyncio.CancelledError):
                        await asyncio.wait_for(
                            asyncio.shield(clearing),
                            timeout=CANCEL_CLEANUP_GRACE_SECONDS,
                        )
                    raise
            remaining()
            if partition is not None:
                assert index is not None
                assert space is not None
                return await self._in_session(request, space, workdir, remaining, index)
            if request.live is not None and self.kind == "codex":
                return await self._live(request, workdir, remaining)
            argv = self._wrapped(self._argv(request))
            prompt = render_prompt(request)

            async def call(reask: ReAsk | None) -> RawAnswer:
                text = prompt
                if reask is not None:
                    text += f"\n\n### PREVIOUS ANSWER\n{reask.previous}\n\n{reask.text}"
                raw, _, _ = await self._once(argv, text, workdir, remaining())
                return raw

            return await answer_with_reask(request, call)
        finally:
            if base is not None and not deferred_release:
                assert index is not None
                _release_core_slot(base, index)

    def _wrapped(self, argv: tuple[str, ...]) -> tuple[str, ...]:
        """``argv`` inside the OS sandbox; no sandbox means the agent does not run."""
        try:
            return self._sandbox(argv, self._hidden, environ=os.environ)
        except SandboxUnavailable as exc:
            raise PermanentInferenceError(f"{self.kind}: {exc}") from exc

    def _live_argv(self) -> tuple[str, ...]:
        """The app server's argv: the transport a mission's turn takes input over (#279).

        ``codex exec`` takes one prompt and exits, so it has no channel for input that arrives
        mid-run. The app server keeps a turn open and ``turn/steer`` adds input to it while it
        runs (``codex app-server generate-json-schema`` names both). Only codex live asks take
        this path; every other ask keeps the one-shot ``exec``.
        """
        return (self._command, "app-server", "--listen", "stdio://")

    async def _live(
        self, request: AskRequest, workdir: Path, remaining: Callable[[], float]
    ) -> AskAnswer:
        """``request`` answered in a codex session whose turn takes input while it runs (#279).

        The turn's last agent message is the answer to everything the turn was given, the prompt
        and each steer alike. A session that fails is asked again as a new one and replays what
        the failed one had already taken from the mailbox; a re-ask after a shape failure replays
        nothing, that input having already run in the answer being corrected.
        """
        inbox = request.live
        assert inbox is not None
        prompt = render_prompt(request)

        async def call(reask: ReAsk | None) -> RawAnswer:
            text = prompt
            if reask is not None:
                text += f"\n\n### PREVIOUS ANSWER\n{reask.previous}\n\n{reask.text}"
            if len(text) > MAX_INPUT_CHARS:
                # The whole turn's input, the correction it carries included, is what codex
                # refuses; the prompt alone fitting is not enough (#279 review F3).
                raise BudgetExhaustedError(
                    f"codex: the turn's input is {len(text):,} characters; codex accepts at "
                    f"most {MAX_INPUT_CHARS:,} in one turn"
                )
            return await self._live_once(
                text,
                workdir,
                remaining(),
                inbox,
                effort=request.budget.effort,
                replay=inbox.taken() if reask is None else (),
            )

        return await answer_with_reask(request, call)

    async def _live_once(
        self,
        text: str,
        workdir: Path,
        timeout: float,
        inbox: LiveInputSource,
        *,
        effort: str | None,
        replay: tuple[str, ...],
    ) -> RawAnswer:
        """One app-server turn of ``text``, and the input the mailbox hands over while it runs."""
        turn = LiveTurn(
            argv=self._wrapped(self._live_argv()),
            prompt=text,
            timeout=timeout,
            env=child_env(os.environ),
            cwd=workdir,
            inbox=inbox,
            model=self._model,
            effort=effort,
            sandbox="workspace-write" if self._workspace else "read-only",
            replay=replay,
        )
        try:
            answer: LiveAnswer = await self._live_run(turn)
        except TimeoutError as exc:
            raise TransientInferenceError(f"{self.kind}: timeout") from exc
        except OSError as exc:
            raise ProviderUnavailableError(f"{self.kind}: CLI unavailable") from exc
        return RawAnswer(
            text=answer.text,
            usage=answer.usage,
            provenance=answer.provenance(clock=self._clock, model=self._model),
        )

    def retire_sessions(self) -> None:
        """Retire every codex session this agent holds; it is being replaced (review F4)."""
        if self._sessions is not None:
            self._sessions.close()

    async def _once(
        self,
        argv: tuple[str, ...],
        text: str,
        workdir: Path,
        timeout: float,
        on_thread: Callable[[str], None] | None = None,
    ) -> tuple[RawAnswer, str | None, bool]:
        """One CLI run of ``text``: its answer, the codex session it ran in if named, and whether
        every usage report carried the input count (an unknown count is not a zero, review F2).
        ``on_thread`` hears the session id as soon as codex names it, before the run ends.

        Codex refuses a turn over ``MAX_INPUT_CHARS``; that is the request's size, not an engine
        outage, so it is refused here, before spawning, naming the limit (#1261)."""
        if self.kind == "codex" and len(text) > MAX_INPUT_CHARS:
            raise BudgetExhaustedError(
                f"codex: the prompt is {len(text):,} characters; codex accepts at most "
                f"{MAX_INPUT_CHARS:,} in one turn"
            )
        events = _EventCollector(self.kind, on_thread)
        invocation = Invocation(
            argv=argv,
            stdin=text.encode(),
            timeout=timeout,
            env=child_env(os.environ),
            cwd=workdir,
            stdout_line=events.feed,
        )
        try:
            result: CompletedRun = await self._run(invocation)
        except TimeoutError as exc:
            raise TransientInferenceError(f"{self.kind}: timeout") from exc
        except OSError as exc:
            raise ProviderUnavailableError(f"{self.kind}: CLI unavailable") from exc
        if result.returncode:
            error = ProviderUnavailableError(f"{self.kind}: CLI exited {result.returncode}")
            error.reason = stderr_reason(result.stderr)
            raise error
        answer, request_id = events.result(dropped_events=result.dropped_events)
        raw = RawAnswer(
            text=answer,
            usage=events.usage(),
            provenance=ModelProvenance(
                adapter=self.kind, model=self._model, at=self._clock(), request_id=request_id
            ),
        )
        return raw, events.thread_id, events.input.known() is not None

    async def _in_session(
        self,
        request: AskRequest,
        space: str,
        workdir: Path,
        remaining: Callable[[], float],
        slot: int = 0,
    ) -> AskAnswer:
        """``request`` answered in its partition's codex session, resumed or fresh (#1199).

        A resumed turn sends only what changed since the session last saw each section; one
        whose new material is most of a fresh prompt (a surface rebase) retires the session and
        starts a fresh one instead. A failed turn retires its session: the next ask is fresh. A
        resumed turn whose input shrank was compacted by codex: its answer rested on a summary,
        so the session retires and the ask is answered again in a fresh one.
        """
        store = self._sessions
        assert store is not None
        if not self._window:
            # Only a found window is kept: codex may write its model list after this ask, so an
            # unknown one is looked up again next time (review F1).
            self._window = await asyncio.to_thread(max_context_window, self._model or None)
        window = self._window
        key = session_key(space, workdir, self._model, request)
        current, reason = store.take(key, time.monotonic())
        if reason == NO_SESSION and slot > 0:
            # Its task's slot 0 is held by another ask of the task: an overlap (#1382 F2).
            reason = BUSY
        try:
            return await self._in_partition(
                request, workdir, remaining, store, key, current, reason, window, slot
            )
        finally:
            store.release(key)

    async def _in_partition(
        self,
        request: AskRequest,
        workdir: Path,
        remaining: Callable[[], float],
        store: SessionStore,
        key: SessionKey,
        current: CodexSession | None,
        reason: str,
        window: int | None,
        slot: int = 0,
    ) -> AskAnswer:
        """``_in_session`` once its partition's session is taken (``current``, or ``None`` for
        ``reason``); logs whether the ask resumes and why not (#1380)."""
        prompt = render_prompt(request)
        turn = resumed_turn(request, current.shown) if current is not None else None
        if current is not None and turn is not None:
            if turn.new_chars >= store.policy.delta_ratio * len(prompt):
                reason = DELTA
            elif len(turn.text) > MAX_INPUT_CHARS:
                reason = TOO_LARGE
            if reason != RESUMED:
                forget(current.thread_id)
                current = turn = None
        _log_session(request.task, current is not None, reason, slot)

        started: list[str] = []

        def named(thread_id: str) -> None:
            opened(thread_id)
            started.append(thread_id)

        async def fresh(reask: ReAsk | None) -> RawAnswer:
            nonlocal current
            text = prompt
            if reask is not None:
                text += f"\n\n### PREVIOUS ANSWER\n{reask.previous}\n\n{reask.text}"
            parts = split_prompt(text)
            if len(parts) > 1:
                return await split(parts)
            argv = self._wrapped(self._argv(request, keep=True, window=window))
            raw, thread_id, counted = await self._once(argv, text, workdir, remaining(), named)
            if thread_id is None:
                return raw
            if not counted:
                # No input count: the session's size and running totals are unknown from the
                # start, so it is not kept (review F7).
                forget(thread_id)
                return raw
            current = CodexSession(
                thread_id=thread_id,
                shown=sections(request),
                base_tokens=raw.usage.input_tokens,
                last_tokens=raw.usage.input_tokens,
                used_at=time.monotonic(),
            )
            current.charge(raw.usage)
            return raw

        async def split(parts: list[str]) -> RawAnswer:
            """A fresh session from a prompt too long for one turn: one turn per part (#1261).

            The answer is the last part's. The session is kept only when every part reported
            its input count and none lost history: otherwise its running totals cannot be
            followed, or codex compacted it between the parts, so it retires (as in ``call``,
            review F1, F2). The session started with this ask, so the ask's usage is codex's
            last running totals (F3).
            """
            nonlocal current
            count = len(parts)
            argv = self._wrapped(self._argv(request, keep=True, window=window))
            first = part_turn(1, count, parts[0])
            raw, thread_id, counted = await self._once(argv, first, workdir, remaining(), named)
            if thread_id is None:
                # The request's size, not the engine, is what needs a session (review F4).
                raise BudgetExhaustedError(
                    f"codex: the prompt is over the {MAX_INPUT_CHARS:,}-character limit of one "
                    "turn, and codex named no session to send it in parts"
                )
            session = CodexSession(
                thread_id=thread_id,
                shown=sections(request),
                base_tokens=raw.usage.input_tokens,
                last_tokens=raw.usage.input_tokens,
                used_at=time.monotonic(),
            )
            session.charge(raw.usage)
            kept = counted
            reported = raw.usage if counted else None
            calls = raw.calls
            resume = self._wrapped(self._argv(request, resume=thread_id, window=window))
            for index, part in enumerate(parts[1:], start=2):
                before = session.last_tokens
                text = part_turn(index, count, part)
                raw, _, counted = await self._once(resume, text, workdir, remaining())
                calls += raw.calls
                if not counted:
                    kept = False
                    continue
                reported = raw.usage
                turn = session.charge(raw.usage)
                if compacted(turn.input_tokens, before, text):
                    kept = False
            last = raw.usage
            usage = replace(
                last,
                input_tokens=reported.input_tokens if reported is not None else 0,
                cache_read_tokens=last.cache_read_tokens if reported is last else None,
            )
            if kept:
                # The session's size is what the whole prompt came to, not its first part.
                session.base_tokens = session.last_tokens
                current = session
            else:
                forget(thread_id)
            return replace(raw, usage=usage, calls=calls)

        async def call(reask: ReAsk | None) -> RawAnswer:
            nonlocal current
            if current is None:
                return await fresh(reask)
            text = reask.text if reask is not None else turn.text if turn is not None else prompt
            argv = self._wrapped(self._argv(request, resume=current.thread_id, window=window))
            before = current.last_tokens
            raw, _, counted = await self._once(argv, text, workdir, remaining())
            if not counted:
                # Without the input count codex's running totals cannot be followed, so a later
                # turn could be misread as a compaction: keep this answer, retire the session (F5).
                # The output it did report is still a running total: only this turn's share is
                # charged (F6).
                output = max(0, raw.usage.output_tokens - current.totals.output)
                forget(current.thread_id)
                current = None
                return replace(raw, usage=replace(raw.usage, output_tokens=output))
            usage = current.charge(raw.usage)
            if compacted(usage.input_tokens, before, text):
                # A session's input only grows; less means codex compacted it (#1199).
                forget(current.thread_id)
                current = None
                try:
                    remaining()
                except TransientInferenceError:
                    # No time left to answer again: keep this answer, as before sessions, rather
                    # than turn it into a failure; the session is retired all the same (F3).
                    return replace(raw, usage=usage)
                # Logged only once a fresh run follows, never for a kept answer (#1381 F1).
                _log_session(request.task, False, COMPACTED, slot)
                again = await fresh(reask)
                return replace(
                    again, usage=add_usage(usage, again.usage), calls=raw.calls + again.calls
                )
            if reask is None:
                current.shown = sections(request)
                current.turns += 1
            current.used_at = time.monotonic()
            return replace(raw, usage=usage)

        try:
            answer = await answer_with_reask(request, call)
        except BaseException:
            # A failed or cancelled turn retires its session, a first turn's included: its id
            # was noted when codex named it, before the turn failed (review F2).
            for thread_id in {*started, *([current.thread_id] if current else [])}:
                forget(thread_id)
            raise
        if current is not None:
            store.keep(key, current)
        return answer


def _log_session(task: str, resumed: bool, reason: str, slot: int) -> None:
    """One line per Core ask on a codex session: resumed, or fresh and why (#1380), and its cwd
    slot (#1399). Names and numbers only, never prompt text, so the log can attribute restarts."""
    logger.info(
        "codex session task=%s start=%s reason=%s slot=%d",
        task,
        "resume" if resumed else "fresh",
        reason,
        slot,
    )
