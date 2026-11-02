"""Run a trusted, bounded E2E lane and emit a machine-verifiable receipt (#988).

This is deliberately a coordinator around existing targets, not another test harness.  It runs
only from the trusted-main manual workflow.  Unsupported or unsafe routes produce BLOCKED (or
NOT_RUN when live spending was not confirmed), never a convenient green substitute.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import nullcontext, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, cast

SCHEMA = "ppma-e2e-evidence-v1"
RESULTS = {"PASS", "FAIL", "BLOCKED", "NOT_RUN", "STALE"}
ROUTES = (
    "offline-check",
    "synthetic-soak",
    "live-suite",
    "health-live-smoke",
    "windows-native",
    "gui-windows",
)
LIVE_CONFIRMATION = "RUN_BOUNDED_SYNTHETIC_SOAK"
KILL_SIGNAL = getattr(signal, "SIGKILL", signal.SIGTERM)
SAFE_VALUE = re.compile(r"[A-Za-z0-9._:/+@-]{1,160}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
MAX_LOG_BYTES = 250_000
INPUT_ROOTS = ("src", "contracts/src", "bridge/src", "connectors", "tests/soak")
INPUT_FILES = (
    ".python-version",
    "Makefile",
    "pyproject.toml",
    "uv.lock",
    ".github/workflows/e2e-evidence.yml",
    "scripts/ci_e2e_evidence.py",
)
_GENERATED_PARTS = frozenset(
    {"__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".venv", "node_modules"}
)
_GENERATED_SUFFIXES = (".pyc", ".pyo")
"""Local build artefacts are not source inputs: hashing them would make the same commit digest
differently between the fresh tarball and a warmed checkout (#988 F32)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def _digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def source_digest(root: Path) -> tuple[str | None, list[str]]:
    """Digest every relevant source/test/config input, reporting missing required inputs."""
    files: list[Path] = []
    missing = [name for name in INPUT_FILES if not (root / name).is_file()]
    files.extend(root / name for name in INPUT_FILES if (root / name).is_file())
    for name in INPUT_ROOTS:
        base = root / name
        if not base.is_dir():
            missing.append(name)
            continue
        files.extend(
            path
            for path in base.rglob("*")
            if path.is_file()
            and path.suffix not in _GENERATED_SUFFIXES
            and not _GENERATED_PARTS.intersection(path.relative_to(root).parts)
        )
    if missing:
        return None, sorted(set(missing))
    entries = [
        [path.relative_to(root).as_posix(), _digest_file(path)]
        for path in sorted(set(files), key=lambda item: item.as_posix())
    ]
    return _digest_bytes(_canonical(entries)), []


def gateway_problem(base_url: str, *, api_key: str | None, probe: bool = True) -> str | None:
    """Refuse ambiguous/insecure gateways; optionally prove reachability without leaking URLs."""
    try:
        parsed = urllib.parse.urlsplit(base_url)
    except ValueError:
        return "model gateway URL is invalid"
    local = (parsed.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return "model gateway URL must not contain credentials, query, or fragment"
    if parsed.scheme not in ({"http", "https"} if local else {"https"}):
        return (
            "remote model gateway must use HTTPS; HTTP is allowed only for an executor-local relay"
        )
    if not parsed.hostname:
        return "model gateway URL has no host"
    if not local and not api_key:
        return "remote model gateway credentials are unavailable on the executor"
    if not probe:
        return None
    endpoint = urllib.parse.urljoin(base_url.rstrip("/") + "/", "models")
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(endpoint, headers=headers)
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(request, timeout=15) as response:
            if not 200 <= response.status < 300:
                return f"model gateway probe returned HTTP {response.status}"
            response.read(1)
    except urllib.error.HTTPError as exc:
        return f"model gateway probe returned HTTP {exc.code}"
    except (OSError, urllib.error.URLError, TimeoutError, http.client.HTTPException) as exc:
        # A malformed gateway reply (``BadStatusLine``, ``IncompleteRead``) is an
        # ``HTTPException``, not an ``OSError``; it must become BLOCKED, not a traceback (#988 F33).
        return f"model gateway probe failed ({type(exc).__name__})"
    return None


def platform_name(runner_os: str) -> str:
    """GitHub's ``runner.os`` in the vocabulary the release matrix compares exactly.

    GitHub spells the runner's platform ``Linux``/``macOS``/``Windows``; the matrix manifest and
    the executor's own capability probe spell it ``linux``/``macos``/``windows``. A receipt that
    kept the raw value was refused by ``_receipt_status`` with ``'Linux' is not 'linux'``, so no
    real receipt could ever prove a row (#1288).
    """
    return runner_os.strip().casefold()


def route_problem(route: str, runner_os: str) -> str | None:
    if route == "live-suite":
        return "make live has no proven aggregate suite-wide model-call budget yet"
    if route == "health-live-smoke":
        return "ppma-health-suite source, dependency ref, and dedicated runner are not configured"
    if route in {"offline-check", "synthetic-soak"} and platform_name(runner_os) != "linux":
        return "routed evidence currently requires Linux process-group isolation"
    if route in {"windows-native", "gui-windows"} and platform_name(runner_os) != "windows":
        return "a real native Windows runner with issue-specific assertions is required"
    if route in {"windows-native", "gui-windows"}:
        return "the native Windows assertion set is not registered for this issue"
    return None


_TUPLE_PAIR = re.compile(
    # ``('Authorization', 'Bearer ...')``: a header or credential printed as a tuple/list item,
    # with no ``:``/``=`` between the key and its value (#988 F31).
    r"""(?i)(?P<open>[\(\[]\s*)(?P<quote>["'])(?P<key>[A-Za-z0-9_.-]{1,96})(?P=quote)"""
    r"""\s*,\s*(?P<value_quote>["'])(?P<value>(?:[^\\\n]|\\.)*?)(?P=value_quote)"""
)
_BEARER = re.compile(r"(?i)(?P<prefix>\bbearer\s+)(?P<token>[A-Za-z0-9._~+/=-]{8,})")


def _redacted_tuple(match: re.Match[str]) -> str:
    """Redact the second element of a tuple/list pair whose key names a credential."""
    if not _sensitive_key(match.group("key")):
        return match.group(0)
    quote = match.group("quote")
    value_quote = match.group("value_quote")
    return (
        f"{match.group('open')}{quote}{match.group('key')}{quote}, "
        f"{value_quote}[REDACTED]{value_quote}"
    )


def redact(text: str) -> str:
    """Bound and redact a log before it may leave the executor."""
    # A private-key block's body lines carry no key of their own, so the pair passes cannot see
    # them; the block is redacted whole, and to the end of the text when its END marker is missing
    # (#988 F35).
    text = _PEM_BLOCK.sub("[REDACTED]", text)
    text = re.sub(
        r"""(?im)((?:\\*["']?)authorization(?:\\*["']?)\s*[:=]\s*).*$""",
        r"\1[REDACTED]",
        text,
    )
    # A sensitive key's value runs to the end of its line: an unquoted value with spaces or a
    # malformed quote must not publish its tail.  This pass also sees every pair before an earlier
    # non-sensitive greedy value can swallow it (#988 F34, F35).
    text = _redact_sensitive_rest(text)
    text = _TUPLE_PAIR.sub(_redacted_tuple, text)
    text = _redact_pairs(text, _MAX_REDACTION_DEPTH)
    # An ``Authorization`` header printed as a tuple or a bare ``Bearer`` token has no ``:``/``=``
    # for the pair passes to anchor on (#988 F31).
    text = _BEARER.sub(r"\g<prefix>[REDACTED]", text)
    # Any scheme's userinfo, not only http(s): ``postgres://user:pass@host`` leaks the password.
    text = re.sub(r"(?i)([a-z][a-z0-9+.-]{0,30}://)[^/\s@]+@", r"\1[REDACTED]@", text)
    return text[-200_000:]


_KEY_PAIR_START = (
    r"""(?i)(?<![A-Za-z0-9_.-])(?P<quote>\\*["']?)(?P<key>[A-Za-z0-9_.-]{1,96})(?P=quote)"""
    r"""\\?\s*(?P<sep>[:=])(?!//)\s*"""
)
"""A ``key: value`` / ``key=value`` pair whose key starts a token. Bounded and anchored on the
token start so a long credential-free line cannot backtrack quadratically (#988 F18). The
leading backslash run (captured and backreferenced, so both sides match) lets it find a pair
inside a serialized document: ``{"Authorization": ...}``, one level of escaping
(``{\\"Authorization\\": ...}``) and a repr of that (``{\\\\"Authorization\\\\": ...}``)
(#988 F27, F28)."""

_QUOTED_VALUE = re.compile(
    # ``\\.`` consumes an escaped character pair, including an escaped quote
    # (``{"env": "API_KEY=\"sk-...\""}``), and no newline is crossed: a quote that opens on one
    # line never pairs with one on another.  Because a backslash pair is one unit, a closing quote
    # is accepted only after an even backslash run, so a value ending in an escaped backslash still
    # closes (#988 F29).  The value is greedy, so among the line's quotes the last one that ends a
    # token wins: an escaped quote inside a serialized or repr'd value is followed by more payload
    # (``\\"api_key\\":``) or closes a nested object (``\\"}"``), while the value's own close ends
    # the token or the line.  A later pair on the same line is then redacted while the
    # non-sensitive value is searched, and that search must re-include this closing quote or the
    # later pair has none left (#988 F28, F29, F34).
    _KEY_PAIR_START
    + r"""(?P<value_quote>\\*["'])(?P<value>(?:[^\\\n]|\\.)*)"""
    + r"""(?P=value_quote)(?=[\s,;)\]}&#'"/\\|]|\Z)"""
)

_PLAIN_VALUE = re.compile(
    # ``(?!\[REDACTED\])``: the plain pass sees the quoted pass's own output, and must not
    # re-redact the placeholder (which would leave a stray ``]`` behind it).
    _KEY_PAIR_START + r"""(?!\[REDACTED\])(?P<value>(?:\\.|[^\s"',}\]&])+)"""
)

_PAIR_START = re.compile(_KEY_PAIR_START)
"""The pair prefix alone, for passes that rewrite the rest of the line themselves."""

_PEM_BLOCK = re.compile(r"(?is)-----BEGIN [A-Z0-9 ]+-----.*?(?:-----END [A-Z0-9 ]+-----|\Z)")
"""A private-key block; its body carries no key, so it must be redacted from its markers."""


def _redact_sensitive_rest(text: str) -> str:
    """Redact a sensitive key's value to the end of its line.

    ``DB_PASSWORD=correct horse battery staple`` has no quote or delimiter after its first word,
    so the token passes would publish the rest; for a credential, dropping the rest of the line is
    the safe direction.  Running before the pair passes also means a later credential is redacted
    even when an earlier non-sensitive value is greedy over the same line (#988 F34, F35).
    """
    if not text:
        return text
    parts: list[str] = []
    last = 0
    for match in _PAIR_START.finditer(text):
        if match.start() < last or not _sensitive_key(match.group("key")):
            continue
        # Bound at the separator, not at the match end: the pair prefix's trailing ``\s*`` may
        # already be on the next line, and searching from there would drop that whole line too
        # (#988 F36).  When only whitespace follows the separator, the value may start on the
        # next line; that line is redacted too, while a blank line separates the pair from
        # unrelated output and ends it (#988 F37).
        sep_end = match.end("sep")
        newline = text.find("\n", sep_end)
        stop = len(text) if newline < 0 else newline
        if not text[sep_end:stop].strip() and stop < len(text):
            next_newline = text.find("\n", stop + 1)
            next_stop = len(text) if next_newline < 0 else next_newline
            if text[stop + 1 : next_stop].strip():
                stop = next_stop
        parts.append(text[last : match.start()])
        quote = match.group("quote")
        parts.append(f"{quote}{match.group('key')}{quote}{match.group('sep')} [REDACTED]")
        last = stop
    parts.append(text[last:])
    return "".join(parts)


_MAX_REDACTION_DEPTH = 3
"""How far into an ordinary key's value the redaction looks: ``env='X={"auth": "..."}'`` is two.
Deeper nesting is left as it is rather than recursing without a bound (#988 F26)."""


def _redact_pairs(text: str, depth: int) -> str:
    """Both pair passes; a non-sensitive key's value is searched in turn, innermost first.

    ``re.sub`` never rescans what a match consumed, so a credential nested in an ordinary key's
    value (``env=OPENAI_API_KEY=...``, ``url=...?token=...``, ``detail='password="..."'``) would be
    swallowed by the outer match. The callback redacts the value it matched (#988 F24, F26).
    """
    if depth <= 0:
        return text

    def pair(match: re.Match[str]) -> str:
        return _redacted_pair(match, depth)

    return _PLAIN_VALUE.sub(pair, _QUOTED_VALUE.sub(pair, text))


def _redacted_pair(match: re.Match[str], depth: int) -> str:
    """Redact the value only when the key names a credential; else look inside that value."""
    key = match.group("key")
    if _sensitive_key(key):
        quote = match.group("quote")
        return f"{quote}{key}{quote}{match.group('sep')} [REDACTED]"
    value = match.group("value")
    whole = match.group(0)
    offset = match.start("value") - match.start()
    # Keep the match's closing quote inside the searched text: a greedy value runs past a later
    # pair on the same line, and that pair can only be recognized with the quote that ends it
    # (#988 F34).
    tail = whole[offset + len(value) :]
    inner = _redact_pairs(value + tail, depth - 1)
    if inner == value + tail:
        return whole
    return whole[:offset] + inner


def _redact_json(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_redact_json(item) for item in value]
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _sensitive_key(str(key)) else _redact_json(item)
            for key, item in value.items()
        }
    return value


_SENSITIVE_WORDS = frozenset(
    {
        "auth",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "key",
        "pass",
        "passphrase",
        "passwd",
        "password",
        "pwd",
        "secret",
        "token",
    }
)
"""Words that make a structured key a credential (#988 F18, F30). Matched as whole words: a
``tokenizer`` or a ``keyboard`` entry is not a credential, but ``token_value`` and ``auth_header``
are once the qualifier below is removed."""

_SENSITIVE_SUFFIXES = frozenset(
    {"pass", "passphrase", "passwd", "password", "pwd", "secret", "token"}
)
"""A run-together key such as ``PGPASSWORD`` or ``clientsecret`` names a credential too (#988 F30).
Only the pass-family and secret/token are suffix-matched: ``monkey``, ``keyboard`` and ``tokenizer``
stay readable, which a suffix rule for ``key`` or a prefix rule for ``token`` would break."""

_QUALIFIERS = frozenset({"alias", "hash", "header", "id", "name", "value"})
"""A trailing qualifier that names the *form* of a credential, not its kind. ``_id`` is included
so ``AWS_ACCESS_KEY_ID``/``accessKeyId`` is recognised by its ``key`` word (#988 F30)."""


def _sensitive_word(word: str) -> bool:
    if word in _SENSITIVE_WORDS:
        return True
    if word.endswith("s") and word[:-1] in _SENSITIVE_WORDS:  # ``secrets``, ``tokens``
        return True
    return any(word.endswith(suffix) for suffix in _SENSITIVE_SUFFIXES)


def _sensitive_key(value: str) -> bool:
    normalized = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value)
    words = re.sub(r"[^A-Za-z0-9]+", "_", normalized).strip("_").lower().split("_")
    if not words:
        return False
    while len(words) > 1 and words[-1] in _QUALIFIERS:
        words.pop()
    last = words[-1]
    if last.endswith("s") and last[:-1] in _SENSITIVE_WORDS:  # ``secrets``, ``tokens``
        last = last[:-1]
    return "".join(words) in {"apikey", "credentials"} or _sensitive_word(last)


