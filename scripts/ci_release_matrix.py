"""Offline, report-only biweekly release-candidate matrix for PPMA issue #1288.

The matrix validates the versioned ``release-matrix-v1`` manifest
(``docs/specs/release-matrix-v1.json``), binds every row to evidence that already exists — a
#988 E2E receipt or a spec §6 manual sign-off — and decides one status per row and one candidate
verdict.  It never calls GitHub, never runs a lane, never touches a ref and never authorizes a
release: every report carries ``release_allowed: false`` until the owner approves a matrix gate
(``docs/specs/regression-scenarios.md`` §13, #1283).  Like ``scripts/ci_cadence.py`` it is a pure
function of its inputs, so a failing row can never be argued green by rerunning it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TypeGuard

try:  # imported by the tests as ``scripts.ci_release_matrix``
    from scripts.ci_capability_probe import platform_name, session_problem
except ImportError:  # ``python3 scripts/ci_release_matrix.py``: scripts/ is then sys.path[0]
    from ci_capability_probe import (  # type: ignore[import-not-found,no-redef]
        platform_name,
        session_problem,
    )

SCHEMA = "ppma-release-matrix-v1"
REPORT_SCHEMA = "ppma-release-matrix-report-v1"
RECEIPT_SCHEMA = "ppma-e2e-evidence-v1"
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
ROW_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
REVISION = re.compile(r"v[1-9][0-9]{0,2}\Z")
CASE_ID = re.compile(r"[a-z0-9-]+/[a-z0-9-]+\Z")
SAFE_TEXT = re.compile(r"[A-Za-z0-9._:/+@ -]{1,120}\Z")
TESTER = re.compile(r"@[A-Za-z0-9][A-Za-z0-9-]{0,38}\Z")
PLATFORMS = frozenset({"linux", "macos", "windows"})
"""The `case.yaml` platform vocabulary (§5.1), kept in step with `tests/scenarios/schema.py`."""
BACKENDS = frozenset({"openai-compat", "claude-code", "jiuwenswarm", "fake"})
SESSIONS = frozenset({"interactive-desktop", "headless"})
EVIDENCE_KINDS = frozenset({"e2e-receipt", "manual-signoff"})
# A row is PASS/FAIL/BLOCKED/STALE/NOT_RUN; a candidate verdict uses the same words.
STATES = ("PASS", "FAIL", "BLOCKED", "STALE", "NOT_RUN")
# Lowest precedence first: the aggregate takes the worst required-row state.
PRECEDENCE = ("PASS", "NOT_RUN", "STALE", "BLOCKED", "FAIL")
ROUTE_PLATFORM = {
    "windows-native": "windows",
    "gui-windows": "windows",
    "offline-check": "linux",
    "synthetic-soak": "linux",
}
"""The subset of #988 routes a row may claim, each bound to the platform it really runs on.

