"""Wiring of the Epistemic Core v0: the agent table, the object graph, plug-ins from a directory.

Part of the composition root: the only place that builds agent adapters and hands them to the
v0 Core (invariant 6). ``build_agent`` picks the adapter (``fake``, ``claude-code``, ``openai``)
and wraps it for record/replay; ``wire_core`` builds the registry, Ingestor, Commander and the
facade over the shared stores; ``load_plugin_dir`` reads a suite's plug-ins (``*.json`` with
``kind``/``name``/``registered_by``/``body``, and ``guide.md``) for registration at startup.
``mission_harness`` is the tool-using harness for ``--agent claude-code``: a Claude Code process
per mission, confined to its workspace (#164).
"""

import contextlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

from ppma.api.auth import OWNER_TOKEN_PATH
from ppma.bootstrap.missions import MISSION_SECONDS
from ppma.bootstrap.trust import engine_trust
from ppma.common.delivery import PromotionPolicy, PromotionRules
from ppma.common.profiling import NO_PROFILING, ProfilingWiring
from ppma.core.calibration import Calibrator
from ppma.core.commander.commander import Commander
from ppma.core.commit import Committer
from ppma.core.credentials import ROTATION_GRACE
from ppma.core.expiry import ExpiryPolicy
from ppma.core.facade import EpistemicCore, PluginSeed
from ppma.core.ingestor.ingestor import Ingestor
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.layout import PRICE_RATIO, LayoutRender, SurfaceLayouts
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD
from ppma.core.views import Views
from ppma.core.workers.settings import (
    CAP,
    COMPACT_FACTOR,
    COMPACT_FLOOR,
    IDLE_AFTER,
    WorkerSettings,
)
from ppma.hyper_agent.adapters.agents._media import FileResolver
from ppma.hyper_agent.adapters.agents._sandbox import (
    SANDBOX_ENV,
    Sandboxer,
    SandboxUnavailable,
    confined,
    sandboxed,
)
from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent, CliKind
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.harnesses.roster import Candidate
from ppma.hyper_agent.adapters.harnesses.workspace import WorkspaceHarness
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.harness import Harness, live_input_of
from ppma.hyper_agent.ports.money import MoneyPolicy
from ppma.hyper_agent.ports.shadow import OutcomeJoin
from ppma.hyper_agent.ports.trust import EngineTrust
from ppma.runtime.ingress.router import Router
from ppma.storage.ports.read import EventLedgerReader, FileReader, StateReader

logger = logging.getLogger(__name__)

AGENTS = ("fake", "claude-code", "codex", "opencode", "openai")
"""The agents ``--agent`` can name; Codex and opencode are follow-ups (spec §13.2)."""

CLI_COMMANDS = {"claude-code": "claude", "codex": "codex", "opencode": "opencode"}
"""The executable each CLI agent kind runs; the engine manager shares it for detection (#855)."""

DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-5"
"""The model the headless Claude Code agent asks for unless ``--agent-model`` says otherwise."""

LIVE_AGENTS = frozenset({"claude-code", "codex", "opencode", "openai"})


def is_live(agent: str, inference_mode: str) -> bool:
    """Whether model calls really happen (sizes the lanes' retry backoff)."""
    return agent in LIVE_AGENTS and inference_mode != "replay"


AGENT_HIDDEN_PATHS = (OWNER_TOKEN_PATH.expanduser().parent,)
"""What an agent's child process may not read: PPMA's config dir (the owner token, ADR-0030).
Bootstrap adds the data dir (the database and imported files) when there is one (#164)."""

MISSION_TOOLS = ("default",)
"""Use the CLI's native tool set for every mission, including an empty workspace (#1466).
The HyperAgent adapter handles headless approvals and withholds web tools from a dispatch that
carries a sensitive label (#1466 F1); the process sandbox enforces isolation.
Repository checkout mode controls staging and patch collection, not tool availability."""


def _claude_engine_state(platform: str) -> tuple[Path, ...]:
    """Allow Claude's Unix temp dir without calling unavailable os.getuid on Windows."""
    paths = (Path.home() / ".claude",)
    if platform == "posix":
        return (*paths, Path("/tmp") / f"claude-{os.getuid()}")
    return paths


CLAUDE_ENGINE_STATE = _claude_engine_state(os.name)
"""Directories the ``claude`` CLI writes to run: ``~/.claude`` on every platform and,
on POSIX, ``/tmp/claude-<uid>``. The Unix temp path comes from a confined
``claude -p`` probe (CLI 2.1.296, 2026-10-17); native Windows has no Unix UID.
The Windows CLI sandbox remains fail-closed until a sandbox backend is supported."""

CLAUDE_GLOBAL_CONFIG = ".claude.json"
"""The CLI's global config file in its config dir: ``~/.claude.json``, or
``$CLAUDE_CONFIG_DIR/.claude.json`` when the owner set that variable."""

CLAUDE_ENGINE_FILES = (Path.home() / CLAUDE_GLOBAL_CONFIG,)
"""Files the ``claude`` CLI saves by a sibling ``.lock``/``.tmp.*`` and a rename (same probe):
writable as path prefixes on macOS (``_sandbox.confined``); on Linux the home is seeded with a
copy instead, because a bind mount cannot be renamed onto (``engine_home``, #450)."""

