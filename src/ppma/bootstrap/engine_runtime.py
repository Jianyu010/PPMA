"""Runtime engine configuration, persistence and OS keychain integration (Issue #289).

Only non-secret selection metadata is written to disk. Credentials stay in the
operating system credential store. The Core is given a stable RuntimeAgent port;
this module never changes Core state or the North Contract.

Each slot's engine sits behind its own ``ClearedAgent`` (ADR-0033 decision 6, #433): the owner
pins a trust level and cleared labels per slot in the app; a slot with no pin takes the install's
default (cloud unless ``--agent-trust`` says otherwise). Local is never inferred from an address.
A pin belongs to the slot's provider, its kind and base URL (#789): another model of the same
provider keeps it; every provider the slot has had keeps its own pin, under ``"pins"`` keyed by
provider, so switching back restores it; and a switch to a provider with no pin of its own keeps
the previous pin, marked for the owner to review (``trust_kept_from``), rather than silently
dropping to the default.

The dispatch roster (#855) lives here too: the CLI engines detectable on this machine plus every
slot configured as an openai engine, each one the owner checks in or out; only those booleans
are persisted, under ``"dispatch"`` in engines.json.

Each slot also remembers every backend's last saved settings (#904), under ``"remembered"``:
switching the slot to another backend and back offers them again. A slot's API key stays in the
keychain while the slot uses a CLI backend, for the base URL it was saved with; another URL, a
cleared key or forgetting the slot's model (kind ``None`` with ``forget``) deletes it. A plain
Disconnect (kind ``None``) keeps the remembered backends, pins and key (#1344). The keychain entry
stores that URL beside the key (``{"base_url": …, "key": …}``), and the key is handed out — on
load, for draft probes, for the health probe and for ``has_api_key`` — only when the entry was
saved for the URL the request targets (#936); a pre-#936 plain entry is bound, once, to the URL
the settings file names for its slot (its current or remembered openai backend) and rewritten in
the bound form right away — a best-effort rewrite, retried on the next load. A plain entry no
load can bind, because the slot names no openai URL, is deleted: on load, on a save that supplies
no key and on Disconnect, never left in the vault for a later save to bind. A JSON object that is
not the exact bound shape is malformed, not a key: it fails closed, never handed out or rewritten.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import importlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from urllib.parse import urlsplit

from ppma.api.auth import owner_token
from ppma.bootstrap.engine_profiles import (
    CredentialJournal,
    CredentialState,
    IdempotencyRecord,
    JournalEntry,
    ProfileBook,
    ProfileCredentials,
    ProfileRecord,
    Tombstone,
    clean_name,
    credential_ref,
    name_key,
    pack_credential,
    unpack_credential,
)
from ppma.bootstrap.wiring import CLI_COMMANDS
from ppma.hyper_agent.adapters.agents._media import FileResolver
from ppma.hyper_agent.adapters.agents._sandbox import SandboxUnavailable, sandboxed
from ppma.hyper_agent.adapters.agents._subprocess import child_env, windows_cli_argv
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent
from ppma.hyper_agent.adapters.agents.jiuwenswarm import MAX_ASK_BYTES, JiuwenSwarmAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient, post_json_direct
from ppma.hyper_agent.adapters.agents.local_policy import local_allowed
from ppma.hyper_agent.adapters.agents.local_router import LocalSends
from ppma.hyper_agent.adapters.agents.ollama_client import OllamaClient, local_context_window
from ppma.hyper_agent.adapters.agents.ollama_runtime import OllamaRuntime
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent, failure_reason
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import JiuwenSwarmA2AHarness
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import (
    PINNED_VERSION,
    A2AEgressError,
    A2AEndpoint,
    DeploymentAttestation,
    LazyA2AHttpTransport,
    fetch_agent_card,
)
from ppma.hyper_agent.adapters.harnesses.roster import Candidate, get_detected_tier
from ppma.hyper_agent.adapters.local.catalog import (
    MEMORY_HEADROOM,
    SHORT_DISK,
    TIGHT_MEMORY,
    UNREAD_DISK,
    UNREAD_MEMORY,
    recommend,
    withheld,
)
from ppma.hyper_agent.adapters.local.catalog import (
    entry as catalog_entry,
)
from ppma.hyper_agent.adapters.local.hardware import probe as probe_hardware
from ppma.hyper_agent.adapters.local.peak import memory_requirement
from ppma.hyper_agent.adapters.local.performance import LocalPerformance
from ppma.hyper_agent.adapters.local.process_host import PosixProcessHost
from ppma.hyper_agent.adapters.local.slot import LocalInferenceSlot
from ppma.hyper_agent.ports.ask import Agent, AskBudget, AskRequest, Effort, TextShape
from ppma.hyper_agent.ports.engine_profiles import (
    MAX_PROFILES,
    ActiveProfileView,
    CredentialSource,
    NoCredential,
    ProfileActivation,
    ProfileConflict,
    ProfileCreate,
    ProfileCredential,
    ProfileDeletion,
    ProfileList,
    ProfileNotFound,
    ProfileRename,
    ProfileUnavailable,
    ProfileUpdate,
    ProfileView,
    ProvidedCredential,
    SlotCredential,
)
from ppma.hyper_agent.ports.local_install import (
    Candidate as InstallCandidate,
)
from ppma.hyper_agent.ports.local_install import (
    CandidateList,
    HardwareSnapshot,
    InstallError,
    InstallJob,
    InstallPhase,
    InstallRequest,
    InstallStart,
)
from ppma.hyper_agent.ports.local_peak import TRIAL_CONTEXT_TOKENS
from ppma.hyper_agent.ports.local_process import LocalProcessHost, ProcessHandle
from ppma.hyper_agent.ports.local_runtime import LocalRuntime, LocalRuntimeError
from ppma.hyper_agent.ports.settings import (
    POLICY_VERSION,
    PURPOSES,
    CatalogSelection,
    DeploymentMode,
    DispatchAgentView,
    DispatchCheckIn,
    EngineUpdate,
    EngineView,
    Kind,
    LocalAttach,
    LocalEngineView,
    LocalSelectionUpdate,
    Purpose,
    PurposeRouteUpdate,
    PurposeRouteView,
    RememberedEngine,
    RoutingCounts,
    RoutingSettings,
    RoutingUpdate,
    RoutingView,
    SettingsConflict,
    Slot,
    TokenPrices,
    TrustUpdate,
)
from ppma.hyper_agent.ports.tasks import check_route_key
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.types import EngineIdentity
from ppma.runtime.local_install import InstallJobs
from ppma.runtime.local_install_runner import InstallRunner, digest_key, tag_key
from ppma_contracts.ids import new_ulid

logger = logging.getLogger(__name__)

SLOTS: tuple[Slot, ...] = ("main", "system1")
KEYCHAIN_SERVICE = "PPMA HyperAgent"
DEFAULT_PATH = Path.home() / ".config" / "ppma" / "engines.json"
CLI_KINDS: tuple[str, ...] = ("claude-code", "codex", "opencode")
"""The CLI kinds the dispatch roster detects by their executable (#855)."""
JIUWENSWARM_KIND = "jiuwenswarm-a2a"
"""The delegated-agent backend of a running JiuwenSwarm gateway (#807)."""
KEYED_KINDS: tuple[str, ...] = ("openai", JIUWENSWARM_KIND)
"""Kinds whose endpoint is a URL and whose credential is bound to that URL in the keychain.

The keychain holds one entry per slot, so at most one of these can have a key there at a
time; a tuple rather than a set so which remembered backend is looked at first is stable.
"""
A2A_REQUEST_TIMEOUT = 300.0
"""One A2A socket deadline; the harness and the ask bound the wait they are willing to do."""
A2A_CONNECTION_TEST_TIMEOUT = 180.0
"""One shared deadline for an explicit JiuwenSwarm test, including readiness and inference."""
A2A_READINESS_INTERVAL = 1.0
"""Poll interval only; readiness is decided by a validated Agent Card response."""
# The UI polls at 1 Hz, but an actual remote/CLI check may need longer.
# The async lock coalesces probes; it never launches overlapping model calls.
HEALTH_HTTP_TIMEOUT = 3.0
HEALTH_CLI_TIMEOUT = 5.0
HEALTH_INTERVAL = 1.0
# The dispatch roster re-checks a CLI's login and re-lists opencode's models at most this often:
# both change only when the owner logs in or out or edits the CLI's providers (#855 review).
DISPATCH_PROBE_TTL = 300.0

_MISSING = object()
"""A settings section the file did not have at all, distinct from one that failed to load (#156)."""
# Health probes never invoke a billable inference prompt.


LOCAL_PROVIDER = "ollama"
"""The one reviewed local runtime of this version (#773 §8.3): an OpenAI-shaped API."""
LOCAL_DEFAULT_URL = "http://127.0.0.1:11434/v1"
"""Ollama's loopback OpenAI-compatible endpoint; a managed install binds there by default."""
LOCAL_LOOPBACK = frozenset({"127.0.0.1", "::1"})
"""Only an IP literal is accepted for a local endpoint: no name can resolve away from loopback."""
REPLY_DRAIN_SECONDS = 30.0
"""How long a delete waits for the replies already writing a local answer (§8.2, D15).

The same 30 seconds an interactive reply is allowed in total, so a send that outlives it has
already broken its own bound and is reported rather than deleted out from under."""
CONSERVATIVE_CONTEXT_TOKENS = TRIAL_CONTEXT_TOKENS
"""The window a local engine starts with before the owner has measured one (§20 R13).

Advertised is not usable: a model that claims 131072 tokens runs slower and reads less once the
key/value cache and the available memory are real. Starting small and raising it on evidence keeps
a first answer honest, and the number is handed to the runtime explicitly so the daemon never
falls back to a default of its own that PPMA cannot see.

It is the same number the chooser prices a trial at (``TRIAL_CONTEXT_TOKENS``), named once so the
window a candidate is offered at and the window an install asks for cannot drift apart. Widening it
is allowed and is priced: a window whose cache does not fit the machine is refused when it is saved
and again before a download starts (D05)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def _model_ready(base_url: str, model: str, secret: str | None) -> tuple[bool, str | None]:
    """Authentication-aware, non-generating /models discovery probe (bounded)."""
    url = base_url.rstrip("/") + "/models"
    headers = {"Accept": "application/json"}
    if secret:
        headers["Authorization"] = f"Bearer {secret}"
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.build_opener(_NoRedirect()).open(
            request, timeout=HEALTH_HTTP_TIMEOUT
        ) as response:
            data = json.loads(response.read(65_537))
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            return False, "Model discovery unavailable (use Test connection)"
        ids = [entry.get("id") for entry in data["data"] if isinstance(entry, dict)]
        return (True, None) if model in ids else (False, "Configured model not listed")
    except (OSError, ValueError, TypeError):
        return False, "Model discovery unreachable (use Test connection)"


def _reported(kind: str | None, reason: str | None) -> str | None:
    """A failure's detail in the engine's own words, when it gave any (#1345)."""
    if reason is None:
        return None
    return f"{kind or 'The model'} reported: {reason}"


def _connection_failure_detail(kind: str, platform: str, sandbox: str | None) -> str:
    """Explain the Windows fail-closed policy without suggesting a CLI login error."""
    if kind == JIUWENSWARM_KIND:
        return (
            "JiuwenSwarm gateway did not answer a test ask; check its endpoint, the bearer "
            "token and that the gateway is running with tools disabled or read-only"
        )
    if platform == "win32" and kind in {"claude-code", "codex", "opencode"} and sandbox != "off":
        return (
            "Windows CLI isolation is unavailable. To use a trusted local CLI, "
            "choose Allow unisolated CLI for this session from PPMA's tray menu."
        )
    return "Connection test failed; check login, URL, key and model"


def _cli_models(kind: str, hidden: Path) -> tuple[list[str], str]:
    """Read a CLI's non-generating model catalog, when a safe command exists.

    Only OpenCode currently has a documented noninteractive listing. Do not
    synthesize model choices for other CLIs or start an inference session.
    """
    if kind != "opencode":
        return [], "This CLI has no supported noninteractive model listing; enter its model ID."

    if shutil.which("opencode") is None:
        return [], "opencode CLI is not installed"

    try:
        argv = sandboxed(("opencode", "models"), (hidden,), environ=os.environ)
        child = subprocess.Popen(
            windows_cli_argv(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=child_env(os.environ),
        )
    except (OSError, SandboxUnavailable):
        return [], "Model listing unavailable or timed out"

    # A bounded pipe reader prevents CLI output from filling RAM or a spool.
    output = bytearray()
    overflow = threading.Event()

    def stop_child() -> None:
        """Stop a child without ever waiting indefinitely for the final reap."""
        with contextlib.suppress(OSError):
            child.terminate()
        try:
            child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                child.kill()
            # Fail closed; do not strand the request thread.
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(timeout=1)

    def read_limited() -> None:
        stream = child.stdout
        if stream is None:
            return
        try:
            with stream:
                while chunk := stream.read(8192):
                    if len(output) + len(chunk) > 65_536:
                        overflow.set()
                        # A CLI may ignore a closed pipe; explicitly stop it
                        # instead of waiting for the full health timeout.
                        with contextlib.suppress(OSError):
                            child.terminate()
                        return
                    output.extend(chunk)
        except (OSError, ValueError):
            return  # An unavailable pipe cannot yield a usable catalog.

    reader = threading.Thread(target=read_limited, daemon=True)
    reader.start()
    timed_out = False
    try:
        child.wait(timeout=HEALTH_CLI_TIMEOUT)
    except subprocess.TimeoutExpired:
        timed_out = True
        stop_child()
    finally:
        # A descendant may keep the pipe open after the parent exits. Never
        # close a BufferedReader's raw fd behind its back: its later close()
        # could then close an unrelated fd recycled by another worker thread.
        reader.join(timeout=1)

    if reader.is_alive():
        return [], "Model listing incomplete; enter the model ID manually"
    if overflow.is_set():
        return [], "Model listing exceeded the safe response limit"
    if timed_out:
        return [], "Model listing unavailable or timed out"
    if child.returncode != 0:
        return [], "Model listing failed; enter the model ID manually"
    names: list[str] = []
    for raw in output.decode("utf-8", errors="replace").splitlines():
        name = raw.strip()
        if name not in names and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}/[A-Za-z0-9][A-Za-z0-9_./:-]{0,159}",
            name,
        ):
            names.append(name)
        if len(names) >= 100:
            break
    if not names:
        return [], "No usable model IDs were listed; enter one manually"
    return names, "CLI-reported models (not account-entitlement or price verification)"


def _cli_ready(kind: str, hidden: Path) -> tuple[bool, str | None]:
    """Check CLI login without starting inference or exposing provider output."""
    command = {
        "claude-code": ("claude", "auth", "status"),
        "codex": ("codex", "login", "status"),
        "opencode": ("opencode", "auth", "list"),
    }[kind]
    if shutil.which(CLI_COMMANDS[kind]) is None:
        return False, f"{command[0]} CLI is not installed"
    try:
        argv = sandboxed(command, (hidden,), environ=os.environ)
        result = subprocess.run(
            windows_cli_argv(argv),
            capture_output=True,
            check=False,
            timeout=HEALTH_CLI_TIMEOUT,
            env=child_env(os.environ),
        )
    except (OSError, subprocess.TimeoutExpired, SandboxUnavailable):
        return False, "CLI login check unavailable or timed out"
    # Only a well-defined status line or structured response may revoke a
    # real, verified CLI call; a status-command error is merely inconclusive.
    logged_out_line = any(
        re.fullmatch(
            rb"(?:error:\s*)?not logged in(?:[.!]|\s+-\s+run codex login)?",
            line.strip(),
            flags=re.IGNORECASE,
        )
        for stream in (result.stdout, result.stderr)
        for line in stream.splitlines()
    )
    if kind == "claude-code":
        # Accept machine-readable logout on either stream, including a JSON
        # line after diagnostics, but never infer logout from an exit code.
        for stream in (result.stdout, result.stderr):
            for payload in (stream, *stream.splitlines()):
                try:
                    status = json.loads(payload)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(status, dict) and status.get("loggedIn") is False:
                    return False, "claude is not logged in"
        if logged_out_line:
            return False, "claude is not logged in"
    if kind == "codex" and logged_out_line:
        return False, "codex is not logged in"
    if kind == "opencode":
        listed = result.stdout.decode("utf-8", errors="replace").strip().lower()
        # Real CLI listings can prefix the zero count with tree punctuation,
        # e.g. "— 0 credentials". Do not match counts such as "10 credentials"
        # or diagnostic prose such as "error: no credentials file found".
        if any(
            re.fullmatch(r"\W*(?:0|no) credentials[.!]?", line.strip())
            for line in listed.splitlines()
        ):
            return False, "No authenticated opencode provider"
        if not listed:
            return False, "CLI login check unavailable or failed"
    if result.returncode != 0:
        return False, "CLI login check unavailable or failed"
    return True, None


class SecretStore(Protocol):
    """OS credential store keyed by account name, injected to keep tests entirely offline.

    A slot's key lives under its slot name (``main``/``system1``) and a saved connection's key
    under its own random reference (#1464), so the same native store serves both without either
    overwriting the other.
    """

    def get(self, account: str) -> str | None: ...

    def set(self, account: str, secret: str) -> None: ...

    def delete(self, account: str) -> None: ...


class OSKeychain:
    """Use the platform credential store through the standard Python keyring API.

    No file-based or plaintext fallback is allowed. Runtime installation must
    provide `keyring` and a functional native keychain backend.
    """

    def __init__(self, settings_path: Path = DEFAULT_PATH) -> None:
        # Identical slots in different installations must never share credentials.
        canonical = str(settings_path.expanduser().resolve()).encode("utf-8")
        self._service = f"{KEYCHAIN_SERVICE}/{hashlib.sha256(canonical).hexdigest()[:24]}"

    def _provider(self) -> Any:
        if os.environ.get("WSL_DISTRO_NAME") and os.environ.get("PPMA_WINDOWS_PYTHON"):
            from ppma.hyper_agent.adapters.credentials.windows import WindowsKeychain

            return WindowsKeychain(os.environ["PPMA_WINDOWS_PYTHON"])
        try:
            library = cast(Any, importlib.import_module("keyring"))
            backend = library.get_keyring()
        except ImportError as exc:
            raise RuntimeError("OS keychain support is unavailable (install keyring)") from exc
        except Exception as exc:
            raise RuntimeError("OS keychain is unavailable") from exc
        # Refuse optional plaintext/file keyring fallbacks, including those in
        # a ChainerBackend. Keys must live in a native credential service.
        allowed = (
            "keyring.backends.macOS",
            "keyring.backends.Windows",
            "keyring.backends.SecretService",
            "keyring.backends.kwallet",
        )
        candidates = getattr(backend, "backends", (backend,))
        for candidate in candidates:
            if type(candidate).__module__.startswith(allowed):
                return candidate
        raise RuntimeError("No native OS keychain backend is available")

    def get(self, account: str) -> str | None:
        try:
            value = self._provider().get_password(self._service, account)
        except Exception as exc:
            raise RuntimeError("OS keychain is locked or unavailable") from exc
        return value if isinstance(value, str) and value else None

    def set(self, account: str, secret: str) -> None:
        try:
            self._provider().set_password(self._service, account, secret)
        except Exception as exc:
            raise RuntimeError("OS keychain refused the credential") from exc

    def delete(self, account: str) -> None:
        try:
            store = self._provider()
            if store.get_password(self._service, account) is not None:
                store.delete_password(self._service, account)
        except Exception as exc:
            raise RuntimeError("OS keychain could not remove the credential") from exc


def _pack_key(base_url: str, key: str) -> str:
    """The keychain value for a credential: the key and the URL it was saved for (#936)."""
    return pack_credential(base_url, key)


def _unpack_key(value: str | None) -> tuple[str | None, str | None]:
    """A keychain entry as ``(bound base URL, key)``; see :func:`unpack_credential`."""
    return unpack_credential(value)


def _url(value: str, *, allow_insecure_http: bool) -> str:
    """Reject credentials in URLs and insecure remote endpoints for API keys."""
    url = value.strip().rstrip("/")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Enter an HTTP(S) base URL without embedded credentials or query")
    if (
        parsed.scheme == "http"
        and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        and not allow_insecure_http
    ):
        raise ValueError("Remote API URLs must use HTTPS (or explicitly allow insecure HTTP)")
    return url


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _loopback_host(host: str) -> bool:
    """Whether a host names this machine without resolving anything."""
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _local_url(value: str) -> str:
    """A local inference endpoint: loopback IP literal only, no credentials, query or fragment.

    A local model is a *local* fallback, so an endpoint that could name another machine is
    refused here rather than trusted because it says ``127.0.0.1`` (#773 §14.4). ``localhost``
    is not accepted: only a literal address proves at save time that the connection cannot
    resolve elsewhere. HTTPS is allowed for a runtime behind a loopback TLS proxy.
    """
    url = value.strip().rstrip("/")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname not in LOCAL_LOOPBACK
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "The local model URL must be loopback (127.0.0.1 or [::1]) with no credentials, "
            "query or fragment"
        )
    return url