``live-suite`` and ``health-live-smoke`` are absent because neither has a proven runner yet
(``scripts/ci_e2e_evidence.py::route_problem``); a manifest that names one is refused rather
than trusted."""
ROUTE_SESSION = {
    "windows-native": "interactive-desktop",
    "gui-windows": "interactive-desktop",
    "offline-check": "headless",
    "synthetic-soak": "headless",
}
"""What a route can prove: a headless route never stands in for a desktop row (D10)."""
MAX_TIMEOUT_SECONDS = 86_400
MAX_CALLS = 2_000
TOP_KEYS = frozenset({"schema", "revision", "policy", "rows"})
ROW_KEYS = frozenset(
    {
        "id",
        "platform",
        "backend",
        "required",
        "native_display",
        "evidence",
        "executor",
        "timeout_seconds",
        "max_calls",
        "agent",
        "model",
    }
)
SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(
        r"(?i)\b(?:api[_-]?key|secret|password|token)\b[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9]{12,}"
    ),
)
"""Evidence is scanned before it is trusted: a credential never becomes a matrix row (#1288)."""


@dataclass(frozen=True)
class Decision:
    """One fail-closed judgement; a PASS here never permits a release on its own."""

    state: str
    reason: str


@dataclass(frozen=True)
class Row:
    """One cell of the release matrix, as the manifest declares it."""

    id: str
    platform: str
    backend: str
    required: bool
    native_display: bool
    evidence_kind: str
    session: str
    timeout_seconds: int
    max_calls: int
    route: str | None = None
    case: str | None = None
    case_hash: str | None = None
    required_checks: int | None = None
    agent: str | None = None
    model: str | None = None


@dataclass(frozen=True)
class RowResult:
    """The status a row earned, with the reason a reader can audit."""

    id: str
    required: bool
    status: str
    reason: str


@dataclass(frozen=True)
class Report:
    """The whole candidate report; ``release_allowed`` stays False while the matrix is advisory."""

    candidate_sha: str | None
    revision: str | None
    digest: str | None
    verdict: str
    reason: str
    rows: tuple[RowResult, ...] = ()
    unmatched: tuple[str, ...] = ()

    def payload(self) -> dict[str, Any]:
        """A deterministic JSON body: no clock, no path, so two runs of one input agree."""
        return {
            "schema": REPORT_SCHEMA,
            "candidate_sha": self.candidate_sha,
            "manifest": {"schema": SCHEMA, "revision": self.revision, "digest": self.digest},
            "report_only": True,
            "release_allowed": False,
            "verdict": {"state": self.verdict, "reason": self.reason},
            "rows": [
                {
                    "id": row.id,
                    "required": row.required,
                    "status": row.status,
                    "reason": row.reason,
                }
                for row in self.rows
            ],
            "unmatched_evidence": list(self.unmatched),
        }


def _canonical(value: Any) -> bytes:
    text = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str)
    return text.encode()


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _is_int(value: Any) -> TypeGuard[int]:
    """An exact int: ``True`` is a bool, and a boolean is never a budget."""
    return type(value) is int


def _text(value: Any, *, limit: int = 120) -> str | None:
    """Return a bounded, printable single-line string, or None when it is not one."""
    if not isinstance(value, str) or not SAFE_TEXT.fullmatch(value):
        return None
    return value if 0 < len(value) <= limit else None


def _digest_text(value: Any) -> bool:
    return isinstance(value, str) and bool(DIGEST.fullmatch(value))


def contains_secret(value: Any) -> bool:
    """Whether evidence carries something that must never be published."""
    text = json.dumps(value, ensure_ascii=True, sort_keys=True, default=str)
    return any(pattern.search(text) for pattern in SECRET_PATTERNS)