ENGINE_HOME = ".engine-home"
"""The directory a mission's child gets as its home on Linux (#450), under the sandbox root.
Its name is not a dispatch id, so ``missions.Sandbox.workspaces`` never lists it."""


CLAUDE_CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"
"""The CLI's config-dir variable. A mission's child inherits PPMA's environment, so an owner
who set it is read and written there, and the child's config dir is that directory (#450)."""


def seed_engine_home(home: Path, source: Path | None = None) -> Path:
    """``home`` seeded with the owner's global ``claude`` config (``source``), and returned.

    The CLI saves that file by writing ``.claude.json.tmp.*`` beside it and renaming it over the
    file. bubblewrap has no path prefix, so binding the file itself leaves a mount point and the
    rename fails with ``EBUSY``; a home directory bound in its place gives the CLI a writable
    directory to save into as usual (#450). The owner's newer file is copied over the seeded one;
    an older one is not, so a mission's own saves survive. The login itself is not copied: it
    stays in ``~/.claude``, which the sandbox binds writable.

    The copy is made in a temporary file and renamed into place, so a crash mid-copy cannot leave
    a truncated config whose newer mtime then keeps it from being seeded again, and concurrent
    missions each see one whole file. That temporary file is made by ``mkstemp``, under a random
    name and with ``O_EXCL``: the home is the mission's own writable ``$HOME``, so a fixed name
    there could be a link PPMA, outside the sandbox, would write through, and two seeds could
    share (and tear) one file (review of #450). No file, or an unreadable one, is not an error.
    """
    seeded = home / CLAUDE_GLOBAL_CONFIG
    owner = Path.home() / CLAUDE_GLOBAL_CONFIG if source is None else source
    try:
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not owner.is_file():
            return home
        try:
            seeded_at = seeded.stat().st_mtime_ns
        except FileNotFoundError:
            seeded_at = -1
        if owner.stat().st_mtime_ns <= seeded_at:
            return home
        descriptor, temporary = tempfile.mkstemp(dir=home, prefix=seeded.name + ".", suffix=".seed")
        renamed = False
        try:
            with os.fdopen(descriptor, "wb") as copy, owner.open("rb") as source_file:
                shutil.copyfileobj(source_file, copy)
                copy.flush()
                os.fsync(copy.fileno())
            shutil.copystat(owner, temporary)
            os.replace(temporary, seeded)
            renamed = True
        finally:
            if not renamed:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
    except OSError as exc:
        raise SandboxUnavailable(f"could not seed the engine home {home}: {exc}") from exc
    return home


def mission_engine_home(workspace_root: Path) -> Path:
    """The directory a mission's child gets as its home on Linux (#450): under the sandbox root,
    beside the dispatch workspaces, so the sandbox gains no writable path of its own."""
    return workspace_root / ENGINE_HOME


CLAUDE_ENGINE_READS = (
    Path.home() / ".local" / "bin",
    Path.home() / ".local" / "share" / "claude",
    Path.home() / "Library" / "Keychains",
)
"""What a mission's ``claude`` must read under the home directory, which is otherwise closed to
it: the installer's binary and its versions, and the macOS keychain files that hold its login
(secrets in them stay behind the keychain's own access rules). Found with ``sandbox-exec`` on
2026-10-17: ``claude -p`` answered with only these readable; ``~/.ssh`` and ``~/Documents`` were
not."""


def engine_reads(command: str = "claude") -> tuple[Path, ...]:
    """``CLAUDE_ENGINE_READS`` plus the directory the ``claude`` on PATH really lives in."""
    found = shutil.which(command)
    extra = (Path(os.path.realpath(found)).parent,) if found is not None else ()
    return (*CLAUDE_ENGINE_READS, *extra)


CODEX_ENGINE_STATE = (Path.home() / ".codex",)
"""Directories the codex CLI writes to run: its config, its login and its session state."""

OPENCODE_ENGINE_STATE = (
    Path.home() / ".config" / "opencode",
    Path.home() / ".local" / "share" / "opencode",
    Path.home() / ".auth",
)
"""Directories the opencode CLI writes to run: its config, its data and its credential store."""


def check_agent_sandbox() -> None:
    """Run ``true`` inside the agent sandbox once, so a missing or unusable one fails at startup.

    An installed sandbox can still be unusable (no unprivileged user namespaces, a bubblewrap
    older than ``--disable-userns``); running it is the only real check. Raises ``ValueError``.
    Skipped when the owner turned the sandbox off (``PPMA_AGENT_SANDBOX=off``).
    """
    if os.environ.get(SANDBOX_ENV) == "off":
        return
    try:
        probe = sandboxed(("true",), AGENT_HIDDEN_PATHS, environ=os.environ)
    except SandboxUnavailable as exc:
        raise ValueError(f"--agent claude-code: {exc}") from exc
    _run_probe(probe)