def _local_client_url(value: str) -> str:
    """The OpenAI-compatible base a local binding is actually spoken to at (§8.4).

    A binding records the endpoint as the owner gave it, and the natural spelling of an Ollama
    daemon is its root: ``http://127.0.0.1:11434`` is what Ollama's documentation, this build's
    attach flow and its own ``/api/*`` API all use. That root serves neither ``/models`` nor
    ``/chat/completions`` — measured against a real daemon, both answer 404 — because Ollama
    mounts its OpenAI-shaped API one segment down, at ``/v1``. A bare root is therefore read as
    "this runtime's root" and the protocol segment is added; a URL that names a path (``/v1``, a
    proxy prefix, a gateway's own base) is taken as given, so a working spelling is never
    rewritten.
    """
    url = value.strip().rstrip("/")
    return f"{url}/v1" if urlsplit(url).path in {"", "/"} else url


def _new_local_binding(
    mode: DeploymentMode, base_url: str, model: str, provider: str
) -> dict[str, Any]:
    """A validated local binding: a loopback endpoint, a model name and a provider label (§8.1).

    The provider is recorded for the owner and the card, and no code branches on it: every local
    binding is spoken to as an OpenAI-shaped endpoint whatever it says, so a value this build has
    never heard of would be a label that changes nothing rather than a second transport. Requiring
    it non-blank keeps the record readable; claiming it is validated against a list would be a
    promise the build does not keep.
    """
    if mode not in {"managed", "external"}:
        raise ValueError("A local binding needs a deployment mode of managed or external")
    if not model or not model.strip():
        raise ValueError("A local engine requires a model")
    if not provider or not provider.strip():
        raise ValueError("A local engine requires a provider")
    return {
        "provider": provider.strip(),
        "base_url": _local_url(base_url),
        "model": model.strip(),
    }


def _local_payload(
    mode: DeploymentMode,
    binding: dict[str, Any] | None,
    trust: EngineTrust,
    selection: CatalogSelection | None,
) -> dict[str, Any]:
    """The ``"local"`` section of engines.json: the binding and its owner-visible pin only.

    No credential is stored here: the local engine needs none, and a remote one's key never
    travels to a local endpoint (§14.4). ``deployment_mode`` ``none`` writes no binding, so a
    cleared local engine leaves nothing that a later save could revive.
    """
    return {
        "deployment_mode": mode,
        "binding": None if mode == "none" or binding is None else dict(binding),
        "trust": {"level": trust.level.value, "cleared": sorted(trust.cleared)},
        "catalog_selection": None if selection is None else selection.model_dump(mode="json"),
    }


def _routing_settings(raw: object) -> tuple[RoutingSettings, bool, str | None]:
    """The saved routing settings, and whether an older feature config needs a save (A09, §8.3.2).

    v4 replaced the participation dial with one switch, so a saved file may still carry the old
    shape: ``strictness`` (the dial), a ``shadow`` block, or a ``policy_version`` this build no
    longer implements. Reading it never refuses the file and never loses the owner's choice —
    the old values are *translated*, and the result is flagged so the settings page can say that
    saving is what rewrites the file in today's shape.

    The translation is the handoff's table (§8.3.2), and it applies to any file whose
    ``policy_version`` is not this build's: routing off or the API-only end become off; local-first
    and every old middle position become on. A file this build wrote keeps its switch value even
    if an older field is still lying beside it, which is the table's own first rule ("a saved new
    value is never overwritten by an old number").

    The shadow block is forced off on *every* load, current version included (§8.3.4): v4 cancels
    local/API parallel comparison, so an old enable value must not survive as a live feature even
    when nothing else about the file is old.
    """
    if raw is None:
        return RoutingSettings(), False, None
    if not isinstance(raw, dict):
        raise ValueError("Invalid routing settings")
    saved = dict(raw)
    version = saved.get("policy_version")
    # The dial is gone from the model. Popping it before validation keeps a saved file readable
    # instead of letting `extra="forbid"` throw the owner's whole config away.
    dial = saved.pop("strictness", None)
    shadow = saved.get("shadow")
    if isinstance(shadow, dict):
        saved["shadow"] = {**shadow, "enabled": False}
    elif shadow is not None:
        saved.pop("shadow", None)
    if version != POLICY_VERSION:
        # A pre-v4 file names the old pair, not the switch. `enabled` was the feature gate and the
        # dial only described how an enabled feature routed, so both decide together; a file with
        # neither is a fresh install and keeps the default, off (§8.3.2's last rule).
        saved["enabled"] = saved.get("enabled") is True and _dial_allowed_local(dial)
    settings = RoutingSettings.model_validate(saved)
    if version == POLICY_VERSION:
        return settings, False, None
    legacy = version if isinstance(version, str) else None
    return settings, True, legacy


def _dial_allowed_local(dial: object) -> bool:
    """Whether a pre-v4 ``strictness`` let a request reach the local engine (§8.3.2).

    Every old middle position (1-99) asked the API first but still allowed the local engine as the
    fallback, which v4's single switch can only express as on. The API-only end (100) is off, and
    so is an absent dial — the predecessor's field defaulted to 100 — or any value it would have
    refused (`strict=True` took integers only), none of which routed a request locally.
    """
    if isinstance(dial, bool) or not isinstance(dial, int):
        return False
    return dial < 100


def _local_trust(raw: object) -> EngineTrust:
    """A local engine's trust pin, defaulting to ``local``: nothing leaves the machine."""
    if raw is None:
        return EngineTrust.of(TrustLevel.LOCAL)
    if not isinstance(raw, dict) or raw.get("level") not in {"local", "approved-cloud", "cloud"}:
        raise ValueError("Invalid local engine trust")
    return EngineTrust.of(TrustLevel(raw["level"]), tuple(raw.get("cleared") or ()))


def _local_settings(
    raw: object,
) -> tuple[DeploymentMode, dict[str, Any] | None, EngineTrust, CatalogSelection | None]:
    """The saved local engine: its mode, binding, trust pin and reviewed catalog choice (§8)."""
    if raw is None:
        return "none", None, _local_trust(None), None
    if not isinstance(raw, dict):
        raise ValueError("Invalid local engine settings")
    mode = raw.get("deployment_mode", "none")
    if mode not in {"none", "managed", "external"}:
        raise ValueError("Invalid local deployment mode")
    trust = _local_trust(raw.get("trust"))
    saved = raw.get("catalog_selection")
    if saved is not None and not isinstance(saved, dict):
        raise ValueError("Invalid local catalog selection")
    selection = None if saved is None else CatalogSelection.model_validate(saved)
    if mode == "none":
        return "none", None, trust, selection
    entry = raw.get("binding")
    if not isinstance(entry, dict):
        raise ValueError("A local deployment needs a binding")
    binding = _new_local_binding(
        cast(DeploymentMode, mode),
        str(entry.get("base_url") or ""),
        str(entry.get("model") or ""),
        str(entry.get("provider") or LOCAL_PROVIDER),
    )
    return cast(DeploymentMode, mode), binding, trust, selection


def _gib(size: int) -> str:
    """Bytes as gigabytes with one decimal, for a sentence an owner reads."""
    return f"{size / 1024**3:.1f}"


def _refuse_window_that_does_not_fit(
    chosen: InstallCandidate,
    snapshot: HardwareSnapshot,
    context_tokens: int,
) -> None:
    """Raise when this model at this window needs more memory than the machine may give it (D05).

    The window is the one thing an owner *can* widen, so a window that does not fit is refused with
    both numbers instead of being downloaded and then failing at the first long prompt: the cache a
    window needs is invisible in the model's file size, which is the whole reason this check exists.
    A candidate whose attention geometry is unknown keeps the publisher's guidance as its figure, so
    an entry this build cannot price is never refused on arithmetic it does not have.
    """
    needed = memory_requirement(chosen, context_tokens=context_tokens)
    allowed = int(snapshot.memory_bytes * MEMORY_HEADROOM)
    if snapshot.memory_bytes <= 0 or needed <= allowed:
        return
    raise ValueError(
        f"{chosen.model} needs about {_gib(needed)} GB of memory at {context_tokens} tokens, and "
        f"this machine may give a model {_gib(allowed)} GB, so keep the window narrower or choose "
        "a smaller reviewed model"
    )


def _local_probe(base_url: str, model: str) -> tuple[bool, str | None]:
    """Whether a bound local engine lists its model, over a proxy-free GET (#773 §12).

    The answer distinguishes four states an owner acts on differently, and names the endpoint it
    asked: nothing answered at that address; something answered and refused the request (another
    service on the port, §8.5); something answered with a body that is not a model list; or the
    runtime answered and does not hold the configured model. Naming the URL is the whole point
    when a second service owns the port — the owner has to know which address PPMA checked before
    deciding what, if anything, to stop.
    """
    url = _local_client_url(base_url)
    request = urllib.request.Request(
        url + "/models",
        headers={"Accept": "application/json"},
        method="GET",
    )
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=HEALTH_HTTP_TIMEOUT) as response:
            body = response.read(1_048_576)
    except urllib.error.HTTPError as refusal:
        # It answered and refused. Saying "nothing answered" would send the owner looking in the
        # wrong place, and an occupied port is exactly the case that needs a true report (§8.5).
        return False, f"{url} answered HTTP {refusal.code}, not a model list"
    except (OSError, ValueError, TypeError):
        return False, f"Nothing answered at {url}"
    try:
        data = json.loads(body)
    except ValueError:
        return False, f"Something answered at {url}, but not a local model runtime"
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return False, f"Something answered at {url}, but not a local model runtime"
    ids = [entry.get("id") for entry in data["data"] if isinstance(entry, dict)]
    if model in ids:
        return True, None
    return False, f"The local engine at {url} does not list {model}"


def _a2a_url(value: str, *, allow_insecure_http: bool) -> str:
    """Admit the endpoint the A2A transport itself would admit, without resolving the host.

    A settings save must not do network work, so the transport's own rule — plain HTTP only to
    a loopback gateway, never to a remote one — is applied to the literal host. A name that only
    resolves to loopback is served by its address or by HTTPS, and a save never leaves a slot
    that every ask, test and health check would then refuse (#807 review F4).
    """
    url = value.strip().rstrip("/")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Enter an HTTP(S) endpoint without embedded credentials or query")
    if not url.isascii() or any(char.isspace() for char in url):
        raise ValueError("Enter an ASCII endpoint without whitespace")
    if parsed.scheme == "http":
        if not _loopback_host(parsed.hostname):
            raise ValueError("A remote A2A endpoint must use HTTPS")
        if not allow_insecure_http:
            raise ValueError(
                "Plain HTTP is only for a loopback gateway; enable insecure HTTP to use it"
            )
    return url


def _pinned(value: TrustUpdate) -> dict[str, Any]:
    """The persisted form of the owner's trust pin: none, or the level and its labels."""
    if value.trust is None:
        if value.cleared is not None:
            raise ValueError("Cleared labels need a trust level")
        return {}
    trust = EngineTrust.of(TrustLevel(value.trust), value.cleared)
    return {"trust": trust.level.value, "cleared": sorted(trust.cleared)}


PIN_KEYS = frozenset({"trust", "cleared", "trust_kept_from"})
"""The keys of a slot's config that are its trust pin, not its engine settings."""
SETTINGS_KEYS: tuple[str, ...] = (
    "kind",
    "base_url",
    "model",
    "allow_insecure_http",
    "session",
    "a2a_attested",
)
"""The keys whose change means the slot runs something else (#1464): a bump and a
cleared source marker. Trust is compared apart: it never clears the marker."""