def _drain_tail(
    stream: BinaryIO,
    tail: bytearray,
    errors: list[str],
    lock: threading.Lock | None = None,
) -> None:
    """Continuously drain output while retaining only a bounded byte tail.

    ``lock`` guards ``tail`` for a caller that gives up on this thread and reads the tail anyway
    (the stream never reached EOF after the process was killed); an unguarded ``extend`` would
    race that read and a ``decode()`` on the buffer could even make the resize raise
    ``BufferError`` here (#988 F25). Without a lock only this thread touches the tail.
    """
    dropping_partial_line = False
    guard = lock if lock is not None else nullcontext()
    try:
        for block in iter(lambda: stream.read(64 * 1024), b""):
            if dropping_partial_line:
                newline = block.find(b"\n")
                if newline < 0:
                    continue
                block = block[newline + 1 :]
                dropping_partial_line = False
            with guard:
                tail.extend(block)
                if len(tail) > MAX_LOG_BYTES:
                    del tail[: len(tail) - MAX_LOG_BYTES]
                    newline = tail.find(b"\n")
                    if newline < 0:
                        tail.clear()
                        dropping_partial_line = True
                    else:
                        del tail[: newline + 1]
    except OSError as exc:
        errors.append(f"test output could not be drained ({type(exc).__name__})")
    finally:
        with suppress(OSError):
            stream.close()