def probe_shell() -> str:
    """The POSIX shell the startup probe runs inside a mission's sandbox: a system one, outside
    the home the sandbox closes (``/bin/sh``, else ``/usr/bin/sh``, else the one on PATH, as on
    NixOS)."""
    for candidate in ("/bin/sh", "/usr/bin/sh"):
        if os.path.exists(candidate):
            return candidate
    return shutil.which("sh") or "/bin/sh"


def check_mission_sandbox(
    workspace_root: Path,
    hidden: Sequence[Path],
    engine_home: Path | None = None,
    config_dir_env: str | None = None,
) -> None:
    """``check_agent_sandbox`` for a mission's sandbox, at startup: the same ``confined``
    arguments a mission gets (``mission_sandbox``), and the probe writes inside the workspace
    root, so a host or a configuration where a mission's sandbox would not run fails now. That
    includes an owner-set ``config_dir_env`` whose directory the wall would refuse (#450)."""
    if os.environ.get(SANDBOX_ENV) == "off":
        return
    workspace_root.mkdir(parents=True, exist_ok=True)
    probe_file = workspace_root / ".ppma-sandbox-probe"
    # A system shell, with the path as its argument, not in the script: no shell parses the data
    # dir's name. Not PPMA's own Python: it lives under the home, which a mission may not read.
    write = (probe_shell(), "-c", 'echo ok > "$1"', "probe", str(probe_file))
    try:
        probe = mission_sandbox(
            workspace_root, engine_reads(), engine_home=engine_home, config_dir_env=config_dir_env
        )(write, hidden, environ=os.environ)
    except SandboxUnavailable as exc:
        raise ValueError(f"--agent claude-code: {exc}") from exc
    try:
        _run_probe(probe)
        if not probe_file.exists():
            raise ValueError(
                "--agent claude-code: the mission sandbox ran but could not write its workspace"
            )
    finally:
        probe_file.unlink(missing_ok=True)


def mission_sandbox(
    workspace: Path,
    reads: Sequence[Path],
    *,
    engine_state: Sequence[Path] = CLAUDE_ENGINE_STATE,
    engine_files: Sequence[Path] = CLAUDE_ENGINE_FILES,
    engine_home: Path | None = None,
    config_dir_env: str | None = None,
    platform: str = sys.platform,
) -> Sandboxer:
    """The ``Sandboxer`` of a mission's agent: ``confined`` to ``workspace`` and the engine's own
    state, the home closed but ``reads`` (#164). Another CLI engine passes its own state.

    ``engine_home`` is the directory a mission's child gets as its home on Linux, seeded with the
    owner's global config: bubblewrap cannot let the CLI save a config file it bound, and a home
    bound in its place can be saved into (#450). macOS keeps the prefix rule and ignores it.

    ``config_dir_env`` names the variable that moves the CLI's config dir (``CLAUDE_CONFIG_DIR``).
    The child inherits PPMA's environment, so when the owner set it, that directory — not the
    home — is where the CLI reads and saves its config: it joins the engine's own state, writable,
    and nothing is seeded into a home the CLI would not look at (#450 review)."""

    def sandbox(
        argv: Sequence[str], hidden: Sequence[Path], *, environ: Mapping[str, str]
    ) -> tuple[str, ...]:
        configured = environ.get(config_dir_env) if config_dir_env is not None else None
        seeded = None
        state = engine_state
        if configured:
            state = (*engine_state, _config_dir(Path(configured)))
        elif (
            engine_home is not None
            and platform.startswith("linux")
            and environ.get(SANDBOX_ENV) != "off"
        ):
            seeded = seed_engine_home(engine_home)
        return confined(
            argv,
            hidden,
            writable=(workspace, *state),
            writable_prefixes=engine_files,
            # The rest of the user's files are not the mission's: no ~/.ssh, no Documents.
            private=(Path.home(),),
            readable=reads,
            home=(Path.home(), seeded) if seeded is not None else None,
            platform=platform,
            environ=environ,
        )

    return sandbox


def _config_dir(path: Path) -> Path:
    """``path``, the owner's configured engine config dir, made if the CLI has not yet (#450).

    Made ``0o700`` like the engine home: the CLI keeps its config, and with the variable set
    possibly its credentials, there, and an existing directory keeps the mode its owner gave it.
    """
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise SandboxUnavailable(f"could not use the engine config dir {path}: {exc}") from exc
    return path


def cli_mission_sandbox(kind: str, workspace: Path) -> Sandboxer:
    """The mission sandbox of a codex or opencode dispatch (#855): Claude Code's wall with the
    CLI's own state writable instead, and the directory its binary lives in readable."""
    state: tuple[Path, ...]
    if kind == "codex":
        state = CODEX_ENGINE_STATE
    elif kind == "opencode":
        state = OPENCODE_ENGINE_STATE
    else:
        raise ValueError(f"not a CLI mission engine: {kind!r}")
    command = shutil.which(CLI_COMMANDS[kind])
    reads = (Path(os.path.realpath(command)).parent,) if command is not None else ()
    return mission_sandbox(workspace, reads, engine_state=state, engine_files=())