def _same_provider(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Whether a pin stays as it is: the slot still names the same kind and base URL (#789).

    The owner's choice: another model of the same provider is the same engine for trust.
    """
    return old["kind"] is not None and all(old.get(f) == new.get(f) for f in ("kind", "base_url"))


def _provider(config: dict[str, Any]) -> str:
    """How the app names a slot's provider: the CLI, or the API's host."""
    if config["kind"] not in KEYED_KINDS:
        return str(config["kind"])
    return urlsplit(config["base_url"]).netloc or str(config["base_url"])


def _provider_key(config: dict[str, Any]) -> str:
    """The key of a slot's provider in its pins: the CLI kind, or the URL engine and its URL."""
    if config["kind"] not in KEYED_KINDS:
        return str(config["kind"])
    return f"{config['kind']} {config['base_url']}"


def _a2a_attestation() -> DeploymentAttestation:
    """The deployment profile a saved JiuwenSwarm backend implies (#807).

    The owner's one checkbox covers both properties the transport requires: the gateway runs
    with tools disabled or read-only, and it does not expose reasoning as working state.
    ``tools`` is recorded as ``read-only``, the weaker of the two admitted profiles; this
    client treats both alike — neither may take effects on the owner's behalf.
    """
    return DeploymentAttestation(version=PINNED_VERSION, tools="read-only", reasoning_exposed=False)


def _with_pin(pins: dict[str, dict[str, Any]], config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``pins`` with ``config``'s own pin recorded for its provider (#789).

    A pin still awaiting review is the other provider's, so it is not recorded; an unpinned
    provider has no entry.
    """
    if config["kind"] is None or "trust_kept_from" in config:
        return pins
    key = _provider_key(config)
    if "trust" not in config:
        return {name: pin for name, pin in pins.items() if name != key}
    return pins | {key: {"trust": config["trust"], "cleared": config.get("cleared", [])}}


def _carried_pin(
    old: dict[str, Any], new: dict[str, Any], pins: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """The pin ``new`` starts with when the slot changes from ``old`` (#789).

    The same provider keeps the pin; a provider the slot has a pin for gets it back; any
    other provider keeps the old pin, marked for review. Unpinned stays unpinned.
    """
    if new["kind"] is None:
        return {}
    if "trust" in old and _same_provider(old, new):
        return {key: old[key] for key in PIN_KEYS if key in old}
    prior = pins.get(_provider_key(new))
    if prior is not None:
        return {"trust": prior["trust"], "cleared": prior.get("cleared", [])}
    if "trust" in old:
        return {
            "trust": old["trust"],
            "cleared": old.get("cleared", []),
            "trust_kept_from": old.get("trust_kept_from") or _provider(old),
        }
    return {}


def _remembered(config: dict[str, Any]) -> dict[str, Any]:
    """What a slot remembers of a saved backend: its settings; its pin is in the pins (#789)."""
    return {key: item for key, item in config.items() if key not in PIN_KEYS | {"kind"}}


def _engine_settings(config: dict[str, Any]) -> dict[str, Any]:
    """``config`` without its trust pin, with only the prices this build can read.

    Every value stays JSON-shaped: this dict is handed to ``_persist``, which writes the document
    with ``json.dump``, so a ``prices`` entry is the stored object, never the model (a trust save
    on a priced slot used to raise ``TypeError`` here).
    """
    settings = {key: item for key, item in config.items() if key not in PIN_KEYS}
    if "prices" in settings:
        priced = _stored_prices(settings["prices"])
        if priced is None:
            settings.pop("prices")
        else:
            settings["prices"] = priced.model_dump(exclude_none=True)
    if "tier" in settings:
        tier = _stored_tier(settings["tier"])
        if tier is None:
            settings.pop("tier")
        else:
            settings["tier"] = tier
    return settings


def _stored_tier(raw: object) -> int | None:
    """A slot's stored tier, or ``None`` when unreadable (#2126 F16)."""
    if raw is None or isinstance(raw, bool) or not isinstance(raw, int):
        return None
    if 0 <= raw <= 2:
        return raw
    return None


def _retire_sessions(agent: Agent | None) -> None:
    """Retire a replaced codex agent's sessions, so their files go now, not at exit (#1199)."""
    inner = agent.inner if isinstance(agent, ClearedAgent) else agent
    if isinstance(inner, CliAgent):
        inner.retire_sessions()


def _stored_prices(raw: object) -> TokenPrices | None:
    """A slot's stored prices, or ``None`` when the file holds nothing this build can read.

    A hand-edited ``engines.json`` is the owner's file, so one unreadable ``prices`` object
    reports as "not priced" instead of failing the whole settings read; the region itself stays
    in the file until the next save of that slot rewrites it (#1861).
    """
    if not isinstance(raw, dict):
        return None
    try:
        parsed = TokenPrices.model_validate(raw)
    except ValueError:
        return None
    return parsed if parsed.priced() else None


def _priced(config: dict[str, Any], prices: TokenPrices | None) -> dict[str, Any]:
    """``config`` with the owner's own token prices, when they priced anything (#1861).

    An explicit ``0`` survives ``exclude_none``: "this endpoint is free" is a real answer, and
    only ``None`` means "not priced".
    """
    if prices is None:
        return config
    return {**config, "prices": prices.model_dump(exclude_none=True)}


def _normalize(slot: Slot, value: EngineUpdate) -> dict[str, Any]:
    prices = value.prices if value.prices is not None and value.prices.priced() else None
    if slot == "system1" and value.kind in {"claude-code", "codex", "opencode", JIUWENSWARM_KIND}:
        raise ValueError("System-1 supports OpenAI-compatible APIs only")
    if value.kind is None:
        if value.api_key or value.base_url or value.model or prices is not None:
            raise ValueError("An unconfigured slot cannot have API settings")
        return {"kind": None}
    if value.session is not None and value.kind != "codex":
        raise ValueError("Only the codex backend has a session mode")
    if value.kind in {"claude-code", "codex", "opencode"}:
        if value.api_key or value.base_url:
            raise ValueError("CLI models use local login, not an API URL or key")
        model = value.model.strip() if value.model else None
        if value.kind == "codex":
            # A codex Core ask resumes its task's session unless the owner chose fresh (#1199).
            return _priced(
                {
                    "kind": "codex",
                    "model": model or None,
                    "session": value.session or "same",
                    "tier": value.tier,
                },
                prices,
            )
        return _priced({"kind": value.kind, "model": model or None, "tier": value.tier}, prices)
    if value.kind == JIUWENSWARM_KIND:
        # A delegated agent names its own model, so the owner may leave that blank; what is
        # mandatory is the endpoint the owner pinned and the attestation of how it runs (#807).
        if not value.base_url:
            raise ValueError("JiuwenSwarm requires the A2A endpoint of the running gateway")
        if not value.a2a_attested:
            raise ValueError(
                "JiuwenSwarm requires attesting that the gateway runs with tools disabled or "
                "read-only and does not expose reasoning"
            )
        return _priced(
            {
                "kind": JIUWENSWARM_KIND,
                "base_url": _a2a_url(value.base_url, allow_insecure_http=value.allow_insecure_http),
                "model": value.model.strip() if value.model and value.model.strip() else None,
                "tier": value.tier,
                "allow_insecure_http": value.allow_insecure_http,
                "a2a_attested": True,
            },
            prices,
        )
    if not value.base_url or not value.model or not value.model.strip():
        raise ValueError("OpenAI-compatible engines require a base URL and model")
    return _priced(
        {
            "kind": "openai",
            "base_url": _url(value.base_url, allow_insecure_http=value.allow_insecure_http),
            "model": value.model.strip(),
            "tier": value.tier,
            "allow_insecure_http": value.allow_insecure_http,
        },
        prices,
    )


RestoreOutcome = Literal["started", "running", "failed", "none"]
"""What bringing back a managed runtime did: started, already up, failed, or nothing to restore."""


class _PlatformLauncher:
    """Marker type for "build this platform's launcher", distinct from ``None`` = cannot launch."""


PLATFORM_LAUNCHER: _PlatformLauncher = _PlatformLauncher()
"""The default ``install_process``: launch what this machine has, logging beside its records."""

_LocalSnapshot = tuple[
    RoutingSettings, DeploymentMode, dict[str, Any] | None, CatalogSelection | None
]
"""The routing state a delete found, and what a delete that removed nothing puts back (§8.2)."""


class EngineManager:
    """Mutable local engine registry behind a fixed Agent port."""

    def __init__(
        self,
        *,
        path: Path | None = None,
        files: FileResolver | None = None,
        secrets: SecretStore | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        default_trust: EngineTrust | None = None,
        install_runtime: LocalRuntime | None = None,
        install_process: LocalProcessHost | _PlatformLauncher | None = PLATFORM_LAUNCHER,
    ) -> None:
        self.path = path or DEFAULT_PATH
        self._default_trust = default_trust or EngineTrust.of(TrustLevel.CLOUD)
        self.setup_token = owner_token(self.path.with_name("setup-token"))
        self._files = files
        self._secrets: SecretStore = secrets if secrets is not None else OSKeychain(self.path)
        self._clock = clock
        self._guard = threading.RLock()
        # Writers serialize separately; health/ask readers never wait for vault I/O.
        self._update_lock = threading.Lock()
        self._health_lock = asyncio.Lock()
        self._last_health: dict[str, float] = {slot: 0.0 for slot in SLOTS}
        # A completed CLI model call is stronger evidence than a non-generating
        # CLI login probe. Keep it until the configured engine changes.
        self._cli_verified: dict[str, bool | None] = {slot: None for slot in SLOTS}
        # Reject a readiness response started before a newer model call/test.
        self._cli_observation_id: dict[str, int] = {slot: 0 for slot in SLOTS}
        self._request_failed: dict[str, bool] = {slot: False for slot in SLOTS}
        # A CLI failure in the engine's own words: a login probe cannot clear it (#1354).
        self._failure_reported: dict[str, bool] = {slot: False for slot in SLOTS}
        # The dispatch roster's check-ins (#855): {CLI kind or openai slot id: checked in}.
        # Only these booleans are persisted; no credential ever is.
        self._dispatch: dict[str, bool] = {}
        self._dispatch_pins: dict[str, dict[str, Any]] = {}
        self._dispatch_models: dict[str, str] = {}
        self._purposes: dict[Purpose, dict[str, Any]] = {}
        # Configured chain routes (#156): a routing key to the purposes asked in order.
        self._chains: dict[str, tuple[Purpose, ...]] = {}
        # The ``chains`` value read from disk when its section did not load. Settings writes
        # put it back untouched rather than replacing an unread table with an empty one (F1).
        self._raw_chains: Any = _MISSING
        # Per CLI kind: (ready, detail, monotonic time checked), and opencode's model listing
        # with its time; reused for DISPATCH_PROBE_TTL so a dispatch spawns no probe (#855).
        self._cli_login: dict[str, tuple[bool, str | None, float]] = {}
        self._opencode_models: tuple[tuple[str, ...], float] | None = None
        # Why a workspace mission cannot run on this host, if the startup probe said so.
        self._mission_sandbox_problem: str | None = None
        self.agent = RuntimeAgent()
        self.agent.bind_status(self._record)
        # How routing actually answered, for the owner's diagnostics (#773 §16): counts only.
        self.switch_stats = SwitchStats(clock=clock)
        self.local_performance = LocalPerformance(clock=clock)
        self._local_slot = LocalInferenceSlot()
        self._local_request_context: int | None = None
        # The managed install (#773 §8.4): persisted records plus the walk that steps them. The
        # runtime is a port the composition root may supply; the default talks to the Ollama daemon
        # the install flow prepares, on loopback and never through a proxy.
        self.install_jobs = InstallJobs(self.path.with_name("local-installs.json"), clock=clock)
        self._install_runtime: LocalRuntime = (
            install_runtime if install_runtime is not None else OllamaRuntime()
        )
        # Who can start a runtime on this machine (#773 §8.4). The default launches a runtime the
        # machine already has, logging beside the install records; a test passes a fake, and
        # ``None`` says this host cannot launch at all, leaving ``starting`` to ask a service the
        # owner already runs and to record the absence rather than wait for one that never comes.
        self._install_process: LocalProcessHost | None
        if isinstance(install_process, _PlatformLauncher):
            self._install_process = PosixProcessHost(
                log_path=self.path.with_name("local-runtime.log")
            )
        else:
            self._install_process = install_process
        self._install_runner = InstallRunner(
            self.install_jobs, self._install_runtime, launcher=self._install_process
        )
        # One walk per job: a second click on resume cannot double-step a running record.
        self._install_tasks: dict[str, asyncio.Task[InstallJob]] = {}
        self._config: dict[str, dict[str, Any]] = {slot: {"kind": None} for slot in SLOTS}
        # Per slot, per backend kind: its last saved settings, the current one included (#904).
        self._remembered: dict[str, dict[str, dict[str, Any]]] = {slot: {} for slot in SLOTS}
        # Per slot, per provider (``_provider_key``): the owner's own pin for it (#789).
        self._pins: dict[str, dict[str, dict[str, Any]]] = {slot: {} for slot in SLOTS}
        # The slot's API key is in the keychain, bound to its current or remembered openai URL.
        self._has_key: dict[str, bool] = {slot: False for slot in SLOTS}
        self._status: dict[str, Literal["not_configured", "untested", "works", "failing"]] = {
            slot: "not_configured" for slot in SLOTS
        }
        self._detail: dict[str, str | None] = {slot: None for slot in SLOTS}
        # The one local-first switch and the interactive bound (#773, handoff §8.3.1). Off by
        # default: an install that never touches it keeps exactly the legacy routing.
        self._routing = RoutingSettings()
        # The one local binding this version allows (#773 §8.1): none, managed or external.
        self._local_mode: DeploymentMode = "none"
        self._local_binding: dict[str, Any] | None = None
        self._local_trust = EngineTrust.of(TrustLevel.LOCAL)
        self._local_selection: CatalogSelection | None = None
        self._local_agent: Agent | None = None
        # The local sends in flight, which an uninstall waits for before deleting the model
        # (§8.2, D15): the router counts them, because it is the one place a local send starts.
        self.local_sends = LocalSends()
        # Stops of a runtime PPMA started that a delete began after its caller had gone: kept so a
        # task nobody awaits is not collected while the thread it wraps is still running (#2034).
        self._pending_stops: set[asyncio.Future[Any]] = set()
        self._local_status: Literal["not_installed", "untested", "works", "failing", "stopped"] = (
            "not_installed"
        )
        self._local_detail: str | None = None
        # A saved older feature configuration is shown, not reinterpreted: it stays off until
        # the owner saves it under the current policy (A09, #773 §9).
        self._migration_required = False
        self._legacy_policy_version: str | None = None
        # How many routing writes this process has made. A failed delete captures it after its own
        # release, so a save that landed while the delete was waiting is recognisable as newer than
        # the snapshot the delete would put back (#2034 F16).
        self._routing_revision = 0
        # Named saved connections (#1464). Only metadata is in memory from the file; a
        # credential is read from its own account in the vault, never copied into a view.
        self._book = ProfileBook()
        # Whether `_load` finished: a write composes the whole document, so it may only run on a
        # file this build actually read (#1464 F31).
        self._loaded = False
        # Whether the saved connections were read, from the file or as "there are none". A write
        # publishes the book, so one that runs before that read would put an empty region over
        # the owner's named connections — and orphan every keychain entry behind them (#1464 F46).
        self._book_read = False
        # Whether the file was readable as an object at all, and — when the load failed before
        # `_load_profiles` ran — the three regions it named, captured verbatim beside main's
        # `_raw_chains` rule (#156 F1/F4): a file this build does not interpret still says what
        # its regions are, so an ordinary write publishes those bytes back rather than empty ones.
        # A root that is not an object names nothing, and every write is refused for it instead.
        self._root_read = False
        self._raw_profiles: Any = _MISSING
        self._raw_active: Any = _MISSING
        self._raw_revisions: Any = _MISSING
        self._credentials = ProfileCredentials(self._secrets)
        self._journal = CredentialJournal(CredentialJournal.path_for(self.path))
        self._active: dict[str, dict[str, Any] | None] = {slot: None for slot in SLOTS}
        self._active_raw: dict[str, Any] | None = None
        """A foreign region's ``active_profiles`` verbatim: unreadable here, so never rewritten."""
        self._slot_revisions: dict[str, int] = {slot: 0 for slot in SLOTS}
        # What this process has itself observed of a credential reference: never inferred.
        self._credential_states: dict[str, tuple[CredentialState, datetime | None]] = {}
        self._load()

    def _build(self, value: dict[str, Any], secret: str | None) -> Agent | None:
        if value["kind"] is None:
            return None
        if value["kind"] == "claude-code":
            return ClaudeCodeAgent(
                model=value.get("model"),
                clock=self._clock,
                files=self._files,
                hidden=(self.path.parent,),
            )
        if value["kind"] in {"codex", "opencode"}:
            return CliAgent(
                value["kind"],
                model=value.get("model"),
                clock=self._clock,
                hidden=(self.path.parent,),
                files=self._files,
                session=value.get("session", "same") == "same",
            )
        if value["kind"] == JIUWENSWARM_KIND:
            # No resolution here: the transport admits the endpoint on first use, so a save
            # never does network work, and every ask re-admits a changed DNS answer (#807).
            return JiuwenSwarmAgent(
                self._a2a_transport(value, secret),
                clock=self._clock,
                model=value.get("model"),
            )
        client = LLMClient(base_url=value["base_url"], model=value["model"], api_key=secret)
        return OpenAIAgent(client, clock=self._clock, files=self._files)

    def _build_local(self) -> Agent | None:
        """The one local engine behind its trust check, rebuilt from the binding (#773 §8.1).

        The transport is proxy-free (§12): a loopback engine is not reachable through a proxy,
        and honoring one would hand the owner's prompts to it. No API key is read or sent: a
        local endpoint needs none, and the main slot's key must never travel to it. The endpoint is
        read through ``_local_client_url`` so a binding records the daemon root while the client
        still speaks the OpenAI-shaped path that root mounts (§8.4).
        """
        binding = self._local_binding
        if binding is None or self._local_mode == "none":
            self.local_performance.bind(None)
            self._local_request_context = None
            return None
        observer = self.local_performance.bind(
            (binding["provider"], binding["base_url"], binding["model"])
        )
        client: LLMClient
        if binding["provider"] == "ollama":
            # The window is only what this build can honestly size (#2113): the reviewed catalog
            # against real memory, or nothing. ``None`` means the client omits ``num_ctx`` and asks
            # the daemon for the model's own ``context_length`` instead, and the router makes no
            # room claim, rather than both reading the old 4096 fallback as a measurement. The
            # client logs once per binding which of the three sources produced the answer.
            self._local_request_context = local_context_window(binding["model"])
            client = OllamaClient(
                base_url=binding["base_url"],
                model=binding["model"],
                context_tokens=self._local_request_context,
                observer=observer,
                allowed=lambda: local_allowed(self.routing()),
                slot=self._local_slot,
            )
        else:
            self._local_request_context = None
            client = LLMClient(
                base_url=_local_client_url(binding["base_url"]),
                model=binding["model"],
                post=post_json_direct,
            )
        engine = OpenAIAgent(client, clock=self._clock, files=self._files)
        return ClearedAgent(engine, self._local_trust)

    def _a2a_transport(
        self,
        value: dict[str, Any],
        token: str | Callable[[], str | None] | None,
        *,
        max_request_bytes: int = MAX_ASK_BYTES,
    ) -> LazyA2AHttpTransport:
        """One lazily admitted transport for a JiuwenSwarm endpoint (#807).

        Saving settings only checks the attestation and the token's shape; the endpoint is
        resolved, classified and pinned on the first send. A dispatch passes a token *callable*
        so the key is read from the vault at send time, never held by the roster.
        """
        return LazyA2AHttpTransport(
            value["base_url"],
            attestation=_a2a_attestation(),
            token=token,
            allow_plain_http=value.get("allow_insecure_http", False),
            timeout=A2A_REQUEST_TIMEOUT,
            max_request_bytes=max_request_bytes,
        )

    def _build_harness(self, slot: Slot, value: dict[str, Any]) -> JiuwenSwarmA2AHarness:
        """The dispatch harness of a JiuwenSwarm slot, rebuilt with its current trust (#807)."""
        return JiuwenSwarmA2AHarness(
            self._a2a_transport(
                value,
                functools.partial(self._token_for, slot, value["base_url"]),
                max_request_bytes=MAX_ASK_BYTES,
            ),
            trust=self._trust(value),
            clock=self._clock,
        )

    def _token_for(self, slot: Slot, base_url: str) -> str | None:
        """The slot's bearer token for ``base_url``, read at send time; ``None`` if unbound.

        A dispatch never rewrites the vault, so a plain pre-#936 entry is used as it is and the
        load's migration binds it; an unavailable keychain simply means no token is sent.
        """
        try:
            return self._load_key(slot, base_url, migrate=False)
        except RuntimeError:
            return None

    def _trust(self, value: dict[str, Any]) -> EngineTrust:
        """The slot's pinned trust, else the install's default."""
        if "trust" not in value:
            return self._default_trust
        return EngineTrust.of(TrustLevel(value["trust"]), value.get("cleared", ()))

    def _guarded(self, value: dict[str, Any], agent: Agent | None) -> Agent | None:
        """``agent`` behind the slot's trust check; nothing reaches an engine around it."""
        return None if agent is None else ClearedAgent(agent, self._trust(value))

    def _load(self) -> None:
        if not self.path.exists():
            # A crash during the very first save published no file, but it may have left a
            # known credential reference in the journal; finish that cleanup anyway (#1464).
            try:
                self._recover_credentials(self._book)
            except (OSError, RuntimeError):
                logger.warning("Could not finish a pending credential cleanup")
            # No file holds no saved connections, so a write here loses nothing (#1464 F46).
            self._book_read = True
            self._loaded = True
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            # Captured before any section validates, the version included: whatever a readable
            # object says about chains, or about the saved connections below, is what a later
            # settings write puts back, so a failed load never erases it (F1, F4; #1464 F46).
            # A root that is not an object says nothing, and is refused a write instead.
            if isinstance(data, dict):
                self._root_read = True
                self._raw_chains = data.get("chains", _MISSING)
                self._raw_profiles = data.get("connection_profiles", _MISSING)
                self._raw_active = data.get("active_profiles", _MISSING)
                self._raw_revisions = data.get("slot_revisions", _MISSING)
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError("Unsupported settings version")
            # The saved connections are read first, before anything that can fail: a later
            # region that does not parse must not leave an empty book behind, which the next
            # save would publish as "no saved connections" (#1464 F31).
            self._load_profiles(data)
            slots = data.get("slots")
            if not isinstance(slots, dict):
                raise ValueError("Missing settings slots")
            for slot in SLOTS:
                raw = slots.get(slot, {"kind": None})
                if not isinstance(raw, dict):
                    raise ValueError("Invalid engine slot")
                config = _normalize(
                    slot,
                    EngineUpdate(
                        kind=raw.get("kind"),
                        base_url=raw.get("base_url"),
                        model=raw.get("model"),
                        tier=_stored_tier(raw.get("tier")),
                        prices=_stored_prices(raw.get("prices")),
                        allow_insecure_http=raw.get("allow_insecure_http", False),
                        session=raw.get("session") if raw.get("kind") == "codex" else None,
                        a2a_attested=raw.get("a2a_attested", False),
                    ),
                )
                if config["kind"] is not None:
                    config |= _pinned(
                        TrustUpdate(trust=raw.get("trust"), cleared=raw.get("cleared"))
                    )
                    kept_from = raw.get("trust_kept_from")
                    if "trust" in config and isinstance(kept_from, str) and kept_from:
                        config["trust_kept_from"] = kept_from
                self._config[slot] = config
                self._remembered[slot] = self._load_remembered(
                    slot, data.get("remembered", {}), config
                )
                self._pins[slot] = _with_pin(self._load_pins(slot, data.get("pins", {})), config)
                if config["kind"] is not None:
                    try:
                        secret = (
                            self._load_key(slot, config["base_url"])
                            if config["kind"] in KEYED_KINDS
                            else None
                        )
                        self._has_key[slot] = bool(secret)
                        self.agent.replace(slot, self._guarded(config, self._build(config, secret)))
                        self._status[slot] = "untested"
                    except RuntimeError:
                        self._status[slot] = "failing"
                        self._detail[slot] = "OS keychain is unavailable"
                if config["kind"] not in KEYED_KINDS:
                    # Only what the summary says of a remembered key: never fails the slot.
                    # A disconnected slot (kind None) binds its remembered key too (#936).
                    self._has_key[slot] = False
                    for kind in KEYED_KINDS:
                        remembered_url = self._remembered[slot].get(kind, {}).get("base_url")
                        if not isinstance(remembered_url, str):
                            continue
                        try:
                            self._has_key[slot] = bool(self._load_key(slot, remembered_url))
                        except RuntimeError:
                            self._has_key[slot] = False
                        if self._has_key[slot]:
                            break
                    if not any(kind in self._remembered[slot] for kind in KEYED_KINDS):
                        # The slot names no keyed URL, current or remembered, so no load
                        # can ever bind a plain pre-#936 entry: drop it rather than leave
                        # it in the vault for whatever URL a later save names (#936).
                        self._drop_unbindable_key(slot)
            # The local-first switch, the bound and the local engine (#773). A malformed section
            # is dropped, never fatal: the slots above still work, and switching stays off rather
            # than acting on a config nobody can read.
            try:
                (
                    self._routing,
                    self._migration_required,
                    self._legacy_policy_version,
                ) = _routing_settings(data.get("routing"))
            except ValueError:
                logger.warning("Ignoring malformed routing settings; switching stays off")
                self._routing = RoutingSettings()
            try:
                (
                    self._local_mode,
                    self._local_binding,
                    self._local_trust,
                    self._local_selection,
                ) = _local_settings(data.get("local"))
            except ValueError:
                logger.warning("Ignoring malformed local engine settings")
                self._local_mode, self._local_binding, self._local_selection = "none", None, None
            self._bind_local()
            # The dispatch roster's check-ins (#855): a file without the key (before #855)
            # loads with nothing checked in; a value that is not a boolean is dropped.
            roster = data.get("dispatch", {})
            if not isinstance(roster, dict):
                raise ValueError("Invalid dispatch roster")
            self._dispatch = {
                str(agent_id): checked
                for agent_id, checked in roster.items()
                if isinstance(checked, bool)
            }
            dispatch_pins = data.get("dispatch_pins", {})
            if not isinstance(dispatch_pins, dict):
                raise ValueError("Invalid dispatch authorization")
            for kind, raw_pin in dispatch_pins.items():
                if kind not in CLI_KINDS or not isinstance(raw_pin, dict):
                    raise ValueError("Invalid dispatch authorization")
                pin = _pinned(TrustUpdate(**raw_pin))
                if pin:
                    self._dispatch_pins[kind] = pin
            dispatch_models = data.get("dispatch_models", {})
            if not isinstance(dispatch_models, dict):
                raise ValueError("Invalid dispatch models")
            for kind, model in dispatch_models.items():
                if (
                    kind not in CLI_KINDS
                    or not isinstance(model, str)
                    or not model.strip()
                    or len(model) > 256
                ):
                    raise ValueError("Invalid dispatch model")
                self._dispatch_models[kind] = model.strip()
            # An absent advanced-routing key preserves the single-main default (#857).
            raw_purposes = data.get("purposes", {})
            if not isinstance(raw_purposes, dict) or any(
                name not in PURPOSES for name in raw_purposes
            ):
                raise ValueError("Invalid advanced purpose routes")
            for purpose in PURPOSES:
                raw_route = raw_purposes.get(purpose)
                if raw_route is None:
                    continue
                if not isinstance(raw_route, dict):
                    raise ValueError("Invalid advanced purpose route")
                route = PurposeRouteUpdate.model_validate(raw_route)
                if route.slot is None:
                    continue
                # The saved route is kept whole, even while its slot has no engine: a Disconnect
                # keeps it for the reconnect (#857 F8). What is in force is derived from the
                # slot's current engine below.
                self._purposes[purpose] = route.model_dump(exclude_none=True)
            # Chain routes (#156): a routing key to the purposes asked in order. Absent: every
            # task keeps its single route, as before.
            raw_chains = data.get("chains", {})
            if not isinstance(raw_chains, dict):
                raise ValueError("Invalid chain routes")
            chains: dict[str, tuple[Purpose, ...]] = {}
            for key, entries in raw_chains.items():
                if not isinstance(key, str) or not isinstance(entries, list) or not entries:
                    raise ValueError("Invalid chain route")
                check_route_key(key)
                if any(entry not in PURPOSES for entry in entries):
                    raise ValueError(f"Invalid chain route {key!r}")
                chains[key] = tuple(cast(Purpose, entry) for entry in entries)
            self._chains = chains
            self._raw_chains = _MISSING
            self._apply_purposes()
            self._apply_chains()
            try:
                if self._recover_credentials(self._book):
                    # Only a finished cleanup changes the file: a plain load of an old file
                    # stays a pure read, so opening the page never migrates it (#1464 §9.1).
                    self._persist(self._config, self._dispatch)
            except (OSError, RuntimeError):
                logger.warning("Could not record the finished credential cleanup")
            self._loaded = True
        except (OSError, ValueError, TypeError) as exc:
            # Do not mask malformed local configuration by silently using fake inference.
            self._status["main"] = "failing"
            self._detail["main"] = f"Cannot load engine settings: {type(exc).__name__}"

    def _load_key(self, slot: Slot, base_url: str | None, *, migrate: bool = True) -> str | None:
        """The slot's keychain key for ``base_url``, binding a plain entry once (#936).

        The key is handed out only when the keychain entry says it was saved for this
        URL. A pre-#936 plain entry is bound, once, to the URL the settings file names
        for the slot and rewritten in the bound form right away; that rewrite is
        best-effort — a keychain that refuses it still gets the key for this session,
        and the next load retries it, still bound to the file's URL.
        """
        bound, key = _unpack_key(self._secrets.get(slot))
        if key is None:
            return None
        if bound is None:
            if not isinstance(base_url, str) or not base_url:
                return None
            if not migrate:
                # A probe reads as the engine does but never writes: the rewrite belongs to
                # the load, under no race with a save, and is not retried at 1 Hz (#936).
                return key
            try:
                self._secrets.set(slot, _pack_key(base_url, key))
            except RuntimeError:
                logger.warning(
                    "Keychain refused the bound-form rewrite of %s's API key; "
                    "keeping the plain entry and retrying on the next load",
                    slot,
                )
            return key
        return key if bound == base_url else None

    def _drop_unbindable_key(self, slot: Slot) -> None:
        """Delete a slot's plain keychain entry when no openai URL can ever bind it (#936).

        The slot names no openai URL, current or remembered, so a plain pre-#936 entry
        can never be bound: left alone it would wait in the vault until some later save
        bound it to whatever URL that save named. A bound entry is the owner's to
        re-save; cleanup never fails the slot.
        """
        try:
            bound, key = _unpack_key(self._secrets.get(slot))
            if bound is None and key is not None:
                self._secrets.delete(slot)
        except RuntimeError:
            pass  # An unavailable keychain is retried on the next load.

    @staticmethod
    def _load_remembered(
        slot: Slot, raw: object, config: dict[str, Any]
    ) -> dict[str, dict[str, Any]]:
        """One slot's remembered backends; a malformed entry is dropped, never fatal (#904)."""
        entries = raw.get(slot, {}) if isinstance(raw, dict) else {}
        remembered: dict[str, dict[str, Any]] = {}
        for kind, value in entries.items() if isinstance(entries, dict) else ():
            if not isinstance(value, dict):
                continue
            try:
                normalized = _normalize(slot, EngineUpdate(kind=kind, **_engine_settings(value)))
            except (ValueError, TypeError):
                continue
            if normalized["kind"] is not None:
                remembered[normalized["kind"]] = _remembered(normalized)
        if config["kind"] is not None:
            remembered[config["kind"]] = _remembered(config)
        return remembered

    def _load_profiles(self, data: dict[str, Any]) -> None:
        """The saved connections and each slot's source marker; a pure read (#1464 §9.1).

        A marker that names a saved connection this file no longer holds is dropped, so a
        deleted profile never leaves a slot claiming to run it.
        """
        self._book = ProfileBook.load(data.get("connection_profiles"))
        # From here the region is known: whatever it holds, a later write republishes exactly
        # this, so it can no longer publish an empty region over an unread one (#1464 F46). The
        # bytes captured before the version check are this build's empty ones no longer.
        self._book_read = True
        self._raw_profiles = _MISSING
        self._raw_active = _MISSING
        self._raw_revisions = _MISSING
        active = data.get("active_profiles", {})
        if not self._book.supported and isinstance(active, dict):
            # Every marker names an item this build cannot read, so filtering them here would
            # forget which connection a slot runs and then write that loss back (#1464 F13).
            self._active_raw = dict(active)
        # An item this build keeps but cannot read (F16) still names the connection a slot runs:
        # dropping its marker would report "no saved connection" and write that loss back on the
        # next save (#1464 F27).
        known = set(self._book.items)
        for raw in self._book.unreadable:
            if isinstance(raw, dict):
                named = raw.get("id")
                if isinstance(named, str) and named:
                    known.add(named)
        for slot in SLOTS:
            entry = active.get(slot) if isinstance(active, dict) else None
            marker: dict[str, Any] | None = None
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                revision = entry.get("revision")
                if entry["id"] in known:
                    marker = {
                        "id": entry["id"],
                        "revision": revision if isinstance(revision, int) and revision >= 0 else 0,
                    }
            self._active[slot] = marker
        revisions = data.get("slot_revisions", {})
        for slot in SLOTS:
            value = revisions.get(slot) if isinstance(revisions, dict) else None
            self._slot_revisions[slot] = value if isinstance(value, int) and value >= 0 else 0
        for record in self._book.items.values():
            self._observe(record)

    def _observe(self, record: ProfileRecord) -> None:
        """Record what the vault actually says of one reference, once, and never infer it.

        A reference this process has neither written nor read reports ``unavailable``: the
        browser then says the credential cannot be read rather than claiming it is saved.
        """
        ref = record.credential_ref
        if ref is None:
            return
        try:
            bound, key = self._credentials.read(ref)
        except RuntimeError:
            self._credential_states.pop(ref, None)
            return
        usable = key is not None and bound == record.base_url
        self._credential_states[ref] = ("present" if usable else "unavailable", self._clock())

    def _recover_credentials(self, book: ProfileBook) -> bool:
        """Finish the credential cleanups a previous process left behind (#1464 §8.1-8.3).

        Only references this install already knew are touched: a journal entry naming one is
        either published (the file names it, so it is kept) or ours to erase. No other
        service's password is scanned or deleted.

        A region this build does not understand is left entirely alone: its items are unreadable
        here, so every journaled reference would look unpublished and be erased although a newer
        build already owns it (#1464 F4).
        """
        if not book.supported:
            return False
        changed = False
        for identity, tombstone in list(book.tombstones.items()):
            if tombstone.credential_ref:
                try:
                    self._credentials.erase(tombstone.credential_ref)
                except RuntimeError:
                    continue  # Still unavailable; the tombstone stays for the next start.
                self._settle_quietly(tombstone.credential_ref)
            del book.tombstones[identity]
            changed = True
        live = book.live_refs()
        try:
            pending = self._journal.entries()
        except OSError:
            # The journal cannot be read, so this start cannot tell which references are still
            # in flight; it must not erase any of them. The tombstones above are the file's own
            # record and were already finished (#1464 F22).
            logger.warning("The credential journal is unreadable; skipping journal recovery")
            return changed
        for entry in pending:
            if entry.ref in live:
                self._settle_quietly(entry.ref)  # Published: the file is the record now.
                continue
            try:
                self._credentials.erase(entry.ref)
            except RuntimeError:
                continue
            self._settle_quietly(entry.ref)
        return changed

    @staticmethod
    def _load_pins(slot: Slot, raw: object) -> dict[str, dict[str, Any]]:
        """One slot's pins per provider; a malformed entry is dropped, never fatal (#789)."""
        entries = raw.get(slot, {}) if isinstance(raw, dict) else {}
        pins: dict[str, dict[str, Any]] = {}
        for key, value in entries.items() if isinstance(entries, dict) else ():
            if not isinstance(key, str) or not isinstance(value, dict):
                continue
            try:
                pin = _pinned(TrustUpdate(trust=value.get("trust"), cleared=value.get("cleared")))
            except (ValueError, TypeError):
                continue
            if pin:
                pins[key] = pin
        return pins

    def _persist(
        self,
        next_config: dict[str, dict[str, Any]],
        dispatch: dict[str, bool],
        remembered: dict[str, dict[str, dict[str, Any]]] | None = None,
        pins: dict[str, dict[str, dict[str, Any]]] | None = None,
        routing: RoutingSettings | None = None,
        local: dict[str, Any] | None = None,
        dispatch_pins: dict[str, dict[str, Any]] | None = None,
        dispatch_models: dict[str, str] | None = None,
        book: ProfileBook | None = None,
        active: dict[str, dict[str, Any] | None] | None = None,
        revisions: dict[str, int] | None = None,
        purposes: dict[Purpose, dict[str, Any]] | None = None,
    ) -> None:
        if not self._book_read and not self._root_read:
            # The one choke point every write goes through, so no path can be added without it.
            # The payload below is composed from what the load held, so a file it could not even
            # parse — invalid JSON, a root that is not an object — would be written over with an
            # empty region: the saved connections, their markers and their slot revisions gone,
            # and every keychain entry behind them orphaned (#1464 F46).
            raise ProfileUnavailable("These settings could not be read; restart PPMA and try again")
        # A readable object this build did not interpret (an unknown ``version``, or a section
        # that failed later) still says what its regions are: those bytes are published back
        # untouched, the way ``chains`` already is (main's F1/F4 rule, #1464 F46).
        book_document = (self._book if book is None else book).document()
        markers = self._markers(active)
        revisions_for_disk = self._slot_revisions if revisions is None else revisions
        if not self._book_read:
            if self._raw_profiles is not _MISSING:
                book_document = self._raw_profiles
            if self._raw_active is not _MISSING:
                markers = self._raw_active
            if self._raw_revisions is not _MISSING:
                revisions_for_disk = self._raw_revisions
        # Every save path writes the saved connections too, so no set_trust, roster change,
        # Disconnect or Forget can ever drop the owner's named connections (#1464 §9.3).
        # Every routing write advances the revision, and every one of them is taken under both
        # locks, so a caller that captured the revision after its own write can tell whether
        # anything else has written routing since (#2034 F16).
        if routing is not None:
            self._routing_revision += 1
        payload = {
            "version": 1,
            "slots": next_config,
            "dispatch": dispatch,
            "remembered": self._remembered if remembered is None else remembered,
            "pins": self._pins if pins is None else pins,
            "routing": (self._routing if routing is None else routing).model_dump(mode="json"),
            "local": self._local_section() if local is None else local,
            "dispatch_pins": self._dispatch_pins if dispatch_pins is None else dispatch_pins,
            "dispatch_models": self._dispatch_models
            if dispatch_models is None
            else dispatch_models,
            "connection_profiles": book_document,
            "active_profiles": markers,
            "slot_revisions": revisions_for_disk,
            "purposes": self._purposes if purposes is None else purposes,
            # Kept verbatim on any other update: a slot change must not erase a chain (#156).
            # A file whose load failed never populated ``_chains``, so what was read is written
            # back untouched: repairing a typo must not cost the owner the table (F1).
            "chains": self._chains_for_disk(),
        }
        # The directory may not exist yet on a fresh install: this write creates its own
        # temporary file beside the target, so it makes the parent first (#1464 F19).
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary = tempfile.mkstemp(prefix=".engines-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(payload, out, sort_keys=True, indent=2)
                out.write("\n")
                out.flush()
                os.fsync(out.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _markers(self, active: dict[str, dict[str, Any] | None] | None) -> dict[str, Any]:
        """The markers to publish: a foreign file's own, else the caller's or this build's.

        A region this build cannot read owns its markers too: they name items that are
        unreadable here, so replacing them with this build's empty ones would lose them (#F13).
        """
        if self._active_raw is not None:
            return self._active_raw
        return self._active if active is None else active

    def _view(self, slot: Slot) -> EngineView:
        current = self._config[slot]
        return EngineView(
            slot=slot,
            kind=current["kind"],
            base_url=current.get("base_url"),
            model=current.get("model"),
            tier=current.get("tier"),
            prices=_stored_prices(current.get("prices")),
            has_api_key=self._has_key[slot] and current["kind"] in KEYED_KINDS,
            allow_insecure_http=current.get("allow_insecure_http", False),
            session=current.get("session"),
            a2a_attested=bool(current.get("a2a_attested", False)),
            status=self._status[slot],
            detail=self._detail[slot],
            trust=self._trust(current).level.value,
            cleared=sorted(self._trust(current).cleared),
            trust_source="owner" if "trust" in current else "default",
            trust_kept_from=current.get("trust_kept_from"),
            remembered={
                cast(Kind, kind): RememberedEngine(
                    **_engine_settings(value),
                    has_api_key=kind in KEYED_KINDS and self._has_key[slot],
                )
                for kind, value in self._remembered[slot].items()
            },
            settings_revision=self._slot_revisions[slot],
            **self._source_marker(slot),
        )

    def _preserved(self, profile_id: str) -> dict[str, Any] | None:
        """The raw entry of a saved connection this build keeps but cannot read (#1464 F16)."""
        for raw in self._book.unreadable:
            if isinstance(raw, dict) and raw.get("id") == profile_id:
                return raw
        return None

    def _source_marker(self, slot: Slot) -> dict[str, Any]:
        """The saved connection this slot was last activated from, if it still exists.

        The name is read from the saved connection, so a rename shows through without
        touching the running slot; the revision is the one the slot actually took, so a
        later update of the saved connection reads as ``profile_outdated`` (#1464 §5). An entry
        this build keeps but cannot read still names what the slot runs, so its own fields are
        reported rather than "no saved connection" (#1464 F27).
        """
        marker = self._active.get(slot)
        if marker is None:
            return {}
        record = self._book.items.get(marker["id"])
        if record is not None:
            return {
                "profile_id": record.id,
                "profile_name": record.name,
                "profile_revision": marker["revision"],
                "profile_outdated": record.revision != marker["revision"],
            }
        raw = self._preserved(marker["id"])
        if raw is None:
            return {}
        name = raw.get("name")
        revision = raw.get("revision")
        return {
            "profile_id": marker["id"],
            "profile_name": name if isinstance(name, str) else "",
            "profile_revision": marker["revision"],
            "profile_outdated": isinstance(revision, int) and revision != marker["revision"],
        }

    def _effective(self, purpose: Purpose) -> dict[str, Any] | None:
        """The route in force for ``purpose``, read under ``_guard``.

        A saved route whose slot has no engine is the single-main default: applying it would fail
        every ask, and a Disconnect keeps it only for the reconnect (#857 F1, F8). An engine that
        takes no thinking flag drops just that override, whatever an older file says.
        """
        route = self._purposes.get(purpose)
        if not route:
            return None
        kind = self._config[cast(Slot, route["slot"])]["kind"]
        if kind is None:
            return None
        if route.get("thinking") is not None and kind != "openai":
            return {key: value for key, value in route.items() if key != "thinking"}
        return route

    def _apply_purposes(self) -> None:
        """Make the agent route every purpose to what is in force, under ``_guard``.

        Run after any change to a slot's engine, so a reconnect restores a saved route without a
        new save (#857 F8).
        """
        for purpose in PURPOSES:
            route = self._effective(purpose) or {}
            self.agent.set_purpose(
                purpose,
                cast(Slot | None, route.get("slot")),
                cast(Effort | None, route.get("effort")),
                cast(bool | None, route.get("thinking")),
            )

    def _chains_for_disk(self) -> Any:
        """The ``chains`` value a settings write puts back (#156).

        After a successful load, the validated table. When the load failed, the value the file
        already held, verbatim — never the empty table the failed load left in memory, which
        would turn a typo being repaired into a lost routing table (F1).
        """
        if self._raw_chains is not _MISSING:
            return self._raw_chains
        return {key: list(entries) for key, entries in self._chains.items()}

    def _apply_chains(self) -> None:
        """Make the agent try each configured chain in order (#156)."""
        self.agent.set_chains(self._chains)

    def purposes(self) -> list[PurposeRouteView]:
        """Advanced routes are opt-in; metrics are process-local and never contain prompts."""
        with self._guard:
            rows = []
            for purpose in PURPOSES:
                route = self._effective(purpose) or {}
                stats = self.agent.purpose_stats(purpose)
                rows.append(
                    PurposeRouteView(
                        purpose=purpose,
                        slot=cast(Slot | None, route.get("slot")),
                        effort=cast(Effort | None, route.get("effort")),
                        thinking=cast(bool | None, route.get("thinking")),
                        asks=cast(int, stats["asks"]),
                        calls=cast(int, stats["calls"]),
                        mean_latency_ms=cast(float | None, stats["mean_latency_ms"]),
                        cost_usd=cast(float | None, stats["cost_usd"]),
                    )
                )
            return rows

    def set_purpose(self, purpose: Purpose, change: PurposeRouteUpdate) -> PurposeRouteView:
        """Persist an optional route atomically; subsequent asks see it without restart."""
        if purpose not in PURPOSES:
            raise ValueError("Unknown model purpose")
        with self._update_lock, self._guard:
            if change.slot is None:
                if change.effort is not None or change.thinking is not None:
                    raise ValueError("A default route cannot override effort or thinking")
            else:
                kind = self._config[change.slot]["kind"]
                if kind is None:
                    raise ValueError("Configure the selected model slot first")
                if change.thinking is not None and kind != "openai":
                    raise ValueError("Thinking on/off requires an OpenAI-compatible model")
            next_purposes = dict(self._purposes)
            if change.slot is None:
                next_purposes.pop(purpose, None)
            else:
                next_purposes[purpose] = change.model_dump(exclude_none=True)
            self._persist(self._config, self._dispatch, purposes=next_purposes)
            self._purposes = next_purposes
            self.agent.set_purpose(purpose, change.slot, change.effort, change.thinking)
            return next(row for row in self.purposes() if row.purpose == purpose)

    def views(self) -> list[EngineView]:
        with self._guard:
            return [self._view(slot) for slot in SLOTS]

    def _local_section(self) -> dict[str, Any]:
        """The persisted local engine, read from the current state (#773)."""
        return _local_payload(
            self._local_mode, self._local_binding, self._local_trust, self._local_selection
        )

    def _bind_local(self) -> None:
        """Rebuild the local engine from its binding; a binding that cannot build is ``failing``."""
        try:
            self._local_agent = self._build_local()
        except ValueError as exc:
            self._local_agent = None
            self._local_status = "failing"
            self._local_detail = str(exc)
            return
        self._local_status = "untested" if self._local_agent is not None else "not_installed"
        self._local_detail = None

    @property
    def local_agent(self) -> Agent | None:
        """The bound local engine, behind its trust check; ``None`` when nothing is bound."""
        with self._guard:
            return self._local_agent

    def _local_view(self) -> LocalEngineView:
        binding = self._local_binding or {}
        # Two different questions, answered by two different records (#773): the card offers the
        # newest install's bytes for deletion, while the measurements below are facts about the
        # model bound now — which may be the one installed before it.
        installed = self._installed()
        bound = self._bound_install()
        model = binding.get("model")
        tier = (
            get_detected_tier(
                EngineIdentity(
                    provider=str(binding.get("provider") or LOCAL_PROVIDER),
                    model=model,
                )
            )
            if model
            else None
        )
        return LocalEngineView(
            deployment_mode=self._local_mode,
            provider=str(binding.get("provider") or LOCAL_PROVIDER),
            base_url=binding.get("base_url"),
            model=model,
            tier=tier,
            status=self._local_status,
            detail=self._local_detail,
            trust=self._local_trust.level.value,
            cleared=sorted(self._local_trust.cleared),
            catalog_selection=self._local_selection,
            installed_model=installed.model if installed is not None else None,
            context_tokens=self._bound_window(bound),
            context_room_tokens=self._bound_context_room(bound),
            request_context_tokens=self._local_request_context,
            media=self._bound_media(bound),
            runtime_version=self._bound_runtime_version(bound),
            removable=installed is not None and installed.already_present is False,
            reclaimable_bytes=installed.total_bytes if installed is not None else None,
        )

    def _bound_install(self) -> InstallJob | None:
        """The finished install whose model is the one bound now, if this build has one (#773).

        ``_installed()`` answers "the newest thing the card can show", which is the right record for
        a delete offer and the wrong one for a measurement: an owner who installs a second model and
        then attaches the first again leaves the newer record newest while the older model is bound,
        so reading the newest would report no window, no room, no media classes and no build for an
        engine PPMA did measure — and a router without a window sends an ask that gets cut in the
        middle (§12). Matching on the bound model also keeps the older guarantee: a record for a
        model that is no longer bound never speaks for the current one.
        """
        bound = (self._local_binding or {}).get("model")
        if bound is None:
            return None
        for job in self.install_jobs.jobs():
            if job.phase is InstallPhase.READY_UNPROFILED and job.model == bound:
                return job
        return None

    def _bound_window(self, installed: InstallJob | None) -> int | None:
        """The window the bound local engine reads, as far as this build established it (§20 R13).

        Two facts can stand for the window, and they are of different kinds. ``context_tokens`` is
        what PPMA *asked* for: the record keeps the number a launcher was handed, and a restart
        hands over the same one. ``window_measured`` is what the daemon said it had loaded, read
        while the install ran. A measurement wins where both exist, and never widens: the memory fit
        the install was accepted on was computed at the requested window, so a daemon reading more
        than PPMA asked for is reported at the asked number, not above it.

        A measurement is also the only answer for a service the owner already ran, which is reused
        without a launch and so has no window PPMA chose. That is worth having rather than ignoring:
        an owner's daemon started without ``OLLAMA_CONTEXT_LENGTH`` reads 4K while the catalog
        advertises 40K, and a 6K ask sent there comes back cut in half (§12) — the very thing the
        router is supposed to prevent.

        With neither fact, this answers ``None``: a record written before the window was kept, a
        daemon that would not say, or a record for a different model. ``None`` is "not known", which
        the router reads as "hold no ask against a window" and never as "small".
        """
        if installed is None:
            return None
        if installed.model != (self._local_binding or {}).get("model"):
            return None
        measured = installed.window_measured
        if measured is None:
            # No measurement: the requested number is still a fact, but only about a launch PPMA
            # performed. An owner's daemon was never handed it, so it says nothing about the engine.
            return installed.context_tokens if installed.managed is not None else None
        chosen = installed.context_tokens
        if chosen is None:
            return measured
        return min(chosen, measured)

    def _bound_context_room(self, installed: InstallJob | None) -> int | None:
        """How much prompt the bound local engine really takes, when the install measured it (R13).

        The window above is what the engine claims; this is what it was charged and cut to, and only
        a measurement can say it — the reserve between the two is a property of the load that no
        daemon publishes and that the delivered ask path cannot ask about, carrying no ``options``.
        Measured on this build's runtime at 2050 prompt tokens behind a 4096 window and 4098 behind
        an 8192 one, with the excess cut in the middle: an ask held against the window alone is an
        ask already over the room (§12).

        Like the media classes and unlike the window it does not depend on who started the daemon.
        A window from ``context_tokens`` is a fact about a launch PPMA performed, so it is withheld
        for a service the owner started; a room is a fact about the engine that answered a synthetic
        prompt, and the install measured it whether or not PPMA launched anything. What it does
        require is that the record names the model bound now, so a leftover record for a swapped
        model cannot speak for the new one.

        ``None`` is "not established" — no probe was read, the model was loaded with a larger
        window than the install was verified against, or the record predates the field — and the
        router then holds its ask against the window, which is what it did before there was a room.
        """
        if installed is None:
            return None
        if installed.model != (self._local_binding or {}).get("model"):
            return None
        return installed.context_room_measured

    def _bound_runtime_version(self, installed: InstallJob | None) -> str | None:
        """The runtime build the bound model's install was proved against (§20 E04).

        Like the media classes and unlike the window, this does not depend on who started the daemon
        — the record observed it whether PPMA launched the runtime or reused the owner's. What it
        requires is that the record names the model bound now, so a leftover record for a swapped
        model cannot claim a build for the new one. ``None`` is "not known", which a profile keeps
        as its own row rather than pooling with a build somebody stated.
        """
        if installed is None:
            return None
        if installed.model != (self._local_binding or {}).get("model"):
            return None
        return installed.runtime_version

    def _bound_media(self, installed: InstallJob | None) -> tuple[str, ...] | None:
        """The media classes the bound local model reads, measured when the runtime said so.

        Unlike the window, this does not depend on who started the daemon: a window belongs to a
        launch, while "this model reads pictures" is a property of the model itself. What it does
        require is that the record names the model that is bound now, so a leftover record for a
        model the owner has since swapped cannot speak for the new one — and ``None`` stays "not
        known", never "reads nothing" (§20 R13).

        A measurement wins over the catalogued line: the catalog is a claim PPMA wrote by hand
        about a model the owner may have re-tagged, while ``media_measured`` is the daemon
        describing the bytes it holds. When the daemon did not say, the claim stands — the older
        answer, kept because "the runtime was too old to be asked" is not evidence that a
        picture-reading model cannot read pictures.
        """
        if installed is None:
            return None
        if installed.model != (self._local_binding or {}).get("model"):
            return None
        if installed.media_measured is not None:
            return installed.media_measured
        return installed.media

    def _installed(self) -> InstallJob | None:
        """The newest install that finished ready, so the card can offer to delete its model.

        Only ``ready_unprofiled`` counts: a job that failed or was cancelled may have left bytes
        behind, but nothing verified that they are this model's, and a delete is not a place to
        find out. The newest wins because the owner's last install is the one they can see; an
        older one becomes visible again once it is deleted.
        """
        for job in self.install_jobs.jobs():
            if job.phase is InstallPhase.READY_UNPROFILED:
                return job
        return None

    def _shares_engine_with_main(self) -> bool:
        """Whether the local binding is the main API slot's own endpoint and model (#773 E05).

        §7 forbids passing one engine off as two independent backups. The comparison is the one the
        owner would make: the same address (their whitespace, a trailing slash and the ``/v1``
        segment Ollama mounts its OpenAI-shaped API on are not a difference) and the same model
        name. Only an ``openai`` main can match — a CLI or the A2A gateway is never this local
        engine — and an unbound or model-less local side matches nothing, so an install that has not
        attached a model is never accused of sharing one.

        Both sides are compared where they are spoken to (``_local_client_url``), because a binding
        recorded at a daemon's root and a main slot recorded at its ``/v1`` mount are one engine:
        comparing the stored spellings reported them as two targets and promised a fallback that
        was the same server (#2022).

        Read from the saved slots rather than from ``views()``: this answers "what is configured",
        and the readiness check calls it on a config this build may have just loaded, where building
        every view would add parsing (and a way to fail) that a routing answer never had.
        """
        binding = self._local_binding or {}
        local_url = str(binding.get("base_url") or "")
        local_model = str(binding.get("model") or "").strip()
        if not local_url.strip() or not local_model:
            return False
        main = self._config["main"]
        if main.get("kind") != "openai":
            return False
        same_url = _local_client_url(str(main.get("base_url") or "")) == _local_client_url(
            local_url
        )
        same_model = str(main.get("model") or "").strip() == local_model
        return same_url and same_model

    def routing_counts(self) -> RoutingCounts:
        """What routing has done since this process started (#773 §16).

        Read-only and live: these counters describe, they never decide, and a restart starts
        from zero. They carry no label, prompt, answer or request id, so they are safe to show.
        There is no comparison block to join any more (§8.3.4): the store that used to hold one
        is gone, so nothing here counts a pair that no code draws.
        """
        return self.switch_stats.snapshot()

    def _routing_view(self) -> RoutingView:
        """The answer every routing change returns: preference, local engine, targets (§9).

        Built in one place so a change cannot answer with a view that has forgotten a field —
        ``shared_engine`` in particular, which no caller computes for itself (#773 E05).
        Callers hold the guard, and reading the slots again here is safe because it re-enters.
        """
        return RoutingView(
            settings=self._routing.model_copy(),
            local=self._local_view(),
            api_ready=self.agent.selected("main") is not None,
            migration_required=self._migration_required,
            legacy_policy_version=self._legacy_policy_version,
            shared_engine=self._shares_engine_with_main(),
        )

    def routing(self) -> RoutingView:
        """The saved preference, the local engine and whether a main target is configured (§9).

        ``api_ready`` reads "some ``main`` slot answers", not "an HTTP API answers": a CLI or the
        JiuwenSwarm gateway fills it too, and neither is dressed as an LLM API (#773 E03).
        """
        with self._guard:
            return self._routing_view()

    def set_routing(self, change: RoutingUpdate) -> RoutingView:
        """Save the owner's local-first switch and deadline bounds (§9).

        There is no shadow switch to save any more (§8.3.4): the comparison is cancelled in both
        states, so this model has no field for it and a caller that sends one is refused.
        """
        with self._guard, self._update_lock:
            saved = self._routing.model_dump(mode="json")
            update = change.model_dump(exclude_none=True)
            if "local_background_deadline_seconds" in change.model_fields_set:
                update["local_background_deadline_seconds"] = (
                    change.local_background_deadline_seconds
                )
            # Saving under this build is exactly what resolves an older config (A09): the switch
            # the owner sees is written in today's semantics, and it stays as they left it.
            next_settings = RoutingSettings.model_validate(
                {**saved, **update, "policy_version": POLICY_VERSION, "shadow": saved["shadow"]}
            )
            if next_settings != self._routing:
                self._persist(self._config, self._dispatch, routing=next_settings)
            self._routing = next_settings
            self._migration_required = False
            self._legacy_policy_version = None
            return self._routing_view()

    def attach_local(self, change: LocalAttach) -> RoutingView:
        """Bind the one local engine, and optionally switch routing on, in one atomic save (§8.1).

        The binding is validated before anything is written: a non-loopback endpoint, a missing
        model or an unknown mode is refused, so the saved file never names a half-set engine.
        """
        binding = _new_local_binding(change.mode, change.base_url, change.model, change.provider)
        with self._guard, self._update_lock:
            settings = self._routing
            if change.enable:
                settings = RoutingSettings.model_validate(
                    {
                        **settings.model_dump(mode="json"),
                        "enabled": True,
                        "policy_version": POLICY_VERSION,
                    }
                )
            self._persist(
                self._config,
                self._dispatch,
                routing=settings,
                local=_local_payload(change.mode, binding, self._local_trust, None),
            )
            self._local_mode, self._local_binding = change.mode, binding
            self._local_selection = None
            self._routing = settings
            if change.enable:
                self._migration_required = False
                self._legacy_policy_version = None
            self._bind_local()
            return self._routing_view()

    def _release(self) -> tuple[RoutingView, str | None]:
        """Forget the local binding and switch routing off, without touching any process.

        Every routing change takes the same lock, so once this returns no send can reach the local
        endpoint. Stopping a process is deliberately not part of it: deleting a model needs the
        service that holds the model to keep answering, and only a caller that knows the order it
        wants may decide when the runtime goes away (§8.1, D15).
        """
        with self._guard, self._update_lock:
            binding = self._local_binding
            settings = RoutingSettings.model_validate(
                {
                    **self._routing.model_dump(mode="json"),
                    "enabled": False,
                    "policy_version": POLICY_VERSION,
                }
            )
            self._persist(
                self._config,
                self._dispatch,
                routing=settings,
                local=_local_payload("none", None, self._local_trust, None),
            )
            self._local_mode, self._local_binding, self._local_selection = "none", None, None
            self._routing = settings
            self._migration_required = False
            self._legacy_policy_version = None
            self._bind_local()
            view = self._routing_view()
            return view, (binding or {}).get("base_url")

    def _restore_local(
        self,
        settings: RoutingSettings,
        mode: DeploymentMode,
        binding: dict[str, Any] | None,
        selection: CatalogSelection | None,
        *,
        revision: int,
    ) -> bool:
        """Put the local binding and the switch back as they were before a failed delete (§8.2).

        A delete that removes nothing has to leave the owner where they started. The release it runs
        first is what makes the delete safe, not a change they asked for, so routing off and the
        binding gone would be a move back to the API that the "nothing was removed" answer never
        mentions.

        It is a reconciliation, not a snapshot write. ``revision`` is what the release left, and a
        save or a second attach that landed while the delete waited for its replies is the owner's
        newer answer: the restore steps aside rather than putting the older state back over it
        (#2034 F16). The write carries today's policy version instead of the one the snapshot was
        loaded with — the release already wrote one, and a file that claimed the older semantics
        would be read as un-migrated on the next start while this process believes it migrated
        (#2034 F18). Only the routing state is reconciled: a migration flag the release resolved
        stays resolved, because the saved switch is written in today's semantics (A09).

        Returns whether the state was put back.
        """
        with self._guard, self._update_lock:
            if self._routing_revision != revision:
                return False
            restored = settings.model_copy(update={"policy_version": POLICY_VERSION})
            self._persist(
                self._config,
                self._dispatch,
                routing=restored,
                local=_local_payload(mode, binding, self._local_trust, selection),
            )
            self._local_mode, self._local_binding = mode, binding
            self._local_selection = selection
            self._routing = restored
            self._bind_local()
            return True

    async def detach_local(self) -> RoutingView:
        """Forget the local engine, switch routing off and stop a runtime PPMA started (§8.1).

        The binding is forgotten first, under the same lock as every other routing change, so no
        send can reach the endpoint once this returns. Only then is a process asked to exit, and
        only the one PPMA launched: an instance the owner runs, and one attached from elsewhere,
        has no handle on the install record and is left alone. A model's files stay either way —
        detaching a service is not deleting a download.
        """
        view, endpoint = self._release()
        stopped = await asyncio.to_thread(self._stop_managed, endpoint)
        if stopped is not None:
            logger.info("local: stopped the runtime PPMA started on %s", stopped.endpoint)
        return view

    async def delete_local_model(self) -> LocalEngineView:
        """Delete the model PPMA installed and leave the owner on the API alone (§8.2, §24).

        The order is the design. A running install is refused rather than cancelled — a download is
        the owner's work, and spending it to free space for a different model is not a trade PPMA
        gets to make unasked (D15). The binding is then released, so no send reaches the model while
        its files are going away, but the service itself is deliberately *not* stopped yet: the same
        daemon that holds the model is the only thing that can delete it. Only a successful delete
        ends the runtime PPMA started, and the owner's API configuration is never part of this.
        The release is not a move the owner asked for, so a delete that removes nothing (the reply
        bound passed, or the runtime refused) puts the binding and the switch back exactly as they
        were before answering (§8.2) — unless the owner saved something newer while the delete was
        waiting, which is theirs and stays (#2034).

        Two refusals carry the whole safety story, and both are answers rather than best efforts: a
        model the owner already held before PPMA pulled it, and one whose origin was never recorded,
        are not PPMA's to delete. Deleting either would remove someone else's copy (D12), which is
        why "we are not sure" is treated exactly like "it was already here".
        """
        if self.install_jobs.active() is not None:
            raise ValueError("an install is still running; cancel it first, then delete this model")
        job = self._installed()
        if job is None:
            raise ValueError("this PPMA has no installed model to delete")
        if job.already_present is not False:
            raise ValueError(
                "this model was already on the machine before PPMA asked for it, so it is not "
                "PPMA's to delete; remove it with the local runtime the owner uses"
            )
        # What the release below overwrites, kept so a delete that removes nothing can put it back.
        state: _LocalSnapshot = (
            self._routing,
            self._local_mode,
            self._local_binding,
            self._local_selection,
        )
        _, endpoint = self._release()
        # What the release left: anything written after this is newer than the snapshot above, and
        # the restore below must not put the older state over it (#2034 F16).
        revision = self._routing_revision
        try:
            # The binding is gone, so no new send can start; the ones already writing hold the
            # binding they froze, and cutting them off would fail a reply the owner is waiting for.
            # They get the same bound a reply has, and a send that outlives its own deadline is
            # reported rather than deleted out from under (§8.2, D15).
            if not await self.local_sends.wait_idle(REPLY_DRAIN_SECONDS):
                raise ValueError(
                    "a local reply is still being written, so the model was not deleted; try again "
                    "when it finishes"
                )
        except BaseException:
            # Nothing reached the runtime, so nothing was removed and the owner may be put back.
            # A cancellation lands here too: the owner's own interrupt has to leave them bound to
            # the model they still have.
            self._reconcile_local(state, revision)
            raise
        # The worker cannot be recalled once the request is out, so it is shielded and its own
        # answer decides: a caller that goes away must not rebind a model the daemon is still
        # deleting (#2034 F17).
        removal: asyncio.Future[None] = asyncio.ensure_future(
            asyncio.to_thread(self._install_runtime.remove, job.model)
        )
        try:
            await asyncio.shield(removal)
        except LocalRuntimeError as exc:
            # The runtime answered "no", so nothing was removed.
            self._reconcile_local(state, revision)
            raise ValueError(
                f"the local runtime could not delete {job.model} ({exc}); nothing was removed"
            ) from exc
        except BaseException:
            removal.add_done_callback(
                functools.partial(self._settle_abandoned_delete, job, state, revision, endpoint)
            )
            raise
        self.install_jobs.mark_removed(job.job_id)
        stopped = await asyncio.to_thread(self._stop_managed, endpoint)
        if stopped is not None:
            logger.info("local: stopped the runtime PPMA started on %s", stopped.endpoint)
        # Read again rather than reusing the released view: it was taken while the record still
        # said the model was there, and the answer has to be the state the owner now has.
        with self._guard:
            return self._local_view()

    def _reconcile_local(self, state: _LocalSnapshot, revision: int) -> None:
        """Put the pre-delete state back, unless routing has moved on since the release.

        The delete's release is not a move the owner asked for, so a delete that removes nothing
        undoes it. A save that landed meanwhile is their newer answer and wins (#2034 F16); saying
        so is worth a line, because the alternative is a restore that silently did nothing.
        """
        if not self._restore_local(*state, revision=revision):
            logger.info("local: kept a newer routing save instead of the pre-delete state")

    def _settle_abandoned_delete(
        self,
        job: InstallJob,
        state: _LocalSnapshot,
        revision: int,
        endpoint: str | None,
        removal: asyncio.Future[None],
    ) -> None:
        """Finish a delete whose caller went away, on the answer the runtime finally gives (§8.2).

        The request is already at the daemon, so only its own answer says whether the model's files
        are gone. Rebinding before that answer arrives could point routing at a model that is being
        removed (F17); waiting here means the record never claims a model the daemon deleted, and
        never deletes the model and leaves the card saying it is installed. A removal that failed
        after all lands in the same reconcile a failure that was still awaited would have used.
        """
        if removal.cancelled() or removal.exception() is not None:
            self._reconcile_local(state, revision)
            return
        self.install_jobs.mark_removed(job.job_id)
        logger.info("local: %s was deleted after its request was abandoned", job.model)
        stopping = asyncio.ensure_future(asyncio.to_thread(self._stop_managed, endpoint))
        self._pending_stops.add(stopping)
        stopping.add_done_callback(self._pending_stops.discard)

    def _stop_managed(self, endpoint: str | None) -> ProcessHandle | None:
        """Stop the runtime PPMA started for ``endpoint``, if any, and only if it is still ours.

        Ownership is answered by the record and re-proved by the process's own command line: a
        pid alone proves nothing, because the system reuses it. ``stop`` refuses when the command
        line is not the one PPMA launched, so a runtime the owner restarted by hand survives.
        Nothing here escalates past a polite termination, and nothing is deleted.
        """
        host = self._install_process
        if host is None or not endpoint:
            return None
        key = _local_client_url(endpoint)
        for job in self.install_jobs.managed_jobs():
            handle = job.managed
            if handle is None or _local_client_url(handle.endpoint) != key:
                continue
            try:
                if host.stop(handle):
                    # The handle is dropped once the process is gone: a pid outlives its process,
                    # and a later one could carry the same command name (D11).
                    self.install_jobs.forget_managed(job.job_id)
                    return handle
                logger.info("local: pid %s is no longer the runtime PPMA started", handle.pid)
            except OSError:
                logger.warning("local: could not stop pid %s", handle.pid, exc_info=True)
        return None

    async def restore_local(self) -> LocalEngineView:
        """Start again the runtime PPMA owns for a saved binding, and never one the owner runs.

        §8.1: a restart restores the saved choice, and — after the ownership check — its own
        service. It is not a login item and it does not adopt an external instance: only a process
        PPMA launched has a handle on the install record, so only that one can come back. Nothing is
        waited for or measured here; a start that is slow must not hold the server's own startup,
        and the probe reports whatever state it finds.
        """
        with self._guard:
            binding = self._local_binding
        endpoint = (binding or {}).get("base_url")
        if not endpoint:
            return self.routing().local
        outcome = await asyncio.to_thread(self._restart_managed, endpoint)
        with self._guard:
            if self._local_binding is not binding:
                # The owner changed the engine while this ran: this answer is about another one.
                return self._local_view()
            if outcome == "failed":
                self._local_status = "stopped"
                self._local_detail = (
                    "PPMA started this runtime before, but could not start it again. "
                    "Start it yourself, or attach one that is already running."
                )
            elif outcome == "started":
                self._local_status = "untested"
                self._local_detail = "PPMA started the local runtime again; it is not checked yet."
            return self._local_view()

    def _restart_managed(self, endpoint: str) -> RestoreOutcome:
        """Bring back the process PPMA started for ``endpoint`` if gone, and say what happened."""
        host = self._install_process
        if host is None:
            return "none"
        key = _local_client_url(endpoint)
        for job in self.install_jobs.managed_jobs():
            handle = job.managed
            if handle is None or _local_client_url(handle.endpoint) != key:
                continue
            if host.running(handle):
                return "running"
            try:
                started = host.start(handle.endpoint, context_tokens=job.context_tokens)
            except (OSError, ValueError):
                logger.warning("local: could not start the runtime PPMA owns again", exc_info=True)
                return "failed"
            try:
                self.install_jobs.record_managed(job.job_id, started)
            except OSError:
                logger.warning("local: started pid %s but could not record it", started.pid)
                return "started"
            logger.info("local: started the runtime PPMA owns again on %s", started.endpoint)
            return "started"
        return "none"

    async def probe_local(self) -> LocalEngineView:
        """A non-generating health check of the bound local engine (§8.4).

        It lists the endpoint's models over a proxy-free transport, so it proves reachability and
        the configured model's presence without a prompt: a probe never spends tokens and leaves
        nothing in the model's log to mistake for the owner's work.
        """
        with self._guard:
            binding = self._local_binding
            if binding is None or self._local_agent is None:
                return self._local_view()
        ready, detail = await asyncio.to_thread(_local_probe, binding["base_url"], binding["model"])
        with self._guard:
            if self._local_binding is not binding:
                # The binding changed while the socket was open: this answer is about another
                # engine, so it says nothing about the current one.
                return self._local_view()
            self._local_status = "works" if ready else "failing"
            self._local_detail = detail
            return self._local_view()

    def _reread_machine(self, snapshot_id: str) -> CandidateList:
        """Read the machine again, refusing a choice made against a machine that has changed.

        The id names the machine, so this refuses a different platform, memory or CPU count. It
        deliberately does not refuse on free disk: that moves by itself while the chooser is open,
        and the disk is checked against this candidate's download in ``_offered_candidate``.
        """
        offered = recommend(probe_hardware())
        if snapshot_id != offered.snapshot.snapshot_id:
            raise ValueError(
                "the machine changed since it was inspected; read the candidates again and choose"
            )
        return offered

    def _offered_candidate(self, offered: CandidateList, catalog_id: str) -> InstallCandidate:
        """The candidate this machine still offers, or a reason the choice cannot be honoured.

        Each way the list can withhold a candidate gets the sentence the owner can act on, rather
        than the same "not a candidate" for every one of them: the reason is read from
        :func:`withheld`, the function that built the list, so the refusal names the reading that
        withheld it and cannot disagree with the note under an empty list. A download that no
        longer fits keeps its two numbers; a volume nobody could read keeps its own sentence,
        because "0 GB is free, free some space" would send the owner looking for room that may be
        there in plenty; and memory that is tight right now says so, instead of denying a model
        this machine can hold until the pressure clears.
        """
        chosen = next(
            (candidate for candidate in offered.candidates if candidate.catalog_id == catalog_id),
            None,
        )
        if chosen is not None:
            return chosen
        known = catalog_entry(catalog_id)
        if known is None:
            raise ValueError(f"{catalog_id} is not a candidate this machine can install")
        reason = withheld(known, offered.snapshot)
        if reason == UNREAD_MEMORY:
            raise ValueError(
                f"{known.model} cannot be sized: this build could not read how much memory this "
                "machine has, so it cannot say whether the model fits. Read the candidates again "
                "once the machine reports its memory"
            )
        if reason == UNREAD_DISK:
            raise ValueError(
                f"{known.model} was not offered: this build could not read the free space on the "
                f"volume the {_gib(known.download_bytes)} GB download would land on, so it cannot "
                "say whether it fits. Read the candidates again once that volume answers"
            )
        if reason == TIGHT_MEMORY:
            raise ValueError(
                f"{known.model} is not offered while memory is tight: only the lightweight model "
                "is offered until the pressure clears, so choose the lighter model or read the "
                "candidates again later"
            )
        if reason == SHORT_DISK:
            raise ValueError(
                f"{known.model} no longer fits: the download needs "
                f"{_gib(known.download_bytes)} GB and {_gib(offered.snapshot.free_disk_bytes)} GB "
                "is free, so free some space and read the candidates again"
            )
        raise ValueError(f"{catalog_id} is not a candidate this machine can install")

    def local_candidates(self) -> CandidateList:
        """What this machine could install, read-only (#773 §8.5).

        Reads the machine and filters the reviewed catalog; it installs nothing, starts nothing
        and sends no private context anywhere. An owner who never installs anything gets an
        ``api_only`` answer, which is a normal outcome rather than a failure.
        """
        return recommend(probe_hardware())

    def select_local_candidate(self, change: LocalSelectionUpdate) -> RoutingView:
        """Record the candidate the owner chose, without installing or enabling anything (§8.3).

        The machine is re-read first: a choice made against a different reading is refused so the
        chooser is shown again instead of an install quietly using a size that no longer fits. An
        id this machine is not offered is refused too, so a saved choice always names a candidate
        that was reviewed and that fits.

        A window the owner names is priced before it is saved (D05): the cache a wide window needs
        is not in the model's file size, so a window that does not fit is refused here, while the
        number can still be changed, rather than after a download.
        """
        offered = self._reread_machine(change.snapshot_id)
        chosen = self._offered_candidate(offered, change.catalog_id)
        window = change.context_tokens or min(CONSERVATIVE_CONTEXT_TOKENS, chosen.context_tokens)
        if change.context_tokens:
            _refuse_window_that_does_not_fit(chosen, offered.snapshot, window)
        selection = CatalogSelection(
            catalog_id=chosen.catalog_id,
            variant=chosen.model,
            digest=chosen.digest,
            # The advertised window is not the usable one: start from a conservative window and
            # let the owner widen it once a trial has been measured.
            context_tokens=window,
        )
        with self._guard, self._update_lock:
            self._local_selection = selection
            self._persist(self._config, self._dispatch)
            return self._routing_view()

    # ------------------------------------------------------------------ installing

    def _window_for(self, chosen: InstallCandidate) -> int:
        """The window this install asks the runtime to run with (§20 R13).

        The owner's saved window wins only when the saved choice names this same candidate: a value
        left over from another model would otherwise set a window nobody reviewed for this one, and
        the install would be verified at a size it will not run at. Without a matching choice the
        conservative default is used, so a PPMA-started runtime is never left on whatever window its
        own daemon happens to default to — a prompt past the real window is cut silently, and the
        answer that comes back is indistinguishable from a good one.
        """
        saved = self._local_selection
        if saved is not None and saved.catalog_id == chosen.catalog_id:
            return saved.context_tokens
        return min(CONSERVATIVE_CONTEXT_TOKENS, chosen.context_tokens)

    async def start_install(self, change: InstallStart) -> InstallJob:
        """Open an install job for a reviewed, pinned candidate and start walking it (§8.4).

        The machine is re-read and the catalog re-filtered exactly as when the owner chose, so a
        stale window or a candidate that no longer fits is refused instead of downloaded. The
        request names only the choice: the tag, the digest, the size and the volume come from this
        build's catalog and this PPMA's own data directory, never from the browser.

        The window is checked once more here, at the last moment before bytes are pulled (D05): a
        saved window is priced against the machine as it is now, and the same wrapper that checks
        the disk checks the memory the cache needs.
        """
        offered = self._reread_machine(change.snapshot_id)
        chosen = self._offered_candidate(offered, change.catalog_id)
        if not chosen.digest:
            raise ValueError("this candidate has no pinned digest, so it cannot be installed yet")
        window = self._window_for(chosen)
        _refuse_window_that_does_not_fit(chosen, offered.snapshot, window)
        job = self.install_jobs.start(
            InstallRequest(
                catalog_id=chosen.catalog_id,
                model=chosen.model,
                digest=chosen.digest,
                snapshot_id=offered.snapshot.snapshot_id,
                catalog_revision=offered.catalog_revision,
                # Where the download would land. This build pulls into the runtime's own store
                # (Ollama's, which PPMA neither chooses nor moves), so the record names the volume
                # the probe measured — the owner's home — rather than this app's config directory.
                install_volume=str(Path.home()),
                idempotency_key=change.idempotency_key,
                total_bytes=chosen.download_bytes,
                # The publisher's window, kept so the long-input check can be reported against it:
                # the profile says how many tokens were actually read, and advertised is not usable.
                advertised_context_tokens=chosen.context_tokens,
                # The window the daemon is actually started with, so the benchmark and every later
                # restart use the one this install was verified against (§8.4, §20 R13).
                context_tokens=window,
                # What the reviewed entry says the model reads, kept on the record so routing can
                # hand an image to the API rather than to a model that would refuse it (§20 R13).
                media=chosen.media,
            )
        )
        self._walk_install(job.job_id)
        return job

    def install(self, job_id: str) -> InstallJob:
        """One install job, or ``KeyError`` when this PPMA never had it."""
        job = self.install_jobs.get(job_id)
        if job is None:
            raise KeyError(f"no install job {job_id}")
        return job

    def installs(self) -> tuple[InstallJob, ...]:
        """Every install attempt this PPMA remembers, newest first."""
        return self.install_jobs.jobs()

    def cancel_install(self, job_id: str) -> InstallJob:
        """Stop an install the owner no longer wants; what landed stays for the next attempt."""
        return self.install_jobs.cancel(job_id)

    def resume_install(self, job_id: str) -> InstallJob:
        """Continue a paused install from the phase it stopped in, re-checking what is on disk."""
        job = self.install_jobs.resume(job_id)
        self._walk_install(job.job_id)
        return job

    def attach_install(self, job_id: str) -> RoutingView:
        """Make a finished install the local engine and switch routing on, in one save (§8.5).

        This is the doc's final wizard action. It re-checks three things rather than trusting the
        record, because a record is a past observation: the job finished, the store still holds the
        model at the digest the choice pinned, and no *other* local endpoint is already attached.
        The third is why this is not a plain re-save of the binding: silently repointing an engine
        the owner connected is a change they did not ask for, so it is refused with the endpoint
        named and they can disconnect it first.

        The deployment mode follows the record, because the record is what knows. An install that
        found nothing listening started the runtime itself and kept the process handle, so the
        binding is ``managed`` and the card may offer to start it again when it stops (§8.1). One
        that found a service already answering started nothing: the model is PPMA's and the service
        is the owner's, so the binding stays ``external`` rather than claiming a process PPMA does
        not own (§8.5, #2059).
        """
        job = self.install(job_id)
        if job.phase != InstallPhase.READY_UNPROFILED:
            raise ValueError(f"install {job_id} is {job.phase}, so there is nothing to attach yet")
        held = {
            tag_key(model.model): digest_key(model.digest)
            for model in self._install_runtime.models()
        }
        landed = held.get(tag_key(job.model))
        if landed is None:
            raise ValueError(
                f"the local runtime no longer holds {job.model}, so this install cannot be attached"
            )
        if landed != digest_key(job.digest):
            raise ValueError(
                f"the local runtime now holds a different {job.model} than this install verified"
            )
        runtime_url = self._install_runtime.base_url
        with self._guard:
            current = dict(self._local_binding or {})
        attached_url = str(current.get("base_url") or "")
        # Compared where the client speaks, not where the owner typed: the daemon root and its
        # ``/v1`` mount are one service, and refusing "already attached at …" because the two
        # spellings differ would send the owner to disconnect the engine they were keeping (§8.4).
        if attached_url and _local_client_url(attached_url) != _local_client_url(runtime_url):
            raise ValueError(
                f"a local service is already attached at {attached_url}; disconnect it first"
            )
        view = self.attach_local(
            LocalAttach(
                mode="managed" if job.managed is not None else "external",
                base_url=runtime_url,
                model=job.model,
                provider=self._install_runtime.provider,
                enable=True,
            )
        )
        if job.probe_seconds is None:
            return view
        with self._guard:
            # This process has just timed the model answering the install's own question, so the
            # state row can say so instead of "not checked yet" under that same sentence.
            if self._local_status == "untested":
                self._local_status = "works"
                self._local_detail = (
                    f"answered the install's test question in {job.probe_seconds:.1f} s"
                )
        return RoutingView(
            settings=view.settings,
            local=self._local_view(),
            api_ready=view.api_ready,
            shared_engine=view.shared_engine,
        )

    def _walk_install(self, job_id: str) -> None:
        """Step one job in the background, once: a second request cannot double-step a record."""
        if job_id in self._install_tasks:
            return
        task = asyncio.create_task(self._install_runner.run(job_id), name=f"install:{job_id}")
        self._install_tasks[job_id] = task
        task.add_done_callback(functools.partial(self._install_done, job_id))

    def _install_done(self, job_id: str, task: asyncio.Task[InstallJob]) -> None:
        """A walk that died of something other than an install failure must not look running.

        ``InstallRunner`` records every runtime failure itself, so anything left here is a defect.
        The record is ended rather than left mid-walk, because a phase nobody is working on is a
        claim that work is happening (§8.4).
        """
        self._install_tasks.pop(job_id, None)
        if task.cancelled():
            return
        error = task.exception()
        if error is None:
            return
        logger.warning("install %s stopped unexpectedly: %r", job_id, error)
        with contextlib.suppress(ValueError):
            self.install_jobs.fail(
                job_id,
                InstallError.INTERRUPTED,
                "This install stopped unexpectedly. Nothing is running now; start it again.",
            )

    def _dispatch_base(self) -> list[Candidate]:
        """The roster under the guard: CLIs detected by their executable, plus every slot
        configured as an openai engine, identified by slot and never copying its key (#855)."""
        entries: list[Candidate] = []
        for kind in CLI_KINDS:
            # A CLI kind configured in a slot carries that slot's model and pinned trust; a
            # detected one that no slot names takes the install's default trust.
            if shutil.which(CLI_COMMANDS[kind]) is None:
                continue
            named = next((slot for slot in SLOTS if self._config[slot]["kind"] == kind), None)
            config = self._config[named] if named is not None else None
            cli_model = self._dispatch_models.get(
                kind,
                config.get("model") if config is not None and kind != "claude-code" else None,
            )
            detected_tier = (
                get_detected_tier(EngineIdentity(provider=kind, model=cli_model))
                or get_detected_tier(EngineIdentity(provider=LOCAL_PROVIDER, model=cli_model))
                if cli_model
                else None
            )
            entries.append(
                Candidate(
                    id=kind,
                    kind=kind,
                    available=self._cli_problem(kind) is None,
                    checked_in=self._dispatch.get(kind, False),
                    workspace=True,
                    trust=(
                        self._trust(self._dispatch_pins[kind])
                        if kind in self._dispatch_pins
                        else self._trust(config)
                        if config is not None
                        else self._default_trust
                    ),
                    # An explicit mission model wins, including on custom gateways.
                    # Otherwise Claude uses tier aliases and other CLIs keep their slot model.
                    model=cli_model,
                    tier=config.get("tier") if config is not None else None,
                    detected_tier=detected_tier,
                )
            )
        for slot in SLOTS:
            config = self._config[slot]
            if config["kind"] not in KEYED_KINDS:
                continue
            selected = self.agent.selected(slot)
            slot_model = config.get("model")
            detected_tier = (
                get_detected_tier(EngineIdentity(provider=config["kind"], model=slot_model))
                or get_detected_tier(EngineIdentity(provider=LOCAL_PROVIDER, model=slot_model))
                if slot_model
                else None
            )
            entries.append(
                Candidate(
                    id=slot,
                    kind=config["kind"],
                    available=selected is not None,
                    checked_in=self._dispatch.get(slot, False),
                    workspace=False,
                    trust=self._trust(config),
                    model=slot_model,
                    agent=selected,
                    tier=config.get("tier"),
                    detected_tier=detected_tier,
                    # A JiuwenSwarm dispatch is one A2A ``SendMessage``, so it runs through its
                    # own harness, rebuilt with the slot's current trust on every read (#807).
                    harness=(
                        self._build_harness(slot, config)
                        if config["kind"] == JIUWENSWARM_KIND
                        else None
                    ),
                )
            )
        return entries

    def dispatch_agents(self) -> list[DispatchAgentView]:
        """The owner's dispatch roster: every candidate and whether it is checked in (#855)."""
        with self._guard:
            views: list[DispatchAgentView] = []
            for entry in self._dispatch_base():
                # An openai slot shows its health detail; a CLI why it cannot run, if known.
                detail = (
                    self._detail.get(entry.id)
                    if entry.kind in KEYED_KINDS
                    else self._cli_problem(entry.kind)
                )
                views.append(
                    DispatchAgentView(
                        id=entry.id,
                        kind=cast(Kind, entry.kind),
                        available=entry.available,
                        checked_in=entry.checked_in,
                        detail=detail,
                        workspace=entry.workspace,
                        model=entry.model,
                        trust=entry.trust.level.value,
                        cleared=sorted(entry.trust.cleared),
                        trust_source=(
                            "owner"
                            if entry.id in self._dispatch_pins
                            else "slot"
                            if entry.kind == "openai"
                            or any(c["kind"] == entry.kind for c in self._config.values())
                            else "default"
                        ),
                    )
                )
            return views

    async def dispatch_candidates(self) -> list[Candidate]:
        """The roster the dispatch harness reads per run, so a check-in applies without a
        restart (#855). opencode's model catalog is listed only when it may actually run, off
        the event loop: a bounded, non-generating CLI call (invariant 12)."""
        with self._guard:
            base = self._dispatch_base()
        now = time.monotonic()
        stale = [
            entry.kind
            for entry in base
            if entry.kind in CLI_KINDS
            and entry.checked_in
            and now - self._cli_login.get(entry.kind, (True, None, -DISPATCH_PROBE_TTL))[2]
            >= DISPATCH_PROBE_TTL
        ]
        for kind in stale:
            ready, detail = await asyncio.to_thread(_cli_ready, kind, self.path.parent)
            with self._guard:
                self._cli_login[kind] = (ready, detail, time.monotonic())
        if stale:
            with self._guard:
                base = self._dispatch_base()
        models: tuple[str, ...] = ()
        if any(entry.kind == "opencode" and entry.checked_in and entry.available for entry in base):
            cached = self._opencode_models
            if cached is not None and now - cached[1] < DISPATCH_PROBE_TTL:
                models = cached[0]
            else:
                found, _detail = await asyncio.to_thread(_cli_models, "opencode", self.path.parent)
                models = tuple(found)
                if models:
                    # A failed listing is not a catalog: the next dispatch lists again.
                    self._opencode_models = (models, time.monotonic())
        return [
            entry if entry.kind != "opencode" else replace(entry, models=models) for entry in base
        ]

    def set_mission_sandbox_problem(self, problem: str | None) -> None:
        """Record why a workspace mission cannot run on this host (the startup probe), so every
        CLI is unavailable for dispatch with that reason instead of failing per mission (#855)."""
        with self._guard:
            self._mission_sandbox_problem = problem

    def _cli_problem(self, kind: str) -> str | None:
        """Why a detected CLI cannot run a mission now, or ``None``. Under the guard.

        The host's mission sandbox comes first; then the last login probe, where an explicit
        logout revokes even a completed model call (as ``_probe_slot`` does). A probe that
        could not run is inconclusive and never makes a CLI unavailable."""
        if self._mission_sandbox_problem is not None:
            return self._mission_sandbox_problem
        ready, detail, _at = self._cli_login.get(kind, (True, None, 0.0))
        if ready or (detail or "").startswith("CLI login check unavailable"):
            return None
        return detail or f"{kind} is not ready"

    def set_dispatch(self, agent_id: str, change: DispatchCheckIn) -> DispatchAgentView:
        """Check one dispatch agent in or out; the next dispatch reads it (#855)."""
        with self._update_lock:
            with self._guard:
                if agent_id not in {entry.id for entry in self._dispatch_base()}:
                    raise ValueError(f"Unknown dispatch agent {agent_id!r}")
                dispatch_pins = dict(self._dispatch_pins)
                dispatch_models = dict(self._dispatch_models)
                if "model" in change.model_fields_set:
                    if agent_id not in CLI_KINDS:
                        raise ValueError("API dispatch model belongs to its engine slot")
                    model = (change.model or "").strip()
                    if model:
                        dispatch_models[agent_id] = model
                    else:
                        dispatch_models.pop(agent_id, None)
                if change.authorization is not None:
                    if agent_id not in CLI_KINDS:
                        raise ValueError("API dispatch authorization belongs to its engine slot")
                    pin = _pinned(change.authorization)
                    if pin:
                        dispatch_pins[agent_id] = pin
                    else:
                        dispatch_pins.pop(agent_id, None)
                dispatch = dict(self._dispatch)
                if change.checked_in:
                    dispatch[agent_id] = True
                else:
                    dispatch.pop(agent_id, None)
                config = dict(self._config)
            self._persist(
                config, dispatch, dispatch_pins=dispatch_pins, dispatch_models=dispatch_models
            )
            with self._guard:
                self._dispatch = dispatch
                self._dispatch_pins = dispatch_pins
                self._dispatch_models = dispatch_models
                # A new check-in is probed afresh: the owner may have just logged in.
                self._cli_login.pop(agent_id, None)
                if agent_id == "opencode":
                    self._opencode_models = None
                return next(view for view in self.dispatch_agents() if view.id == agent_id)

    async def discover_models(self, kind: Kind) -> dict[str, list[str] | str]:
        """Bounded, read-only discovery; never changes saved engine or its trust."""
        models, detail = await asyncio.to_thread(_cli_models, kind, self.path.parent)
        return {"models": models, "detail": detail}

    def update(self, slot: Slot, change: EngineUpdate) -> EngineView:
        # FastAPI executes this synchronous PUT in a worker thread. Serialize
        # settings writes, but release _guard during keychain and fsync operations.
        with self._update_lock:
            with self._guard:
                if change.clear_api_key and change.api_key is not None:
                    raise ValueError("Specify api_key or clear_api_key, not both")
                if change.forget and change.kind is not None:
                    raise ValueError("Only removing the model can forget its saved settings")
                if (
                    change.expected_revision is not None
                    and change.expected_revision != self._slot_revisions[slot]
                ):
                    raise SettingsConflict(
                        "This slot's settings changed since they were read; reload and retry"
                    )
                config = _normalize(slot, change)
                old = dict(self._config[slot])
                config |= _carried_pin(old, config, self._pins[slot])
                next_config = dict(self._config)
                next_config[slot] = config
                dispatch = dict(self._dispatch)
                if config["kind"] is not None and config["kind"] not in KEYED_KINDS:
                    # A slot's check-in names its URL engine; a CLI kind has its own id.
                    dispatch.pop(slot, None)
                elif config["kind"] is None and change.forget:
                    # A Disconnect keeps the check-in for the reconnect (the roster hides
                    # an unconfigured slot); only a Forget drops it (#1350).
                    dispatch.pop(slot, None)
                # Every backend keeps its last saved settings in the slot (#904). A Disconnect
                # keeps them, with the pins and the key; only an explicit Forget erases them
                # (#1344), so a failing engine never costs the owner what they saved.
                remembered = dict(self._remembered)
                pins = dict(self._pins)
                if config["kind"] is None and change.forget:
                    remembered[slot] = {}
                    pins[slot] = {}
                elif config["kind"] is not None:
                    remembered[slot] = self._remembered[slot] | {
                        config["kind"]: _remembered(config)
                    }
                    pins[slot] = _with_pin(self._pins[slot], config)
                # The keyed settings the slot's key may have been saved with, current or
                # remembered: the key is kept only if one of them names the draft's URL (#936).
                keyed = [old] if old["kind"] in KEYED_KINDS else []
                keyed += [
                    settings
                    for kind, settings in self._remembered[slot].items()
                    if kind in KEYED_KINDS
                ]
                # The one URL a load binds a plain pre-#936 entry to: the current keyed URL,
                # else the first remembered one in KEYED_KINDS order, as the load does.
                candidates = [old.get("base_url")] if old["kind"] in KEYED_KINDS else []
                candidates += [
                    self._remembered[slot].get(kind, {}).get("base_url") for kind in KEYED_KINDS
                ]
                plain_url = next((url for url in candidates if isinstance(url, str)), None)
                # A saved route is only as good as the slot it names (#857 F1). A Disconnect
                # keeps it saved for the reconnect, as it keeps the slot's remembered settings
                # (#1344) and `_apply_purposes` stops using it; only a Forget erases it, and an
                # engine that takes no thinking flag drops just that override, since it could
                # never be cleared or saved again (#857 F8).
                next_purposes = dict(self._purposes)
                if change.forget:
                    next_purposes = {
                        purpose: route
                        for purpose, route in next_purposes.items()
                        if route.get("slot") != slot
                    }
                elif config["kind"] is not None and config["kind"] != "openai":
                    for purpose, route in next_purposes.items():
                        if route.get("slot") == slot and route.get("thinking") is not None:
                            next_purposes[purpose] = {
                                key: value for key, value in route.items() if key != "thinking"
                            }
            cli = config["kind"] is not None and config["kind"] not in KEYED_KINDS
            # A Disconnect that keeps a keyed backend keeps its key as it is, bound or plain:
            # the next load binds a plain one to that remembered URL (#936, #1344).
            kept = config["kind"] is None and not change.forget and bool(keyed)
            if (cli or kept) and not change.clear_api_key:
                # A CLI backend leaves the API key where it is: no keychain access at all.
                old_entry = new_entry = None
                api_key = None
                changed_key = False
            else:
                # The vault is read even when no keyed backend is remembered, so a
                # plain pre-#936 entry cannot survive this save to be bound to the
                # URL it names later (#936); it counts as no key and is deleted.
                try:
                    old_entry = self._secrets.get(slot)
                except RuntimeError:
                    if config["kind"] is not None or change.clear_api_key or keyed:
                        raise
                    # A Disconnect with no keyed backend on a vault that cannot be read:
                    # the credential is still removed, whatever its form, or the Disconnect
                    # fails here and says so; it never leaves a key behind (#936).
                    self._secrets.delete(slot)
                    old_entry = None
                bound, saved_key = _unpack_key(old_entry)
                # The key is kept only when the keychain entry itself was saved for the
                # URL being configured (#936); the file's word alone is not enough.
                keep_key = (
                    config["kind"] in KEYED_KINDS
                    and change.api_key is None
                    and not change.clear_api_key
                    and any(item.get("base_url") == config.get("base_url") for item in keyed)
                    and (
                        bound == config.get("base_url")
                        # A plain pre-#936 entry whose load-time rewrite was refused counts
                        # as bound to the URL the next load would bind it to (#1350).
                        or (bound is None and plain_url == config.get("base_url"))
                    )
                )
                if config["kind"] in KEYED_KINDS and not change.clear_api_key:
                    if keep_key:
                        new_entry, api_key = old_entry, saved_key
                    elif change.api_key:
                        # A newly saved key is stored bound to its URL (#936).
                        new_entry = _pack_key(config["base_url"], change.api_key)
                        api_key = change.api_key
                    else:
                        new_entry = api_key = None
                else:
                    new_entry = api_key = None
                changed_key = old_entry != new_entry
            settings_changed = (
                any(old.get(key) != config.get(key) for key in SETTINGS_KEYS) or changed_key
            )
            # The owner's prices are part of the slot's settings, so they move the revision: a
            # second window's ``expected_revision`` must not accept a save that would clear what
            # this one just wrote. They are not in SETTINGS_KEYS, which also clears the
            # saved-connection marker: pricing a provider does not make the slot stop running the
            # connection the owner picked (#1861).
            prices_changed = old.get("prices") != config.get("prices")
            tier_changed = old.get("tier") != config.get("tier")
            trust_changed = (
                old.get("trust") != config.get("trust")
                or sorted(old.get("cleared", ())) != sorted(config.get("cleared", ()))
                or old.get("trust_kept_from") != config.get("trust_kept_from")
            )
            revisions = dict(self._slot_revisions)
            if settings_changed or trust_changed or prices_changed or tier_changed:
                revisions[slot] = self._slot_revisions[slot] + 1
            active = dict(self._active)
            if settings_changed:
                # Saved by hand: the slot no longer runs a named connection, so ``当前`` must
                # stop naming one; a trust-only change keeps the marker (#1464 §5).
                active[slot] = None
            replacement = self._guarded(config, self._build(config, api_key))
            try:
                if changed_key:
                    if new_entry:
                        self._secrets.set(slot, new_entry)
                    else:
                        self._secrets.delete(slot)
                self._persist(
                    next_config,
                    dispatch,
                    remembered,
                    pins,
                    active=active,
                    revisions=revisions,
                    purposes=next_purposes,
                )
            except Exception:
                if changed_key:
                    try:
                        if old_entry:
                            self._secrets.set(slot, old_entry)
                        else:
                            self._secrets.delete(slot)
                    except Exception:
                        pass  # Original error is primary; no in-memory swap occurred.
                raise
            with self._guard:
                self._config = next_config
                self._dispatch = dispatch
                self._remembered = remembered
                self._pins = pins
                self._active = active
                self._slot_revisions = revisions
                if not (cli or kept) or change.clear_api_key:
                    self._has_key[slot] = bool(api_key)
                self._status[slot] = "untested" if replacement is not None else "not_configured"
                self._detail[slot] = None
                self._last_health[slot] = 0.0
                self._cli_verified[slot] = None
                self._request_failed[slot] = False
                self._failure_reported[slot] = False
                self._cli_observation_id[slot] += 1
                self._purposes = next_purposes
                # Route every purpose to what the slot now is before swapping the agent, so a
                # concurrent ask never pairs a new (or missing) agent with a route that no longer
                # fits it (#857 F9).
                self._apply_purposes()
                previous = self.agent.selected(slot)
                self.agent.replace(slot, replacement)
                _retire_sessions(previous)
                return self._view(slot)

    def set_trust(self, slot: Slot, change: TrustUpdate) -> EngineView:
        """Pin (or unpin) the trust of ``slot``'s engine; the next ask uses it.

        The engine itself is kept (no credential or rebuild): only its trust check is replaced.
        """
        with self._update_lock:
            with self._guard:
                current = self._config[slot]
                if current["kind"] is None:
                    raise ValueError("Configure an engine in this slot before setting its trust")
                # The owner's answer settles a kept pin's review (#789).
                config = _engine_settings(current) | _pinned(change)
                next_config = dict(self._config)
                next_config[slot] = config
                # The provider keeps its pin too, so switching back restores it (#789).
                pins = dict(self._pins)
                pins[slot] = _with_pin(self._pins[slot], config)
                selected = self.agent.selected(slot)
                dispatch = dict(self._dispatch)
                revisions = dict(self._slot_revisions)
                if (
                    current.get("trust") != config.get("trust")
                    or sorted(current.get("cleared", ())) != sorted(config.get("cleared", ()))
                    or current.get("trust_kept_from") != config.get("trust_kept_from")
                ):
                    revisions[slot] = self._slot_revisions[slot] + 1
            inner = selected.inner if isinstance(selected, ClearedAgent) else selected
            self._persist(next_config, dispatch, pins=pins, revisions=revisions)
            with self._guard:
                self._config = next_config
                self._pins = pins
                self._slot_revisions = revisions
                if inner is not None and self.agent.selected(slot) is selected:
                    self.agent.replace(slot, ClearedAgent(inner, self._trust(config)))
                return self._view(slot)

    # -- saved named connections (#1464) ------------------------------------------------
    #
    # A saved connection is a versioned snapshot of one endpoint plus its own credential;
    # the slot keeps running its own snapshot, so updating a saved connection never changes
    # a running one and a slot's source marker only records where it came from. Every
    # credential write is journaled first and published with the metadata in one atomic
    # file replace, so a crash never leaves a key the file cannot account for.

    def profiles(self) -> ProfileList:
        """Every saved connection and each slot's source marker; never reads a secret."""
        with self._guard:
            return ProfileList(
                revision=self._book.revision,
                items=[self._profile_view(record) for record in self._ordered()],
                active={slot: self._active_view(slot) for slot in SLOTS},
                pending_cleanup=sorted(self._book.tombstones),
                problems=list(self._book.problems),
            )

    def _ordered(self) -> list[ProfileRecord]:
        """The saved connections in the order they were created."""
        return sorted(self._book.items.values(), key=lambda item: (item.created_at, item.id))

    def _profile_view(self, record: ProfileRecord) -> ProfileView:
        """One saved connection as the browser may see it: never a secret or a reference."""
        ref = record.credential_ref
        if ref is None:
            state: CredentialState = "absent"
            checked = None
        else:
            state, checked = self._credential_states.get(ref, ("unavailable", None))
        used_by = [
            slot
            for slot in SLOTS
            if (marker := self._active.get(slot)) is not None and marker["id"] == record.id
        ]
        return ProfileView(
            **record.view_fields(),
            credential_state=state,
            credential_checked_at=checked,
            used_by=used_by,
        )

    def _active_view(self, slot: Slot) -> ActiveProfileView | None:
        """``slot``'s source marker, with the saved connection's current name and revision."""
        marker = self._active.get(slot)
        if marker is None:
            return None
        record = self._book.items.get(marker["id"])
        if record is None:
            raw = self._preserved(marker["id"])
            if raw is None:
                return None
            name = raw.get("name")
            revision = raw.get("revision")
            return ActiveProfileView(
                slot=slot,
                id=marker["id"],
                name=name if isinstance(name, str) else "",
                revision=marker["revision"],
                outdated=isinstance(revision, int) and revision != marker["revision"],
            )
        return ActiveProfileView(
            slot=slot,
            id=record.id,
            name=record.name,
            revision=marker["revision"],
            outdated=record.revision != marker["revision"],
        )

    def create_profile(
        self, change: ProfileCreate, idempotency_key: str | None = None
    ) -> ProfileView:
        """Save the submitted form or a slot's current connection as a new named profile."""
        with self._update_lock:
            with self._guard:
                self._ensure_writable()
                name = clean_name(change.name)
                base_url = self._profile_url(change.base_url, change.allow_insecure_http)
                model = self._profile_model(change.model)
                fingerprint_fields: dict[str, Any] = {
                    "name": name_key(name),
                    "base_url": base_url,
                    "model": model,
                    "allow_insecure_http": change.allow_insecure_http,
                    "credential": self._credential_shape(change.credential),
                }
                if change.tier is not None:
                    fingerprint_fields["tier"] = change.tier
                fingerprint = self._fingerprint(fingerprint_fields)
                # Replay first: the first call already took this name (#1464 §7).
                replay = self._replay_create(idempotency_key, fingerprint, change.credential)
                if replay is not None:
                    return replay
                self._ensure_free_name(name)
                if len(self._book.items) >= MAX_PROFILES:
                    raise ProfileConflict(
                        f"This install keeps at most {MAX_PROFILES} saved connections"
                    )
                key = self._credential_for(change.credential, base_url)
                identity = new_ulid(self._clock())
                now = self._clock()
                ref = credential_ref(identity, now) if key is not None else None
                record = ProfileRecord(
                    id=identity,
                    revision=1,
                    name=name,
                    base_url=base_url,
                    model=model,
                    allow_insecure_http=change.allow_insecure_http,
                    credential_ref=ref,
                    created_at=now.isoformat(),
                    updated_at=now.isoformat(),
                    tier=change.tier,
                )
                book = self._book.copy()
                book.items[identity] = record
                book.revision += 1
                if idempotency_key is not None:
                    book.remember(
                        IdempotencyRecord(
                            key=idempotency_key,
                            operation="create",
                            fingerprint=fingerprint,
                            result={"id": identity},
                            credential_ref=ref,
                            created_at=now.isoformat(),
                        )
                    )
            if ref is not None and key is not None:
                self._store_credential(ref, base_url, key)
            try:
                self._persist_profiles(book)
            except OSError:
                if ref is not None:
                    self._discard_credential(ref)
                raise ProfileUnavailable("Unable to save the connection settings") from None
            # The file is the record from here on: a failed journal cleanup must not report a
            # save that already happened, nor leave the manager one save behind (#1464 F15).
            with self._guard:
                self._book = book
                view = self._profile_view(record)
            if ref is not None:
                self._settle_quietly(ref)
            return view

    def update_profile(self, profile_id: str, change: ProfileUpdate) -> ProfileView:
        """Replace a saved connection's content; never the slot that is running it."""
        with self._update_lock:
            with self._guard:
                self._ensure_writable()
                record = self._saved(profile_id)
                if change.expected_revision != record.revision:
                    raise ProfileConflict("This saved connection changed; reload and retry")
                name = record.name
                if change.name is not None:
                    name = clean_name(change.name)
                    self._ensure_free_name(name, exclude=profile_id)
                base_url = self._profile_url(change.base_url, change.allow_insecure_http)
                key = self._credential_for(change.credential, base_url)
                now = self._clock()
                ref = credential_ref(profile_id, now) if key is not None else None
                book = self._book.copy()
                updated = record.model_copy(
                    update={
                        "revision": record.revision + 1,
                        "name": name,
                        "base_url": base_url,
                        "model": self._profile_model(change.model),
                        "allow_insecure_http": change.allow_insecure_http,
                        "credential_ref": ref,
                        "updated_at": now.isoformat(),
                        "tier": change.tier if "tier" in change.model_fields_set else record.tier,
                    }
                )
                book.items[profile_id] = updated
                book.revision += 1
            if ref is not None and key is not None:
                self._store_credential(ref, base_url, key)
            replaced = record.credential_ref
            if replaced is not None and replaced != ref:
                # Name the reference this update replaces before it stops being named anywhere,
                # so a crash right after the publish still finds it (#1464 F14).
                try:
                    self._journal.record(
                        JournalEntry(ref=replaced, state="cleanup", at=now.isoformat())
                    )
                except OSError:
                    if ref is not None:
                        self._discard_credential(ref)
                    raise ProfileUnavailable("Unable to save the connection settings") from None
            try:
                self._persist_profiles(book)
            except OSError:
                if ref is not None:
                    self._discard_credential(ref)
                raise ProfileUnavailable("Unable to save the connection settings") from None
            with self._guard:
                self._book = book
                view = self._profile_view(updated)
            if ref is not None:
                self._settle_quietly(ref)
            self._reclaim(replaced, ref)
            return view

    def rename_profile(self, profile_id: str, change: ProfileRename) -> ProfileView:
        """Change only the name; no keychain access and no rebuild of a running slot."""
        with self._update_lock:
            with self._guard:
                self._ensure_writable()
                record = self._saved(profile_id)
                if change.expected_revision != record.revision:
                    raise ProfileConflict("This saved connection changed; reload and retry")
                name = clean_name(change.name)
                self._ensure_free_name(name, exclude=profile_id)
                now = self._clock()
                book = self._book.copy()
                renamed = record.model_copy(
                    update={
                        "name": name,
                        "revision": record.revision + 1,
                        "updated_at": now.isoformat(),
                    }
                )
                book.items[profile_id] = renamed
                book.revision += 1
                # The slots running it still run it: a name is not an endpoint to adopt, so a
                # marker that was current follows the new revision instead of reporting an
                # update. A marker already behind stays behind, or a rename would hide the
                # update the owner has not applied yet (#1464 F18).
                active = dict(self._active)
                for slot in SLOTS:
                    marker = active.get(slot)
                    if (
                        marker is not None
                        and marker["id"] == profile_id
                        and marker["revision"] == record.revision
                    ):
                        active[slot] = {"id": profile_id, "revision": renamed.revision}
            try:
                self._persist_profiles(book, active=active)
            except OSError:
                raise ProfileUnavailable("Unable to save the connection settings") from None
            with self._guard:
                self._book = book
                self._active = active
                return self._profile_view(renamed)

    def activate_profile(
        self, slot: Slot, change: ProfileActivation, idempotency_key: str | None = None
    ) -> EngineView:
        """Switch ``slot`` to a saved connection's full snapshot, offline (#1464 §8.2).

        The saved connection's settings are published through the ordinary slot path and its
        credential is copied into the slot's own account, so every existing read path keeps
        working; the source marker records where the slot came from, never a live lookup.
        """
        with self._update_lock:
            with self._guard:
                # Switching publishes the whole document too, and a file that did not finish
                # loading still has this connection in it, so the button is reachable: it must
                # answer 503 rather than write the constructor's defaults over the rest (#1464 F35).
                self._ensure_writable()
                record = self._saved(change.profile_id)
                # The revisions are part of what this request is: a reused key for the same
                # connection at another revision is another request, and answers 409 like the
                # create path does (#1464 F33).
                fingerprint = self._fingerprint(
                    {
                        "slot": slot,
                        "id": record.id,
                        "profile_revision": change.expected_profile_revision,
                        "slot_revision": change.expected_slot_revision,
                    }
                )
                # A replay is not a second switch, so it is answered before the revisions:
                # the first call already moved them (#1464 §7).
                replayed = self._replay_activation(idempotency_key, fingerprint, slot)
                if replayed is not None:
                    return replayed
                if change.expected_slot_revision != self._slot_revisions[slot]:
                    raise ProfileConflict(
                        "This slot's settings changed since they were read; reload and retry"
                    )
                if change.expected_profile_revision != record.revision:
                    raise ProfileConflict("This saved connection changed; reload and retry")
                config = _normalize(
                    slot,
                    EngineUpdate(
                        kind="openai",
                        base_url=record.base_url,
                        model=record.model,
                        tier=record.tier,
                        allow_insecure_http=record.allow_insecure_http,
                    ),
                )
                base_url = cast(str, config["base_url"])
                key = None
                if record.credential_ref is not None:
                    try:
                        bound, key = self._credentials.read(record.credential_ref)
                    except RuntimeError:
                        raise ProfileUnavailable(
                            "The OS credential store is unavailable; retry"
                        ) from None
                    if key is None or bound != base_url:
                        raise ValueError(
                            "This saved connection's credential cannot be read for its URL; "
                            "update the connection to save the key again"
                        )
                    self._credential_states[record.credential_ref] = ("present", self._clock())
                old = dict(self._config[slot])
                # A connection at the endpoint the slot already prices keeps the prices the
                # owner typed for it (#1861): the saved-connection row has no price boxes to
                # resend them, so dropping them here would lose the numbers silently. While the
                # slot runs another kind the live config names no endpoint, so the prices it had
                # for that URL live in the ``openai`` backend it remembers.
                prior = (
                    old
                    if old.get("base_url") == config["base_url"]
                    else self._remembered[slot].get("openai")
                )
                if (
                    isinstance(prior, dict)
                    and prior.get("base_url") == config["base_url"]
                    and isinstance(prior.get("prices"), dict)
                ):
                    config = {**config, "prices": dict(prior["prices"])}
                config |= _carried_pin(old, config, self._pins[slot])
                next_config = dict(self._config)
                next_config[slot] = config
                remembered = dict(self._remembered)
                remembered[slot] = self._remembered[slot] | {"openai": _remembered(config)}
                pins = dict(self._pins)
                pins[slot] = _with_pin(self._pins[slot], config)
                revisions = dict(self._slot_revisions)
                revisions[slot] = self._slot_revisions[slot] + 1
                active = dict(self._active)
                active[slot] = {"id": record.id, "revision": record.revision}
                try:
                    old_entry = self._secrets.get(slot)
                except RuntimeError:
                    raise ProfileUnavailable("The OS credential store is unavailable; retry") from (
                        None
                    )
                new_entry = pack_credential(base_url, key) if key is not None else None
                changed_key = old_entry != new_entry
                book = self._book.copy()
                if idempotency_key is not None:
                    book.remember(
                        IdempotencyRecord(
                            key=idempotency_key,
                            operation=f"activate:{slot}",
                            fingerprint=fingerprint,
                            result={"slot": slot, "id": record.id},
                            credential_ref=None,
                            created_at=self._clock().isoformat(),
                        )
                    )
            replacement = self._guarded(config, self._build(config, key))
            try:
                if changed_key:
                    if new_entry:
                        self._secrets.set(slot, new_entry)
                    else:
                        self._secrets.delete(slot)
                self._persist(
                    next_config,
                    self._dispatch,
                    remembered,
                    pins,
                    book=book,
                    active=active,
                    revisions=revisions,
                )
            except Exception:
                if changed_key:
                    try:
                        if old_entry:
                            self._secrets.set(slot, old_entry)
                        else:
                            self._secrets.delete(slot)
                    except Exception:
                        logger.warning(
                            "Could not restore the slot's previous credential; "
                            "the saved connection still holds its own"
                        )
                raise
            with self._guard:
                self._config = next_config
                self._remembered = remembered
                self._pins = pins
                self._book = book
                self._active = active
                self._slot_revisions = revisions
                self._has_key[slot] = key is not None
                self._status[slot] = "untested" if replacement is not None else "not_configured"
                self._detail[slot] = None
                self._last_health[slot] = 0.0
                self._cli_verified[slot] = None
                self._request_failed[slot] = False
                self._failure_reported[slot] = False
                self._cli_observation_id[slot] += 1
                # A slot that was disconnected or saved by hand dropped its purpose routes from
                # the runtime while _purposes kept them; publishing the connection's engine has to
                # put them back, or purposes() would name a route nothing follows (#1464 F44).
                self._apply_purposes()
                previous = self.agent.selected(slot)
                self.agent.replace(slot, replacement)
                _retire_sessions(previous)
                return self._view(slot)

    def delete_profile(self, profile_id: str, expected_revision: int) -> ProfileDeletion:
        """Delete a saved connection and its credential, or report the cleanup as pending."""
        with self._update_lock:
            with self._guard:
                self._ensure_writable()
                record = self._saved(profile_id)
                if expected_revision != record.revision:
                    raise ProfileConflict("This saved connection changed; reload and retry")
                users = tuple(
                    slot
                    for slot in SLOTS
                    if (marker := self._active.get(slot)) is not None and marker["id"] == profile_id
                )
                if users:
                    raise ProfileConflict(
                        "Switch or disconnect this connection's slot before deleting it",
                        slots=users,
                    )
                now = self._clock()
                ref = record.credential_ref
                book = self._book.copy()
                del book.items[profile_id]
                book.tombstones[profile_id] = Tombstone(
                    id=profile_id, credential_ref=ref, requested_at=now.isoformat()
                )
                book.revision += 1
            try:
                # The tombstone is published before the vault is touched, so a crash after
                # this point leaves a known reference for the next start to finish (#8.3).
                self._persist_profiles(book)
            except OSError:
                raise ProfileUnavailable("Unable to save the connection settings") from None
            with self._guard:
                self._book = book
            if ref is not None:
                # The tombstone above is what a later start reads, so a journal write that fails
                # here costs nothing: the erase is still recorded where recovery looks (#F15).
                try:
                    self._journal.record(JournalEntry(ref=ref, state="cleanup", at=now.isoformat()))
                except OSError:
                    logger.warning("A delete could not journal its credential cleanup")
                try:
                    self._credentials.erase(ref)
                except RuntimeError:
                    return ProfileDeletion(id=profile_id, status="pending_cleanup")
                self._settle_quietly(ref)
                self._credential_states.pop(ref, None)
            final = self._book.copy()
            final.tombstones.pop(profile_id, None)
            try:
                self._persist_profiles(final)
            except OSError:
                # The record is gone and the credential is; only the tombstone lingers, and
                # erasing an absent entry is harmless, so the retry costs nothing.
                logger.warning("Could not clear a finished delete's tombstone")
                return ProfileDeletion(id=profile_id, status="deleted")
            with self._guard:
                self._book = final
            return ProfileDeletion(id=profile_id, status="deleted")

    def _ensure_writable(self) -> None:
        """Refuse to change a region another build owns (#1464 §9): write it back verbatim.

        A file that did not load is refused too: the write composes the whole document from what
        was read, so writing over a file this build could not parse would drop every connection it
        could not see (#1464 F31).
        """
        if not self._loaded:
            raise ProfileUnavailable("These settings could not be read; restart PPMA and try again")
        if not self._book.supported:
            raise ProfileUnavailable(
                "Saved connections use a newer format; this build cannot change them"
            )

    def _saved(self, profile_id: str) -> ProfileRecord:
        """The saved connection, or 404 with a fixed reason."""
        record = self._book.items.get(profile_id)
        if record is None:
            raise ProfileNotFound("No saved connection with that id")
        return record

    def _ensure_free_name(self, name: str, *, exclude: str | None = None) -> None:
        """Names are unique per install, ignoring case, so two entries are never confused."""
        if self._book.by_name(name, exclude=exclude) is not None:
            raise ProfileConflict("A saved connection already has that name")

    @staticmethod
    def _profile_url(value: str, allow_insecure_http: bool) -> str:
        """A saved connection's URL, validated by the same rule the slots use."""
        return _url(value, allow_insecure_http=allow_insecure_http)

    @staticmethod
    def _profile_model(value: str) -> str:
        """A saved connection's model: never blank, trimmed as a slot's is."""
        model = value.strip()
        if not model:
            raise ValueError("Enter a model name for this connection")
        return model

    def _credential_for(self, source: CredentialSource, base_url: str) -> str | None:
        """The key a save may store, from the one source the request named (#1464 §6).

        A copy is refused unless the source entry's own binding says it was saved for this
        exact URL: the same host, provider or name is never enough.
        """
        if isinstance(source, NoCredential):
            return None
        if isinstance(source, ProvidedCredential):
            return source.api_key
        if isinstance(source, SlotCredential):
            if source.expected_slot_revision != self._slot_revisions[source.slot]:
                raise ProfileConflict("That slot's settings changed; reload and save again")
            slot_config = self._config[source.slot]
            if slot_config.get("kind") != "openai" or slot_config.get("base_url") != base_url:
                raise ValueError(
                    "That slot runs a different connection; save its own settings instead"
                )
            try:
                # Read as the slot itself does: a plain pre-#936 entry the load may not have
                # rewritten is still this slot's key for this URL, so a copy must not refuse
                # it as "saved for a different URL" (#1464 F20).
                key = self._load_key(source.slot, base_url, migrate=False)
            except RuntimeError:
                raise ProfileUnavailable("The OS credential store is unavailable") from None
            if key is None:
                raise ValueError("That slot has no key to copy; enter the key for this connection")
            return key
        record = self._saved(source.profile_id)
        if record.revision != source.expected_profile_revision:
            raise ProfileConflict("That saved connection changed; reload and retry")
        if record.credential_ref is None:
            raise ValueError("That saved connection has no credential to copy")
        try:
            bound, key = self._credentials.read(record.credential_ref)
        except RuntimeError:
            raise ProfileUnavailable("The OS credential store is unavailable") from None
        if key is None or bound != base_url:
            raise ValueError(
                "That saved connection's key was saved for a different URL; enter the key for "
                "this connection"
            )
        self._credential_states[record.credential_ref] = ("present", self._clock())
        return key

    def _store_credential(self, ref: str, base_url: str, key: str) -> None:
        """Write one credential revision under its own reference, journaled first (#8.1)."""
        try:
            self._journal.record(
                JournalEntry(
                    ref=ref, state="writing", base_url=base_url, at=self._clock().isoformat()
                )
            )
        except OSError:
            # Nothing was written to the vault: without a journal entry a crash between the key
            # write and the publish would leave a key nothing can find (#1464 F22).
            raise ProfileUnavailable(
                "The saved connections' recovery journal could not be updated; no key was saved"
            ) from None
        try:
            self._credentials.write(ref, base_url, key)
            bound, stored = self._credentials.read(ref)
        except RuntimeError:
            self._discard_credential(ref)
            raise ProfileUnavailable("The OS credential store is unavailable") from None
        if stored is None or bound != base_url:
            self._discard_credential(ref)
            raise ProfileUnavailable("The OS credential store did not keep the credential")
        self._credential_states[ref] = ("present", self._clock())

    def _discard_credential(self, ref: str) -> None:
        """Drop a credential revision this save just failed to publish; best effort."""
        try:
            self._credentials.erase(ref)
        except RuntimeError:
            logger.warning("A failed save left a credential reference for the next start")
            return
        self._settle_quietly(ref)
        self._credential_states.pop(ref, None)

    def _settle_quietly(self, ref: str) -> None:
        """Close a journal entry after the file was published; a failure is not the caller's."""
        try:
            self._journal.settle(ref)
        except OSError:
            logger.warning("A published credential kept its journal entry for the next start")

    def _reclaim(self, ref: str | None, keep: str | None) -> None:
        """Erase a replaced credential revision once no saved connection names it (§8.1.5)."""
        if not ref or ref == keep or ref in self._book.live_refs():
            return
        try:
            self._journal.record(
                JournalEntry(ref=ref, state="cleanup", at=self._clock().isoformat())
            )
        except OSError:
            logger.warning("A replaced credential was not journaled before it is erased")
        try:
            self._credentials.erase(ref)
        except RuntimeError:
            logger.warning("A replaced credential is still in the vault; retried on next start")
            return
        self._settle_quietly(ref)
        self._credential_states.pop(ref, None)

    def _persist_profiles(
        self,
        book: ProfileBook,
        *,
        active: dict[str, dict[str, Any] | None] | None = None,
        revisions: dict[str, int] | None = None,
    ) -> None:
        """Publish the saved-connection region with every other region intact."""
        self._persist(self._config, self._dispatch, book=book, active=active, revisions=revisions)

    @staticmethod
    def _credential_shape(credential: CredentialSource) -> dict[str, Any]:
        """What a credential *is*, never what it holds: the replay digest is written to disk.

        A typed key is compared with the stored one by :meth:`_replay_create`, so leaving it out
        of the digest still tells two differently-keyed requests apart (#1464 F7). A copied key
        names the revision it was read at, so one idempotency key asking for another revision is
        another request rather than a replay of the first answer (#1464 F39).
        """
        if isinstance(credential, ProvidedCredential):
            return {"kind": "provided"}
        if isinstance(credential, SlotCredential):
            return {
                "kind": "slot",
                "slot": credential.slot,
                "expected_slot_revision": credential.expected_slot_revision,
            }
        if isinstance(credential, ProfileCredential):
            return {
                "kind": "profile",
                "profile_id": credential.profile_id,
                "expected_profile_revision": credential.expected_profile_revision,
            }
        return {"kind": "none"}

    @staticmethod
    def _fingerprint(fields: dict[str, Any]) -> str:
        """A stable digest of a request's non-secret fields, for idempotent replay only."""
        payload = json.dumps(fields, sort_keys=True, default=str, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _replay_create(
        self, key: str | None, fingerprint: str, source: CredentialSource
    ) -> ProfileView | None:
        """The first create for this key, or a 409 when the key was used for another request.

        A reference the vault no longer holds was replaced by a later update, so its absence
        proves nothing about the key; the replay still answers with the saved connection (#F17).
        """
        if key is None:
            return None
        record = self._book.replay(key, "create")
        if record is None:
            return None
        if record.fingerprint != fingerprint:
            raise ProfileConflict("That idempotency key was used for a different request")
        if isinstance(source, ProvidedCredential) and record.credential_ref is not None:
            try:
                _, stored = self._credentials.read(record.credential_ref)
            except RuntimeError:
                raise ProfileUnavailable("The OS credential store is unavailable; retry") from None
            if stored is not None and stored != source.api_key:
                raise ProfileConflict("That idempotency key was used for a different request")
        saved = self._book.items.get(cast(str, record.result.get("id", "")))
        if saved is None:
            raise ProfileConflict("That saved connection no longer exists; reload and retry")
        return self._profile_view(saved)

    def _replay_activation(
        self, key: str | None, fingerprint: str, slot: Slot
    ) -> EngineView | None:
        """The slot as this activation left it; a reused key for another request is a 409."""
        if key is None:
            return None
        record = self._book.replay(key, f"activate:{slot}")
        if record is None:
            return None
        if record.fingerprint != fingerprint:
            raise ProfileConflict("That idempotency key was used for a different request")
        return self._view(slot)

    def _a2a_card_probe(
        self, config: dict[str, Any], token: str | None, timeout: float = HEALTH_HTTP_TIMEOUT
    ) -> tuple[bool, str | None, bool]:
        """Make one bounded Agent Card GET and classify only safe-to-repeat failures.

        This request carries no user context and cannot submit a task. Transport timeouts,
        dropped connections and server-side 5xx responses can mean a cold-starting gateway;
        authentication, endpoint-policy and protocol failures must fail immediately.
        """
        try:
            endpoint = A2AEndpoint.parse(
                config["base_url"],
                allow_plain_http=config.get("allow_insecure_http", False),
            )
            card = fetch_agent_card(
                endpoint,
                attestation=_a2a_attestation(),
                token=token,
                timeout=timeout,
            )
        except A2AEgressError as exc:
            transient = (
                exc.transient
                or exc.status in {408, 425, 429}
                or (exc.status is not None and exc.status >= 500)
            )
            return False, str(exc), transient
        except (OSError, ValueError, RuntimeError):
            return False, "JiuwenSwarm gateway unavailable", False
        return True, f"JiuwenSwarm gateway {card.version or PINNED_VERSION} reachable", False

    async def _wait_for_a2a_ready(
        self, config: dict[str, Any], token: str | None, *, deadline: float
    ) -> tuple[bool, str | None]:
        """Wait for a real Agent Card, retrying only bounded, side-effect-free transient GETs.

        The deadline is shared with the subsequent synthetic ask, so a cold start cannot make
        Test connection wait forever or silently gain a second full timeout budget.
        """
        last_reason = "No Agent Card response yet"
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return (
                    False,
                    "JiuwenSwarm gateway did not become ready before the "
                    f"{A2A_CONNECTION_TEST_TIMEOUT:g}-second connection-test deadline; "
                    f"last Agent Card probe: {last_reason}",
                )
            ready, reason, transient = await asyncio.to_thread(
                self._a2a_card_probe,
                config,
                token,
                min(HEALTH_HTTP_TIMEOUT, remaining),
            )
            if ready:
                return True, None
            last_reason = reason or "Agent Card probe failed"
            if not transient:
                return False, last_reason
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return (
                    False,
                    "JiuwenSwarm gateway did not become ready before the "
                    f"{A2A_CONNECTION_TEST_TIMEOUT:g}-second connection-test deadline; "
                    f"last Agent Card probe: {last_reason}",
                )
            await asyncio.sleep(min(A2A_READINESS_INTERVAL, remaining))

    def _a2a_ready(self, slot: Slot, config: dict[str, Any]) -> tuple[bool, str | None]:
        """Read the Agent Card for background health; never wait or run a billable ask."""
        try:
            token = self._token_for(slot, config["base_url"])
        except (OSError, ValueError, RuntimeError):
            return False, "OS keychain is unavailable"
        ready, reason, _transient = self._a2a_card_probe(config, token, HEALTH_HTTP_TIMEOUT)
        return ready, reason

    def _record(self, slot: str, ok: bool, reason: str | None = None) -> None:
        with self._guard:
            self._status[slot] = "works" if ok else "failing"
            self._detail[slot] = (
                None
                if ok
                else _reported(self._config[slot]["kind"], reason)
                or "The last model request failed"
            )
            self._request_failed[slot] = not ok
            self._failure_reported[slot] = not ok and reason is not None
            self._cli_observation_id[slot] += 1
            if self._config[slot]["kind"] in CLI_KINDS:
                self._cli_verified[slot] = ok

    async def _probe_slot(self, slot: Slot) -> None:
        """Probe a single engine without erasing newer inference or hot-swap evidence."""
        with self._guard:
            config = dict(self._config[slot])
            chosen = self.agent.selected(slot)
            old = self._last_health[slot]
            observed_id = self._cli_observation_id[slot]
        if config["kind"] is None or chosen is None:
            return
        now = time.monotonic()
        if old and now - old < HEALTH_INTERVAL:
            return
        result: tuple[bool, str | None]
        try:
            if config["kind"] == "openai":
                try:
                    # The probe dials the configured URL: only a key bound to it, read as
                    # the built engine read it, a plain entry's migration included (#936).
                    key = await asyncio.to_thread(
                        functools.partial(self._load_key, slot, config["base_url"], migrate=False)
                    )
                except RuntimeError:
                    result = (False, "OS keychain is unavailable")
                else:
                    result = await asyncio.to_thread(
                        _model_ready, config["base_url"], config["model"], key
                    )
            elif config["kind"] == JIUWENSWARM_KIND:
                # A card read is a bounded GET that sends no user context and runs no task.
                result = await asyncio.to_thread(self._a2a_ready, slot, config)
            else:
                result = await asyncio.to_thread(_cli_ready, config["kind"], self.path.parent)
        except Exception:
            result = (False, "Readiness probe failed")
        with self._guard:
            if self.agent.selected(slot) is not chosen:
                return
            if observed_id != self._cli_observation_id[slot]:
                return
            if config["kind"] not in CLI_KINDS and result[0] and self._request_failed[slot]:
                # /models says nothing about generation quota or permissions. Only a real
                # successful ask/test or changed settings can clear a generation failure.
                self._last_health[slot] = time.monotonic()
                return
            if config["kind"] in CLI_KINDS:
                verified = self._cli_verified[slot]
                # A successful login probe can recover a previous failed
                # ask. An explicit logout or removed executable invalidates
                # previous success; only inconclusive probe failures must
                # not override a completed model call (#376, #536).
                reason = result[1] or ""
                revoked = (
                    reason.endswith(" CLI is not installed")
                    or reason.endswith(" is not logged in")
                    or reason == "No authenticated opencode provider"
                )
                if verified is not None and not result[0] and not revoked:
                    self._last_health[slot] = time.monotonic()
                    return
                if result[0] and self._failure_reported[slot]:
                    # Still logged in says nothing about quota or an outage: a failure the
                    # CLI explained stays until a real ask or Test succeeds (#1354).
                    self._last_health[slot] = time.monotonic()
                    return
                if (verified is False and result[0]) or revoked:
                    self._cli_verified[slot] = None
                if revoked:
                    # The logout or missing CLI replaces the reason on display (#1354 F1).
                    self._failure_reported[slot] = False
            self._status[slot] = "works" if result[0] else "failing"
            # A Windows sandbox refusal is not a login failure. Preserve definitive
            # missing-executable/logout evidence, and never mask a verified real ask.
            detail = result[1]
            inconclusive = detail in {
                "CLI login check unavailable or timed out",
                "CLI login check unavailable or failed",
            }
            if (
                not result[0]
                and config["kind"] in CLI_KINDS
                and sys.platform == "win32"
                and os.environ.get("PPMA_AGENT_SANDBOX") != "off"
                and inconclusive
            ):
                detail = _connection_failure_detail(config["kind"], sys.platform, None)
            self._detail[slot] = detail
            self._last_health[slot] = time.monotonic()

    async def refresh_health(self) -> list[EngineView]:
        """Coalesce browser polls and refresh independent engine slots concurrently.

        Each slot keeps its original stale-result and CLI verification guards.
        """
        if self._health_lock.locked():
            return self.views()
        async with self._health_lock:
            await asyncio.gather(*(self._probe_slot(slot) for slot in SLOTS))
            return self.views()

    @staticmethod
    async def _connection_probe(
        selected: Agent, *, timeout: float = 30.0
    ) -> tuple[bool, str | None]:
        """Check that a bounded synthetic ask returns usable text, not a literal token.

        Real providers may prefix/format an OK reply, even when inference works. JiuwenSwarm
        passes the remaining shared cold-start deadline; every other backend keeps the existing
        30-second bound.
        """
        request = AskRequest(
            task="hyper_agent.connection_test",
            instructions="You are a connection test. Reply with exactly OK.",
            question="Reply with OK.",
            shape=TextShape(),
            # A reasoning model (GLM-5.3) may spend a small cap thinking and return no text (#852).
            budget=AskBudget(max_seconds=timeout, max_tokens=1024),
            sensitivity=frozenset({"general"}),
        )
        try:
            answer = await asyncio.wait_for(selected.ask(request), timeout=timeout)
            return isinstance(answer.text, str) and bool(answer.text.strip()), None
        except Exception as exc:
            return False, failure_reason(exc)

    async def _test_selected_connection(
        self, config: dict[str, Any], selected: Agent, token: str | None
    ) -> tuple[bool, str | None]:
        """Use a readiness GET before the one billable A2A test ask, under one deadline."""
        if config["kind"] != JIUWENSWARM_KIND:
            # Preserve the existing per-engine timeout and retry policy for other backends.
            return await self._connection_probe(self.agent.retrying(selected))

        deadline = time.monotonic() + A2A_CONNECTION_TEST_TIMEOUT
        ready, reason = await self._wait_for_a2a_ready(config, token, deadline=deadline)
        if not ready:
            return False, reason
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, "JiuwenSwarm gateway became ready too late to run the test ask"
        return await self._connection_probe(self.agent.retrying(selected), timeout=remaining)

    def _saved_probe_key(self, slot: Slot, base_url: str) -> str | None:
        """Read one matching saved credential atomically with respect to settings writes."""
        with self._update_lock:
            with self._guard:
                current = self._config[slot]
                # The key of the slot's current or remembered keyed backend (#904), matched on
                # the URL, not on KEYED_KINDS order: openai and jiuwenswarm remember separate
                # endpoints, and a token bound to one must never be offered to the other
                # (#807 review F5).
                if current["kind"] in KEYED_KINDS:
                    matches = current.get("base_url") == base_url
                else:
                    matches = any(
                        self._remembered[slot][kind].get("base_url") == base_url
                        for kind in KEYED_KINDS
                        if kind in self._remembered[slot]
                    )
            if not matches:
                return None
            # ... and only when the keychain entry itself is bound to that URL (#936): read
            # as the built engine read it, so a plain entry kept after a refused rewrite works.
            return self._load_key(slot, base_url, migrate=False)

    async def probe(self, slot: Slot, change: EngineUpdate) -> EngineView:
        """Test unsaved editor values without persisting, swapping engines or changing health.

        Reuse a saved secret only for the *same* API endpoint and only if no key
        was supplied in the form. Never forward the old provider key to a new URL.
        """
        if change.kind is None or change.clear_api_key:
            raise ValueError("Select a model to test; clearing a credential cannot be previewed")
        config = _normalize(slot, change)
        secret = (change.api_key or None) if config["kind"] in KEYED_KINDS else None
        if config["kind"] in KEYED_KINDS and secret is None:
            # Serialize the vault read with writers: a concurrent URL change
            # must not make us send another provider's key to the draft URL.
            secret = await asyncio.to_thread(self._saved_probe_key, slot, config["base_url"])
        # A draft probe never opens a codex session: it would write a session file that
        # nothing resumes (#1199 review F4).
        draft = config | {"session": "fresh"} if config["kind"] == "codex" else config
        selected = self._guarded(config, self._build(draft, secret))
        if selected is None:
            raise ValueError("Select a model to test")
        valid, reason = await self._test_selected_connection(config, selected, secret)
        trust = self._trust(config)
        return EngineView(
            slot=slot,
            kind=config["kind"],
            base_url=config.get("base_url"),
            model=config.get("model"),
            allow_insecure_http=config.get("allow_insecure_http", False),
            has_api_key=bool(secret),
            a2a_attested=bool(config.get("a2a_attested", False)),
            status="works" if valid else "failing",
            detail=(
                None
                if valid
                else _reported(config["kind"], reason)
                or _connection_failure_detail(
                    config["kind"], sys.platform, os.environ.get("PPMA_AGENT_SANDBOX")
                )
            ),
            trust=trust.level.value,
            cleared=sorted(trust.cleared),
        )

    async def test(self, slot: Slot) -> EngineView:
        """Test the *saved* engine and update only its live status."""
        with self._guard:
            selected = self.agent.selected(slot)
            config = dict(self._config[slot])
        if selected is None:
            with self._guard:
                return self._view(slot)
        token: str | None = None
        valid: bool
        reason: str | None
        if config["kind"] == JIUWENSWARM_KIND:
            try:
                token = await asyncio.to_thread(self._token_for, slot, config["base_url"])
            except (OSError, ValueError, RuntimeError):
                valid, reason = False, "OS keychain is unavailable"
            else:
                valid, reason = await self._test_selected_connection(config, selected, token)
        else:
            valid, reason = await self._test_selected_connection(config, selected, token)
        with self._guard:
            if self.agent.selected(slot) is selected:
                self._status[slot] = "works" if valid else "failing"
                self._detail[slot] = (
                    None
                    if valid
                    else _reported(self._config[slot]["kind"], reason)
                    or _connection_failure_detail(
                        self._config[slot]["kind"],
                        sys.platform,
                        os.environ.get("PPMA_AGENT_SANDBOX"),
                    )
                )
                self._request_failed[slot] = not valid
                self._failure_reported[slot] = not valid and reason is not None
                self._cli_observation_id[slot] += 1
                if self._config[slot]["kind"] in CLI_KINDS:
                    self._cli_verified[slot] = valid
            return self._view(slot)
