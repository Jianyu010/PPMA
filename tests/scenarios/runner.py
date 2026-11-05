"""Fail-closed, SHA-bound Weekly scenario execution (not release authorization).

Documented and unsupported cases cannot become green merely because pytest or
make check passed. Only explicitly reviewed executable entrypoints are run.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic_ns
from typing import Any
from urllib.parse import quote, quote_plus, unquote, urlsplit

from scripts.ci_scenario_select import applicable_rows, select
from tests.scenarios import case_checks, invariants
from tests.scenarios.child_usage import wait_with_child_usage
from tests.scenarios.observed_usage import observed_inference_usage
from tests.scenarios.schema import (
    BACKENDS,
    TIERS,
    Case,
    CoverageManifest,
    Scenario,
    ValidationProblem,
    load_coverage,
    load_impact,
    load_reservoir,
    validate_performance_pack,
)
from tests.scenarios.vote import evaluate_coverage

SHA = re.compile(r"[0-9a-f]{40}\Z")
LANE = re.compile(r"[a-z0-9][a-z0-9_./-]{0,79}\Z")
"""A receipt's lane: `<workflow>/<job>`, the one that asked for this selection (#2215).

The tier says which cases a lane selected; the lane says who selected them. Several lanes select
different tiers, and the Nightly's GUI rehearsal and the Weekly both select `weekly`, so a receipt
that names only its tier reads as the Weekly's own evidence. The field is a label, never an
authorization input: the run identity and the pins decide.
"""
LOCAL_LANE = "local"
"""Every run that is not a workflow job says so, rather than borrowing a tier's name."""
# Owner #1283 D8: every Weekly/Biweekly case has three independent attempts.
WEEKLY_REPEATS = 3
# A versioned root keeps current evidence out of artifact globs that still see
# the pre-isolation `cases/<scenario>/<case>` layout (#1286 F3).
EVIDENCE_LAYOUT = "v2"