def _run_probe(probe: Sequence[str]) -> None:
    try:
        ran = subprocess.run(probe, capture_output=True, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"--agent claude-code: the agent sandbox does not run: {exc}") from exc
    if ran.returncode != 0:
        detail = ran.stderr.decode("utf-8", "replace").strip()[:200] or f"exit {ran.returncode}"
        raise ValueError(
            f"--agent claude-code: the agent sandbox does not run on this host ({detail}); "
            "fix it or set PPMA_AGENT_SANDBOX=off"
        )


def build_agent(
    kind: str,
    *,
    clock: Callable[[], datetime],
    model: str | None = None,
    client: LLMClient | None = None,
    cassette: CassetteStore | None = None,
    inference_mode: str = "live",
    replay_policy: str = "s2",
    replay_engine_version: str | None = None,
    files: FileResolver | None = None,
    trust: EngineTrust | None = None,
    hidden: Sequence[Path] = AGENT_HIDDEN_PATHS,
    profiling: ProfilingWiring = NO_PROFILING,
    fake_script: Mapping[str, Any] | None = None,
) -> Agent:
    """One agent per ``--agent`` kind, wrapped for record/replay when a cassette is given.

    ``files`` reads the ``files://`` URIs of imported files (the data directory's file store);
    ``hidden`` is what an agent's child process may not read. The engine sits behind the trust
    check (``trust``, else its kind's default level): a request it is not cleared for is refused
    before it is sent, recorded too (ADR-0033). Replay sends nothing, so it has no check.
    ``profiling`` is the injected diagnostic capability (#1530): an adapter that can time its own
    step (the shape-failure re-ask) needs it, and the stateless no-op is the default.
    ``fake_script`` is the ``fake`` agent's script (the ``FakeAgent`` mapping, #1293): the fake
    profile has no other way to make a decision that asks the user something, and the GUI lane
    seeds one that way. No other kind takes one — a real engine is answered by the model.
    """
    if kind not in AGENTS:
        raise ValueError(f"unknown agent {kind!r}; known: {', '.join(AGENTS)}")
    if fake_script is not None and kind != "fake":
        raise ValueError(f"a fake agent script applies to --agent fake, not {kind!r}")
    if kind == "fake" and fake_script is not None:
        for key in fake_script:
            if not isinstance(key, str) or not key:
                raise ValueError("a fake agent script is keyed by task name")
    if replay_policy not in {"s1", "s2"}:
        raise ValueError("replay_policy must be s1 or s2")
    s1_engine: tuple[str, str] | None = None
    if replay_policy == "s1":
        if cassette is None:
            raise ValueError("S1 replay requires a cassette")
        if not isinstance(replay_engine_version, str) or not replay_engine_version.strip():
            raise ValueError("S1 replay requires a pinned replay_engine_version")
        s1_engine = (kind, replay_engine_version.strip())
    if cassette is not None and inference_mode == "replay":
        # Replay never calls the agent, so none is built (no endpoint or CLI needed).
        return ReplayAgent(cassette, clock=clock, s1_engine=s1_engine)
    inner: Agent
    if kind == "fake":
        # Without a script the constructor call stays as it was: tests substitute this class
        # with their own ``(*, clock)`` factory (the soak nights' scripted engines).
        inner = (
            FakeAgent(fake_script, clock=clock)
            if fake_script is not None
            else FakeAgent(clock=clock)
        )
    elif kind == "claude-code":
        check_agent_sandbox()
        inner = ClaudeCodeAgent(
            model=model or DEFAULT_CLAUDE_MODEL,
            clock=clock,
            hidden=hidden,
            files=files,
        )
    elif kind in {"codex", "opencode"}:
        check_agent_sandbox()
        inner = CliAgent(
            cast(CliKind, kind),
            model=model,
            clock=clock,
            hidden=AGENT_HIDDEN_PATHS,
            files=files,
            session=kind == "codex",  # #1199: codex resumes one session per task
        )
    else:
        if client is None:
            raise ValueError(
                "--agent openai needs PPMA_LLM_BASE_URL (an OpenAI-compatible endpoint)"
            )
        inner = OpenAIAgent(client, clock=clock, files=files, profiling=profiling)
    if trust is None:
        trust = engine_trust(kind)
    inner = ClearedAgent(inner, trust)
    if cassette is not None:
        return ReplayAgent(cassette, inner=inner, clock=clock, s1_engine=s1_engine)
    # One routing table (spec §13.2): every task on the same agent until a second one is configured.
    return RoutingAgent({}, inner)


def mission_agent_for(
    *,
    clock: Callable[[], datetime],
    hidden: Sequence[Path],
    reads: Sequence[Path],
    files: FileResolver | None = None,
    engine_home: Path | None = None,
) -> Callable[[Path, str | None], Agent]:
    """The tool-using Claude Code agent of a mission's workspace (#164, #855).

    ``agent_for(workspace, model)`` builds the bare agent — file tools, its fixed ``cwd``, the
    mission sandbox — with no trust check and no call policy: ``mission_harness`` and the roster
    harness each add their own, so the engine a dispatch runs on is checked as itself.
    ``engine_home`` seeds the child's home on Linux (#450)."""

    def agent_for(workspace: Path, model: str | None = None) -> Agent:
        return ClaudeCodeAgent(
            model=model or DEFAULT_CLAUDE_MODEL,
            clock=clock,
            hidden=hidden,
            files=files,
            cwd=workspace,
            tools=MISSION_TOOLS,
            sandbox=mission_sandbox(
                workspace, reads, engine_home=engine_home, config_dir_env=CLAUDE_CONFIG_DIR_ENV
            ),
        )

    return agent_for