def _parse_row(raw: Any, seen: set[str]) -> tuple[Row | None, str]:
    """Validate one manifest row; every unexpected key is a refusal, not a warning."""
    if not isinstance(raw, Mapping):
        return None, "matrix row is not a mapping"
    unknown = set(raw) - ROW_KEYS
    if unknown:
        return None, f"matrix row names unknown keys {sorted(unknown)}"
    row_id = raw.get("id")
    if not isinstance(row_id, str) or not ROW_ID.fullmatch(row_id):
        return None, "matrix row id is not a stable lower-case slug"
    if row_id in seen:
        return None, f"duplicate matrix row id {row_id}"
    # Every membership test is guarded by a string check: a hand-edited list or mapping must be a
    # refusal, never a `TypeError` that swallows the report (#1288 F2).
    platform = raw.get("platform")
    if not isinstance(platform, str) or platform not in PLATFORMS:
        return None, f"{row_id}: unknown platform"
    backend = raw.get("backend")
    if not isinstance(backend, str) or backend not in BACKENDS:
        return None, f"{row_id}: unknown backend"
    required = raw.get("required")
    native_display = raw.get("native_display")
    if not isinstance(required, bool) or not isinstance(native_display, bool):
        return None, f"{row_id}: required and native_display must be booleans"
    if platform == "macos" and required:
        # §13 D10: macOS rows are optional and never block a release.
        return None, f"{row_id}: a macOS row cannot be required (#1283 D10)"
    if native_display and platform == "linux":
        return None, f"{row_id}: Linux has no native desktop claim to prove"
    executor = raw.get("executor")
    if not isinstance(executor, Mapping) or set(executor) != {"session"}:
        return None, f"{row_id}: executor needs exactly session"
    session = executor.get("session")
    if not isinstance(session, str) or session not in SESSIONS:
        return None, f"{row_id}: executor session is unknown"
    if native_display and session != "interactive-desktop":
        return None, f"{row_id}: a native desktop claim requires an interactive desktop session"
    timeout = raw.get("timeout_seconds")
    if not _is_int(timeout) or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        return None, f"{row_id}: timeout_seconds is out of bounds"
    max_calls = raw.get("max_calls")
    if not _is_int(max_calls) or not 0 <= max_calls <= MAX_CALLS:
        return None, f"{row_id}: max_calls is out of bounds"
    agent = raw.get("agent")
    model = raw.get("model")
    if backend == "fake":
        if max_calls != 0:
            return None, f"{row_id}: the fake backend spends nothing"
    elif _text(agent, limit=60) is None or _text(model) is None:
        return None, f"{row_id}: a live backend needs a pinned agent and model"
    evidence = raw.get("evidence")
    if not isinstance(evidence, Mapping):
        return None, f"{row_id}: evidence is not a mapping"
    kind = evidence.get("kind")
    if not isinstance(kind, str) or kind not in EVIDENCE_KINDS:
        return None, f"{row_id}: unknown evidence kind"
    route = case = case_hash = None
    required_checks = None
    if kind == "e2e-receipt":
        if set(evidence) != {"kind", "route"}:
            return None, f"{row_id}: an E2E row names exactly one route"
        route = evidence.get("route")
        if not isinstance(route, str) or route not in ROUTE_PLATFORM:
            return None, f"{row_id}: unknown or unbound E2E route"
        if ROUTE_PLATFORM[route] != platform:
            return None, f"{row_id}: route {route} runs on another platform"
        if ROUTE_SESSION[route] != session:
            return None, f"{row_id}: route {route} cannot prove a {session} row"
    else:
        if set(evidence) not in (
            {"kind", "case", "case_hash"},
            {"kind", "case", "case_hash", "required_checks"},
        ):
            return None, f"{row_id}: a manual row names exactly one case and its hash"
        if session != "interactive-desktop":
            return None, f"{row_id}: a manual checklist is driven at a desktop"
        case = evidence.get("case")
        if not isinstance(case, str) or not CASE_ID.fullmatch(case):
            return None, f"{row_id}: manual case id must be scenario/case"
        case_hash = evidence.get("case_hash")
        if not _digest_text(case_hash):
            return None, f"{row_id}: manual case hash is not a SHA-256"
        if "required_checks" in evidence:
            required_checks = evidence["required_checks"]
            if not _is_int(required_checks) or not 1 <= required_checks <= 1000:
                return None, f"{row_id}: required_checks is out of bounds"
    seen.add(row_id)
    return (
        Row(
            id=row_id,
            platform=platform,
            backend=backend,
            required=required,
            native_display=native_display,
            evidence_kind=kind,
            session=session,
            timeout_seconds=timeout,
            max_calls=max_calls,
            route=route,
            case=None if case is None else str(case),
            case_hash=None if case_hash is None else str(case_hash),
            required_checks=required_checks,
            agent=None if agent is None else str(agent),
            model=None if model is None else str(model),
        ),
        "",
    )


