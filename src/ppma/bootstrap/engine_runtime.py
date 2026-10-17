"""Runtime engine configuration, persistence and OS keychain integration (Issue #289).

Only non-secret selection metadata is written to disk. Credentials stay in the
operating system credential store. The Core is given a stable RuntimeAgent port;
this module never changes Core state or the North Contract.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from urllib.parse import urlsplit

from ppma.api.auth import owner_token
from ppma.hyper_agent.adapters.agents._media import FileResolver
from ppma.hyper_agent.adapters.agents._sandbox import SandboxUnavailable, sandboxed
from ppma.hyper_agent.adapters.agents._subprocess import scrub_env, windows_cli_argv
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.ports.ask import Agent, AskBudget, AskRequest, TextShape
from ppma.hyper_agent.ports.settings import EngineUpdate, EngineView, Slot

SLOTS: tuple[Slot, ...] = ("main", "system1")
KEYCHAIN_SERVICE = "PPMA HyperAgent"
DEFAULT_PATH = Path.home() / ".config" / "ppma" / "engines.json"
# The UI polls at 1 Hz, but an actual remote/CLI check may need longer.
# The async lock coalesces probes; it never launches overlapping model calls.
HEALTH_HTTP_TIMEOUT = 3.0
HEALTH_CLI_TIMEOUT = 5.0
HEALTH_INTERVAL = 1.0
# Health probes never invoke a billable inference prompt.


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


def _cli_ready(kind: str, hidden: Path) -> tuple[bool, str | None]:
    """Check CLI login without starting inference or exposing provider output."""
    command = {
        "claude-code": ("claude", "auth", "status"),
        "codex": ("codex", "login", "status"),
        "opencode": ("opencode", "auth", "list"),
    }[kind]
    if shutil.which(command[0]) is None:
        return False, f"{command[0]} CLI is not installed"
    try:
        argv = sandboxed(command, (hidden,), environ=os.environ)
        result = subprocess.run(
            windows_cli_argv(argv),
            capture_output=True,
            check=False,
            timeout=HEALTH_CLI_TIMEOUT,
            env=scrub_env(os.environ),
        )
    except (OSError, subprocess.TimeoutExpired, SandboxUnavailable):
        return False, "CLI login check unavailable or timed out"
    if result.returncode != 0:
        return False, f"{command[0]} is not logged in"
    if kind == "claude-code":
        try:
            status = json.loads(result.stdout)
        except ValueError:
            status = {}
        if isinstance(status, dict) and status.get("loggedIn") is False:
            return False, "claude is not logged in"
    if kind == "opencode":
        # Empty credentials are not a usable login. Never show credential output.
        listed = result.stdout.decode("utf-8", errors="replace").strip()
        if not listed or "0 credentials" in listed.lower() or "no credentials" in listed.lower():
            return False, "No authenticated opencode provider"
    return True, None


class SecretStore(Protocol):
    """OS credential store, injected to keep unit tests entirely offline."""

    def get(self, slot: Slot) -> str | None: ...

    def set(self, slot: Slot, secret: str) -> None: ...

    def delete(self, slot: Slot) -> None: ...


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

    def get(self, slot: Slot) -> str | None:
        try:
            value = self._provider().get_password(self._service, slot)
        except Exception as exc:
            raise RuntimeError("OS keychain is locked or unavailable") from exc
        return value if isinstance(value, str) and value else None

    def set(self, slot: Slot, secret: str) -> None:
        try:
            self._provider().set_password(self._service, slot, secret)
        except Exception as exc:
            raise RuntimeError("OS keychain refused the credential") from exc

    def delete(self, slot: Slot) -> None:
        try:
            store = self._provider()
            if store.get_password(self._service, slot) is not None:
                store.delete_password(self._service, slot)
        except Exception as exc:
            raise RuntimeError("OS keychain could not remove the credential") from exc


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


def _normalize(slot: Slot, value: EngineUpdate) -> dict[str, Any]:
    if slot == "system1" and value.kind in {"claude-code", "codex", "opencode"}:
        raise ValueError("System-1 supports OpenAI-compatible APIs only")
    if value.kind is None:
        if value.api_key or value.base_url or value.model:
            raise ValueError("An unconfigured slot cannot have API settings")
        return {"kind": None}
    if value.kind in {"claude-code", "codex", "opencode"}:
        if value.api_key or value.base_url:
            raise ValueError("CLI models use local login, not an API URL or key")
        return {"kind": value.kind, "model": value.model or None}
    if not value.base_url or not value.model or not value.model.strip():
        raise ValueError("OpenAI-compatible engines require a base URL and model")
    return {
        "kind": "openai",
        "base_url": _url(value.base_url, allow_insecure_http=value.allow_insecure_http),
        "model": value.model.strip(),
        "allow_insecure_http": value.allow_insecure_http,
    }


class EngineManager:
    """Mutable local engine registry behind a fixed Agent port."""

    def __init__(
        self,
        *,
        path: Path | None = None,
        files: FileResolver | None = None,
        secrets: SecretStore | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.path = path or DEFAULT_PATH
        self.setup_token = owner_token(self.path.with_name("setup-token"))
        self._files = files
        self._secrets: SecretStore = secrets if secrets is not None else OSKeychain(self.path)
        self._clock = clock
        self._guard = threading.RLock()
        # Writers serialize separately; health/ask readers never wait for vault I/O.
        self._update_lock = threading.Lock()
        self._health_lock = asyncio.Lock()
        self._last_health: dict[str, float] = {slot: 0.0 for slot in SLOTS}
        self.agent = RuntimeAgent()
        self.agent.bind_status(self._record)
        self._config: dict[str, dict[str, Any]] = {slot: {"kind": None} for slot in SLOTS}
        self._has_key: dict[str, bool] = {slot: False for slot in SLOTS}
        self._status: dict[str, Literal["not_configured", "untested", "works", "failing"]] = {
            slot: "not_configured" for slot in SLOTS
        }
        self._detail: dict[str, str | None] = {slot: None for slot in SLOTS}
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
            )
        client = LLMClient(base_url=value["base_url"], model=value["model"], api_key=secret)
        return OpenAIAgent(client, clock=self._clock, files=self._files)

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError("Unsupported settings version")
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
                        allow_insecure_http=raw.get("allow_insecure_http", False),
                    ),
                )
                self._config[slot] = config
                if config["kind"] is not None:
                    try:
                        secret = self._secrets.get(slot) if config["kind"] == "openai" else None
                        self._has_key[slot] = bool(secret)
                        self.agent.replace(slot, self._build(config, secret))
                        self._status[slot] = "untested"
                    except RuntimeError:
                        self._status[slot] = "failing"
                        self._detail[slot] = "OS keychain is unavailable"
        except (OSError, ValueError, TypeError) as exc:
            # Do not mask malformed local configuration by silently using fake inference.
            self._status["main"] = "failing"
            self._detail["main"] = f"Cannot load engine settings: {type(exc).__name__}"

    def _persist(self, next_config: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = {"version": 1, "slots": next_config}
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

    def _view(self, slot: Slot) -> EngineView:
        current = self._config[slot]
        return EngineView(
            slot=slot,
            kind=current["kind"],
            base_url=current.get("base_url"),
            model=current.get("model"),
            has_api_key=self._has_key[slot],
            allow_insecure_http=current.get("allow_insecure_http", False),
            status=self._status[slot],
            detail=self._detail[slot],
        )

    def views(self) -> list[EngineView]:
        with self._guard:
            return [self._view(slot) for slot in SLOTS]

    def update(self, slot: Slot, change: EngineUpdate) -> EngineView:
        # FastAPI executes this synchronous PUT in a worker thread. Serialize
        # settings writes, but release _guard during keychain and fsync operations.
        with self._update_lock:
            with self._guard:
                if change.clear_api_key and change.api_key is not None:
                    raise ValueError("Specify api_key or clear_api_key, not both")
                config = _normalize(slot, change)
                old = dict(self._config[slot])
                next_config = dict(self._config)
                next_config[slot] = config
            old_secret = self._secrets.get(slot) if old["kind"] == "openai" else None
            keep_key = (
                config["kind"] == "openai"
                and old["kind"] == "openai"
                and change.api_key is None
                and not change.clear_api_key
                and old.get("base_url") == config.get("base_url")
            )
            new_secret = (
                (old_secret if keep_key else change.api_key)
                if config["kind"] == "openai" and not change.clear_api_key
                else None
            )
            replacement = self._build(config, new_secret)
            changed_key = old_secret != new_secret
            try:
                if changed_key:
                    if new_secret:
                        self._secrets.set(slot, new_secret)
                    else:
                        self._secrets.delete(slot)
                self._persist(next_config)
            except Exception:
                if changed_key:
                    try:
                        if old_secret:
                            self._secrets.set(slot, old_secret)
                        else:
                            self._secrets.delete(slot)
                    except Exception:
                        pass  # Original error is primary; no in-memory swap occurred.
                raise
            with self._guard:
                self._config = next_config
                self._has_key[slot] = bool(new_secret)
                self._status[slot] = "untested" if replacement is not None else "not_configured"
                self._detail[slot] = None
                self._last_health[slot] = 0.0
                self.agent.replace(slot, replacement)
                return self._view(slot)

    def _record(self, slot: str, ok: bool) -> None:
        with self._guard:
            self._status[slot] = "works" if ok else "failing"
            self._detail[slot] = None if ok else "The last model request failed"

    async def refresh_health(self) -> list[EngineView]:
        """Refresh per-slot readiness, at most once a second without inference calls.

        Multiple browser polls share one in-flight probe. Each result is bound to
        the exact selected adapter, so an old response cannot override a hot swap.
        """
        if self._health_lock.locked():
            return self.views()
        async with self._health_lock:
            for slot in SLOTS:
                with self._guard:
                    config = dict(self._config[slot])
                    chosen = self.agent.selected(slot)
                    old = self._last_health[slot]
                if config["kind"] is None or chosen is None:
                    continue
                now = time.monotonic()
                if old and now - old < HEALTH_INTERVAL:
                    continue
                with self._guard:
                    if self.agent.selected(slot) is chosen:
                        self._status[slot] = "untested"
                result: tuple[bool, str | None]
                try:
                    if config["kind"] == "openai":
                        try:
                            key = await asyncio.to_thread(self._secrets.get, slot)
                        except RuntimeError:
                            result = (False, "OS keychain is unavailable")
                        else:
                            result = await asyncio.to_thread(
                                _model_ready, config["base_url"], config["model"], key
                            )
                    else:
                        result = await asyncio.to_thread(
                            _cli_ready, config["kind"], self.path.parent
                        )
                except Exception:
                    result = (False, "Readiness probe failed")
                with self._guard:
                    if self.agent.selected(slot) is chosen:
                        self._status[slot] = "works" if result[0] else "failing"
                        self._detail[slot] = result[1]
                        self._last_health[slot] = time.monotonic()
            return self.views()

    async def test(self, slot: Slot) -> EngineView:
        with self._guard:
            selected = self.agent.selected(slot)
        if selected is None:
            with self._guard:
                return self._view(slot)
        probe = AskRequest(
            task="hyper_agent.connection_test",
            instructions="You are a connection test. Reply with exactly OK.",
            question="Reply with OK.",
            shape=TextShape(),
            budget=AskBudget(max_seconds=30, max_tokens=32),
        )
        try:
            answer = await selected.ask(probe)
            valid = (answer.text or "").strip().strip(".").upper() == "OK"
        except Exception:
            valid = False
        with self._guard:
            if self.agent.selected(slot) is selected:
                self._status[slot] = "works" if valid else "failing"
                self._detail[slot] = (
                    None if valid else "Connection test failed; check login, URL, key and model"
                )
            return self._view(slot)
