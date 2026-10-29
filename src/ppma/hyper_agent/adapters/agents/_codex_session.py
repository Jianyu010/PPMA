"""Codex Core asks in one resumed session per partition, so the prompt cache holds (#1199).

Codex tags every request with a prompt-cache key tied to its session, and the provider uses it
to decide where to look for a cached prefix. One ``codex exec --ephemeral`` per ask is one new
session each time, so nothing past Codex's own preamble ever hits, however stable PPMA's prompt
is (#677, #783). Here a Core ask resumes the session the same partition used last
(``codex exec resume``) and sends only what changed since that session last saw each block:

- a block the session already holds verbatim is named as unchanged;
- a block that grew at its end (the stable surface layout's changes log, #1056) is sent as
  "the previous version minus its last few lines, then these lines";
- anything else (the time, the event, a rewritten block) is sent whole and replaces it.

A session is retired, and the next ask starts a fresh one, when what has to be sent is most of
a fresh prompt anyway (the surface rebased: a flush), when its history has grown past its first
turn by ``growth_ratio``, after ``max_turns`` asks, or when it has been idle past the provider's
cache lifetime. A partition is the space (``ASK_SPACE``, which the Core sets while it handles
a trigger), the stable working directory slot (#951), the task, the model, the reasoning effort
and the ask's sensitivity labels: an ask never resumes another space's session, nor one that
holds material labelled differently from its own (ADR-0033), so a session cannot carry content
across spaces or past a clearance its asks do not have. An ask with no known space never uses
a session. Codex reports a resumed session's usage as running totals; the
session keeps them so each ask is charged only its own turn. A retired session's rollout file
(Codex writes the conversation under ``$CODEX_HOME/sessions``) is deleted, and so is every
session still open when PPMA exits.

Codex accepts at most 1,048,576 characters in one turn, and a full-surface ask can be longer
(#1261). A fresh session's prompt over that is sent as several turns, cut at line ends; every
part but the last asks for a bare acknowledgement, and the last carries the question. A resumed
turn only sends what changed, so it fits unless the change itself is that large; then the
session starts fresh, split the same way.

Codex compacts a conversation (summarises it in place) once it nears the model's default
context window: a 390k-token surface was summarised to ~110k before the next turn, so that turn
missed the cache and, worse, a section named "unchanged" then meant a summary of it. A session
therefore runs with the model's largest context window (``max_context_window``, from Codex's own
model list) and no compaction below it; a resumed turn whose input still shrank was compacted,
and the ask is answered again in a fresh session (``cli_agents``). Core codex asks also run
without the owner's plugins
(``cli_agents``): the skills list they inject changed from run to run and, rebuilt on every
resume, moved the start of the prompt.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import re
import threading
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ppma.hyper_agent.adapters.agents._render import closing_instruction
from ppma.hyper_agent.ports import AskRequest, Usage

INSTRUCTIONS = "INSTRUCTIONS"
"""The section name of an ask's instructions in a session (they are a block like the others)."""

TOOLS = "TOOLS"
"""The section name of an ask's tool list in a session."""

RESUMED = "resumed"
NO_SESSION = "none"
BUSY = "busy"
IDLE = "idle"
MAX_TURNS = "max_turns"
GROWTH = "growth"
DELTA = "delta"
TOO_LARGE = "too_large"
COMPACTED = "compacted"
"""Why an ask resumed its partition's session or started a fresh one (#1380): there was none
(never opened, or retired after a failure, a flush or an unfollowable turn), another ask of the
partition held it (``BUSY``), it expired (``IDLE``, ``MAX_TURNS``, ``GROWTH``), what changed was
most of a fresh prompt (``DELTA``, a surface rebase) or too long for one turn (``TOO_LARGE``),
or codex compacted it (``COMPACTED``). Names only: they are logged, never prompt text."""

MAX_SWEPT = 256
"""The most swept-as-idle partitions a store remembers for attribution; oldest go first."""