def parse_manifest(document: Any) -> tuple[tuple[Row, ...], str]:
    """Validate a whole manifest; the returned rows are empty when the reason is not empty."""
    if not isinstance(document, Mapping):
        return (), "manifest is not a mapping"
    if set(document) != TOP_KEYS:
        return (), "manifest names unknown or missing top-level keys"
    if document.get("schema") != SCHEMA:
        return (), "manifest schema is not release-matrix-v1"
    revision = document.get("revision")
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        return (), "manifest revision is not a versioned label"
    policy = document.get("policy")
    if not isinstance(policy, Mapping) or policy.get("status") != "proposed":
        # Report-only until the owner approves the matrix gate: an edited data file alone must
        # never switch a release gate on (#1288, #1283).
        return (), "manifest policy is not marked proposed"
    if policy.get("issue") != 1288 or policy.get("decided_by") != 1283:
        return (), "manifest policy does not name its issues"
    raw_rows = document.get("rows")
    if not isinstance(raw_rows, list) or not raw_rows:
        return (), "manifest has no rows"
    seen: set[str] = set()
    rows: list[Row] = []
    for raw in raw_rows:
        row, reason = _parse_row(raw, seen)
        if row is None:
            return (), reason
        if (
            revision != "v1"
            and row.evidence_kind == "manual-signoff"
            and row.required_checks is None
        ):
            return (), f"{row.id}: manual row requires a checklist count"
        rows.append(row)
    if not any(row.required and row.platform == "windows" for row in rows):
        # §13 D10: Windows is the desktop platform this release must prove by hand.
        return (), "no required Windows row is declared"
    return tuple(rows), ""


def _parse_time(value: Any) -> datetime | None:
    # PyYAML turns an unquoted ``2026-11-03T15:20:00Z`` into a datetime, so both shapes count.
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _earlier(first: datetime, second: datetime) -> bool | None:
    """Compare two stamps, or None when one is naive and the other is zoned."""
    if (first.tzinfo is None) != (second.tzinfo is None):
        return None
    return first < second


def _receipt_status(row: Row, receipt: Mapping[str, Any], sha: str) -> RowResult:
    """Judge one E2E receipt against the row it claims to prove."""

    def result(status: str, reason: str) -> RowResult:
        return RowResult(row.id, row.required, status, reason)

    if contains_secret(receipt):
        return result("BLOCKED", "evidence carries a credential and cannot be published")
    if receipt.get("tested_sha") != sha:
        return result("STALE", "evidence names another candidate SHA")
    runner = receipt.get("runner")
    if not isinstance(runner, Mapping):
        return result("BLOCKED", "evidence has no runner identity")
    # ``runner.os`` is GitHub's spelling (``Linux``) and the row's is the manifest's (``linux``);
    # normalising here keeps the receipt a real executor already published usable (#1284).
    if platform_name(str(runner.get("os") or "")) != platform_name(row.platform):
        return result("BLOCKED", f"evidence ran on {runner.get('os')!r}, not {row.platform}")
    if runner.get("environment") != "self-hosted":
        # #988 already refuses this, and a rerun is never evidence from a hosted shim.
        return result("BLOCKED", "evidence did not come from the self-hosted executor")
    # A route name and ``executor.session`` state a required capability; only the executor's own
    # probe shows it had one. An absent or contradictory probe is BLOCKED, never inferred from
    # the runner label, so a hosted or headless shim cannot prove a desktop row (#1288).
    problem = session_problem(row.session, receipt.get("capabilities"), row.platform)
    if problem is not None:
        return result("BLOCKED", problem)
    if not _digest_text(receipt.get("artifact_digest")):
        return result("BLOCKED", "evidence has no artifact digest")
    budget = receipt.get("budget")
    if not isinstance(budget, Mapping):
        return result("BLOCKED", "evidence has no budget record")
    spent = budget.get("max_calls")
    if not _is_int(spent) or spent > row.max_calls:
        return result("BLOCKED", "evidence budget exceeds the row cap")
    limited = budget.get("timeout_seconds")
    if not _is_int(limited) or limited > row.timeout_seconds:
        return result("BLOCKED", "evidence timeout exceeds the row bound")
    outcome = receipt.get("result")
    if outcome not in STATES:
        return result("BLOCKED", "evidence result is not a matrix state")
    if outcome == "PASS":
        return result("PASS", "the E2E receipt proves the row")
    return result(str(outcome), "the E2E receipt did not prove the row")


