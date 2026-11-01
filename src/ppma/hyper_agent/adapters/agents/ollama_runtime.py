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

from ppma.hyper_agent.adapters.agents._media import IMAGE, TEXT
from ppma.hyper_agent.adapters.harnesses.roster import parse_parameter_tier, record_detected_tier
from ppma.hyper_agent.ports.local_benchmark import Measurement, SyntheticAsk
from ppma.hyper_agent.ports.local_runtime import (
    LocalRuntimeError,
    PulledModel,
    PullProgress,
)
from ppma.hyper_agent.ports.types import EngineIdentity

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
"""Where Ollama listens by default; the owner's own service, never a remote host."""

MAX_LINE_BYTES = 64 * 1024
"""One NDJSON event larger than this is not a progress line this build will parse."""

MAX_EVENTS = 100_000
"""Enough for a long multi-gigabyte pull, bounded so a looping daemon cannot spin forever."""

MAX_BODY_BYTES = 4 * 1024 * 1024
"""A management answer is a small JSON object; four megabytes is already generous."""

REFUSAL_CHARS = 200
"""How much of a refused request's own words is quoted back; enough to act on, never a body dump."""

ROOM_PROBE_CHARS_PER_TOKEN = 8
"""Characters of ordinary prose per token, which is how the room probe is sized (§20 R13).

The constant is a ratio of the *probe's own text*, not a claim about what the engine charges a
class of prompt — that would be the guess round 79 proved wrong. The probe is plain prose, prose is
charged about eight characters a token, and asking for eight times the window in characters is
therefore enough to be cut by any room smaller than the window.
"""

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
            details = entry.get("details")
            if isinstance(details, dict):
                tier = parse_parameter_tier(details.get("parameter_size"))
                if tier is not None:
                    record_detected_tier(EngineIdentity(provider="ollama", model=model), tier)
            models.append(
                PulledModel(
                    model=model,
                    digest=digest,
                    size_bytes=size if isinstance(size, int) and size >= 0 else 0,
                )
            )
        return tuple(models)

    def read_media(self, model: str) -> tuple[str, ...] | None:
        """What the daemon says this model accepts, translated into PPMA's media classes (§20 R13).

        ``POST /api/show`` reports the model's own capability list — ``completion``, ``tools``,
        ``vision`` on the build this was written against — and that list is the only measurement
        this build has: the reviewed catalog's media line is a claim PPMA wrote by hand about a
        model the owner may since have re-tagged, while this is the daemon describing the bytes it
        actually holds.

        Translation, not interpretation: ``vision`` is ``image``, and a chat-capable model reads
        ``text``. A daemon that answers without a capability list is ``None`` ("did not say"), and
        so is a model whose list carries no chat capability at all — an embedding-only model is not
        described here as "reads nothing", because the caller would then refuse it files it was
        never going to be sent. ``pdf`` is never claimed: no local runtime reads one here, and
        guessing it from a text-capable model would send a file the model cannot open (§20 R13).
        """
        if not model.strip():
            raise ValueError("a model tag cannot be blank")
        document = self._json("POST", "/api/show", {"model": model})
        details = document.get("details") if isinstance(document, dict) else None
        if isinstance(details, dict):
            tier = parse_parameter_tier(details.get("parameter_size"))
            if tier is not None:
                record_detected_tier(EngineIdentity(provider="ollama", model=model), tier)
        listed = document.get("capabilities")
        if not isinstance(listed, list):
            return None
        named = {
            entry.strip().lower() for entry in listed if isinstance(entry, str) and entry.strip()
        }
        if "completion" not in named and "vision" not in named:
            # Nothing says this model answers a chat turn, so its media are not this build's to
            # state: "not known" is the honest answer, and it never blocks.
            return None
        media = [TEXT]
        if "vision" in named:
            media.append(IMAGE)
        return tuple(media)

    def running_window(self, model: str) -> int | None:
        """The window the daemon loaded this model with, as ``GET /api/ps`` reports it (§20 R13).

        Ollama answers with the models it is *currently serving*, and each entry carries the
        ``context_length`` that load was started with — a number that is only as old as the load.
        That is the fact this build was missing: ``OLLAMA_CONTEXT_LENGTH`` is a request, the daemon
        may have been started without it or by somebody else, and a model advertised at 40K that is
        actually loaded at 4K answers a long ask in half rather than refusing it (§12).

        ``None`` is "did not say", and it covers every way this call can come up empty: nothing
        loaded, this model not among the loaded ones, an entry without ``context_length``, or a
        daemon that does not answer ``/api/ps`` at all. None of those is a window of zero — a model
        that is not loaded will be loaded later, with whatever it is started with — so the caller
        keeps the window it had rather than being told the engine reads nothing (§20 R13).
        """
        if not model.strip():
            raise ValueError("a model tag cannot be blank")
        listed = self._json("GET", "/api/ps").get("models")
        if not isinstance(listed, list):
            return None
        wanted = model if ":" in model else f"{model}:latest"
        for entry in listed:
            if not isinstance(entry, dict):
                continue
            name = entry.get("model") or entry.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            if (name if ":" in name else f"{name}:latest") != wanted:
                continue
            window = entry.get("context_length")
            if isinstance(window, int) and not isinstance(window, bool) and window > 0:
                return window
            # The daemon names the model but not its window: "did not say", never "zero".
            return None
        return None

    def context_room(self, model: str, window: int) -> int | None:
        """What this daemon really accepts at ``window``, measured by asking it too much (§20 R13).

        A window is not a room, and the gap is not readable from anything the daemon says. Measured
        on this build's runtime with ``qwen3:0.6b``, ``qwen2.5:3b`` and ``llama3.2:3b``: a 4096
        window evaluated 2050 prompt tokens and a 8192 window 4098 — half, plus two — and the prompt
        above that was cut in the middle and answered as if nothing had been lost. The reserve is a
        property of the load, so ``/api/ps`` reports the window and stays silent about the room, and
        the ask path this build actually delivers on (``/v1/chat/completions``) carries no
        ``options``, so PPMA cannot ask for a window either. It can only ask for too much and read
        back what the runtime charged.

        The probe carries no ``num_ctx``, for the reason the ask path carries none: a window asked
        for here would be a window PPMA created for its own measurement, and what the router needs
        is the room a real ask will get. Measured, this is not a detail — asking with one window in
        ``/api/ps`` and then sending a normal ask makes the daemon reload at its own default, which
        is why a probe with no options describes the load the owner's questions actually land on.

        It is sized from the caller's window at the ratio prose is charged at (eight characters a
        token), so an honest window makes a prompt that only just fits and any room smaller than
        the window cuts it. What comes back is the number of prompt tokens the runtime
        evaluated: under the window means the prompt was cut, and the number it was cut to is the
        room. At or above the window means nothing was hidden, so there is nothing to report —
        which is also the answer when the model was loaded with a *larger* window than the caller
        thought, and why an under-stated window is never widened by this call.

        Detection therefore reaches every room below the window it is asked about, which covers the
        case this round is about — a daemon at its 4K default under a catalogued 40K — and an
        over-stated window is corrected while an under-stated one stays unknown. One synthetic call,
        bounded like ``measure`` by the adapter's timeout: measured at 0.3-4.7 s across the three
        models, first call included.
        """
        if not model.strip():
            raise ValueError("a model tag cannot be blank")
        if window < 1:
            raise ValueError("a window cannot be smaller than one token")
        body: dict[str, object] = {
            "model": model,
            "prompt": _too_much_for(window),
            "stream": False,
            # The same reason ``measure`` sends this: a model left to deliberate would spend the
            # budget thinking, and the question here is what the runtime charged for the prompt.
            "think": False,
            # One token of answer is enough to make this a generation and not a tokenization call;
            # the prompt is what is being measured and it is already far too big.
            "options": {"num_predict": 1},
        }
        answer = self._json("POST", "/api/generate", body)
        failure = answer.get("error")
        if isinstance(failure, str) and failure.strip():
            # A refusal in a 200 body is still a refusal, and its reason is worth logging: this is
            # the one answer that might mean the daemon would rather say no than cut.
            raise LocalRuntimeError(f"the local runtime failed the room probe: {failure.strip()}")
        counted = _count(answer.get("prompt_eval_count"))
        if counted is None or counted < 1 or counted >= window:
            # "Not established": no count, no count worth a room (§20 R13 keeps a room above zero),
            # or a prompt that came back whole, which says the window was under-stated.
            return None
        return counted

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

    def measure(self, model: str, ask: SyntheticAsk) -> Measurement:
        """Run one synthetic check and report what the daemon says it did, plus PPMA's own clock.

        The timing is a wall clock around the whole call, so a first call includes loading the
        weights off disk — the number the owner actually waits for. It is recorded as a latency
        observation, never converted into a pass: a slow answer still proves the model can answer,
        and a blank one proves it cannot. Whether the answer satisfies the check is not decided
        here, which is why a blank answer comes back as empty text rather than an exception.
        """
        if not model.strip():
            raise ValueError("a model tag cannot be blank")
        body: dict[str, object] = {
            "model": model,
            "prompt": ask.prompt,
            "stream": False,
            # A reasoning model left to deliberate spends the whole budget thinking and returns
            # nothing usable with done_reason "length". Measured on qwen3:8b — the one candidate
            # this build pins — where the same 16-token request answered "" without this flag and
            # "ready" with it. The question is whether the model can answer, so it is asked to.
            "think": False,
            "options": {"num_predict": ask.max_tokens},
        }
        if ask.json_object:
            # The typed questions the Core sends are JSON, so the check asks for JSON the way the
            # runtime can actually enforce it rather than by hoping the prompt is obeyed.
            body["format"] = "json"
        started = self._clock()
        answer = self._json("POST", "/api/generate", body)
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
        return Measurement(
            text=text if isinstance(text, str) else "",
            seconds=max(elapsed, 0.0),
            prompt_tokens=_count(answer.get("prompt_eval_count")),
            output_tokens=_count(answer.get("eval_count")),
            load_seconds=_seconds(answer.get("load_duration")),
            stopped_at_token_cap=_cut_short(answer.get("done_reason")),
        )

    def remove(self, model: str) -> None:
        """Delete one model from the daemon's store; the caller has already checked ownership.

        This is the one route that answers with no body at all, so success is the status alone:
        requiring JSON here would report every successful deletion as a failure. A refusal still
        carries its reason (``model 'x' not found``), and a delete that did not happen must never
        look like one that did, because the record then says the space was freed (§8.2, D15).
        """
        connection, response = self._open("DELETE", "/api/delete", _dump({"model": model}))
        try:
            raw = response.read(MAX_BODY_BYTES)
        finally:
            response.close()
            connection.close()
        if response.status != 200:
            raise LocalRuntimeError(
                f"the local runtime answered HTTP {response.status}{_because(raw)}", transient=True
            )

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
            # Read *with* the bound, not past it (#2023): a daemon that never emits a newline would
            # otherwise have its whole line allocated before the length check could refuse it, so
            # the capped-line claim held for well-formed streams only.
            line = response.readline(MAX_LINE_BYTES + 1)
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
            # The body is read even on a refusal: a daemon that answers 500 says why in the body,
            # and "answered HTTP 500" alone would send the owner looking at the wrong thing. It is
            # bounded and quoted, never forwarded whole.
            raw = response.read(MAX_BODY_BYTES)
        finally:
            response.close()
            connection.close()
        if response.status != 200:
            raise LocalRuntimeError(
                f"the local runtime answered HTTP {response.status}{_because(raw)}", transient=True
            )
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
            # and it is worth another try: nothing about the request was wrong. It is also the one
            # failure that is about the *connection*, which is how a killed model process looks to
            # a caller mid-benchmark — kept apart from a daemon that answered and said no.
            connection.close()
            raise LocalRuntimeError(
                f"the local runtime is not reachable: {exc.__class__.__name__}",
                transient=True,
                unreachable=True,
            ) from None