MAX_DROPPED_LINES = 3
"""How many trailing lines of the previous version a grown block may rewrite (a list's
closing bracket and its last item's comma) and still be sent as a continuation."""

NEW_ASK = (
    "### NEW ASK\n"
    "This is a new, independent ask in the same session. Answer only this ask: the asks and "
    "answers earlier in this session are settled and are not to be revisited. The instructions "
    "of the first message still apply unless an INSTRUCTIONS section below replaces them. Each "
    "section below updates the latest version of that section this session has shown: "
    '"unchanged" keeps it as it is; "continues" keeps it except its last lines, as stated, '
    'and adds the lines given; a section given in full replaces it; "not part of this ask" '
    "means leave it out of this answer."
)
"""The head of every resumed turn: how to read the sections that follow it."""


@dataclass(frozen=True, slots=True)
class SessionPolicy:
    """When a session is retired and the next ask starts a fresh one."""

    idle_seconds: float = 600.0
    """Past this the provider's cache is cold: resuming would pay the whole history uncached."""
    max_turns: int = 64
    """A bound on how many asks one session answers."""
    growth_ratio: float = 0.5
    """Retire once the history has grown past the first turn by this fraction of it."""
    delta_ratio: float = 0.5
    """Start fresh when a turn's new material is at least this fraction of a fresh prompt."""


@dataclass(frozen=True, slots=True)
class SessionKey:
    """One partition: an ask resumes only a session whose key is equal to its own."""

    space: str
    workdir: Path
    task: str
    model: str | None
    effort: str | None
    labels: frozenset[str] | None
    representation: tuple[str, ...]
    """The section names this ask renders, sorted: its representation, not its content.

    A session holds what it has shown, so an ask whose sections differ from the ones a session
    remembers is not a turn of that session - it is a different rendering of the same task. The
    case the handoff names (§8.2) is the full surface giving way to a menu: the old blocks are
    then announced as "not part of this ask" while the session's history still holds them, so the
    first menu ask is charged the whole full-surface history. It is *not* cheaper than the ask it
    replaced, and it grows with each further menu ask.

    The names are the ones ``sections`` derives from the blocks the Core handed in -
    ``INSTRUCTIONS``, each block's label, ``TOOLS`` - so this stays a technical signature: it says
    which shape of prompt the session was built on, never what the prompt decided. No business
    task is added and the adapter judges no candidate (#1979, handoff §8.2). The one direction
    that must keep resuming is ``menu -> menu``: equal signatures are equal keys, so a compatible
    representation reuses its session rather than cold-starting on every ask.
    """


def session_key(space: str, workdir: Path, model: str | None, request: AskRequest) -> SessionKey:
    """The partition ``request`` of ``space`` belongs to in ``workdir``."""
    return SessionKey(
        space=space,
        workdir=workdir,
        task=request.task,
        model=model,
        effort=request.budget.effort,
        labels=request.sensitivity,
        representation=tuple(sorted(sections(request))),
    )


@dataclass(slots=True)
class Totals:
    """Codex's running usage totals for one session, as its last turn reported them."""

    input: int = 0
    cache_read: int | None = 0
    output: int = 0