def _signoff_status(
    row: Row, signoff: Mapping[str, Any], sha: str, frozen_at: datetime | None
) -> RowResult:
    """Judge one manual sign-off against the row it claims to prove (§6, §13 D10)."""

    def result(status: str, reason: str) -> RowResult:
        return RowResult(row.id, row.required, status, reason)

    if contains_secret(signoff):
        return result("BLOCKED", "the sign-off carries a credential and cannot be published")
    tester = signoff.get("tester")
    if not isinstance(tester, str) or not TESTER.fullmatch(tester):
        # A sign-off is a person taking responsibility: an unsigned one proves nothing (§6).
        return result("BLOCKED", "the sign-off names no tester")
    platform = signoff.get("platform")
    if not isinstance(platform, Mapping) or platform.get("os") != row.platform:
        return result("STALE", "the sign-off names another platform")
    if signoff.get("candidate_sha") != sha:
        return result("STALE", "the sign-off names another candidate SHA")
    if signoff.get("case_hash") != row.case_hash:
        return result("STALE", "the sign-off names another case revision")
    if signoff.get("backend") != row.backend or signoff.get("agent") != row.agent:
        return result("STALE", "the sign-off names another backend or agent")
    if signoff.get("model") != row.model:
        return result("STALE", "the sign-off names another model")
    signed_at = _parse_time(signoff.get("signed_at"))
    if signed_at is None:
        return result("BLOCKED", "the sign-off has no usable timestamp")
    if frozen_at is not None:
        earlier = _earlier(signed_at, frozen_at)
        if earlier is None:
            return result("BLOCKED", "the sign-off and the freeze are not comparable stamps")
        if earlier:
            return result("STALE", "the sign-off predates the candidate freeze")
    if not signoff.get("checked") or not signoff.get("recording"):
        return result("BLOCKED", "the sign-off omits checked boxes or its recording")
    verdict = signoff.get("verdict")
    if verdict == "PASS":
        checked = signoff.get("checked")
        if row.required_checks is not None and (
            not isinstance(checked, list)
            or any(not _is_int(item) for item in checked)
            or sorted(checked) != list(range(1, row.required_checks + 1))
        ):
            return result("BLOCKED", "the sign-off does not cover the complete checklist")
        return result("PASS", "the manual sign-off proves the row")
    if verdict == "FAIL":
        return result("FAIL", "the manual sign-off failed the row")
    return result("BLOCKED", "the sign-off verdict is neither PASS nor FAIL")


def _worse(first: RowResult, second: RowResult) -> RowResult:
    rank = {state: index for index, state in enumerate(PRECEDENCE)}
    return first if rank[first.status] >= rank[second.status] else second


def _same_platform(signoff: Mapping[str, Any], platform: str) -> bool:
    named = signoff.get("platform")
    return isinstance(named, Mapping) and named.get("os") == platform


def _judge_row(
    row: Row,
    receipts: Sequence[Mapping[str, Any]],
    signoffs: Sequence[Mapping[str, Any]],
    sha: str,
    frozen_at: datetime | None,
) -> RowResult:
    """Decide one row from every piece of evidence that names it."""
    if row.evidence_kind == "e2e-receipt":
        results = [
            _receipt_status(row, receipt, sha)
            for receipt in receipts
            if receipt.get("schema") == RECEIPT_SCHEMA and receipt.get("route") == row.route
        ]
        if not results:
            return RowResult(row.id, row.required, "NOT_RUN", "no E2E receipt names this row")
    else:
        results = [
            _signoff_status(row, signoff, sha, frozen_at)
            for signoff in signoffs
            if signoff.get("case") == row.case and _same_platform(signoff, row.platform)
        ]
        if not results:
            # §13 D10: an absent sign-off is missing infrastructure, never "not run".
            return RowResult(row.id, row.required, "BLOCKED", "the manual sign-off is missing")
    # Two documents that disagree prove nothing: the row takes the worst of them, never the
    # majority, so one PASS never outvotes a FAIL, a BLOCKED or a STALE for the same row.
    decision = results[0]
    for other in results[1:]:
        decision = _worse(decision, other)
    return decision


