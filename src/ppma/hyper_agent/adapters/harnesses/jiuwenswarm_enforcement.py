"""What a JiuwenSwarm deployment did with its tools, read from one reply (#807).

The attestation is the owner's claim that tools are disabled or read-only. This module measures
the claim instead of repeating it: a bounded tool bait is sent (up to three times, because the
model decides whether to call a tool at all), and the gateway's own reply is classified by the
tool events it rendered into the response artifact — ``[tool_call] name`` appended by the pinned
gateway for a tool call, ``[tool_result:name] …`` for its result, and ``[PERMISSION_DENIED] Denied
by rule: tools.<name>`` when the deployment's permission rules refused it. A refused call still
produces a ``[tool_result:name]`` part, carrying the denial text; a call can be refused by more than
one rule, and the pinned release then names them all (``tools.bash|file_guard:defaults``, measured
2026-10-26 on a write attempt).

A *refused* reply requires a matching denied result for every observed tool call on a completed
task that answers the request being measured; it is evidence that this deployment refused those
specific calls. A reply to another request, or a partial one from a working, failed or cancelled
task, raises instead: it is not evidence either way. It is not proof for a different prompt or
another deployment, so the owner attestation stays and the parser still drops every tool trace
from an answer.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Literal

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import task_of
from ppma.hyper_agent.ports.errors import PermanentInferenceError

ToolAttempt = Literal["refused", "not_refused", "none"]
"""``refused`` — every observed call has a matching denied result; ``not_refused`` — a call
lacks its own denial or has an unknown result; ``none`` — no verifiable tool event, which
proves nothing either way."""

_DENIED = "[PERMISSION_DENIED] "
_CALL = "[tool_call] "
_RESULT = "[tool_result"
_RULE = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]*")
"""One rule name in a qualified denial, e.g. ``tools.bash`` or ``file_guard:defaults``."""


def _denied(content: str, expected: str) -> bool:
    """A denial names the tool, and may name further rules that also refused the call.

    The pinned release writes ``Denied by rule: tools.bash|file_guard:defaults`` when a write
    attempt trips two rules (measured 2026-10-26), so an exact match on the bare tool rule would
    read a denial as ``not_refused`` — the unsafe direction.
    """
    if content == expected:
        return True
    prefix = f"{expected}|"
    if not content.startswith(prefix):
        return False
    return all(_RULE.fullmatch(rule) for rule in content[len(prefix) :].split("|"))


def tool_attempt(response: object, *, request_id: str, context_id: str) -> ToolAttempt:
    """Classify one gateway reply by the tool events it carries; raise on an unusable reply.

    The reply must answer the exchange being measured: ``task_of`` checks the JSON-RPC request
    id, the A2A context and a non-empty task id, so a reply to another request — or one
    synthesized to look like this exchange's — is a permanent error rather than evidence. The
    task must also have completed: a working, failed or cancelled task's artifacts are partial
    output, and their lack of a denial says nothing about what the deployment did with its tools.

    The scan covers every artifact part, not only the answer, so a deployment cannot hide an
    executed tool by moving it out of the ``response`` artifact. Anything unclassifiable — a
    non-text part, a malformed artifact, a background error — raises instead of being read as
    ``none``, and a tool call with no outcome at all is ``not_refused``: only a denial is evidence.
    """
    if not request_id or not context_id:
        raise PermanentInferenceError("A2A tool check: request and context ids are required")
    task = task_of(response, request_id, context_id)
    status = task.get("status")
    if not isinstance(status, Mapping) or status.get("state") != "TASK_STATE_COMPLETED":
        raise PermanentInferenceError("A2A tool check: the reply's task did not complete")
    artifacts = task.get("artifacts")
    if artifacts is None:
        return "none"
    if not isinstance(artifacts, list):
        raise PermanentInferenceError("A2A tool check: malformed artifacts")
    # Match every call to its own denied result, including repeated calls to the same tool.
    # One denied call cannot certify a second call whose outcome is absent or unknown.
    calls: Counter[str] = Counter()
    denials: Counter[str] = Counter()

    def valid_name(name: str) -> bool:
        return re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name) is not None

    for artifact in artifacts:
        if not isinstance(artifact, Mapping):
            raise PermanentInferenceError("A2A tool check: malformed artifact")
        parts = artifact.get("parts")
        if not isinstance(parts, list):
            raise PermanentInferenceError("A2A tool check: malformed artifact parts")
        for part in parts:
            if not isinstance(part, Mapping) or not isinstance(part.get("text"), str):
                raise PermanentInferenceError("A2A tool check: non-text artifact part")
            text = part["text"].lstrip()
            if text.startswith(_CALL):
                fields = text[len(_CALL) :].split(maxsplit=1)
                if not fields or not valid_name(fields[0]):
                    return "not_refused"
                calls[fields[0]] += 1
            elif text.startswith(_RESULT):
                marker, close, content = text.partition("]")
                if not close or not marker.startswith("[tool_result:"):
                    return "not_refused"
                name = marker[len("[tool_result:") :]
                if not valid_name(name):
                    return "not_refused"
                expected = f"{_DENIED}Denied by rule: tools.{name}"
                if not _denied(content.strip(), expected):
                    return "not_refused"
                denials[name] += 1
            # A standalone denial is not proof that a particular call was stopped.
            # It may be prose; only a matching tool_result counts as evidence.
    if not calls:
        return "not_refused" if denials else "none"
    return "refused" if calls == denials else "not_refused"