def _dump(body: dict[str, object]) -> bytes:
    return json.dumps(body).encode("utf-8")


_PROBE_PROSE = (
    "The owner asked for a summary of the term: the work that is still open, the material already "
    "read, and what should come next.\n"
)
"""The prose the room probe repeats: plain running text, which is the shape charged closest to the
eight characters a token the probe is sized at (§20 R13). Nothing about the owner's own work."""


def _too_much_for(window: int) -> str:
    """A prose prompt larger than ``window``, whole lines, sized by ``ROOM_PROBE_CHARS_PER_TOKEN``.

    Whole lines so the probe's ratio stays the ratio it was measured at: a prompt cut mid-sentence
    would spend its last tokens on a fragment no tokenizer counts the way it counts prose.
    """
    wanted = window * ROOM_PROBE_CHARS_PER_TOKEN
    return _PROBE_PROSE * (-(-wanted // len(_PROBE_PROSE)))


def _count(value: object) -> int | None:
    """A count the daemon reported, or ``None`` when it did not give a usable one."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _seconds(value: object) -> float | None:
    """A duration the daemon reported in nanoseconds, as seconds; ``None`` when it did not."""
    nanos = _count(value)
    return None if nanos is None else nanos / 1_000_000_000


def _cut_short(reason: object) -> bool | None:
    """Whether the daemon says the answer stopped at the cap; ``None`` when it is silent."""
    if not isinstance(reason, str) or not reason.strip():
        return None
    return reason.strip() == "length"


def _because(raw: bytes) -> str:
    """A refusal's own explanation, quoted in one bounded line, or nothing when there is none."""
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return ""
    reason = decoded.get("error") if isinstance(decoded, dict) else None
    if not isinstance(reason, str) or not reason.strip():
        return ""
    return f": {' '.join(reason.split())[:REFUSAL_CHARS]}"
