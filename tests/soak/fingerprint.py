"""Which model answered behind the configured name (#2097).

The baseline key and the night's evidence identify a model by the string the owner configured
(``SOAK_MODEL``, ``PPMA_LLM_MODEL``). A gateway can change the weights, the quantization, the
routing or the upstream behind that name between two nights without a commit: the next night then
compares against a baseline from a different model and calls the difference a regression.

So a live night records a *fingerprint* of the model that actually answered:

- the provider-reported ``model`` and any version field (``system_fingerprint`` …);
- the gateway's base URL with credentials, query and fragment removed, the agent's name and the
  shape of the usage block (which of input/output/cache the provider reports at all);
- three fixed prompts asked at temperature 0, stored as digests of the answer only;
- one ``model_fingerprint`` hash over the canonical JSON of all of it.

Nothing here stores a prompt or an answer: the probes are constants and their answers are
hashed. Two fingerprints compare only when both nights are ``verified`` (the provider named a
version) and the configured name did not change; anything less is ``NO_BASELINE``, never a
comparison and never a drift event. A provider without a version field yields ``unverified`` —
its metrics have no honest baseline either, because the weights may have moved silently.

Standard library only; the probe transport is injected, so the tests run offline.
"""

from __future__ import annotations

import hashlib
import json
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from typing import Any

FORMAT = 1

PROBES: tuple[tuple[str, str], ...] = (
    ("ack", "Reply with the single word: OK"),
    ("count", "Reply with the single word: 137"),
    ("echo", "Reply with the single word: PPMA"),
)
"""The fixed probes: three deterministic prompts whose answers are hashed, never stored."""

PROBE_BODY = {"temperature": 0, "max_tokens": 8}
"""Every probe asks the same way, so a change in the answer is a change in the model."""

VERSION_FIELDS = ("system_fingerprint", "model_version", "fingerprint")
"""Where a provider may name the build of the weights behind a model name."""

Transport = Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]]
"""One probe POST: URL, headers and chat-completions body in, the decoded JSON object out."""


def endpoint(url: str) -> str:
    """The gateway URL as an artifact may carry it: no credentials, query or fragment."""
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        return ""
    host = parsed.hostname or ""
    if not parsed.scheme or not host:
        return ""
    where = f"{host}:{port}" if port else host
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{where}{path}"


def usage_shape(usage: Any) -> dict[str, bool]:
    """Which usage fields the provider reports, as booleans: a gateway may drop some silently."""
    block: Mapping[str, Any] = usage if isinstance(usage, Mapping) else {}
    details = block.get("prompt_tokens_details")
    extra: Mapping[str, Any] = details if isinstance(details, Mapping) else {}
    return {
        "input": "prompt_tokens" in block,
        "output": "completion_tokens" in block,
        "cache_read": "cached_tokens" in extra,
        "cache_write": "cache_creation_input_tokens" in block
        or "prompt_cache_miss_tokens" in block,
    }


def _text(payload: Mapping[str, Any]) -> str | None:
    """The first choice's answer text, or ``None`` when the response has none."""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, Mapping):
        return None
    message = first.get("message")
    if not isinstance(message, Mapping):
        return None
    text = message.get("content")
    return text if isinstance(text, str) else None


def _version(payload: Mapping[str, Any]) -> dict[str, str] | None:
    """The provider's version field and its value, if it named one."""
    for field in VERSION_FIELDS:
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            return {"field": field, "value": value.strip()}
    return None


