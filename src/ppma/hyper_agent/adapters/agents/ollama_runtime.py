"""Ollama as the local runtime, over loopback HTTP (#773 §8.3, §8.4).

The first version of the managed install reuses Ollama rather than shipping its own weights: it
already resolves a tag to a manifest digest, reports pull progress, and serves an OpenAI-compatible
inference endpoint the local binding already speaks to.

Everything here talks to ``127.0.0.1`` through :mod:`http.client`, not through an opener built from
the environment. That is deliberate and stronger than clearing a proxy variable: no
``HTTP_PROXY``/``HTTPS_PROXY``/``ALL_PROXY``, no ``no_proxy`` exception and no redirect handler is
consulted at all, so the owner's prompts and model bytes cannot be routed through a proxy by
accident (§12), and a redirect cannot move a local call somewhere else.

A pull is a stream: Ollama answers ``POST /api/pull`` with one JSON object per line, mixing status
lines ("pulling manifest") with blob progress (``completed``/``total``). The stream is read line by
line with a cap on both the line length and the number of lines, since a hostile or broken daemon
must not be able to grow this process without bound.

Nothing here decides anything: it moves bytes and reports what happened. Whether a digest matches,
whether a version is new enough and what a failure means is the install flow's judgement.
"""

from __future__ import annotations

import http.client
import json
import time
from collections.abc import Callable
from urllib.parse import urlsplit

from ppma.hyper_agent.ports.local_runtime import (
    PROBE_PROMPT,
    LocalRuntimeError,
    ProbeAnswer,
    PulledModel,
    PullProgress,
)

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
"""Where Ollama listens by default; the owner's own service, never a remote host."""

MAX_LINE_BYTES = 64 * 1024
"""One NDJSON event larger than this is not a progress line this build will parse."""

MAX_EVENTS = 100_000
"""Enough for a long multi-gigabyte pull, bounded so a looping daemon cannot spin forever."""

MAX_BODY_BYTES = 4 * 1024 * 1024
"""A management answer is a small JSON object; four megabytes is already generous."""

PROBE_TOKENS = 16
"""The synthetic check asks for one word; a cap keeps a runaway generation from stalling it."""

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


Connect = Callable[[str, int, float], http.client.HTTPConnection]
"""How a connection is opened: host, port, timeout. Injected so tests open no socket."""


def _connect(host: str, port: int, timeout: float) -> http.client.HTTPConnection:
    return http.client.HTTPConnection(host, port, timeout=timeout)