@dataclass(slots=True)
class CodexSession:
    """One resumable Codex session and what it has shown of each section."""

    thread_id: str
    shown: dict[str, str]
    base_tokens: int
    last_tokens: int
    used_at: float
    turns: int = 1
    totals: Totals = field(default_factory=Totals)

    def idle(self, policy: SessionPolicy, now: float) -> bool:
        """Whether this session has been idle at or past ``policy.idle_seconds``.

        ``>=``, not ``>``: ``idle_seconds=0`` means "never resume", and ``time.monotonic()``
        advances in ticks of ~15.6 ms on Windows, so two asks of the same partition can read the
        same tick. With a strict bound that pair measured as zero idle time and the Windows
        session was resumed anyway (#466). At any other bound the difference is one tick.
        """
        return now - self.used_at >= policy.idle_seconds

    def expiry(self, policy: SessionPolicy, now: float) -> str | None:
        """Why this session must not be resumed, whatever the next ask holds (``IDLE``,
        ``MAX_TURNS`` or ``GROWTH``), or ``None`` while it may be (#1380)."""
        if self.idle(policy, now):
            return IDLE
        if self.turns >= policy.max_turns:
            return MAX_TURNS
        if self.last_tokens - self.base_tokens > policy.growth_ratio * self.base_tokens:
            return GROWTH
        return None

    def expired(self, policy: SessionPolicy, now: float) -> bool:
        """Whether this session must not be resumed, whatever the next ask holds."""
        return self.expiry(policy, now) is not None

    def charge(self, reported: Usage) -> Usage:
        """This turn's usage from Codex's running ``reported`` totals; the totals advance."""
        cache = reported.cache_read_tokens
        previous = self.totals
        turn = Usage(
            input_tokens=max(0, reported.input_tokens - previous.input),
            output_tokens=max(0, reported.output_tokens - previous.output),
            cache_read_tokens=(
                None
                if cache is None or previous.cache_read is None
                else max(0, cache - previous.cache_read)
            ),
            cache_write_tokens=reported.cache_write_tokens,
        )
        self.totals = Totals(reported.input_tokens, cache, reported.output_tokens)
        self.last_tokens = turn.input_tokens
        return turn


def sections(request: AskRequest) -> dict[str, str]:
    """The parts of ``request`` a session remembers: instructions, context blocks, tools.

    A label used twice gets a ``#n`` suffix, so every block keeps its own place."""
    found: dict[str, str] = {INSTRUCTIONS: request.instructions.rstrip()}
    for block in request.context:
        name = block.label
        count = 2
        while name in found:
            name = f"{block.label}#{count}"
            count += 1
        found[name] = block.content.rstrip()
    if request.tools:
        tools = [
            {"name": tool.name, "description": tool.description, "schema": dict(tool.schema)}
            for tool in request.tools
        ]
        found[TOOLS] = json.dumps(tools, sort_keys=True, ensure_ascii=False)
    return found


def _continuation(old: str, new: str) -> tuple[int, str] | None:
    """``new`` as ``old`` minus its last ``k`` lines plus a tail, if it grew at its end.

    ``None`` when more than :data:`MAX_DROPPED_LINES` of ``old`` would be rewritten."""
    old_lines = old.split("\n")
    new_lines = new.split("\n")
    common = 0
    for before, after in zip(old_lines, new_lines, strict=False):
        if before != after:
            break
        common += 1
    dropped = len(old_lines) - common
    if common == 0 or dropped > MAX_DROPPED_LINES or len(new_lines) <= common:
        return None
    return dropped, "\n".join(new_lines[common:])


MAX_INPUT_CHARS = 1_048_576
"""The most characters codex accepts in one turn (``input_too_large`` above it, #1261)."""

PART_CHARS = 1_000_000
"""The most characters of a prompt one turn of a split prompt carries, header aside (#1261)."""


MAX_CHARS_PER_TOKEN = 8
"""More characters per token than any prompt text comes to (prose ~4, JSON ~2.5)."""


def compacted(input_tokens: int, before: int, text: str) -> bool:
    """Whether a resumed turn of ``text``, ``input_tokens`` in all, lost history: it should hold
    the ``before`` tokens of the session so far plus at least ``len(text) / 8`` of its own.

    A plain "less than before" misses a compaction followed by a large turn (a split prompt's
    next part, #1261 review F2)."""
    return input_tokens < before + len(text) // MAX_CHARS_PER_TOKEN