def _new_run_id() -> str:
    """A fresh evidence root per invocation so a failed attempt never blocks a retry (#1286 F2)."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{os.getpid()}-{secrets.token_hex(4)}"


def _legacy_case_entries(out: Path) -> list[str]:
    """Entries directly under ``out/cases`` that precede the versioned layout."""
    cases = out / "cases"
    if not cases.is_dir():
        return []
    return sorted(entry.name for entry in cases.iterdir() if entry.name != EVIDENCE_LAYOUT)


def _capabilities() -> dict[str, Any]:
    """The session this run can actually prove (#1286 §13), never a claim from a label.

    The record is ``scripts/ci_capability_probe.py``'s own, so a scenario receipt and the
    release matrix read the same evidence: an interactive desktop needs an attached display,
    and every unconfirmed answer stays ``headless``. Probing here only records; whether a
    mismatch refuses the run is ``--verify-runner``'s decision.

    The probe is called while the receipt is being built, before the runner's own error
    boundary, so a probe that cannot run must still leave a JSON record: the fallback names
    no platform, which ``--verify-runner`` refuses. A probe failure is never a pass.
    """
    fallback = {
        "schema": 0,
        "platform": None,
        "session": "headless",
        "display": False,
        "method": "session probe unavailable",
        "probed_at": datetime.now(UTC).isoformat(),
    }
    try:
        from scripts.ci_capability_probe import capability

        record = capability()
    except Exception as exc:
        # Any probe failure proves nothing, so it becomes a refusal, never a pass.
        fallback["method"] = f"session probe failed ({type(exc).__name__})"
        return fallback
    if not isinstance(record, Mapping):
        fallback["method"] = "session probe returned no record"
        return fallback
    return dict(record)


def _runner_mismatch(platform: str, capabilities: Mapping[str, Any]) -> str | None:
    """Why this host may not stand in for the pinned platform, or ``None`` when it may."""
    probed = capabilities.get("platform")
    if probed is None:
        return "runner platform is unknown; no capability check can pass"
    if probed != platform:
        return f"runner platform {probed} does not match the pinned {platform}"
    return None


def _d9_attempt(
    scenario: Scenario, artifact_dir: Path, *, secrets: tuple[str, ...]
) -> tuple[dict[str, Any], invariants.Result | None]:
    """Run the D9 invariants over one attempt's evidence, or say why it cannot.

    The attempt directory is the spec §7.3 one the entrypoint writes under the runner's attempt
    root. Until an entrypoint writes all four files the attempt is ``NOT_VERIFIED``; an empty
    observation never passes every invariant by default (#1508 F2). A hard failure (past its
    report-only window) is returned so the caller fails the case: passing steps never outweigh a
    broken privacy/auth/causality invariant (D9; #1286).
    """
    try:
        seen = invariants.Observation.from_dir(artifact_dir, secrets=secrets)
        # ``hard_invariants`` is a scenario field (spec §4); a case carries none.
        declared = getattr(scenario, "hard_invariants", "default")
        names = list(declared) if isinstance(declared, list) else ["default"]
        results = invariants.check(seen, list(invariants.INVARIANTS))
        failure = invariants.case_fails(results)
    except invariants.MissingEvidence as exc:
        return {"state": "NOT_VERIFIED", "missing": list(exc.missing)}, None
    except Exception:  # any malformed evidence must fail closed, not abort the run
        # Parseable but wrong-shaped evidence (or an invariant that trips on it) is recorded,
        # never raised into the cadence run; the reason stays generic so no value is copied.
        return {"state": "NOT_VERIFIED", "reason": "unreadable attempt evidence"}, None
    # ``default`` is the twelve; a declared extra is only checkable when it is one of them. An
    # unverifiable declaration makes the attempt NOT_VERIFIED rather than silently narrower.
    extra = sorted(set(names) - {"default"} - set(invariants.INVARIANTS))
    receipt: dict[str, Any] = {"results": [result.render() for result in results]}
    if failure is not None:
        # Checked and failed is not verified: a run-level VERIFIED may never cover a leak.
        receipt["state"] = "FAILED"
        receipt["failed"] = failure.name
    elif extra:
        receipt.update(state="NOT_VERIFIED", unverified=extra)
    else:
        receipt["state"] = "VERIFIED"
    return receipt, failure


def _case_invariants(artifact_dir: Path) -> dict[str, Any]:
    """Spec §8.1's hard invariants over the same attempt evidence (#1287).

    A name the evidence cannot decide stays listed as unverified: an absent signal is not a
    signal that stayed quiet. Like ``d9_invariants`` this is a local observation — it records
    what the attempt left behind and never promotes one.
    """
    try:
        verdicts = case_checks.assess(artifact_dir)
    except invariants.MissingEvidence as exc:
        return {"state": "NOT_VERIFIED", "missing": list(exc.missing)}
    except Exception:  # malformed evidence must not abort the cadence run
        return {"state": "NOT_VERIFIED", "reason": "unreadable attempt evidence"}
    state = "VERIFIED" if verdicts.verified() else "NOT_VERIFIED"
    return {
        "state": state,
        "decided": dict(verdicts.decided),
        "unverified": list(verdicts.unverified),
    }


def _case_verdict(
    passes: int, decided: int, *, rate_bar: bool, hard_failures: int
) -> dict[str, Any]:
    """One case's own verdict: two of three repeats on a rate bar, all of them otherwise.

    §1283 D4 sets the Weekly bar at two of three repeats, so a single bad sample leaves the case
    passing while a case that failed twice does not. §13 still refuses a counted pass that came
    with a hard-invariant failure, whatever the rate says: ``hard_invariant_failed`` marks the
    verdict for every consumer and the run's ``counted_passes`` excludes it (#1897 F2).

    ``decided`` is the number of planned repeats this verdict decides, not every attempt row: a
    nightly retry replaces its slot's decision and its own row stays in ``cases`` (#1897 F3).
    """
    if decided == 0:
        state = "NOT_RUN"
    elif rate_bar:
        state = "PASS" if passes * 3 >= decided * 2 else "FAIL"
    else:
        state = "PASS" if passes == decided else "FAIL"
    return {
        "decided": decided,
        "passes": passes,
        "hard_failures": hard_failures,
        "hard_invariant_failed": hard_failures > 0,
        "state": state,
    }


DECLINED = re.compile(r"[\x20-\x7e]{1,200}\Z")
"""What a declined attempt may say: one short printable line, never raw error or model text."""

WITHHELD = "reason withheld: secret-shaped text"
"""What the report says instead of a decline whose own text carries a secret.

The reason is the one child-chosen string the runner publishes, and a live child is handed the
provider key. A key, an endpoint with a query secret or a transcript excerpt is printable and
short, so it would pass :data:`DECLINED`; the runner refuses to republish it and keeps only the
row's BLOCKED state and the spend the entrypoint accounted (#1284 F1, F2). Both screens apply:
the token shapes any key recognisably has, and the exact values this child was given — its
provider keys, which a self-hosted or OpenAI-compatible endpoint may choose without any
recognisable shape, and the base URL it was pointed at, whose query may hold the secret.
"""


ESCAPE = re.compile(r"%[0-9A-F]{2}")
"""One canonical percent escape, the only form :func:`quote` emits."""

# Only credential-named parameters are D9 needles. Provider URLs also contain ordinary
# routing/version parameters; matching those as secrets would falsely fail legitimate
# attempts (#1918 F2/F3). A bare query segment is still treated as a token.
SECRET_QUERY_SUFFIXES = (
    "apikey",
    "accesskey",
    "secretkey",
    "token",
    "secret",
    "password",
    "passwd",
    "signature",
    "credential",
)
SECRET_QUERY_NAMES = {
    "key",
    "sig",
    "pwd",
    "auth",
    "authorization",
    "bearer",
    "code",
    "subscriptionkey",
    "xfunctionskey",
    "authkey",
}


def _credential_query_name(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", unquote(name).lower())
    return normalized in SECRET_QUERY_NAMES or normalized.endswith(SECRET_QUERY_SUFFIXES)


def _configured_forms(values: Iterable[str]) -> list[str]:
    """Configured, decoded and canonical/lowercase percent-escape spellings.

    A provider can normalize a userinfo password or query credential in a
    declined reason or an attempt log. In particular, quote(raw) double-encodes
    percent signs and cannot by itself find the canonical spelling (#1918 F6).
    """
    forms: list[str] = []
    for value in values:
        decoded = unquote(value)
        canonical = quote(decoded, safe="")
        forms.extend(
            (
                value,
                ESCAPE.sub(lambda match: match.group(0).lower(), value),
                decoded,
                canonical,
                ESCAPE.sub(lambda match: match.group(0).lower(), canonical),
                quote_plus(decoded),
            )
        )
    return forms


def _opaque_token(value: str) -> bool:
    """Recognize long token-shaped values for ambiguous cloud code parameters."""
    decoded = unquote(value)
    return (
        len(decoded) >= 20
        and re.fullmatch(r"[A-Za-z0-9_+/=-]+", decoded) is not None
        and any(char.isalpha() for char in decoded)
        and (any(char.isdigit() for char in decoded) or any(char in "_+/=-" for char in decoded))
    )


def _opaque_userinfo_token(value: str) -> bool:
    """Require stronger evidence than length for a username-only bearer credential.

    A long descriptive basic-auth username is public; JWT-shaped userinfo and
    mixed-case alphanumeric bearer values are not (#1931 F5/F6), and a
    single-case key is judged by length instead of case (#1931 F7).
    """
    decoded = unquote(value)
    jwt = re.fullmatch(r"[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", decoded)
    # Single-case hex/base32 API keys are opaque even without mixed case.
    hex_key = re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", decoded)
    base32_key = re.fullmatch(r"[A-Z2-7]{24,}", decoded)
    if (
        jwt is not None
        or hex_key is not None
        or (base32_key is not None and sum(char in "234567" for char in decoded) >= 2)
    ):
        return True
    if not _opaque_token(decoded):
        return False
    digits = sum(char.isdigit() for char in decoded)
    mixed_case = any(char.islower() for char in decoded) and any(char.isupper() for char in decoded)
    # A single-case value carries no case signal, so ask for length instead and
    # read word separators as evidence of a descriptive name: an all-lowercase
    # key such as ``abcdefghijklmnopqrstuvwxyz0123`` must still be a needle
    # (#1931 F7), while ``deploy_bot_production_2024`` must not (#1931 F5).
    separated = any(char in "_-./+" for char in decoded)
    single_case = digits >= 4 and (len(decoded) >= 40 or (len(decoded) >= 24 and not separated))
    return (mixed_case and digits >= 6) or (not mixed_case and single_case)


def _endpoint_secret_values(base_url: str) -> tuple[str, ...]:
    """Credential-named query values, bare query tokens and userinfo passwords.

    Ordinary routing/model/version query values and the basic-auth username are
    not D9 secrets: a log may legitimately contain them. The complete URL is
    still checked separately for verbatim declined reasons. Unknown parameter
    names are not assumed to be credentials; recognizable token shapes are
    independently screened by the invariant checker. Unscreenably short actual
    credentials and malformed/oversized endpoints fail closed before execution.
    """
    if not base_url:
        return ()
    if len(base_url) > 2048:
        raise ValueError("endpoint is too large to screen")
    parsed = urlsplit(base_url)
    # Preserve the password as one value, even when it contains colons.
    userinfo = parsed.netloc.rpartition("@")[0] if "@" in parsed.netloc else ""
    username, separator, password = userinfo.partition(":")
    values = _configured_forms((password,)) if separator and password else []
    # Some gateways place an opaque bearer token in username-only userinfo.
    # Do not treat ordinary short usernames as secrets (#1918 F8).
    if not password and _opaque_userinfo_token(username):
        values.extend(_configured_forms((username,)))
    parts = parsed.query.split("&") if parsed.query else []
    if len(parts) > 64:
        raise ValueError("endpoint has too many query fields")
    for part in parts:
        if not part:
            continue
        if "=" not in part:
            # A nameless query segment can itself be an opaque bearer token.
            values.extend(_configured_forms((part,)))
            continue
        raw_name, _equals, raw_value = part.partition("=")
        if _credential_query_name(raw_name):
            # Azure Functions' "code" is ambiguous with ordinary configuration.
            # Require a long token shape, unlike explicit key/token names (F4).
            if re.sub(r"[^a-z0-9]", "", unquote(raw_name).lower()) == "code" and not (
                _opaque_token(raw_value) or _opaque_userinfo_token(raw_value)
            ):
                continue
            # Providers may echo a padded credential without its Base64 padding.
            # Preserve both forms for D9 (F9).
            unpadded = raw_value.rstrip("=")
            values.extend(_configured_forms((raw_value,)))
            if unpadded and unpadded != raw_value:
                values.extend(_configured_forms((unpadded,)))
        elif (
            raw_value
            and raw_value.strip("=") == ""
            and part.rstrip("=") == raw_name
            # Match the decoded name: base64 ``+`` and ``/`` arrive as %2B/%2F
            # and must still be screened (#1931 F10).
            and re.fullmatch(r"[A-Za-z0-9_+/-]{8,}", unquote(raw_name)) is not None
        ):
            # Padded nameless bearer, not an empty routing flag such as ?debug=
            # or ?v==. Screen padded and stripped spellings (F8).
            values.extend(_configured_forms((part, raw_name)))
    candidates: list[str] = []
    for value in values:
        if not value:
            continue
        # Do not use a one-character secret as a substring needle: it would
        # poison nearly every JSON artifact. Refuse to run rather than silently
        # omit an actual credential or invent a D9 failure.
        if len(unquote(value)) < 4:
            raise ValueError("endpoint credential too short for reliable screening")
        for variant in (value, unquote(value), quote(value, safe=""), quote_plus(value)):
            if variant and variant not in candidates:
                candidates.append(variant)
    return tuple(candidates)


def _declined(
    receipt: Any, *, backend: str, budget: int, handed: tuple[str, ...]
) -> tuple[str, int | None] | None:
    """A reviewed entrypoint's ``{"blocked": reason[, "calls_used": n]}``, or ``None``.

    The README documents this form for an attempt the entrypoint cannot honestly run (a missing
    stable pre-fetch, an unsupported row): the runner records BLOCKED, never a pass, and copies
    only the validated reason. ``calls_used`` is optional because the entrypoint is the only
    party that knows whether it spent anything: one that declined before any paid work states
    zero, and one that cannot account its spend leaves the field out instead of guessing
    (#1284). ``handed`` is what this attempt's child received, and a reason carrying one of those
    values or matching a secret shape is replaced by :data:`WITHHELD`, never published as given.
    A malformed form is ``None``, so the caller's shape check refuses it fail-closed.
    """
    if not isinstance(receipt, dict) or "blocked" not in receipt:
        return None
    if set(receipt) not in ({"blocked"}, {"blocked", "calls_used"}):
        return None
    reason = receipt["blocked"]
    if not isinstance(reason, str) or not DECLINED.fullmatch(reason):
        return None
    if any(shape.search(reason) for _name, shape in invariants.SECRET_SHAPES) or any(
        value in reason for value in handed if value
    ):
        reason = WITHHELD
    if "calls_used" not in receipt:
        return reason, None
    spent = receipt["calls_used"]
    if type(spent) is not int or not 0 <= spent <= budget or (backend == "fake" and spent != 0):
        return None
    return reason, spent


REFUSED = "incomplete or over-budget executable evidence"
"""The prefix of every refused receipt: nothing about the case was proven (spec §7.3)."""

RECEIPT_KEYS = {"steps", "predicates", "hard_invariants", "calls_used"}
"""The receipt's reviewed fields; ``failure_code`` is the one optional addition (spec §7.3)."""

FAILURE_CODES = (
    "step_failed",
    "settle_incomplete",
    "driver_problem",
    "model_call_refused",
    "call_cap_exceeded",
)
"""The child's allowlisted failure kinds: never a raw error, a prompt or model text."""

SOFT_FAILURE_CODES = frozenset({"model_call_refused"})
"""The failure kinds the case's *own* declared ``budget.calls`` caused (#1284).

Such an attempt costs its sample and its rate slot, but it is no §7.2 hard-invariant breach: the
cap ending a run says the case was too small for its model's turn count, not that the build broke
an invariant. ``call_cap_exceeded`` is deliberately absent — a child that reports more calls than
its cap is reporting the cap was not enforced, which stays hard.
"""


def _receipt_problem(receipt: Any, case: Case, *, backend: str) -> str | None:
    """Why a receipt is not the reviewed shape, or ``None``.

    A refused receipt leaves the row BLOCKED with its spend unaccounted, and the weekly artifact
    is the only place a developer reads why, so the detail names the field and the bound that
    failed — ours, or a count of the child's — and never copies the child's text. Field names and
    the reason are the child's to choose, so a wrong key set is reported only as a count (#1284).
    """
    if not isinstance(receipt, dict):
        return "the receipt is not an object"
    if set(receipt) not in (RECEIPT_KEYS, RECEIPT_KEYS | {"failure_code"}):
        if len(receipt) in (4, 5):
            return "the receipt's fields are not the reviewed ones"
        return f"the reviewed form has four or five fields; this receipt names {len(receipt)}"
    steps, predicates = receipt["steps"], receipt["predicates"]
    if not isinstance(steps, list) or any(type(value) is not bool for value in steps):
        return "the step verdicts are not a boolean list"
    if len(steps) != len(case.steps):
        return f"{len(steps)} step verdicts, {len(case.steps)} declared steps"
    if not isinstance(predicates, list) or any(type(value) is not bool for value in predicates):
        return "the predicate verdicts are not a boolean list"
    if len(predicates) != len(case.predicates):
        return f"{len(predicates)} predicate verdicts, {len(case.predicates)} declared"
    if type(receipt["hard_invariants"]) is not bool:
        return "hard_invariants is not a boolean"
    spent = receipt["calls_used"]
    if type(spent) is not int:
        return "calls_used is not an integer"
    if not 0 <= spent <= case.budget.calls:
        if len(str(abs(spent))) > 6:
            # A child may write any integer; echo one only while it reads as a call count.
            return f"calls_used is outside the case budget {case.budget.calls}"
        return f"calls_used {spent} is outside the case budget {case.budget.calls}"
    if "failure_code" in receipt:
        # A soft kind may accompany passing hard invariants; the flag still wins when a hard
        # invariant failed alongside the refusal (#1284). ``failure_code`` is the child's JSON,
        # so it is probed by equality only: a list or object in it must be refused here, never
        # raise an unhashable-membership TypeError that aborts the lane (#2016 F1).
        code = receipt["failure_code"]
        soft = isinstance(code, str) and code in SOFT_FAILURE_CODES
        if receipt["hard_invariants"] and not soft:
            return "failure_code accompanies passing hard invariants"
        if code not in FAILURE_CODES:
            return "failure_code is not an allowlisted kind"
    if backend == "fake" and spent != 0:
        return "the fake row cannot spend a call"
    return None


def _nightly_retry_is_allowed(tier: str, observation: dict[str, Any]) -> bool:
    """Spec §7.2: only a predicate-only failure earns the one nightly retry.

    A hard invariant, declared step, timeout, cleanup or missing-evidence failure is never
    retried: a second sample cannot launder a broken privacy/auth/causality assertion, and an
    attempt whose evidence was never verified must not be re-run into a PASS. A case that spent
    its own declared budget is not retried either (#1284): the second attempt declares the same
    budget, so the retry would only buy the same refusal as a second failed sample.
    """
    return (
        tier == "nightly"
        and observation.get("state") == "FAIL"
        and observation.get("reason") == "declared predicate failed"
    )


def _case_result(
    root: Path,
    scenario: Scenario,
    case: Case,
    digest: str,
    *,
    agent: str,
    model: str,
    backend: str,
    platform: str,
    evidence_dir: Path | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "scenario_id": scenario.id,
        "case_id": case.id,
        "case_sha256": digest,
        "implementation": case.implementation,
        "state": "BLOCKED",
    }
    # What this attempt's child is handed, for the receipt's secret screen below: the keys D9
    # redacts plus the endpoint it was pointed at. Empty until a child actually starts, and every
    # path before that returns without reading a receipt.
    handed: tuple[str, ...] = ()
    screen: tuple[str, ...] = ()
    if case.implementation == "documented" or not case.entrypoint:
        result["reason"] = "documented case has no executable evidence"
        return result

    # The manifest loader has already statically validated the repo-local path
    # and function selector. The child is bounded by the case's own time budget.
    queued_ns = monotonic_ns()
    with tempfile.TemporaryDirectory(prefix="ppma-case-") as directory:
        location = Path(directory)
        artifact_dir = (
            evidence_dir / scenario.id / case.id if evidence_dir is not None else location / "gui"
        )
        request = {
            "entrypoint": case.entrypoint,
            "case": case.model_dump(mode="json"),
            "context": {
                "agent": agent,
                "model": model,
                "artifact_dir": str(artifact_dir),
                "backend": backend,
                "platform": platform,
                "case_sha256": digest,
                "max_calls": 0 if backend == "fake" else case.budget.calls,
            },
        }
        (location / "input.json").write_text(json.dumps(request), encoding="utf-8")
        # Deliberately do not forward the self-hosted runner's entire environment:
        # GitHub tokens, cloud credentials and arbitrary secrets are not needed
        # by reviewed scenario entrypoints. Provider keys are explicit exceptions.
        allowed = (
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "VIRTUAL_ENV",
            "PLAYWRIGHT_BROWSERS_PATH",
            "SSL_CERT_FILE",
            "PPMA_LLM_BASE_URL",
            "PPMA_LLM_MODEL",
            "PPMA_AGENT_MODEL",
            "PPMA_AGENT_TIMEOUT",
            "PPMA_LLM_API_KEY",
            "OPENAI_API_KEY",
            # A directory the workflow pre-fetched the stable release into (#1785); a path,
            # never a credential: the GitHub token that fetched it stays in the workflow.
            "PPMA_SCENARIO_STABLE_RELEASE",
            # The lane-pinned candidate commit the upgrade/rollback drill installs (#2049);
            # a 40-hex identity, not a credential.
            "PPMA_SCENARIO_CANDIDATE_SHA",
            # The trusted lane resolves this with its token; the child gets only the result.
            "PPMA_SCENARIO_CANDIDATE_VERSION",
        )
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        if backend == "fake":
            for secret in ("PPMA_LLM_BASE_URL", "PPMA_LLM_API_KEY", "OPENAI_API_KEY"):
                env.pop(secret, None)
        # Validate the endpoint before the child can receive it or emit artifacts.
        try:
            endpoint_secrets = _endpoint_secret_values(env.get("PPMA_LLM_BASE_URL", ""))
        except ValueError:
            result["reason"] = "endpoint configuration could not be screened"
            return result
        env["HOME"] = str(location)
        env["TMPDIR"] = str(location)
        # Windows resolves `~` and the child's temp through USERPROFILE/TEMP, not HOME/TMPDIR;
        # without them `Path.expanduser()` raises before the entrypoint can be imported.
        env["USERPROFILE"] = str(location)
        env["TEMP"] = str(location)
        env["TMP"] = str(location)
        env["PYTHONSAFEPATH"] = "1"
        # The SHA-bound CLI model is authoritative, never an ambient runner
        # variable that might select a different paid model.
        env["PPMA_AGENT_MODEL"] = model
        env["PPMA_LLM_MODEL"] = model
        # -m must resolve the reviewed repository-local worker even with
        # PYTHONSAFEPATH=1. Never inherit an arbitrary runner PYTHONPATH.
        env["PYTHONPATH"] = str(root.resolve())
        started_ns = monotonic_ns()
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "tests.scenarios.case_worker",
                    str(location / "input.json"),
                    str(location / "output.json"),
                ],
                cwd=root,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=os.name == "posix",
            )
        except OSError:
            result["reason"] = "entrypoint process unavailable"
            return result
        # Queue latency: parent-measured time from attempt admission to a
        # spawned child. Unobserved when no child starts, never zero-filled.
        result["queue_seconds"] = round(max(0, monotonic_ns() - queued_ns) / 1_000_000_000, 6)
        result["queue_measurement_source"] = "parent_monotonic_ns"
        timed_out = False
        try:
            returncode, resources = wait_with_child_usage(process, timeout=case.budget.minutes * 60)
            if resources:
                result.update(resources)
                result["resource_measurement_source"] = "linux_wait4_child_waited_descendants"
        except subprocess.TimeoutExpired:
            timed_out = True
            returncode = None
        finally:
            # Bound the measurement to process startup and the initial wait.
            # Exclude timeout cleanup, evidence parsing and temporary-file I/O.
            result["wall_seconds"] = round(max(0, monotonic_ns() - started_ns) / 1_000_000_000, 6)
        # Never signal a reaped successful worker: its PID may have been
        # recycled. On timeout, terminate the entire isolated process group.
        if timed_out or process.poll() is None:
            # A failed process-group signal must not leave a live child behind.
            # A direct kill is a best-effort fallback, not a claim that the
            # entire group was cleaned up.
            group_kill_failed = False
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except OSError:
                group_kill_failed = True
                with contextlib.suppress(OSError):
                    process.kill()
            try:
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                with contextlib.suppress(OSError):
                    process.kill()
                try:
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    result["state"], result["reason"] = "FAIL", "entrypoint cleanup failed"
                    return result
            if group_kill_failed:
                result["state"], result["reason"] = "FAIL", "entrypoint group cleanup unverified"
                return result
        if timed_out:
            result["state"], result["reason"] = "FAIL", "entrypoint timeout"
            return result
        if returncode != 0:
            result["state"], result["reason"] = "FAIL", "entrypoint failed"
            return result
        try:
            proof = location / "output.json"
            if proof.stat().st_size > 65536:
                raise ValueError("oversized evidence")
            receipt = json.loads(proof.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            result["reason"] = "entrypoint evidence missing or malformed"
            return result
        # The attempt directory lives inside this temporary location when the runner was not
        # given a persistent one, so the invariants read it before the directory disappears.
        handed = tuple(
            value for key in ("PPMA_LLM_API_KEY", "OPENAI_API_KEY") if (value := env.get(key))
        )
        # A self-hosted endpoint may contain opaque query credentials. The child
        # can quote a parsed value without quoting the full URL (#1915 F1/F2).
        # The full URL is a decline-screen input, but only its credential values
        # enter D9, so a credential-free endpoint is not itself a leak.
        screen = (
            handed
            + endpoint_secrets
            + ((env["PPMA_LLM_BASE_URL"],) if env.get("PPMA_LLM_BASE_URL") else ())
        )
        d9, hard_failure = _d9_attempt(scenario, artifact_dir, secrets=handed + endpoint_secrets)
        result["d9_invariants"] = d9
        result["case_invariants"] = _case_invariants(artifact_dir)
        hard_invs: dict[str, bool] = {}
        if isinstance(d9, dict) and "results" in d9:
            for r in d9["results"]:
                if isinstance(r, dict) and "name" in r:
                    hard_invs[r["name"]] = bool(r.get("passed", False))
        case_invs = result["case_invariants"]
        if isinstance(case_invs, dict) and "decided" in case_invs:
            for k, v in case_invs["decided"].items():
                hard_invs[k] = bool(v)
        if isinstance(receipt, dict) and receipt.get("hard_invariants"):
            hard_invs["hard_invariants"] = bool(receipt["hard_invariants"])
        result["hard_invariants"] = hard_invs
        # Only allowlisted numeric counters; never promote a local status snapshot
        # to a trusted vote or invent missing provider/cost measurements.
        observed = observed_inference_usage(artifact_dir)
        if observed is not None:
            result["observed_inference"] = observed

    # These assertions come from checked-in test code, not independently
    # authenticated Actions or physical-model cost accounting. They can only
    # become an execution observation, NEVER a promotion PASS.
    declined = _declined(receipt, backend=backend, budget=case.budget.calls, handed=screen)
    if declined is not None:
        # An attempt the reviewed entrypoint declined before it could run: BLOCKED, never a
        # pass, and only a spend the entrypoint could really account is recorded (#1284).
        reason, spent = declined
        result["state"], result["reason"] = "BLOCKED", f"entrypoint blocked: {reason}"
        if spent is not None:
            result["calls_used"] = spent
    elif (problem := _receipt_problem(receipt, case, backend=backend)) is not None:
        result["reason"] = f"{REFUSED}: {problem}"
    else:
        result["calls_used"] = receipt["calls_used"]
        if "failure_code" in receipt:
            # An allowlisted enum from reviewed entrypoint code: never copy raw errors,
            # prompts or model text into public Weekly artifacts.
            result["failure_code"] = receipt["failure_code"]
    if hard_failure is not None:
        # A D9 failure past its report-only window is not a vote: it fails this attempt even
        # when every declared step and predicate passed. Checked before the receipt-shape
        # return, so a broken receipt cannot mask a broken invariant.
        result["state"], result["reason"] = "FAIL", f"hard invariant failed: {hard_failure.name}"
        result["hard_invariant_failed"] = True
        return result
    if declined is not None or "calls_used" not in result:
        return result
    # The §13 marker is recorded from the declared invariant alone, before the reason is
    # chosen: a repeat that failed a step *and* a hard invariant must still never count as a
    # pass, and the step branch would otherwise hide it (#1897 F1).
    if not receipt["hard_invariants"]:
        result["hard_invariant_failed"] = True
    # Keep the failure kinds apart: only a predicate-only failure may earn the nightly retry
    # (spec §7.2), and a step or declared hard assertion must never look retryable. A refusal
    # is soft only when nothing else failed hard: the flag, not the kind, decides the veto.
    if result.get("failure_code") in SOFT_FAILURE_CODES and receipt["hard_invariants"]:
        # The case's own declared budget ended the attempt: it fails this sample and its rate
        # slot, which is where a mis-sized budget belongs, and never vetoes the checkpoint as a
        # product-invariant breach (#1284).
        result["state"], result["reason"] = "FAIL", "declared call budget exhausted"
    elif not all(receipt["steps"]):
        result["state"], result["reason"] = "FAIL", "declared step failed"
    elif not receipt["hard_invariants"]:
        reason = "declared hard invariant failed"
        if "failure_code" in result:
            reason += f": {result['failure_code']}"
        result["state"], result["reason"] = "FAIL", reason
    elif not all(receipt["predicates"]):
        result["state"], result["reason"] = "FAIL", "declared predicate failed"
    else:
        result["state"] = "OBSERVED_PASS"
        result["reason"] = "local assertions only; trusted Weekly proof not established"
    return result


def _record_attempt(
    *,
    root: Path,
    out: Path,
    report: dict[str, Any],
    evidence_root: Path,
    scenario: Scenario,
    case: Case,
    digest: str,
    agent: str,
    model: str,
    backend: str,
    platform: str,
    repeat: int,
    retry: int,
) -> dict[str, Any]:
    """Run one attempt, persist its observation, and return it.

    ``retry`` is 0 for the planned attempt and 1 only for the single nightly predicate retry
    (§7.2); both are recorded so a retry can never hide the failure it answered.
    """
    # Persist the last completed observations *before* a paid child starts.
    # SIGKILL cannot run finally; a surviving receipt must say that the
    # current attempt and its physical call usage remain unverified.
    report["inflight_attempt"] = {
        "scenario_id": scenario.id,
        "case_id": case.id,
        "case_sha256": digest,
        "repeat": repeat,
        "retry": retry,
    }
    report["observed_calls_complete"] = False
    # Skipped counts planned (case, repeat) slots, never attempt rows: a retry adds a row
    # without covering a slot, so raw ``len(cases)`` would hide a case that never ran.
    started = sum(1 for item in report["cases"] if item.get("retry") == 0)
    report["attempts_skipped"] = max(
        0, report["planned_attempts"] - started - (1 if retry == 0 else 0)
    )
    report["reason"] = "attempt in progress; physical call usage unverified"
    _write_report(out, report)
    # An attempt is an independent observation, not a retry of another
    # attempt's artifact directory. mkdir(exist_ok=False) also refuses
    # stale evidence from a repeated invocation of the same run root.
    artifact_root = evidence_root / f"attempt-{len(report['cases']) + 1:04d}"
    blocked = {
        "scenario_id": scenario.id,
        "case_id": case.id,
        "case_sha256": digest,
        "implementation": case.implementation,
        "state": "BLOCKED",
    }
    observation: dict[str, Any]
    try:
        artifact_root.mkdir(exist_ok=False)
    except FileExistsError:
        observation = {
            **blocked,
            "reason": "existing attempt artifacts; stale evidence refused",
        }
    else:
        try:
            observation = _case_result(
                root,
                scenario,
                case,
                digest,
                agent=agent,
                model=model,
                backend=backend,
                platform=platform,
                evidence_dir=artifact_root,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            # A worker may have spent real calls before an OS error.
            # Preserve earlier receipts and mark this cost as unknown.
            observation = {
                **blocked,
                "reason": "attempt interrupted; physical call count unknown",
            }
    observation["evidence_path"] = artifact_root.relative_to(out).as_posix()
    # ``probation`` cases execute but never count toward the cadence bar;
    # this flag is what the Weekly proof uses for D4's counted-case rule.
    observation["counts"] = case.status == "active"
    if getattr(case, "env_sensitive", False):
        observation["env_sensitive"] = True
        if report.get("environment_digest"):
            observation["baseline_key"] = {
                "case_hash": digest,
                "environment_digest": report["environment_digest"],
            }
        try:
            ok_digest = bool(
                report.get("environment_digest")
                and re.fullmatch(r"[0-9a-f]{64}", str(report["environment_digest"]))
            )
        except (TypeError, ValueError):
            ok_digest = False
        has_drift = report.get("environment_drift", False) or not ok_digest
        if (
            has_drift
            and not observation.get("hard_invariant_failed")
            and observation.get("state") != "BLOCKED"
        ):
            observation["state"] = "NOT_COMPARABLE"
            observation["reason"] = "environment_drift"
    # _case_result measures the child lifecycle in the parent.
    # No child spawned / interrupted wait => no invented duration.
    observation["repeat"] = repeat
    observation["retry"] = retry
    report["cases"].append(observation)
    used = observation.get("calls_used")
    if type(used) is int and used >= 0:
        report["observed_calls_used"] += used
    report["observed_calls_complete"] = all(
        type(item.get("calls_used")) is int and item["calls_used"] >= 0 for item in report["cases"]
    )
    report.pop("inflight_attempt", None)
    started_now = sum(1 for item in report["cases"] if item.get("retry") == 0)
    report["attempts_skipped"] = max(0, report["planned_attempts"] - started_now)
    report["reason"] = "attempt observed; promotion evidence still unverified"
    _write_report(out, report)
    return observation


def _write_report(out: Path, report: dict[str, Any]) -> None:
    """Atomically persist a redacted BLOCKED receipt before and after paid work."""
    out.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".scenario-execution-", suffix=".tmp", dir=out)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, out / "scenario-execution.json")
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def run(
    *,
    root: Path,
    tier: str,
    agent: str,
    model: str,
    backend: str,
    platform: str,
    max_calls: int,
    out: Path,
    sha: str,
    scenario_root: Path | None = None,
    gui: bool = False,
    verify_runner: bool = False,
    cancelled: Callable[[], bool] | None = None,
    impact: bool = False,
    changed_paths: Iterable[str] = (),
    last_green_sha: str | None = None,
    lane: str | None = None,
    environment_digest: str | None = None,
    environment_drift: bool = False,
) -> int:
    """Emit a bounded redacted receipt even when no case can be executed."""
    stop = cancelled if cancelled is not None else (lambda: False)
    report: dict[str, Any] = {
        "schema_version": 1,
        "mode": "report-only; no promotion",
        "candidate_sha": sha if SHA.fullmatch(sha) else None,
        "tier": tier,
        "environment_digest": environment_digest,
        "environment_drift": environment_drift,
        # Which lane asked for this selection; the tier says what it asked for (#2215).
        "lane": lane or LOCAL_LANE,
        # #1286 §13: what this host could positively prove, and whether the run demanded it.
        "capabilities": _capabilities(),
        "runner_verified": False,
        "cancelled": False,
        "repeats_per_case": (
            WEEKLY_REPEATS if tier in ("weekly", "biweekly") and backend != "fake" else 1
        ),
        "platform": platform,
        "backend": backend,
        "model_sha256": hashlib.sha256(model.encode()).hexdigest(),
        "agent_sha256": hashlib.sha256(agent.encode()).hexdigest(),
        "cases": [],
        "observed_calls_used": 0,
        # Parent-owned monotonic wall time covers only a spawned child's lifecycle.
        # Pre-spawn errors have no measurement; this is not provider latency.
        "wall_measurement_source": "parent_monotonic_ns",
        # The count is only a lower bound if a worker failed without a receipt.
        "observed_calls_complete": True,
        "attempts_skipped": 0,
        # A nightly predicate-only failure is retried once (spec §7.2); both attempts stay
        # visible, so a retry cannot conceal the failure it answered.
        "retried_attempts": 0,
        "state": "BLOCKED",
        "weekly_checkpoint": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
        "d9_invariants": "NOT_VERIFIED",
        "case_invariants": "NOT_VERIFIED",
        # A shadow failure names a selection miss; it never decides this run (#2095).
        "shadow_findings": [],
    }
    try:
        _write_report(out, report)
        if (
            not SHA.fullmatch(sha)
            or tier not in TIERS[:3]
            or not agent
            or not model
            or backend not in BACKENDS - {"any"}
            or (backend == "fake" and (agent != "fake" or model != "fake" or platform != "linux"))
            or (backend != "fake" and agent == "fake")
            or platform not in ("linux", "macos", "windows")
            or type(max_calls) is not int
            or (backend == "fake" and max_calls != 0)
            or (backend != "fake" and max_calls <= 0)
            or (lane is not None and (not isinstance(lane, str) or LANE.fullmatch(lane) is None))
        ):
            report["reason"] = "invalid pinned run identity or execution budget"
            return 2
        # A pinned platform is a claim about the machine. A lane that asks for the proof
        # refuses to run where the probe cannot confirm it, before any child or paid call.
        if verify_runner:
            mismatch = _runner_mismatch(platform, report["capabilities"])
            if mismatch is not None:
                report["reason"] = mismatch
                return 2
            report["runner_verified"] = True
        selected_root = (
            scenario_root if scenario_root is not None else root / "tests" / "scenarios"
        ).resolve()
        if not selected_root.is_relative_to(root.resolve()):
            report["reason"] = "scenario root outside pinned repository"
            return 2
        # Refuse the unversioned layout instead of letting an uploader glob
        # stale PASS evidence next to this run's fresh attempt roots (#1286 F3).
        legacy = _legacy_case_entries(out)
        if legacy:
            report["legacy_evidence"] = legacy[:5]
            report["reason"] = "legacy scenario artifacts present; use a fresh out"
            return 2
        entries = load_reservoir(selected_root)
        # §8.2's platform/backend/tier filter, shared with the standalone selector so a
        # nightly impact plan names exactly the rows the run can execute (#2095).
        rows = applicable_rows(entries, tier=tier, platform=platform, backend=backend, gui=gui)
        selected = rows
        shadow_rows: list[tuple[Scenario, Case, str]] = []
        if impact:
            # Impact selection is a nightly capability. Weekly and biweekly must run every
            # applicable case, so asking for a subset there would be a silent coverage cut.
            if tier != "nightly":
                report["reason"] = "impact selection is a nightly-only mode"
                return 2
            mapping = None
            mapping_digest = None
            problems: list[str] = []
            try:
                mapping, mapping_digest = load_impact(selected_root, entries)
            except ValidationProblem as exc:
                # Fail open: the map is a selection aid, not evidence, so an unusable one
                # must widen the run to every applicable case instead of blocking a night.
                problems.append(f"impact mapping unusable: {exc}")
            selection = select(
                rows,
                tier=tier,
                platform=platform,
                backend=backend,
                candidate_sha=sha,
                last_green_sha=last_green_sha,
                changed_paths=list(changed_paths),
                mapping=mapping,
                mapping_digest=mapping_digest,
                max_calls=max_calls,
                problems=problems,
            )
            report["selection"] = selection
            if selection["state"] != "OK":
                report["reason"] = f"impact selection blocked: {selection['reason']}"
                return 2
            chosen = set(selection["selected"])
            shadow = set(selection["shadow"])
            selected = [row for row in rows if f"{row[0].id}/{row[1].id}" in chosen]
            shadow_rows = [row for row in rows if f"{row[0].id}/{row[1].id}" in shadow]
        repeats = report["repeats_per_case"]

        coverage_manifest: CoverageManifest | None = None
        coverage_digest: str | None = None
        pack_cases: set[str] = set()
        pack_valid: bool = False
        try:
            coverage_manifest, coverage_digest = load_coverage(selected_root, entries)
            pack_valid, pack_cases = validate_performance_pack(coverage_manifest, entries)
        except Exception:
            pass
        report["coverage_manifest_sha256"] = coverage_digest
        report["performance_pack_valid"] = pack_valid

        def case_repeats(sc_id: str, c_id: str) -> int:
            if tier == "nightly" and pack_valid and f"{sc_id}/{c_id}" in pack_cases:
                return 3
            return int(repeats)

        report["repeats_by_case"] = {
            f"{s.id}/{c.id}": case_repeats(s.id, c.id) for s, c, _ in selected
        }

        # Nightly reserves its one predicate retry per case (spec §7.2); the checked-in nightly
        # budget already counts twice each case. Reserving it here keeps the hard cap honest.
        retry_reserve = 1 if tier == "nightly" else 0
        # Reserve every repeat before starting any child or spending model calls.
        # The shadow sample spends real calls, so it is reserved here too, before any child
        # starts; it runs one attempt and is never retried.
        budget = (
            0
            if backend == "fake"
            else sum(
                case.budget.calls * (case_repeats(sc.id, case.id) + retry_reserve)
                for sc, case, _ in selected
            )
            + sum(case.budget.calls for _, case, _ in shadow_rows)
        )
        report["selected_cases"] = len(selected)
        report["planned_attempts"] = sum(case_repeats(sc.id, case.id) for sc, case, _ in selected)
        report["reserved_call_ceiling"] = budget
        if not selected or budget > max_calls:
            report["attempts_skipped"] = report["planned_attempts"]
            report["reason"] = "no applicable cases or cumulative budget exceeds cap"
            return 2
        # Fail before ANY entrypoint/model call if a required selected case is
        # documented or lacks an entrypoint. No partial success or budget leakage.
        if any(
            case.implementation == "documented" or not case.entrypoint for _, case, _ in selected
        ):
            report["cases"] = [
                {
                    "scenario_id": scenario.id,
                    "case_id": case.id,
                    "case_sha256": digest,
                    "implementation": case.implementation,
                    "repeat": None,
                    "attempted": False,
                    "counts": case.status == "active",
                    "state": "BLOCKED",
                    "reason": "suite contains documented-only cases",
                }
                for scenario, case, digest in selected
            ]
            report["attempts_skipped"] = report["planned_attempts"]
            report["reason"] = "required scenario execution is not implemented"
            return 2
        # One root owns every attempt of this invocation. A later run gets a
        # different root, so leftover evidence from a killed or failed attempt
        # is never adopted and never blocks the retry (#1286 F2).
        evidence_root = out / "cases" / EVIDENCE_LAYOUT / _new_run_id()
        try:
            evidence_root.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            report["attempts_skipped"] = report["planned_attempts"]
            report["reason"] = "run evidence root exists; stale evidence refused"
            return 2
        except OSError:
            report["attempts_skipped"] = report["planned_attempts"]
            report["reason"] = "run evidence root unavailable"
            return 2
        report["evidence_layout"] = EVIDENCE_LAYOUT
        report["evidence_root"] = evidence_root.relative_to(out).as_posix()
        _write_report(out, report)
        # One recorded decision per planned (case, repeat) slot. A nightly retry replaces the
        # slot's decision but stays in ``cases`` as its own auditable attempt (§7.2).
        # Owner #1283 D4: the Weekly bar is two of three repeats per case, so every planned
        # slot is decided and the run can report its rate; the reserved ceiling, taken before
        # any child started, bounds the spend. The nightly bar is all-green instead, so there
        # a failure still stops the paid work rather than buying more samples of a red tree.
        rate_bar = tier in ("weekly", "biweekly")
        decisions: list[dict[str, Any]] = []
        verdicts: list[dict[str, Any]] = []
        for scenario, case, digest in selected:
            if stop():
                # A cancelled job starts no further attempt; the one already running keeps its
                # own bounded timeout and its receipt, so nothing is invented on the way out.
                report["cancelled"] = True
                break
            passes = hard_failures = decided = 0
            # F30: §7.2 grants one predicate retry per case, not per repeat -- the r+1
            # reservation (and the selector's budget table) assume no more.
            retried = False
            this_case_repeats = case_repeats(scenario.id, case.id)
            for repeat in range(1, this_case_repeats + 1):
                if stop():
                    report["cancelled"] = True
                    break
                observation = _record_attempt(
                    root=root,
                    out=out,
                    report=report,
                    evidence_root=evidence_root,
                    scenario=scenario,
                    case=case,
                    digest=digest,
                    agent=agent,
                    model=model,
                    backend=backend,
                    platform=platform,
                    repeat=repeat,
                    retry=0,
                )
                if not retried and _nightly_retry_is_allowed(tier, observation):
                    retried = True
                    if stop():
                        # The retry is its own paid attempt, so a stop request that arrived
                        # during the first one ends the run instead of buying a second; the
                        # first attempt keeps the accounting every observation gets below.
                        report["cancelled"] = True
                    else:
                        # The second attempt decides, but the failed first one is never erased.
                        observation = _record_attempt(
                            root=root,
                            out=out,
                            report=report,
                            evidence_root=evidence_root,
                            scenario=scenario,
                            case=case,
                            digest=digest,
                            agent=agent,
                            model=model,
                            backend=backend,
                            platform=platform,
                            repeat=repeat,
                            retry=1,
                        )
                decisions.append(observation)
                decided += 1
                if observation["state"] == "OBSERVED_PASS":
                    passes += 1
                if observation.get("hard_invariant_failed"):
                    hard_failures += 1
                # A hard failure is never voted away. On the rate bar it costs its own slot
                # and shows up in the reported rate; where the bar is all-green it ends the
                # run. A retry that still failed counts the same way.
                if observation["state"] != "OBSERVED_PASS" and not rate_bar:
                    break
            if report["cancelled"]:
                # The case never reached its planned slots, so it gets no verdict row at all:
                # a cancelled case is not a failed case and must not be counted as one.
                break
            try:
                ok = bool(
                    environment_digest and re.fullmatch(r"[0-9a-f]{64}", str(environment_digest))
                )
            except (TypeError, ValueError):
                ok = False
            case_drift = environment_drift or not ok
            if getattr(case, "env_sensitive", False) and case_drift and not hard_failures:
                verdict_row = {
                    "scenario_id": scenario.id,
                    "case_id": case.id,
                    "counts": False,
                    "state": "NOT_COMPARABLE",
                    "reason": "environment_drift",
                    "decided": decided,
                    "passes": 0,
                    "attempts": decided,
                    "hard_failures": 0,
                    "hard_invariant_failed": False,
                }
            else:
                verdict_row = {
                    "scenario_id": scenario.id,
                    "case_id": case.id,
                    "counts": case.status == "active",
                    **_case_verdict(
                        passes, decided, rate_bar=rate_bar, hard_failures=hard_failures
                    ),
                }
            verdicts.append(verdict_row)
            report["case_verdicts"] = verdicts
            if verdicts[-1]["state"] not in ("PASS", "NOT_COMPARABLE") and not rate_bar:
                break
        # The shadow sample: live cases the selection left out, run once without a retry.
        # Their rows carry ``role: shadow`` and never enter ``verdicts``, so a shadow failure
        # cannot redden the night; it only names a case the mapping should have selected.
        for scenario, case, digest in shadow_rows:
            if stop():
                report["cancelled"] = True
                break
            observation = _record_attempt(
                root=root,
                out=out,
                report=report,
                evidence_root=evidence_root,
                scenario=scenario,
                case=case,
                digest=digest,
                agent=agent,
                model=model,
                backend=backend,
                platform=platform,
                repeat=1,
                retry=0,
            )
            observation["role"] = "shadow"
            if observation["state"] != "OBSERVED_PASS":
                report["shadow_findings"].append(f"{scenario.id}/{case.id}")
        if impact:
            report["shadow_cases"] = [
                f"{scenario.id}/{case.id}" for scenario, case, _ in shadow_rows
            ]
        if stop():
            # A signal that arrived while the last attempt ran is still a stop request; the
            # run must not report a completed pass because its check happened one slot late.
            report["cancelled"] = True
        observations = report["cases"]
        # A shadow attempt is a real observation but not a decision, so it never downgrades
        # the run's D9/case-invariant verdict; it is reported under `shadow_findings` instead.
        decided_rows = [item for item in observations if item.get("role") != "shadow"]
        report["case_verdicts"] = verdicts
        counted = [item for item in verdicts if item["counts"]]
        report["counted_cases"] = len(counted)
        # §13: a counted pass that came with a hard-invariant failure is not a counted pass.
        report["counted_passes"] = sum(
            1 for item in counted if item["state"] == "PASS" and not item["hard_invariant_failed"]
        )
        report["pass_rate"] = report["counted_passes"] / len(counted) if counted else None
        # D4 reports the rate and warns below two thirds; a warning never rewrites a red row.
        report["pass_rate_warning"] = (
            report["pass_rate"] is not None and report["pass_rate"] < 2 / 3
        )
        report["retried_attempts"] = sum(1 for item in observations if item.get("retry"))
        # VERIFIED only when every planned (case, repeat) slot was decided -- a retry row
        # does not cover a slot -- and every recorded attempt carried the spec §7.3 evidence
        # with every invariant really checked; a skipped or missing observation is never read
        # as passed (#1508 F2, this PR F1/F2).
        report["d9_invariants"] = (
            "VERIFIED"
            if decisions
            and len(decisions) == report["planned_attempts"]
            and all(
                isinstance(item.get("d9_invariants"), dict)
                and item["d9_invariants"].get("state") == "VERIFIED"
                for item in decided_rows
            )
            else "NOT_VERIFIED"
        )
        # The same rule for spec §8.1's names: every planned slot decided, every attempt's
        # evidence carrying every name it can decide (#1287).
        report["case_invariants"] = (
            "VERIFIED"
            if decisions
            and len(decisions) == report["planned_attempts"]
            and all(
                isinstance(item.get("case_invariants"), dict)
                and item["case_invariants"].get("state") == "VERIFIED"
                for item in decided_rows
            )
            else "NOT_VERIFIED"
        )
        if coverage_manifest is not None:
            cov_result = evaluate_coverage(
                coverage_manifest,
                tier=tier,
                case_verdicts={f"{v['scenario_id']}/{v['case_id']}": v for v in verdicts},
                attempts=decisions,
                candidate_sha=sha,
                platform=platform,
                backend=backend,
            )
            report["required_coverage_verdict"] = cov_result.state
            report["required_coverage_reason"] = cov_result.reason
            report["required_coverage"] = cov_result.details
        else:
            report["required_coverage_verdict"] = "BLOCKED"
            report["required_coverage_reason"] = "coverage manifest unavailable"
            report["required_coverage"] = {}

        report["recovery_verdict"] = "BLOCKED"
        report["performance_verdict"] = "NO_BASELINE" if pack_valid else "BLOCKED"
        report["legacy_rollout_state"] = "REPORT_ONLY"

        if rate_bar:
            functional_verdict = (
                "PASS"
                if len(decisions) == report["planned_attempts"]
                and (report["counted_passes"] >= 1 or not counted)
                else "FAIL"
            )
        else:
            functional_verdict = (
                "PASS"
                if len(decisions) == report["planned_attempts"]
                and all(item["state"] in ("OBSERVED_PASS", "NOT_COMPARABLE") for item in decisions)
                else "FAIL"
            )
        report["functional_verdict"] = functional_verdict

        if report["cancelled"]:
            # Fail closed: a cancelled run never reports success, even when the signal
            # arrived after the last planned slot was decided, because the operator asked
            # for the run to stop and no receipt was completed under that request.
            started_now = sum(1 for item in report["cases"] if item.get("retry") == 0)
            report["attempts_skipped"] = max(0, report["planned_attempts"] - started_now)
            report["reason"] = (
                "run cancelled before every planned attempt started"
                if len(decisions) != report["planned_attempts"]
                else "run cancelled after every planned attempt; not a completed run"
            )
            return 2
        if rate_bar:
            # §15 decides the Weekly bar, not this stage: every planned slot was decided, so
            # the run reports its rows and rate, and the checkpoint observer refuses a lane
            # without a counted pass. A lane with counted cases still fails here when none of
            # them passed; a probation-only lane runs and leaves that verdict to the observer.
            if len(decisions) == report["planned_attempts"] and (
                report["counted_passes"] >= 1 or not counted
            ):
                # Exit success means the scenario execution stage completed, not
                # that the report grants Weekly checkpoint or release authorization.
                report["reason"] = "local observations only; authenticated proof pending"
                return 0
            report["reason"] = (
                "not every planned Weekly slot was decided"
                if len(decisions) != report["planned_attempts"]
                else "no counted case passed; the Weekly bar is not met"
            )
            return 2
        if len(decisions) == report["planned_attempts"] and all(
            item["state"] in ("OBSERVED_PASS", "NOT_COMPARABLE") for item in decisions
        ):
            report["reason"] = "local observations only; authenticated proof pending"
            return 0
        report["reason"] = "one or more scenario observations failed or were blocked"
        return 2
    except (OSError, ValueError):
        report["reason"] = "reservoir validation or filesystem failed"
        return 2
    finally:
        _write_report(out, report)
        print(
            f"scenario execution: {report['state']} ({report.get('reason', 'blocked')})",
            file=sys.stderr,
        )