def mission_harness(
    *,
    clock: Callable[[], datetime],
    hidden: Sequence[Path],
    workspace_root: Path,
    model: str | None = None,
    files: FileResolver | None = None,
    wrap: Callable[[Agent], Agent] = lambda agent: agent,
    admit: Callable[[Agent], Agent] = lambda agent: agent,
    trust: EngineTrust | None = None,
    money: MoneyPolicy | None = None,
) -> WorkspaceHarness:
    """The live ``--agent claude-code`` mission harness: per dispatch, Claude Code with
    its native tools (``MISSION_TOOLS``) in the workspace, independent of a code checkout,
    in a sandbox that hides ``hidden`` and lets it write only to the workspace and the engine's
    own state, behind the call policy (ADR-0028 §6). The
    sandbox is tried once now (``workspace_root`` holds the workspaces), so a host where it does
    not run fails at startup. ``wrap`` adds what every agent gets (the call tally); ``admit`` is
    what every physical attempt gets, applied *under* the call policy so a retry reserves again
    (#157, #1793 F1); ``trust`` is the engine's (ADR-0033), else ``claude-code``'s default. The
    agent factory itself is ``mission_agent_for``, shared with the roster harness (#855).
    ``money`` is the owner's S2 admission policy, so each dispatch's ask carries the ledger's
    terms (#157). Live input is declared (#279): the CLI's ``--input-format stream-json`` keeps
    the session open, so an input the Core authorizes while the dispatch runs is written into
    the same session instead of waiting for the mission's next turn."""
    engine_home = mission_engine_home(workspace_root)
    check_mission_sandbox(workspace_root, hidden, engine_home, CLAUDE_CONFIG_DIR_ENV)
    bare = mission_agent_for(
        clock=clock, hidden=hidden, files=files, reads=engine_reads(), engine_home=engine_home
    )

    def agent_for(workspace: Path) -> Agent:
        agent = bare(workspace, model)
        # The mission's engine is the same engine: the same trust check, before anything is sent.
        cleared = ClearedAgent(agent, engine_trust("claude-code") if trust is None else trust)
        # The call policy is outside ``admit``: one hold per physical attempt, never one hold for
        # every retry the policy makes (#1793 F1).
        return wrap(CallPolicyAgent(admit(cleared), clock=clock))

    return WorkspaceHarness(agent_for, clock=clock, money=money, live=True, runs_commands=True)


class CheckedInClaude:
    """``--agent claude-code``: the CLI is the one dispatch agent, checked in implicitly (#855).

    The check-in lives in this run only and is never persisted: there is no engine manager to
    read or write it, and the owner asked for this engine on the command line.
    """

    def __init__(self, trust: EngineTrust, model: str | None = None) -> None:
        self._trust = trust
        self._model = model

    async def dispatch_candidates(self) -> list[Candidate]:
        return [
            Candidate(
                id="claude-code",
                kind="claude-code",
                available=True,
                checked_in=True,
                workspace=True,
                trust=self._trust,
                # ``--agent-model`` pins every Claude Code model, missions included.
                model=self._model,
            )
        ]


@dataclass(frozen=True, slots=True)
class WiredCore:
    """The Core with its views, harness and router, ready for the Runtime."""

    core: EpistemicCore
    views: Views
    harness: Harness
    router: Router
    trim_threshold: int = DEFAULT_TRIM_THRESHOLD
    """The base surface size the Core runs with, for the surface growth report (#953)."""


FAST_EVENTS_ENV = "PPMA_FAST_EVENTS"
"""Set to ``on`` to let a gate verdict wake the Commander before the event is read (#405).

Part of #405's staged rollout (design §6): the durable progress, continuation and receipt
foundation is inert while this is unset — a verdict that asks for an early wake is then simply a
digest verdict like any other, and no event ever stops at the gate.
"""


def fast_events_enabled(environ: Mapping[str, str]) -> bool:
    """Whether the environment opted into the early Commander wake (default: off, #405)."""
    return environ.get(FAST_EVENTS_ENV, "").strip().lower() == "on"


SURFACE_MENU_ENV = "PPMA_SURFACE_MENU"
"""Set to ``on`` to let a decide ask read a menu of the surface instead of the surface (#1767).

Off by default: the menu reading is the new representation of the surface, so it is turned on
knowingly. ``off`` is today's behaviour, the 6,000-token slice included.
"""


def surface_menu_enabled(environ: Mapping[str, str]) -> bool:
    """Whether decide reads a menu, from ``PPMA_SURFACE_MENU`` (default: off, #1767).

    ``on`` and ``off`` are the only settings, as for ``PPMA_MISSIONS``: a mistyped value fails
    before serving starts rather than leaving an operator believing the menu reading is on.
    """
    setting = environ.get(SURFACE_MENU_ENV)
    if setting is None:
        return False
    if setting == "on":
        return True
    if setting == "off":
        return False
    raise ValueError(f"{SURFACE_MENU_ENV} must be on or off")