def split_prompt(text: str, limit: int | None = None) -> list[str]:
    """``text`` cut at line ends into parts of at most ``limit`` (``PART_CHARS``) characters.

    A single line longer than ``limit`` is cut inside it. Joining the parts with nothing in
    between gives ``text`` back."""
    limit = PART_CHARS if limit is None else limit
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                parts.append("".join(current))
                current, size = [], 0
            parts.append(line[:limit])
            line = line[limit:]
        if size + len(line) > limit:
            parts.append("".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line)
    if current or not parts:
        parts.append("".join(current))
    return parts


def part_turn(index: int, count: int, part: str) -> str:
    """The text of part ``index`` (from 1) of ``count``: early parts are acknowledged only."""
    if index < count:
        head = (
            f"### PART {index} OF {count}\n"
            "This message is one part of a single request that is too long for one message; "
            "the rest follows. Do not answer yet: reply with exactly OK.\n\n"
        )
    else:
        head = (
            f"### PART {index} OF {count}\n"
            "This is the last part of the request: the parts before it and this one are one "
            "request. Answer it now.\n\n"
        )
    return head + part


@dataclass(frozen=True, slots=True)
class Turn:
    """A resumed turn: its text and how many characters of new material it sends."""

    text: str
    new_chars: int


def resumed_turn(request: AskRequest, shown: dict[str, str]) -> Turn:
    """The text of ``request`` as a turn in a session that has shown ``shown``."""
    current = sections(request)
    parts = [NEW_ASK]
    new_chars = 0
    for name, content in current.items():
        before = shown.get(name)
        if before == content:
            parts.append(f"### {name}: unchanged")
            continue
        grown = None if before is None else _continuation(before, content)
        if grown is not None:
            dropped, tail = grown
            lines = "line" if dropped == 1 else "lines"
            parts.append(
                f"### {name} (continues: the previous version without its last {dropped} "
                f"{lines}, then these lines)\n{tail}"
            )
            new_chars += len(tail)
        else:
            parts.append(f"### {name}\n{content}")
            new_chars += len(content)
    for name in shown:
        if name not in current:
            parts.append(f"### {name}: not part of this ask")
    parts.append(f"### QUESTION\n{request.question.rstrip()}")
    parts.append(closing_instruction(request))
    return Turn("\n\n".join(parts), new_chars)


def resumable(request: AskRequest) -> bool:
    """Whether ``request`` may run in a session: attachments and history never do."""
    return not request.attachments and not request.history


class SessionStore:
    """The open sessions of one agent, taken out while an ask uses one (thread-safe)."""

    def __init__(self, policy: SessionPolicy | None = None) -> None:
        self.policy = policy or SessionPolicy()
        self._sessions: dict[SessionKey, CodexSession] = {}
        self._busy: dict[SessionKey, int] = {}
        # Partitions whose session another partition's ``take`` retired as idle, oldest first,
        # so their next ask says ``IDLE``, not ``NO_SESSION`` (#1382 F3).
        self._swept: dict[SessionKey, None] = {}
        self._lock = threading.Lock()
        self._closed = False

    def take(self, key: SessionKey, now: float) -> tuple[CodexSession | None, str]:
        """The partition's session, removed from the store, or ``None``, and why (``RESUMED``,
        ``BUSY``, ``NO_SESSION`` or the session's expiry); stale ones retire. The partition
        counts as busy until ``release``, so a concurrent ask of it says ``BUSY`` (#1380)."""
        with self._lock:
            found = self._sessions.pop(key, None)
            busy = self._busy.get(key, 0) > 0
            self._busy[key] = self._busy.get(key, 0) + 1
            stale = [
                other for other, session in self._sessions.items() if session.idle(self.policy, now)
            ]
            retired = [self._sessions.pop(other) for other in stale]
            for other in stale:
                self._swept[other] = None
            while len(self._swept) > MAX_SWEPT:
                del self._swept[next(iter(self._swept))]
            swept = key in self._swept or key in stale
            self._swept.pop(key, None)
        if found is not None:
            reason = RESUMED
        elif busy:
            reason = BUSY
        else:
            reason = IDLE if swept else NO_SESSION
        if found is not None:
            expiry = found.expiry(self.policy, now)
            if expiry is not None:
                retired.append(found)
                found, reason = None, expiry
        for session in retired:
            forget(session.thread_id)
        return found, reason

    def release(self, key: SessionKey) -> None:
        """The ask that took ``key`` is done with it, whether it kept a session or not."""
        with self._lock:
            left = self._busy.get(key, 0) - 1
            if left > 0:
                self._busy[key] = left
            else:
                self._busy.pop(key, None)

    def keep(self, key: SessionKey, session: CodexSession) -> None:
        """Return ``session`` to the store; an older one under the same key retires, and so
        does ``session`` itself once the store is closed (its agent was replaced)."""
        with self._lock:
            if self._closed:
                older, session_kept = None, False
            else:
                older = self._sessions.get(key)
                self._sessions[key] = session
                session_kept = True
        if not session_kept:
            forget(session.thread_id)
        if older is not None and older.thread_id != session.thread_id:
            forget(older.thread_id)

    def close(self) -> None:
        """Retire every session, and any an in-flight ask returns later (review F4)."""
        with self._lock:
            self._closed = True
            retired = list(self._sessions.values())
            self._sessions.clear()
        for session in retired:
            forget(session.thread_id)

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)


