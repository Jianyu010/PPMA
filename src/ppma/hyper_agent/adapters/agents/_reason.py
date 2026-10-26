"""A CLI's own failure message, made safe to show the owner and to log (#1345).

Codex and opencode say why a turn failed (a usage limit, a timeout, a refused model) in their
JSON events. Without it a failing engine reads only as "Disconnected", and the owner cannot tell
a passing provider problem from a broken setup. The message is kept to one line of bounded
length, with anything shaped like a credential replaced, since provider errors may echo request
headers or URLs.
"""

from __future__ import annotations

import re

MAX_REASON_CHARS = 300
_MAX_SCANNED_CHARS = 4096

# A value, quoted or bare: a quoted value is redacted whole, quotes included.
_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s,;&"']+)"""

# Terminal escapes (CSI colours, OSC titles and links, other two-byte ESC forms) and control
# characters: a CLI writing to a terminal may colour its errors, and none of it is text (#1353).
_ESCAPES = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"  # OSC, to BEL or ST (or the end)
    r"|\x1b[@-Z\\-_]"  # other Fe escapes
    r"|[\x00-\x1f\x7f-\x9f]"  # C0, DEL and C1 controls (whitespace becomes a space)
)

_SECRETS = (
    # An Authorization header of any scheme (Bearer, Basic, token, Digest, …): the scheme
    # is kept, its value redacted (#1355). A bare value with no scheme is redacted too.
    re.compile(
        r"""(?i)(?P<keep>["']?[A-Za-z0-9_\-]{0,64}?authorization["']?\s*[:=]\s*"""
        r"""(?:[A-Za-z][A-Za-z0-9_\-]*\s+(?=[^\s,;&]))?)""" + _VALUE
    ),
    # A Bearer or Basic credential outside a header.
    re.compile(r"(?i)(?P<keep>\b(?:bearer|basic)\s+)" + _VALUE),
    # key=value / key: value / JSON "key": "value" pairs naming a credential: any *key,
    # *token, *secret name (key, api_key, access_key, x-api-key, GITHUB_TOKEN), so no word
    # boundary before it; the prefix is bounded so a long unbroken run cannot backtrack
    # quadratically.
    re.compile(
        r"""(?i)(?P<keep>["']?[A-Za-z0-9_\-]{0,64}?(?:key|token|secret|password|passwd)"""
        r"""["']?\s*[:=]\s*)""" + _VALUE
    ),
    # Provider key prefixes (OpenAI, Anthropic, GitHub, Slack) and long opaque tokens.
    re.compile(r"\b(?:sk|rk|pk|ghp|gho|ghs|xox[abpr])[-_][A-Za-z0-9_\-]{8,}"),
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),
)


def safe_reason(text: object) -> str | None:
    """``text`` as one redacted line of at most ``MAX_REASON_CHARS``; ``None`` when empty."""
    if not isinstance(text, str):
        return None
    # Only the start can be shown; the rest is never scanned (#1345 review F5).
    line = " ".join(_ESCAPES.sub(" ", text[:_MAX_SCANNED_CHARS]).split())
    for pattern in _SECRETS:
        line = pattern.sub(_redacted, line)
    if not line:
        return None
    if len(line) > MAX_REASON_CHARS:
        line = line[: MAX_REASON_CHARS - 1].rstrip() + "…"
    return line


def _redacted(match: re.Match[str]) -> str:
    """Keep a named credential's name (``token=``, ``Bearer``), never its value."""
    keep = match.groupdict().get("keep") or ""
    return f"{keep}[redacted]"


def event_reason(event: dict[str, object]) -> str | None:
    """The failure message of a CLI error event, wherever its CLI puts it.

    Codex: ``{"type": "error", "message": …}`` and ``{"type": "turn.failed", "error":
    {"message": …}}``; opencode: ``{"type": "error", "error": {"data": {"message": …}}}``.
    """
    error = event.get("error")
    candidates: list[object] = [event.get("message")]
    if isinstance(error, dict):
        data = error.get("data")
        candidates.append(error.get("message"))
        candidates.append(data.get("message") if isinstance(data, dict) else None)
    elif isinstance(error, str):
        candidates.append(error)
    for candidate in candidates:
        reason = safe_reason(candidate)
        if reason is not None:
            return reason
    return None


def stderr_reason(stderr: bytes) -> str | None:
    """The last non-empty line a CLI wrote to stderr, as a reason."""
    for raw in reversed(stderr.decode("utf-8", errors="replace").splitlines()):
        reason = safe_reason(raw)
        if reason is not None:
            return reason
    return None