CACHE_PRICE_RATIO_ENV = "PPMA_CACHE_PRICE_RATIO"
"""The engine's price of an uncached input token over a cached one (#677), which decides when a
full surface's stable layout rebases (``core.surface.layout``): about 10 for OpenAI, the
default, and about 50 for DeepSeek."""


def cache_price_ratio(environ: Mapping[str, str]) -> float:
    """The cache price ratio from the environment; the default for an unset or unusable value."""
    raw = environ.get(CACHE_PRICE_RATIO_ENV, "").strip()
    try:
        value = float(raw)
    except ValueError:
        return PRICE_RATIO
    return value if math.isfinite(value) and value >= 1.0 else PRICE_RATIO


DELIVERY_PROMOTION_ENV = "PPMA_DELIVERY_PROMOTION"
"""Which withheld publications PPMA activates by itself (#2211, #2227).

A comma- or space-separated list of ``<selector>=<auto|ask|never>``, e.g. ``github=auto``, where a
selector is a target scheme (``github``) or a whole target (``github://owner/repo``). It overrides
:data:`PROMOTION_FILE` for the same selector and leaves the file's other rules in force. A target
no rule names asks: the delivery is recorded as pending and the owner promotes it explicitly.
Unset is empty, so nothing is ever activated on its own until the owner says so.
"""

PROMOTION_FILE = Path.home() / ".config" / "ppma" / "promotion.json"
"""The owner's saved activation policy, beside ``engines.json`` (ADR-0053 §2).

``{"schema_version": 1, "promotion": {"<selector>": "<auto|ask|never>"}}``, where a selector is a
target scheme (``github``) or a whole target (``github://owner/repo``). A whole target's rule wins
over its scheme's. A missing file means nothing is configured, so every target asks.
"""

PROMOTION_SCHEMA_VERSION = 1
"""The one file layout this version reads; any other is refused rather than guessed at."""


def delivery_promotion(
    environ: Mapping[str, str], path: Path | None = None
) -> dict[str, PromotionPolicy]:
    """The owner's promotion rules: the saved file, then the environment over it.

    A target's own rule decides it, then its scheme's, else it asks (ADR-0053 §2). The file is the
    setting the owner saved; the environment is an operator's act for this one run, so it wins for
    the same selector while a more specific selector still beats a broader one. Anything mistyped
    fails before serving starts, as ``PPMA_SURFACE_MENU`` does: an owner who wrote ``github=alway``
    must not believe activation is automatic.
    """
    saved = _promotion_file(PROMOTION_FILE if path is None else path)
    operator = _promotion_environment(environ.get(DELIVERY_PROMOTION_ENV, ""))
    combined = PromotionRules(
        schemes={**saved.schemes, **operator.schemes},
        targets={**saved.targets, **operator.targets},
    )
    return {**combined.targets, **combined.schemes}


def _promotion_environment(raw: str) -> PromotionRules:
    """``PPMA_DELIVERY_PROMOTION`` as rules; a mistyped entry fails naming the variable."""
    entries: dict[str, str] = {}
    for entry in re.split(r"[,\s]+", raw):
        if not entry:
            continue
        # The policy is the last field, so a target's own ``?base=`` query survives the split.
        selector, separator, value = entry.rpartition("=")
        if not separator or not selector.strip() or not value.strip():
            raise ValueError(f"{DELIVERY_PROMOTION_ENV} entries are <selector>=<auto|ask|never>")
        key = selector.strip()
        if key in entries:
            raise ValueError(f"{DELIVERY_PROMOTION_ENV} names {key} twice")
        entries[key] = value.strip()
    try:
        return PromotionRules.of(entries)
    except ValueError as exc:
        raise ValueError(f"{DELIVERY_PROMOTION_ENV}: {exc}") from exc


def _promotion_file(path: Path) -> PromotionRules:
    """The saved rules; a missing file is empty, any other failure names the file and stops.

    A mistyped policy must never read as ``ask``: the owner would then believe activation is
    automatic when it is not, which is the same reason an environment entry fails. A key written
    twice is refused too — the second copy would silently decide the first.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return PromotionRules(schemes={}, targets={})
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"{path} cannot be read: {exc}") from exc
    try:
        settings = json.loads(text, object_pairs_hook=_written_once)
    except ValueError as exc:
        raise ValueError(f"{path} is not a readable promotion file: {exc}") from exc
    if not isinstance(settings, dict):
        raise ValueError(f"{path} must hold a JSON object")
    unknown = sorted(set(settings) - {"schema_version", "promotion"})
    if unknown:
        raise ValueError(f"{path} does not know {', '.join(unknown)}")
    version = settings.get("schema_version")
    # A JSON true or 1.0 compares equal to 1; only the layout's own integer names it.
    exact = isinstance(version, int) and not isinstance(version, bool)
    if not exact or version != PROMOTION_SCHEMA_VERSION:
        raise ValueError(
            f"{path} schema_version must be {PROMOTION_SCHEMA_VERSION}, not {version!r}"
        )
    entries = settings.get("promotion", {})
    if not isinstance(entries, dict) or not all(
        isinstance(value, str) for value in entries.values()
    ):
        raise ValueError(f"{path} promotion must map each selector to auto, ask or never")
    try:
        return PromotionRules.of(cast(dict[str, Any], entries))
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def _written_once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A JSON object, refusing a key the file wrote twice."""
    built: dict[str, Any] = {}
    for key, value in pairs:
        if key in built:
            raise ValueError(f"the same key is written twice: {key!r}")
        built[key] = value
    return built