def _new_soak_reports(artifact: Path, before: set[Path]) -> list[Path]:
    return sorted(
        path
        for path in set(artifact.glob("soak-*.json")) - before
        if not path.name.endswith((".cassette.json", ".partial", ".redacted.json"))
    )


def _soak_assertions(
    report: Any, *, sha: str, max_calls: int
) -> tuple[list[dict[str, Any]], list[str]]:
    problems: list[str] = []
    if not isinstance(report, dict):
        return [], ["soak report is not an object"]
    item = cast(dict[str, Any], report)
    run = cast(dict[str, Any], item["run"]) if isinstance(item.get("run"), dict) else {}
    metrics = cast(dict[str, Any], item["metrics"]) if isinstance(item.get("metrics"), dict) else {}
    checks = cast(list[Any], item["checks"]) if isinstance(item.get("checks"), list) else []
    phases = cast(dict[str, Any], run["phases"]) if isinstance(run.get("phases"), dict) else {}
    from tests.soak.checks import CHECKS
    from tests.soak.driver import REQUIRED_PHASES

    expected = [check.__name__ for check in CHECKS]
    names: list[str] = []
    malformed_checks = False
    for check in checks:
        if not isinstance(check, dict) or not isinstance(check.get("name"), str):
            malformed_checks = True
            continue
        names.append(check["name"])
    if malformed_checks:
        problems.append("soak report contains malformed check entries")
    if len(names) != len(set(names)):
        problems.append("soak report contains duplicate check IDs")
    if set(names) != set(expected):
        problems.append("soak report has an incomplete or unknown check set")
    if set(phases) != set(REQUIRED_PHASES):
        problems.append("soak report has absent or unknown test phases")
    calls = metrics.get("model_calls")
    if not isinstance(calls, int) or isinstance(calls, bool) or not 0 < calls <= max_calls:
        problems.append("soak report has no positive model-call count within the global budget")
    if run.get("git_head") != sha:
        problems.append("soak report is not bound to the tested commit")
    if run.get("max_calls") != max_calls:
        problems.append("soak report does not match the authorized call budget")
    if run.get("inference") != "record":
        problems.append("soak report is not a real recorded run")
    assertions = [
        {
            "id": f"soak.{item.get('group')}.{item.get('name')}",
            "passed": item.get("ok") is True,
        }
        for item in checks
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    ]
    if item.get("passed") is not True or any(not assertion["passed"] for assertion in assertions):
        problems.append("one or more soak assertions failed")
    return assertions, problems


