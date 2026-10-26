"""What a JiuwenSwarm deployment did with its tools, read from one reply (#807).

The attestation is the owner's claim that tools are disabled or read-only. This module measures
the claim instead of repeating it: a bounded tool bait is sent (up to three times, because the
model decides whether to call a tool at all), and the gateway's own reply is classified by the
tool events it rendered into the response artifact — ``[tool_call] name`` appended by the pinned
gateway for a tool call, ``[tool_result:name] …`` for its result, and ``[PERMISSION_DENIED] Denied
by rule: tools.<name>`` when the deployment's permission rules refused it. A refused call still
produces a ``[tool_result:name]`` part, carrying the denial text.

A *refused* reply is evidence that this deployment refused that tool call. It is not proof for a
different prompt or another deployment, so the owner attestation stays and the parser still drops
every tool trace from an answer.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from ppma.hyper_agent.ports.errors import PermanentInferenceError

ToolAttempt = Literal["refused", "not_refused", "none"]
"""``refused`` — every tool event was a permission denial; ``not_refused`` — a tool call or a
non-denied result was rendered, so the deployment did not refuse it; ``none`` — no tool event at
all, which proves nothing either way."""

_DENIED = "[PERMISSION_DENIED] "
_CALL = "[tool_call] "
_RESULT = "[tool_result"


def tool_attempt(response: object) -> ToolAttempt:
    """Classify one gateway reply by the tool events it carries; raise on an unusable reply.

    The scan covers every artifact part, not only the answer, so a deployment cannot hide an
    executed tool by moving it out of the ``response`` artifact. Anything unclassifiable — a
    non-text part, a malformed artifact, a background error — raises instead of being read as
    ``none``, and a tool call with no outcome at all is ``not_refused``: only a denial is evidence.
    """
    if not isinstance(response, Mapping):
        raise PermanentInferenceError("A2A tool check: reply is not an object")
    if "error" in response:
        raise PermanentInferenceError("A2A tool check: the gateway returned an error")
    result = response.get("result")
    if not isinstance(result, Mapping):
        raise PermanentInferenceError("A2A tool check: reply has no result")
    task = result.get("task", result)
    if not isinstance(task, Mapping):
        raise PermanentInferenceError("A2A tool check: result is not a task")
    artifacts = task.get("artifacts")
    if artifacts is None:
        return "none"
    if not isinstance(artifacts, list):
        raise PermanentInferenceError("A2A tool check: malformed artifacts")
    called = False
    denied = False
    unrefused_result = False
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
                called = True
            elif text.startswith(_RESULT):
                if _DENIED in text:
                    denied = True
                else:
                    unrefused_result = True
            elif text.startswith(_DENIED):
                denied = True
    if not called and not denied and not unrefused_result:
        return "none"
    if unrefused_result or (called and not denied):
        # A call with no outcome is not a refusal, and a non-denied result is the opposite.
        return "not_refused"
    return "refused"