ROTATION_GRACE_ENV = "PPMA_ROTATION_GRACE_SECONDS"
"""How long a rotated app token stays valid, in seconds (default five minutes, ADR-0030).

A test setting: ``scripts/conformance_serve.py`` shortens it so the conformance suite can watch
a rotated token turn 401 when its grace ends (#1503). It is no part of the contract."""


def rotation_grace(environ: Mapping[str, str]) -> timedelta:
    """The rotation grace from the environment; the default for an unset or unusable value."""
    raw = environ.get(ROTATION_GRACE_ENV, "").strip()
    try:
        seconds = float(raw)
    except ValueError:
        return ROTATION_GRACE
    return timedelta(seconds=seconds) if math.isfinite(seconds) and seconds > 0 else ROTATION_GRACE


WORKERS_ENV = "PPMA_WORKERS"
"""Mission Workers (ADR-0041, #910): on by default since #918; ``off`` turns them off, and a
mission then runs fresh, with no transcript, as before #915."""


WORKERS_OFF = frozenset({"off", "false", "0", "no", "disabled"})
"""The values that turn Workers off: every way an operator plausibly writes it (#990 F1)."""


def workers_enabled(environ: Mapping[str, str]) -> bool:
    """Whether mission Workers are on (default: on; ``PPMA_WORKERS=off`` turns them off)."""
    return environ.get(WORKERS_ENV, "").strip().lower() not in WORKERS_OFF


WORKERS_COMPACT_ENV = "PPMA_WORKERS_COMPACT_AT"
"""A Worker's transcript is compacted past this many times its base (ADR-0041 point 6; 2)."""

WORKERS_COMPACT_FLOOR_ENV = "PPMA_WORKERS_COMPACT_FLOOR"
"""The base a compaction threshold is measured from, at least, in tokens (#1010; 2000)."""

WORKERS_IDLE_ENV = "PPMA_WORKERS_IDLE_DAYS"
"""Days without an input before a Worker is archived (ADR-0041 point 8; 7)."""

WORKERS_CAP_ENV = "PPMA_WORKERS_CAP"
"""The most live Workers a space keeps (ADR-0041 point 8; 512)."""


def _tunable[T](
    environ: Mapping[str, str],
    name: str,
    read: Callable[[str], T],
    check: Callable[[T], WorkerSettings],
    default: T,
) -> T:
    """One Worker tunable from the environment; unset or unreadable keeps ``default`` alone.

    Each value is checked on its own (``check`` builds settings with it), so one bad variable
    never resets the others (#973 F11); ``inf`` or a huge number overflows an int or a timedelta
    and keeps the default too (#973 F1)."""
    raw = environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = read(raw)
        check(value)
    except (ValueError, OverflowError):
        logger.warning("%s=%r is unreadable; its default stays", name, raw)
        return default
    return value


def worker_settings(environ: Mapping[str, str]) -> WorkerSettings:
    """The Workers' tunables from the environment; an unreadable value keeps its default."""
    return WorkerSettings(
        compact_factor=_tunable(
            environ,
            WORKERS_COMPACT_ENV,
            float,
            lambda value: WorkerSettings(compact_factor=value),
            COMPACT_FACTOR,
        ),
        compact_floor=_tunable(
            environ,
            WORKERS_COMPACT_FLOOR_ENV,
            int,
            lambda value: WorkerSettings(compact_floor=value),
            COMPACT_FLOOR,
        ),
        idle_after=_tunable(
            environ,
            WORKERS_IDLE_ENV,
            lambda raw: timedelta(days=float(raw)),
            lambda value: WorkerSettings(idle_after=value),
            IDLE_AFTER,
        ),
        cap=_tunable(
            environ,
            WORKERS_CAP_ENV,
            lambda raw: int(float(raw)),
            lambda value: WorkerSettings(cap=value),
            CAP,
        ),
    )