def verify_current(
    receipt: Any,
    *,
    sha: str,
    source: str,
    fingerprint: str,
    issue: int | None = None,
    route: str | None = None,
) -> str:
    """Return the current receipt verdict, making changed evidence inputs explicitly STALE.

    ``issue`` and ``route`` bind the receipt to the question being asked: a PASS for one issue's
    route is not evidence for another's at the same commit (#988 F19). They are optional so an
    unbound query still verifies the commit, source and fingerprint.
    """
    if not isinstance(receipt, dict) or receipt.get("schema") != SCHEMA:
        return "BLOCKED"
    result = receipt.get("result")
    if not isinstance(result, str) or result not in RESULTS:
        return "BLOCKED"
    if (
        receipt.get("tested_sha") != sha
        or receipt.get("source_digest") != source
        or receipt.get("acceptance_fingerprint") != fingerprint
        or (issue is not None and receipt.get("issue") != issue)
        or (route is not None and receipt.get("route") != route)
    ):
        return "STALE"
    return str(result)


_CAPABILITY_KEYS = ("schema", "platform", "session", "display", "method", "probed_at")
_CAPABILITY_LIMITS = {
    "schema": 64,
    "platform": 16,
    "session": 32,
    "display": 0,
    "method": 160,
    "probed_at": 64,
}