class OllamaRuntime:
    """A loopback Ollama daemon, used as the runtime a managed deployment installs into."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        timeout: float = 120.0,
        connect: Connect = _connect,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "http" or parts.hostname not in _LOOPBACK:
            raise ValueError("a local runtime must be a loopback http endpoint")
        self._host = parts.hostname
        self._port = parts.port or 80
        self._prefix = parts.path.rstrip("/")
        self._timeout = timeout
        self._connect = connect
        self._clock = clock
        # Kept as given so a binding records the endpoint the owner's model was actually verified
        # on, rather than a spelling this adapter rebuilt from its parts.
        self._base_url = base_url.rstrip("/")

    # ------------------------------------------------------------------ identity

    @property
    def provider(self) -> str:
        """The provider name a local binding records for an Ollama endpoint."""
        return "ollama"

    @property
    def base_url(self) -> str:
        """The loopback endpoint this client speaks to."""
        return self._base_url

    # ------------------------------------------------------------------ reading

    def version(self) -> str:
        """The daemon's version string; a caller enforces the minimum it needs before pulling."""
        version = self._json("GET", "/api/version").get("version")
        if not isinstance(version, str) or not version.strip():
            raise LocalRuntimeError("the local runtime did not report its version")
        return version

    def models(self) -> tuple[PulledModel, ...]:
        """What the daemon holds, with each model's manifest digest."""
        listed = self._json("GET", "/api/tags").get("models")
        if not isinstance(listed, list):
            raise LocalRuntimeError("the local runtime did not list its models")
        models: list[PulledModel] = []
        for entry in listed:
            if not isinstance(entry, dict):
                continue
            model, digest, size = entry.get("model"), entry.get("digest"), entry.get("size")
            if not isinstance(model, str) or not isinstance(digest, str) or not digest:
                continue
            models.append(
                PulledModel(
                    model=model,
                    digest=digest,
                    size_bytes=size if isinstance(size, int) and size >= 0 else 0,
                )
            )
        return tuple(models)

    # ------------------------------------------------------------------ changing

    def pull(
        self, model: str, *, on_progress: Callable[[PullProgress], None] = lambda _: None
    ) -> PulledModel:
        """Pull ``model`` and answer what the tag resolved to once the daemon says it is done."""
        if not model.strip():
            raise ValueError("a model tag cannot be blank")
        body = json.dumps({"model": model, "stream": True}).encode("utf-8")
        connection, response = self._open("POST", "/api/pull", body)
        try:
            self._read_pull(response, on_progress)
        finally:
            response.close()
            connection.close()
        return self._landed(model)

    def probe(self, model: str, *, prompt: str = PROBE_PROMPT) -> ProbeAnswer:
        """Ask one synthetic question and time it here, not by the daemon's own report.

        The timing is a wall clock around the call, so the first probe of a session includes
        loading the weights off disk — the number the owner actually waits for. It is recorded as a
        latency observation, never converted into a pass: a slow answer still proves the model can
        answer, and a blank one proves it cannot.
        """
        if not model.strip():
            raise ValueError("a model tag cannot be blank")
        started = self._clock()
        answer = self._json(
            "POST",
            "/api/generate",
            {
                "model": model,
                "prompt": prompt,
                "stream": False,
                # A reasoning model left to deliberate spends the whole budget thinking and
                # returns an empty answer with done_reason "length". Measured on qwen3:8b — the one
                # candidate this build pins — where the probe with 16 tokens answered "" and the
                # same request with this flag answered "ready". The question is whether the model
                # can answer, so it is asked to answer.
                "think": False,
                "options": {"num_predict": PROBE_TOKENS},
            },
        )
        elapsed = self._clock() - started
        failure = answer.get("error")
        if isinstance(failure, str) and failure.strip():
            raise LocalRuntimeError(f"the local runtime failed the check: {failure.strip()}")
        reasoned = answer.get("thinking")
        text = answer.get("response")
        if not (isinstance(text, str) and text.strip()) and isinstance(reasoned, str) and reasoned:
            raise LocalRuntimeError(
                "the model reasoned instead of answering: this runtime ignored the request not to "
                "think, so the probe timed a deliberation and not an answer"
            )
        return ProbeAnswer(
            model=model,
            text=text if isinstance(text, str) else "",
            seconds=max(elapsed, 0.0),
        )

    def remove(self, model: str) -> None:
        """Delete one model from the daemon's store; the caller has already checked ownership."""
        self._json("DELETE", "/api/delete", {"model": model})

    # ------------------------------------------------------------------ internals

    def _landed(self, model: str) -> PulledModel:
        """The model as the daemon now holds it, so the digest is the one actually resolved.

        Ollama spells a tag without an explicit "latest" as ``name:latest``, so the two spellings
        are compared as the same tag; no other rewriting is guessed at.
        """
        wanted = model if ":" in model else f"{model}:latest"
        for entry in self.models():
            if (entry.model if ":" in entry.model else f"{entry.model}:latest") == wanted:
                return entry
        raise LocalRuntimeError("the pull finished but the runtime does not list the model")

    def _read_pull(
        self, response: http.client.HTTPResponse, on_progress: Callable[[PullProgress], None]
    ) -> None:
        if response.status != 200:
            raise LocalRuntimeError(
                f"the local runtime refused the pull with HTTP {response.status}", transient=True
            )
        for _ in range(MAX_EVENTS):
            line = response.readline()
            if not line:
                return
            if len(line) > MAX_LINE_BYTES:
                raise LocalRuntimeError("the local runtime sent an oversized progress line")
            event = self._event(line)
            if event is None:
                continue
            failure = event.get("error")
            if isinstance(failure, str) and failure.strip():
                raise LocalRuntimeError(f"the local runtime failed the pull: {failure.strip()}")
            if event.get("status") == "success":
                return
            on_progress(
                PullProgress(
                    status=str(event.get("status") or ""),
                    completed_bytes=_count(event.get("completed")),
                    total_bytes=_count(event.get("total")),
                )
            )
        raise LocalRuntimeError("the local runtime sent more progress lines than expected")

    @staticmethod
    def _event(line: bytes) -> dict[str, object] | None:
        try:
            event = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            raise LocalRuntimeError(
                "the local runtime sent a progress line that is not JSON"
            ) from None
        return event if isinstance(event, dict) else None

    def _json(
        self, method: str, path: str, body: dict[str, object] | None = None
    ) -> dict[str, object]:
        connection, response = self._open(method, path, None if body is None else _dump(body))
        try:
            if response.status != 200:
                raise LocalRuntimeError(
                    f"the local runtime answered HTTP {response.status}", transient=True
                )
            raw = response.read(MAX_BODY_BYTES)
        finally:
            response.close()
            connection.close()
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise LocalRuntimeError(
                "the local runtime answered something that is not JSON"
            ) from None
        if not isinstance(decoded, dict):
            raise LocalRuntimeError("the local runtime answered a non-object")
        return decoded

    def _open(
        self, method: str, path: str, body: bytes | None
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        connection = self._connect(self._host, self._port, self._timeout)
        headers = {"Content-Type": "application/json"} if body is not None else {}
        try:
            connection.request(method, f"{self._prefix}{path}", body=body, headers=headers)
            return connection, connection.getresponse()
        except OSError as exc:
            # A daemon that is not listening is the ordinary "not installed / not running" case,
            # and it is worth another try: nothing about the request was wrong.
            connection.close()
            raise LocalRuntimeError(
                f"the local runtime is not reachable: {exc.__class__.__name__}", transient=True
            ) from None


def _dump(body: dict[str, object]) -> bytes:
    return json.dumps(body).encode("utf-8")


def _count(value: object) -> int | None:
    """A byte count the daemon reported, or ``None`` when it did not give a usable one."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