def wire_core(
    committer: Committer,
    state: StateReader,
    ledger: EventLedgerReader,
    agent: Agent,
    *,
    calibrator: Calibrator,
    clock: Callable[[], datetime],
    ids: Callable[[], str],
    expiry: ExpiryPolicy | None = None,
    trim_threshold: int = DEFAULT_TRIM_THRESHOLD,
    plugins: Sequence[PluginSeed] = (),
    harness: Harness | None = None,
    dispatch_capabilities: Callable[[frozenset[str]], Awaitable[str]] | None = None,
    fast_events: bool = False,
    default_zone: str = "UTC",
    cache_price_ratio: float = PRICE_RATIO,
    missions_enabled: bool = False,
    menu_reading: bool = False,
    files: FileReader | None = None,
    rotation_grace: timedelta = ROTATION_GRACE,
    mission_seconds: int = MISSION_SECONDS,
    profiling: ProfilingWiring = NO_PROFILING,
    join_outcome: OutcomeJoin | None = None,
) -> WiredCore:
    """Build the object graph over the shared stores (plan §9.2).

    ``trim_threshold`` is the base surface size: the first trim trigger and the unit of the
    resistance levels, never a limit (#953; tests lower it to exercise the trim);
    ``plugins`` are the seeds the Core registers at every start (``--plugins``, the suite guide);
    ``harness`` runs missions (default: ``AskHarness`` over ``agent``); ``fast_events`` turns on
    the early Commander wake :func:`fast_events_enabled` reads from the environment (#405, off).
    ``harness`` runs missions (default: ``AskHarness`` over ``agent``); ``default_zone`` is the
    user's timezone until the PPMA app reports one (#668). One ``SurfaceLayouts`` registry is
    shared by the Ingestor and the Commander, so every full-surface ask of a Core extends the
    same stable base (#677); ``cache_price_ratio`` decides when it rebases. ``menu_reading``
    makes each decide ask read a bounded menu plus the entries the Core expanded for it
    (:func:`surface_menu_enabled`, #1767, off). ``rotation_grace``
    is how long a rotated app token stays valid (:func:`rotation_grace`, #1503).
    ``mission_seconds`` is the wall clock a ``medium`` dispatch gets, the base ``hard`` doubles
    (:func:`ppma.bootstrap.missions.mission_seconds`, #2239). Whether a
    mission task may declare live input follows from the wired harness's own declaration
    (ADR-0029 point 5, ADR-0044 §6.2), never from a flag set beside it.
    """
    registry = PluginRegistry(state)
    policy = expiry or ExpiryPolicy()
    layouts = SurfaceLayouts(price_ratio=cache_price_ratio, observer=_log_layout_render)
    # The deployment's engine answers whether Missions may hand a running attempt a live input;
    # the Core only declares what that engine takes (ADR-0044 §6.2).
    mission_harness = harness if harness is not None else AskHarness(agent, clock=clock)
    ingestor = Ingestor(
        state,
        agent,
        registry,
        clock=clock,
        ids=ids,
        size_base=trim_threshold,
        layouts=layouts,
        profiling=profiling,
    )
    commander = Commander(
        state,
        agent,
        registry,
        clock=clock,
        ids=ids,
        expiry=policy,
        mission_seconds=mission_seconds,
        dispatch_capabilities=dispatch_capabilities,
        layouts=layouts,
        missions_enabled=missions_enabled,
        menu_reading=menu_reading,
        profiling=profiling,
    )
    core = EpistemicCore(
        committer,
        state,
        ledger,
        ingestor,
        commander,
        registry,
        agent,
        calibrator=calibrator,
        expiry=policy,
        clock=clock,
        ids=ids,
        trim_threshold=trim_threshold,
        plugins=plugins,
        fast_events=fast_events,
        default_zone=default_zone,
        files=files,
        missions_enabled=missions_enabled,
        mission_live_input=live_input_of(mission_harness) is not None,
        rotation_grace=rotation_grace,
        profiling=profiling,
        join_outcome=join_outcome,
    )
    return WiredCore(
        core=core,
        views=Views(state, registry, ledger, files),
        harness=mission_harness,
        router=Router(core),
        trim_threshold=trim_threshold,
    )


def load_plugin_dir(directory: Path) -> list[PluginSeed]:
    """Read a suite's plug-ins: ``*.json`` files and an optional ``guide.md``.

    A JSON file holds ``{"kind": "category|verb|usage", "name": ..., "registered_by": <app>,
    "body": {...}}``; ``guide.md`` becomes the guide plug-in registered by ``config``.
    """
    if not directory.is_dir():
        raise ValueError(f"plug-in directory not found: {directory}")
    found: list[PluginSeed] = []
    for path in sorted(directory.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"plug-in file {path} must hold one JSON object")
        try:
            found.append(
                PluginSeed(
                    kind=str(raw["kind"]),
                    name=str(raw["name"]),
                    body=dict(raw["body"]),
                    registered_by=str(raw["registered_by"]),
                )
            )
        except KeyError as exc:
            raise ValueError(f"plug-in file {path} lacks {exc}") from exc
    guide = directory / "guide.md"
    if guide.is_file():
        found.append(
            PluginSeed(
                kind="guide",
                name="guide",
                body={"text": guide.read_text(encoding="utf-8")},
                registered_by="config",
            )
        )
    return found


def _log_layout_render(render: LayoutRender) -> None:
    """One line per stable-layout render: appended or why it rebased (#1380). Names and sizes
    only, never entry text, so the log can attribute cache resets (#677)."""
    logger.info(
        "surface layout render task=%s label=%s reason=%s appended=%d log_lines=%d base_tokens=%d",
        render.task,
        render.label,
        render.reason,
        render.appended,
        render.log_lines,
        render.base_tokens,
    )