def _capabilities(path: Path | None) -> dict[str, Any] | None:
    """Project the executor's session probe onto its six bounded keys, or drop it entirely.

    The projection is the boundary: only a scalar of the documented shape and length survives, so
    a hand-written or oversized file cannot reach the receipt, and a probe that cannot be read or
    is incomplete leaves the key absent so the matrix refuses the row instead of trusting an
    unproven session (#1288, review F4).
    """
    if path is None:
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    projected: dict[str, Any] = {}
    for key in _CAPABILITY_KEYS:
        value = record.get(key)
        if key == "display":
            if isinstance(value, bool):
                projected[key] = value
        elif isinstance(value, str) and 0 < len(value) <= _CAPABILITY_LIMITS[key]:
            projected[key] = value
    return projected if len(projected) == len(_CAPABILITY_KEYS) else None


def _write_receipt(
    args: argparse.Namespace,
    *,
    result: str,
    reason: str,
    source: str | None,
    assertions: list[dict[str, Any]],
    report: Path | None,
    log: Path | None,
    exit_code: int | None,
) -> dict[str, Any]:
    artifact_files = [path for path in (report, log) if path is not None and path.is_file()]
    artifact_map = {path.name: _digest_file(path) for path in artifact_files}
    receipt = {
        "schema": SCHEMA,
        "issue": args.issue,
        "route": args.route,
        "result": result,
        "reason": reason,
        "tested_sha": args.sha,
        "acceptance_fingerprint": args.acceptance_fingerprint,
        "source_digest": source,
        "dependency_refs": {
            "python": (
                (args.root / ".python-version").read_text(encoding="utf-8").strip()
                if (args.root / ".python-version").is_file()
                else None
            )
        },
        "runner": {
            "name": args.runner_name,
            # The matrix compares this against a row's platform exactly, and the capability
            # probe beside it already says ``linux``; GitHub's ``Linux`` would prove nothing.
            "os": platform_name(args.runner_os),
            "arch": args.runner_arch,
            "environment": args.runner_environment,
            "expected_labels": ["self-hosted", "ppma-gate"],
        },
        "workflow_url": args.workflow_url,
        "budget": {
            "max_calls": args.max_calls if args.route == "synthetic-soak" else 0,
            "timeout_seconds": args.timeout_seconds,
            "retries": 0,
        },
        "exit_code": exit_code,
        "assertions": assertions,
        "check_digest": _digest_bytes(_canonical(assertions)),
        "artifact_files": artifact_map,
        "artifact_digest": _digest_bytes(_canonical(artifact_map)),
        "issue_acceptance_verified": False,
        # Captured before the routed run: the target writes into the artifact directory, so a file
        # read at the end could be the run's output rather than the executor's probe (review F3).
        "capabilities": args.capabilities,
        # ``timezone.utc``, not the ``datetime.UTC`` alias: this module also runs on the
        # executor's system python3 before the locked venv exists, which may be 3.10 (#988 F20).
        "created_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017
    }
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return receipt