def _digest(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def observe(name: str, payload: Any) -> dict[str, Any]:
    """One probe's observation: a digest of the answer plus the provider's own labels."""
    if not isinstance(payload, Mapping):
        return {"probe": name, "error": "not an object"}
    text = _text(payload)
    if text is None:
        return {"probe": name, "error": "no answer"}
    model = payload.get("model")
    return {
        "probe": name,
        "digest": _digest(text),
        "model": model if isinstance(model, str) and model.strip() else None,
        "version": _version(payload),
        "usage_shape": usage_shape(payload.get("usage")),
    }


def failed(name: str, error: BaseException | str) -> dict[str, Any]:
    """A probe that did not get an answer. The failure's type is kept, never its text."""
    reason = error if isinstance(error, str) else type(error).__name__
    return {"probe": name, "error": reason[:80]}


def probe_gateway(
    *, base_url: str, model: str, api_key: str | None, transport: Transport
) -> list[dict[str, Any]]:
    """Ask the three probes once each; a failed probe is recorded, never raised."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    url = base_url.rstrip("/") + "/chat/completions"
    found: list[dict[str, Any]] = []
    for name, prompt in PROBES:
        body = {**PROBE_BODY, "model": model, "messages": [{"role": "user", "content": prompt}]}
        try:
            found.append(observe(name, transport(url, headers, body)))
        except Exception as exc:  # any transport failure is evidence, not a failed night
            found.append(failed(name, exc))
    return found


def canonical(document: Mapping[str, Any]) -> bytes:
    """The bytes the fingerprint hashes: the document without its own hash field."""
    body = {key: value for key, value in document.items() if key != "model_fingerprint"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def document(
    *,
    agent: str,
    model: str | None,
    base_url: str,
    observations: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """One night's fingerprint from its probes (and the failures among them).

    ``verified`` needs every probe to answer, every answer to name the same provider model and a
    version field; anything less is ``unverified``, and no answer at all is ``NO_DATA`` with no
    fingerprint: absent, not fabricated.
    """
    answered = [item for item in observations if "digest" in item]
    errors = [
        f"{item.get('probe')}: {item.get('error')}" for item in observations if "error" in item
    ]
    labels = {item.get("model") for item in answered}
    versions = {json.dumps(item.get("version"), sort_keys=True) for item in answered}
    reported = labels.pop() if len(labels) == 1 and answered else None
    version = None
    if len(versions) == 1 and answered:
        version = answered[0].get("version")
    shapes = [item.get("usage_shape") or {} for item in answered]
    state = "NO_DATA"
    if answered:
        complete = not errors and _full(answered)
        if complete and version is not None and reported is not None:
            state = "verified"
        else:
            state = "unverified"
    built: dict[str, Any] = {
        "format": FORMAT,
        "agent": agent,
        "model": model,
        "reported_model": reported if state == "verified" else None,
        "version": version,
        "base_url": endpoint(base_url),
        "usage_shape": shapes[0] if shapes else usage_shape(None),
        "probes": [{"probe": item["probe"], "digest": item["digest"]} for item in answered],
        "probe_errors": errors,
        "state": state,
        "model_fingerprint": None,
    }
    if state != "NO_DATA":
        built["model_fingerprint"] = hashlib.sha256(canonical(built)).hexdigest()
    return built


def _full(answered: Sequence[Mapping[str, Any]]) -> bool:
    """Every probe answered, and each answer carried the provider's own labels."""
    names = {item.get("probe") for item in answered}
    if names != {name for name, _ in PROBES}:
        return False
    return all(item.get("model") and item.get("version") for item in answered)


def _fingerprint_of(document: Any) -> str | None:
    if not isinstance(document, Mapping):
        return None
    found = document.get("model_fingerprint")
    return found if isinstance(found, str) and found else None


def comparison(previous: Any, current: Any) -> dict[str, Any]:
    """Whether this night's metrics may be compared with the previous night's at all.

    ``COMPARED`` needs both nights verified and the same fingerprint. A fingerprint missing from
    either night — never recorded, ``NO_DATA`` after a gateway error, or ``unverified`` because
    the provider names no version — is ``NO_BASELINE`` with the reason, never a drift event and
    never a comparison. The same configured name over two fingerprints is ``DRIFT``.
    """
    if not isinstance(current, Mapping) or current.get("state") == "NO_DATA":
        return {"state": "NO_BASELINE", "reason": "this night recorded no model fingerprint"}
    if not isinstance(previous, Mapping) or previous.get("state") == "NO_DATA":
        return {
            "state": "NO_BASELINE",
            "reason": "the previous night recorded no model fingerprint",
        }
    if previous.get("state") != "verified" or current.get("state") != "verified":
        return {
            "state": "NO_BASELINE",
            "reason": "the provider names no model version, so the weights cannot be told apart",
        }
    if previous.get("model") != current.get("model"):
        moved = f"{previous.get('model')} -> {current.get('model')}"
        return {"state": "NO_BASELINE", "reason": f"the configured model changed ({moved})"}
    old, new = _fingerprint_of(previous), _fingerprint_of(current)
    if old is None or new is None or old != new:
        return {
            "state": "DRIFT",
            "reason": f"model {current.get('model')} changed under the same name ({old} -> {new})",
            "event": drift_event(previous, current),
        }
    return {"state": "COMPARED", "reason": ""}


def drift_event(previous: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """The one drift event a (name, old -> new) pair earns, whichever night notices it."""
    return {
        "name": str(current.get("model")),
        "old": _fingerprint_of(previous),
        "new": _fingerprint_of(current),
        "from_version": previous.get("version"),
        "to_version": current.get("version"),
    }


def drift_title(event: Mapping[str, Any]) -> str:
    """The issue title, stable per (name, old -> new): one issue, not one per night."""
    return f"Model drift ({event.get('name')})"


def drift_key(event: Mapping[str, Any]) -> str:
    """What makes two nights' events the same event."""
    return f"{event.get('name')}|{event.get('old')}|{event.get('new')}"