def evaluate(
    *,
    manifest: Any,
    receipts: Iterable[Any],
    signoffs: Iterable[Any],
    candidate_sha: str,
    frozen_at: datetime | None = None,
) -> Report:
    """Decide the whole candidate; every refusal path keeps its own reason."""
    rows, reason = parse_manifest(manifest)
    if not rows:
        return Report(
            candidate_sha if isinstance(candidate_sha, str) else None,
            None,
            None,
            "BLOCKED",
            reason,
        )
    if not isinstance(candidate_sha, str) or not SHA.fullmatch(candidate_sha):
        return Report(None, None, None, "BLOCKED", "candidate SHA is not a full commit SHA")
    digest = _digest(manifest)
    revision = str(manifest["revision"])
    receipts_list = [item for item in receipts if isinstance(item, Mapping)]
    signoffs_list = [item for item in signoffs if isinstance(item, Mapping)]
    results = tuple(
        _judge_row(row, receipts_list, signoffs_list, candidate_sha, frozen_at) for row in rows
    )
    # Only bounded identifiers from clean documents may reach the report: a hostile or unhashable
    # value is dropped rather than echoed, and an unhashable one would crash the run (#1288 F3, F5).
    claimed = {
        value
        for item in (*receipts_list, *signoffs_list)
        if not contains_secret(item)
        for value in (item.get("route"), item.get("case"))
        if isinstance(value, str) and _text(value, limit=60) is not None
    }
    known = {row.route for row in rows if row.route} | {row.case for row in rows if row.case}
    unmatched = tuple(sorted(value for value in claimed if value not in known))
    required = [result for result in results if result.required]
    if not required:
        return Report(
            candidate_sha,
            revision,
            digest,
            "BLOCKED",
            "no required row is declared",
            results,
            unmatched,
        )
    for state in reversed(PRECEDENCE[1:]):
        blocking = [result for result in required if result.status == state]
        if blocking:
            return Report(
                candidate_sha,
                revision,
                digest,
                state,
                f"required row {blocking[0].id} is {state}: {blocking[0].reason}",
                results,
                unmatched,
            )
    return Report(
        candidate_sha,
        revision,
        digest,
        "PASS",
        "every required row is PASS on this candidate",
        results,
        unmatched,
    )


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _load_yaml(path: Path) -> Any:
    # The CLI accepts authored YAML when PyYAML is installed; the trusted release
    # reader imports this module on a stdlib-only runner and consumes JSON artifacts.
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None


def _evidence_files(directory: Path | None, suffix: str) -> list[Path]:
    """Every evidence file below ``directory``: spec §7.3 nests sign-offs by scenario and case."""
    if directory is None or not directory.is_dir():
        return []
    return sorted(path for path in directory.rglob(f"*{suffix}") if path.is_file())


def main(argv: Sequence[str] | None = None) -> int:
    """Write one report-only candidate report; no exit code is a release permission."""
    parser = argparse.ArgumentParser(prog="ci_release_matrix", description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--candidate", required=True, help="the frozen candidate's full SHA")
    parser.add_argument("--receipts", type=Path, help="directory of #988 receipt JSON files")
    parser.add_argument("--signoffs", type=Path, help="directory of §6 sign-off YAML files")
    parser.add_argument("--frozen-at", help="ISO time the candidate was frozen; older stamps stale")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    frozen_at = _parse_time(args.frozen_at) if args.frozen_at else None
    if args.frozen_at and frozen_at is None:
        report = Report(
            args.candidate, None, None, "BLOCKED", "--frozen-at is not an ISO timestamp"
        )
    else:
        report = evaluate(
            manifest=_load_json(args.manifest),
            receipts=[_load_json(path) for path in _evidence_files(args.receipts, ".json")],
            signoffs=[_load_yaml(path) for path in _evidence_files(args.signoffs, ".yaml")],
            candidate_sha=args.candidate,
            frozen_at=frozen_at,
        )
    body = json.dumps(report.payload(), indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(body, encoding="utf-8")
    else:
        sys.stdout.write(body)
    print(f"{report.verdict}: {report.reason} (report-only; no release is authorized)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