def _terminate_process_group(process: subprocess.Popen[bytes], first_signal: int) -> None:
    """Reap the routed target and every child before evidence can be finalized."""
    if os.name == "posix":
        killpg = cast(Any, getattr(os, "killpg"))  # noqa: B009 - absent from Windows stubs
        with suppress(ProcessLookupError):
            killpg(process.pid, first_signal)
        if process.poll() is None:
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=10)
        # The session leader can exit while a descendant ignores the first signal.  Always
        # escalate against the process group; waiting only on Popen cannot detect that survivor.
        with suppress(ProcessLookupError):
            killpg(process.pid, KILL_SIGNAL)
        if process.poll() is None:
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=10)
        return
    if process.poll() is not None:
        return
    if first_signal == KILL_SIGNAL:
        process.kill()
    else:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _signal_process_group(process: subprocess.Popen[bytes], sent: int) -> None:
    """Signal without waiting; safe to call from the SIGTERM/SIGINT handler."""
    if os.name == "posix":
        killpg = cast(Any, getattr(os, "killpg"))  # noqa: B009 - absent from Windows stubs
        with suppress(ProcessLookupError):
            killpg(process.pid, sent)
    elif process.poll() is None:
        process.terminate()


def _run(args: argparse.Namespace) -> int:
    source, missing = source_digest(args.root)
    problem = args.blocked_reason or route_problem(args.route, args.runner_os)
    if missing:
        problem = f"trusted source is incomplete: {', '.join(missing)}"
    elif problem:
        pass
    elif shutil.which("uv") is None:
        problem = "uv is unavailable after bootstrap"
    elif os.name != "posix":
        problem = "routed evidence requires local POSIX process-group isolation"
    elif args.runner_environment != "self-hosted":
        problem = "live evidence requires the registered self-hosted executor"
    elif args.route == "synthetic-soak" and args.confirm != LIVE_CONFIRMATION:
        return _finish_without_run(
            args, "NOT_RUN", "live-model spending was not explicitly confirmed", source
        )
    elif args.route == "synthetic-soak":
        problem = gateway_problem(
            os.environ.get("PPMA_LLM_BASE_URL", ""),
            api_key=os.environ.get("PPMA_LLM_API_KEY"),
        )
    if problem:
        return _finish_without_run(args, "BLOCKED", problem, source)

    args.artifact.mkdir(parents=True, exist_ok=True)
    clean = args.artifact / "redacted.log"
    before = set(args.artifact.glob("soak-*.json"))
    if args.route == "offline-check":
        command = ["make", "check"]
    else:
        if not SAFE_VALUE.fullmatch(args.agent) or not SAFE_VALUE.fullmatch(args.model):
            return _finish_without_run(args, "BLOCKED", "agent or model name is unsafe", source)
        soak_args = (
            f"--agent {args.agent} --agent-model {args.model} --max-calls {args.max_calls} "
            f"--out {args.artifact}"
        )
        command = ["make", "soak", f"SOAK_ARGS={soak_args}"]
    env = dict(os.environ)
    env.update({"PPMA_TESTED_SHA": args.sha, "PPMA_LLM_MODEL": args.model})
    exit_code = 124
    timed_out = False
    tail = bytearray()
    tail_lock = threading.Lock()
    drain_errors: list[str] = []
    log_thread: threading.Thread | None = None
    process: subprocess.Popen[bytes] | None = None
    cancelled = False
    try:
        process = subprocess.Popen(
            command,
            cwd=args.root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        assert process.stdout is not None
        log_thread = threading.Thread(
            target=_drain_tail,
            args=(process.stdout, tail, drain_errors, tail_lock),
            name="e2e-evidence-log",
            daemon=True,
        )
        log_thread.start()
        watched_signals = (signal.SIGTERM, signal.SIGINT)
        previous_handlers = {item: signal.getsignal(item) for item in watched_signals}

        def cancel(signum: int, _frame: Any) -> None:
            nonlocal cancelled
            cancelled = True
            _signal_process_group(process, signal.SIGTERM)
            raise SystemExit(128 + signum)

        for item in watched_signals:
            signal.signal(item, cancel)
        try:
            try:
                exit_code = process.wait(timeout=args.timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                _terminate_process_group(process, KILL_SIGNAL)
        finally:
            if cancelled:
                _terminate_process_group(process, KILL_SIGNAL)
            for item, handler in previous_handlers.items():
                signal.signal(item, handler)
    except subprocess.TimeoutExpired:
        timed_out = True
    except OSError as exc:
        tail.extend(f"executor could not start command ({type(exc).__name__})\n".encode())
        exit_code = 127
    finally:
        if log_thread is not None:
            log_thread.join(timeout=15)
            if log_thread.is_alive():
                # Never close the stream from here: the drain thread holds the buffer lock while
                # blocked in ``read()``, so ``close()`` waits for that lock, and closing the raw
                # descriptor races a reused fd (#988 F21, F23). Record the failure and let the
                # daemon thread be abandoned; the receipt is written either way.
                drain_errors.append("test output stream did not close after process termination")
    # A copy under the lock: the abandoned drain thread may still extend the buffer (#988 F25),
    # and decoding outside the lock keeps the buffer from being pinned under that writer.
    with tail_lock:
        captured = bytes(tail)
    clean.write_text(redact(captured.decode("utf-8", errors="replace")), encoding="utf-8")

    assertions: list[dict[str, Any]] = []
    report_path: Path | None = None
    problems: list[str] = []
    problems.extend(drain_errors)
    if timed_out:
        problems.append("the bounded test timed out")
    if exit_code != 0:
        problems.append(f"the existing test target exited {exit_code}")
    if args.route == "offline-check":
        assertions = [{"id": "make-check", "passed": exit_code == 0 and not timed_out}]
    else:
        reports = _new_soak_reports(args.artifact, before)
        if len(reports) != 1:
            problems.append(f"expected exactly one new soak report, found {len(reports)}")
        else:
            raw_report_path = reports[0]
            try:
                report = json.loads(raw_report_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                problems.append("soak report is unreadable")
            else:
                assertions, report_problems = _soak_assertions(
                    report, sha=args.sha, max_calls=args.max_calls
                )
                problems.extend(report_problems)
                report_path = args.artifact / "soak-report.redacted.json"
                report_path.write_text(
                    json.dumps(_redact_json(report), indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
    result = "FAIL" if problems else "PASS"
    reason = "; ".join(dict.fromkeys(problems)) if problems else "all routed assertions passed"
    receipt = _write_receipt(
        args,
        result=result,
        reason=reason,
        source=source,
        assertions=assertions,
        report=report_path,
        log=clean,
        exit_code=exit_code,
    )
    print(f"{receipt['result']}: {receipt['reason']}")
    return 0 if result == "PASS" else 1


def _finish_without_run(
    args: argparse.Namespace, result: str, reason: str, source: str | None
) -> int:
    receipt = _write_receipt(
        args,
        result=result,
        reason=reason,
        source=source,
        assertions=[],
        report=None,
        log=None,
        exit_code=None,
    )
    print(f"{receipt['result']}: {receipt['reason']}")
    return 0 if result == "NOT_RUN" else 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--issue", type=int, required=True)
    parser.add_argument("--route", choices=ROUTES, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--acceptance-fingerprint", required=True)
    parser.add_argument("--workflow-url", required=True)
    parser.add_argument("--runner-name", required=True)
    parser.add_argument("--runner-os", required=True)
    parser.add_argument("--runner-arch", required=True)
    parser.add_argument("--runner-environment", required=True)
    parser.add_argument("--agent", default="openai")
    parser.add_argument("--model", default="")
    parser.add_argument("--max-calls", type=int, default=60)
    parser.add_argument("--timeout-seconds", type=int, default=9000)
    parser.add_argument("--confirm", default="")
    parser.add_argument("--blocked-reason", default="")
    # #1288: the executor's own session probe (``scripts/ci_capability_probe.py``), read into
    # memory before the routed run. It is optional here and absent on the single-file bootstrap
    # path, which only writes a blocked receipt; the release matrix refuses a row it cannot prove.
    parser.add_argument("--capabilities", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    args.root = args.root.resolve()
    args.artifact = args.artifact.resolve()
    args.receipt = args.receipt.resolve()
    args.sha = args.sha.lower()
    if SHA.fullmatch(args.sha) is None:
        raise SystemExit("--sha must be a full 40-character commit SHA")
    if re.fullmatch(r"[0-9a-f]{64}", args.acceptance_fingerprint) is None:
        raise SystemExit("--acceptance-fingerprint must be a 64-character lowercase hex digest")
    if args.issue < 1 or not 1 <= args.max_calls <= 60:
        raise SystemExit("--issue must be positive and --max-calls must be between 1 and 60")
    if not 60 <= args.timeout_seconds <= 10_800:
        raise SystemExit("--timeout-seconds must be between 60 and 10800")
    # Read before anything runs: the routed target writes into the artifact directory, so a probe
    # read at receipt time could be its output instead of the executor's own record (review F3).
    args.capabilities = _capabilities(args.capabilities)
    return _run(args)


if __name__ == "__main__":
    sys.exit(main())