_open: set[str] = set()
"""Every session this process has open, so their rollout files go when it exits."""

_open_lock = threading.Lock()

_THREAD_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
"""What a codex session id looks like (a UUID); nothing else is ever globbed or resumed."""


def valid_thread_id(thread_id: object) -> bool:
    """Whether ``thread_id`` is a plain session id: no glob or path characters (review F3)."""
    return isinstance(thread_id, str) and _THREAD_ID.fullmatch(thread_id) is not None


def opened(thread_id: str) -> None:
    """Note a session whose rollout file must be deleted when it retires or PPMA exits."""
    with _open_lock:
        _open.add(thread_id)


def codex_home() -> Path:
    """Where Codex keeps its state: ``$CODEX_HOME``, else ``~/.codex``."""
    configured = os.environ.get("CODEX_HOME")
    return Path(configured) if configured else Path.home() / ".codex"


def max_context_window(model: str | None) -> int | None:
    """``model``'s largest context window as Codex's own model list states it, or ``None``.

    No model means the owner's configured one (``config.toml``). Anything unreadable is
    ``None``: the session then keeps Codex's defaults, and a compaction is caught afterwards."""
    home = codex_home()
    try:
        if not model:
            # A blank model means the configured one, as ``--model`` is then left out (F4).
            with (home / "config.toml").open("rb") as config:
                configured = tomllib.load(config).get("model")
            model = configured if isinstance(configured, str) and configured.strip() else None
        if not model:
            return None
        listed = json.loads((home / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return None
    models = listed.get("models") if isinstance(listed, dict) else None
    for entry in models if isinstance(models, list) else ():
        if isinstance(entry, dict) and entry.get("slug") == model:
            window = entry.get("max_context_window")
            if isinstance(window, int) and not isinstance(window, bool) and window > 0:
                return window
    return None


def _rollouts(thread_id: str) -> Iterator[Path]:
    """The rollout files Codex wrote for ``thread_id`` (``sessions/YYYY/MM/DD/rollout-…``)."""
    root = codex_home() / "sessions"
    if not valid_thread_id(thread_id) or not root.is_dir():
        return iter(())
    return root.glob(f"*/*/*/rollout-*{thread_id}.jsonl")


def forget(thread_id: str) -> None:
    """Delete a retired session's rollout file; a missing one is fine."""
    with _open_lock:
        _open.discard(thread_id)
    with contextlib.suppress(OSError):
        for path in _rollouts(thread_id):
            path.unlink(missing_ok=True)


def _forget_all() -> None:
    with _open_lock:
        remaining = list(_open)
    for thread_id in remaining:
        forget(thread_id)


atexit.register(_forget_all)
