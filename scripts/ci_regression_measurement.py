"""Trusted per-task measurement join and durable benchmark history (#2052).

This is the measurement mechanism #1287's release evidence and the M6
benchmark pack (#2061) consume. It joins trusted per-scenario reports into a
per-task measurement payload (the shape ``scripts/ci_regression_promotion.py``
verifies), authenticating every identity dimension before a benchmark is
published, qualifying only complete quality-qualified cohorts for reference
establishment (#2053), and retaining append-only authenticated history beyond
30-day Actions artifacts.

No model or network call and no GitHub write. All inputs must already be
authenticated by the caller (Actions run/attempt, candidate SHA, environment
fingerprint, price and measurement-source pins). Missing usage, truncated
output, mismatched price/source, tampered archives or duplicate imports are
BLOCKED/NO_BASELINE — never zero, never a new best.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from scripts.ci_regression_metrics import (
    HASH_RE,
    SECRET_RE,
    SHA_RE,
    MetricsError,
    _history_lock,
    _identifier,
    _load_history,
    _load_history_unlocked,
    _metric,
    _nonempty,
    _read_json,
    _reject_unsafe_history_paths,
    _timestamp,
)

ARCHIVE_FORMAT = 1
ARCHIVE_MANIFEST = "manifest.json"
# History content subtrees carried by a durable archive. ``records`` holds the
# sanitized per-run cohort records; ``references``, ``bridges`` and ``resets``
# carry the best-verified reference state and its audited provenance.
ARCHIVE_SUBDIRS = ("records", "references", "bridges", "resets")
ARCHIVE_MARKER = ".actions-workflow.json"
RESTORE_RECEIPT = ".archive-restore.json"
RESTORE_RECEIPT_MODE = "digest-verified archive restore (#2052)"
LEDGER_STATES = ("PASS", "FAIL", "BLOCKED")
USAGE_CLASSES = ("product", "judge", "ci")
# A reference-establishing cohort must measure every one of these on every
# planned first attempt; a correctness-majority PASS with a missing or failed
# measurement does not qualify (#2052).
REQUIRED_MEASUREMENTS = ("model_calls", "input_tokens", "output_tokens", "wall_seconds")
PLANNED_REPEATS = 3
# Per-attempt usage fields carried in the physical ledger. Cache subsets stay
# listed separately; input-token totals never have cache added to them.
LEDGER_COUNTER_FIELDS = (
    "model_calls",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)
LEDGER_COST_FIELD = "cost_usd"
LEDGER_LATENCY_FIELDS = (
    "wall_seconds",
    "queue_seconds",
    "first_answer_seconds",
    "complete_seconds",
)
_LEDGER_NUMERIC_FIELDS = (*LEDGER_COUNTER_FIELDS, LEDGER_COST_FIELD, *LEDGER_LATENCY_FIELDS)
# Every totals block: exact integer counter sums, cache sums kept apart from
# input/output, wall-time total, and USD settled with fsum. There is
# deliberately no ``total_tokens``: provider input totals may already include
# cache hits, so summing cache into input would double-count (#2052).
TOTALS_FIELDS = (
    "model_calls",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "wall_seconds",
    "cost_usd",
)
MEASUREMENT_STATES = ("PASS", "FAIL", "BLOCKED", "STALE")
_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


def _usage_class(value: Any) -> str:
    if value not in USAGE_CLASSES:
        raise MetricsError("invalid usage class in measurement ledger")
    return cast(str, value)


def _ledger_counter(value: Any, name: str) -> int | None:
    """Validate one nullable integer counter; absent stays absent."""
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise MetricsError(f"{name} must be a non-negative integer or null")
    return value


def _ledger_number(value: Any, name: str) -> float | None:
    """Validate one nullable finite measurement; absent stays absent."""
    if value is None:
        return None
    number = _metric(value, name)
    if number is None:
        raise MetricsError(f"{name} must be a finite non-negative number or null")
    return number


def _common_identity(
    report: Mapping[str, Any], sha: str, *, run_id: str, tier: str
) -> dict[str, str]:
    """Authenticate the run-level identity one scenario report claims.

    The report must belong to the pinned candidate SHA and the pinned
    Actions run/attempt and cadence: a report from another attempt of the
    same commit, or another tier's run, is foreign evidence and is refused.
    """
    if report.get("sha") != sha or report.get("run_id") != run_id or report.get("tier") != tier:
        raise MetricsError(
            "stale measurement report identity: evidence belongs to another run or commit"
        )
    pin = report.get("evidence_pin")
    if not isinstance(pin, Mapping):
        raise MetricsError("measurement report row has no evidence pin")
    if pin.get("sha") != sha:
        raise MetricsError("measurement report pin belongs to another commit")
    identity = {
        field: _identifier(pin.get(field), field)
        for field in ("platform", "backend", "agent", "model")
    }
    judge_model, rubric = pin.get("judge_model"), pin.get("rubric_version")
    if (judge_model is None) != (rubric is None):
        raise MetricsError("measurement report row has a partial judge/rubric pin")
    if judge_model is not None:
        identity["judge_model"] = _identifier(judge_model, "judge_model")
        identity["rubric_revision"] = _identifier(rubric, "rubric_version")
    return identity


def _case_identity(
    case_row: Mapping[str, Any],
    *,
    scenario_id: str,
    common: Mapping[str, str],
    sha_ref: str,
) -> tuple[str, dict[str, str]]:
    """Authenticate one case's fixture hash and per-case pin agreement.

    When the run pins a judge, every case must carry the same judge/rubric
    identity. When the run leaves the judge unpinned (multi-case reports
    carry per-case judge pins and a nulled run-level judge), each case's own
    judge pin is validated independently instead of being read as "no judge".
    """
    case_id = _nonempty(case_row.get("id"), "case.id")
    if not _ID_RE.fullmatch(case_id) or SECRET_RE.search(case_id):
        raise MetricsError("unsafe case identity in measurement evidence")
    pin = case_row.get("evidence_pin")
    if not isinstance(pin, Mapping):
        raise MetricsError("measurement case row has no evidence pin")
    if pin.get("sha") != sha_ref:
        raise MetricsError("measurement case pin belongs to another commit")
    for field in ("platform", "backend", "agent", "model"):
        if pin.get(field) != common.get(field):
            raise MetricsError("measurement case pin disagrees with the run identity")
    case_judge, case_rubric = pin.get("judge_model"), pin.get("rubric_version")
    if (case_judge is None) != (case_rubric is None):
        raise MetricsError("measurement case row has a partial judge/rubric pin")
    if case_judge is not None:
        case_judge = _identifier(case_judge, "judge_model")
        case_rubric = _identifier(case_rubric, "rubric_version")
    if common.get("judge_model") is not None and (
        case_judge != common.get("judge_model") or case_rubric != common.get("rubric_revision")
    ):
        raise MetricsError("measurement case rubric pin disagrees with the run identity")
    case_hash = pin.get("case_hash")
    if not isinstance(case_hash, str) or not HASH_RE.fullmatch(case_hash):
        raise MetricsError("case_hash must be SHA-256 of executable case and fixtures")
    identity = {
        "case_hash": case_hash,
        "backend": common["backend"],
        "model": common["model"],
        "rubric_revision": case_rubric or "none",
    }
    return case_id, identity


def _ledger_row(
    attempt: Mapping[str, Any],
    *,
    price_revision: str | None,
    measurement_source: str,
) -> dict[str, Any]:
    """Project one physical attempt with explicit unknowns and pinned provenance."""
    repeat, retry = attempt.get("repeat"), attempt.get("retry")
    if type(repeat) is not int or not 1 <= repeat <= PLANNED_REPEATS:
        raise MetricsError("invalid repeat number in measurement attempt")
    if type(retry) is not int or not 0 <= retry <= 1:
        raise MetricsError("invalid retry marker in measurement attempt")
    verdict = attempt.get("verdict")
    if verdict not in MEASUREMENT_STATES:
        raise MetricsError("unknown attempt state in measurement evidence")
    metrics = attempt.get("metrics")
    if not isinstance(metrics, Mapping):
        raise MetricsError("measurement attempt has no metrics")
    row: dict[str, Any] = {
        "repeat": repeat,
        "retry": retry,
        # Stale evidence is blocked evidence: both stay visible, neither passes.
        "state": "BLOCKED" if verdict == "STALE" else verdict,
        "usage_class": _usage_class(attempt.get("usage_class", "product")),
        "hard_failure": attempt.get("hard_failure") is True,
        "price_revision": price_revision,
        "measurement_source": measurement_source,
    }
    for name in LEDGER_COUNTER_FIELDS:
        row[name] = _ledger_counter(metrics.get(name), name)
    for name in LEDGER_LATENCY_FIELDS:
        row[name] = _ledger_number(metrics.get(name), name)
    row[LEDGER_COST_FIELD] = _ledger_number(metrics.get(LEDGER_COST_FIELD), LEDGER_COST_FIELD)
    if row[LEDGER_COST_FIELD] is not None and price_revision is None:
        raise MetricsError("missing_price_provenance: cost without a pinned price revision")
    return row


def _ledger_totals(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Sum every physical attempt exactly; USD settles with fsum.

    Product and overhead classes are totaled separately: judge/CI overhead is
    never folded into product cost. Cache subsets are never added into input
    or output token totals. A field any attempt left unknown stays ``None``
    for the whole class: a partial total would read as exact and understate
    the run's real spend.
    """
    totals: dict[str, Any] = {}
    for usage_class in USAGE_CLASSES:
        class_rows = [row for row in rows if row.get("usage_class", "product") == usage_class]
        block: dict[str, Any] = {"attempts": len(class_rows)}
        for name in LEDGER_COUNTER_FIELDS:
            block[name] = (
                sum(cast(int, row.get(name)) for row in class_rows)
                if all(row.get(name) is not None for row in class_rows)
                else None
            )
        for name in (LEDGER_COST_FIELD, "wall_seconds"):
            block[name] = (
                math.fsum(cast(float, row.get(name)) for row in class_rows)
                if all(row.get(name) is not None for row in class_rows)
                else None
            )
        totals[usage_class] = block
    return totals


def _ledger_hard_failure(ledger: Sequence[Mapping[str, Any]]) -> str:
    """The hard-invariant verdict re-derived from the ledger's own rows."""
    return "FAIL" if any(row.get("hard_failure") is True for row in ledger) else "PASS"


def qualified_cohort(case_measurement: Mapping[str, Any]) -> dict[str, Any] | None:
    """The quality-qualified cohort, or ``None`` when incomplete.

    Qualification requires an active, PASS case and exactly the three planned
    first attempts (retry=0, repeats 1-3), every one PASS with every required
    measurement present, and no hard-invariant failure anywhere in the
    physical ledger. A correctness-majority PASS with a missing, failed or
    truncated measurement does not qualify, and neither does a probation,
    quarantined, retired or case-failed row: missing stays missing, never
    zero, and an unqualified cohort can never establish or improve a
    reference. The hard-invariant verdict is recomputed from the ledger rows
    themselves, never taken from the payload's own claim.
    """
    ledger = case_measurement.get("physical_attempts")
    if not isinstance(ledger, list) or _ledger_hard_failure(ledger) != "PASS":
        return None
    if case_measurement.get("status") != "active":
        return None
    if case_measurement.get("state") != "PASS":
        return None
    first: dict[int, Mapping[str, Any]] = {}
    for row in ledger:
        if not isinstance(row, Mapping):
            return None
        # Judge/CI overhead never qualifies or contaminates a product cohort.
        if row.get("usage_class", "product") != "product":
            continue
        if row.get("retry") == 0 and type(row.get("repeat")) is int:
            first[row["repeat"]] = row
    if set(first) != set(range(1, PLANNED_REPEATS + 1)):
        return None
    samples: list[Mapping[str, Any]] = []
    for repeat in range(1, PLANNED_REPEATS + 1):
        row = first[repeat]
        if row.get("state") != "PASS":
            return None
        if any(row.get(name) is None for name in REQUIRED_MEASUREMENTS):
            return None
        samples.append(row)
    medians: dict[str, Any] = {}
    for name in (*REQUIRED_MEASUREMENTS, *LEDGER_LATENCY_FIELDS, LEDGER_COST_FIELD):
        series = [row[name] for row in samples]
        if all(value is not None for value in series):
            ordered = sorted(float(cast(float, value)) for value in series)
            medians[name] = ordered[1]
    for name in LEDGER_COUNTER_FIELDS:
        if name in REQUIRED_MEASUREMENTS:
            continue
        series = [row[name] for row in samples]
        if all(value is not None for value in series):
            ordered = sorted(int(cast(int, value)) for value in series)
            medians[name] = ordered[1]
    return {
        "repeat_count": PLANNED_REPEATS,
        "medians": medians,
        "finished_at": case_measurement.get("finished_at"),
    }


def _case_measurement(
    case_row: Mapping[str, Any],
    *,
    scenario_id: str,
    common: Mapping[str, str],
    sha_ref: str,
    finished_at: str,
    environment_id: str,
    price_revision: str | None,
    measurement_source: str,
) -> tuple[str, dict[str, Any]]:
    """Authenticate and join one case's physical attempt ledger."""
    case_id, identity = _case_identity(
        case_row, scenario_id=scenario_id, common=common, sha_ref=sha_ref
    )
    full_id = f"{scenario_id}/{case_id}"
    status = case_row.get("status")
    if status not in ("active", "probation", "quarantined", "retired"):
        raise MetricsError("unknown case status in measurement evidence")
    verdict = case_row.get("verdict")
    if verdict not in MEASUREMENT_STATES:
        raise MetricsError("unknown case verdict in measurement evidence")
    attempts = case_row.get("attempts")
    if not isinstance(attempts, list):
        raise MetricsError("measurement case has no attempt evidence")
    if not attempts:
        # Unexecuted non-active cases are skipped by the caller before this
        # point; an active case with no physical attempts is incomplete.
        raise MetricsError("active measurement case has no physical attempt evidence")
    ledger = [
        _ledger_row(
            attempt,
            price_revision=price_revision,
            measurement_source=measurement_source,
        )
        for attempt in attempts
        if isinstance(attempt, Mapping)
    ]
    if len(ledger) != len(attempts):
        raise MetricsError("invalid attempt row in measurement evidence")
    slots = {(row["repeat"], row["retry"]) for row in ledger}
    if len(slots) != len(ledger):
        raise MetricsError("duplicate physical attempt identity in measurement ledger")
    sources = {row["measurement_source"] for row in ledger}
    if len(sources) != 1:
        raise MetricsError("mixed measurement sources in one case; refusing comparison")
    hard = _ledger_hard_failure(ledger)
    totals = _ledger_totals(ledger)
    pins = {
        "case_hash": identity["case_hash"],
        "backend": common["backend"],
        "model": common["model"],
        "environment": environment_id,
        "price_revision": price_revision or "none",
        "measurement_source": measurement_source,
        "rubric_revision": identity["rubric_revision"],
        "reference_revision": "none",
    }
    measurement: dict[str, Any] = {
        "pins": pins,
        "state": "BLOCKED" if verdict == "STALE" else verdict,
        "status": status,
        "hard_invariants": hard,
        "physical_ledger_complete": True,
        "physical_attempts": ledger,
        "totals": totals["product"],
        "overhead": {
            "state": "NOT_SEPARATELY_MEASURED"
            if totals["judge"]["attempts"] == 0 and totals["ci"]["attempts"] == 0
            else "MEASURED",
            "totals": None
            if totals["judge"]["attempts"] == 0 and totals["ci"]["attempts"] == 0
            else {name: totals[name] for name in ("judge", "ci")},
        },
        "finished_at": finished_at,
    }
    cohort = qualified_cohort(measurement)
    measurement["qualified"] = cohort is not None
    # Baseline-facing metrics come only from the quality-qualified cohort; an
    # incomplete or unqualified case publishes no metrics, never zeros.
    measurement["metrics"] = cohort["medians"] if cohort is not None else {}
    return full_id, measurement


def join_task_measurements(
    reports: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    sha: str,
    tier: str,
    run_id: str,
    started_at: Any,
    finished_at: Any,
    environment: Mapping[str, Any],
    environment_id: str,
    price_revision: str | None,
    measurement_source: str,
) -> dict[str, Any]:
    """Join trusted reports into the per-task measurement payload (#2052).

    Every identity dimension — run/attempt, candidate SHA, case/fixture,
    backend, model, environment, measurement source, price revision and
    rubric — is authenticated before anything is published. All inputs must
    already be authenticated by the caller; this function trusts no local
    cache, no artifact-supplied run identity and no self-reported provenance.
    """
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise MetricsError("requires a full lowercase commit SHA")
    if tier not in ("weekly", "biweekly"):
        raise MetricsError("a benchmark cohort plans three repeats on a weekly cadence")
    run_id = _identifier(run_id, "run_id")
    started, finished = _timestamp(started_at), _timestamp(finished_at)
    if started > finished:
        raise MetricsError("run finishes before it starts")
    finished_iso = finished.isoformat()
    source = _identifier(measurement_source, "measurement_source")
    revision = None if price_revision is None else _identifier(price_revision, "price_revision")
    if not isinstance(environment, Mapping):
        raise MetricsError("environment fingerprint is mandatory")
    for field in ("os_version", "architecture", "runner_class"):
        _identifier(environment.get(field), f"environment.{field}")
    env_id = _identifier(environment_id, "environment.id")
    if not reports:
        raise MetricsError("no trusted scenario reports to join")
    cases: dict[str, Any] = {}
    common: dict[str, str] | None = None
    seen_hashes: set[str] = set()
    for scenario_id, report in reports:
        if not isinstance(scenario_id, str) or not _ID_RE.fullmatch(scenario_id):
            raise MetricsError("unsafe scenario identity in measurement evidence")
        if SECRET_RE.search(scenario_id):
            raise MetricsError("unsafe scenario identity in measurement evidence")
        identity = _common_identity(report, sha, run_id=run_id, tier=tier)
        if common is None:
            common = identity
        elif identity != common:
            raise MetricsError("scenario reports disagree on the run identity pin")
        rows = report.get("cases")
        if not isinstance(rows, list):
            raise MetricsError("measurement report has no case evidence")
        for row in rows:
            if not isinstance(row, Mapping):
                raise MetricsError("invalid case row in measurement evidence")
            attempts = row.get("attempts")
            if attempts == []:
                status = row.get("status")
                if status not in ("active", "probation", "quarantined", "retired"):
                    raise MetricsError("unknown case status in measurement evidence")
                if status == "active":
                    # An active case with no physical attempts is incomplete;
                    # fall through to the explicit refusal.
                    pass
                else:
                    # The green envelope legitimately excludes an unexecuted
                    # non-active case; with no physical usage there is nothing
                    # to account and nothing that can qualify, so it never
                    # blocks the join of the cases that did execute. Its
                    # identity is still authenticated so a reused fixture
                    # hash cannot hide under an unexecuted ID.
                    _, skipped_identity = _case_identity(
                        row, scenario_id=scenario_id, common=common, sha_ref=sha
                    )
                    skipped_hash = skipped_identity["case_hash"]
                    if skipped_hash in seen_hashes:
                        raise MetricsError(
                            "measurement evidence reuses one case hash under several IDs"
                        )
                    seen_hashes.add(skipped_hash)
                    continue
            full_id, measurement = _case_measurement(
                row,
                scenario_id=scenario_id,
                common=common,
                sha_ref=sha,
                finished_at=finished_iso,
                environment_id=env_id,
                price_revision=revision,
                measurement_source=source,
            )
            if full_id in cases:
                raise MetricsError("duplicate case identity in measurement evidence")
            case_hash = measurement["pins"]["case_hash"]
            if case_hash in seen_hashes:
                raise MetricsError("measurement evidence reuses one case hash under several IDs")
            seen_hashes.add(case_hash)
            cases[full_id] = measurement
    if common is None or not cases:
        raise MetricsError("no trusted scenario reports to join")
    json.dumps(cases, allow_nan=False)
    return {
        "format": 1,
        "sha": sha,
        "tier": tier,
        "run_id": run_id,
        "started_at": started.isoformat(),
        "finished_at": finished_iso,
        "measurement_source": source,
        "price_revision": revision,
        "identity": dict(common),
        "cases": cases,
    }


def eligible_cohorts(measurement: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The quality-qualified cohorts one measurement contributes to #2053.

    Only qualified cases yield a cohort; unqualified cases are omitted, so a
    correctness-majority PASS with missing or failed measurements can never
    establish or improve a reference.
    """
    cases = measurement.get("cases")
    if not isinstance(cases, Mapping):
        raise MetricsError("invalid measurement payload")
    cohorts: list[dict[str, Any]] = []
    for case_id, case_measurement in cases.items():
        if not isinstance(case_measurement, Mapping):
            raise MetricsError("invalid measurement case row")
        cohort = qualified_cohort(case_measurement)
        if cohort is not None:
            cohorts.append(
                {
                    "case_id": case_id,
                    "sha": measurement.get("sha"),
                    "run_id": measurement.get("run_id"),
                    "finished_at": cohort["finished_at"],
                    "medians": cohort["medians"],
                }
            )
    return cohorts


def validate_measurement_payload(payload: Any) -> dict[str, Any]:
    """Re-validate a joined payload without trusting its producer.

    Used before staging a measurement next to published records and before an
    archive restore trusts restored content: shape, pins, ledger accounting,
    hard invariants, case state and qualification are recomputed from the
    payload's own rows. Lifecycle status is the payload's own claim, checked
    for shape and consistency but only the trusted join can authenticate it
    against the scenario report; the qualification gate ensures only
    claimed-active, internally consistent cases yield metrics.
    """
    if not isinstance(payload, Mapping):
        raise MetricsError("measurement payload must be a JSON object")
    sha = payload.get("sha")
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise MetricsError("measurement payload needs a full lowercase commit SHA")
    cases = payload.get("cases")
    if not isinstance(cases, Mapping) or not cases:
        raise MetricsError("measurement payload has no case evidence")
    measurement_source = _identifier(payload.get("measurement_source"), "measurement_source")
    price_revision = payload.get("price_revision")
    if price_revision is not None:
        price_revision = _identifier(price_revision, "price_revision")
    _timestamp(payload.get("started_at"))
    _timestamp(payload.get("finished_at"))
    seen_hashes: set[str] = set()
    for case_id, case_measurement in cases.items():
        if not isinstance(case_id, str) or "/" not in case_id:
            raise MetricsError("invalid measurement case identity")
        if not isinstance(case_measurement, Mapping):
            raise MetricsError("invalid measurement case row")
        pins = case_measurement.get("pins")
        if not isinstance(pins, Mapping):
            raise MetricsError("measurement case has no pins")
        for key in (
            "case_hash",
            "backend",
            "model",
            "environment",
            "price_revision",
            "measurement_source",
            "rubric_revision",
            "reference_revision",
        ):
            if not isinstance(pins.get(key), str) or not pins[key]:
                raise MetricsError(f"measurement case pin {key} is missing")
        if not HASH_RE.fullmatch(cast(str, pins["case_hash"])):
            raise MetricsError("measurement case_hash must be a SHA-256 digest")
        if pins["measurement_source"] != measurement_source:
            raise MetricsError("measurement case source disagrees with the payload pin")
        if (pins["price_revision"] == "none") != (price_revision is None):
            raise MetricsError("measurement case price pin disagrees with the payload")
        if pins["case_hash"] in seen_hashes:
            raise MetricsError("measurement evidence reuses one case hash under several IDs")
        seen_hashes.add(cast(str, pins["case_hash"]))
        if case_measurement.get("status") not in ("active", "probation", "quarantined", "retired"):
            raise MetricsError("unknown case status in measurement payload")
        ledger = case_measurement.get("physical_attempts")
        if not isinstance(ledger, list) or not ledger:
            raise MetricsError("measurement case has no physical attempt ledger")
        slots: set[tuple[Any, Any]] = set()
        for row in ledger:
            if not isinstance(row, Mapping):
                raise MetricsError("invalid ledger row in measurement payload")
            slot = (row.get("repeat"), row.get("retry"))
            if (
                type(slot[0]) is not int
                or not 1 <= slot[0] <= PLANNED_REPEATS
                or type(slot[1]) is not int
                or not 0 <= slot[1] <= 1
                or slot in slots
            ):
                raise MetricsError("duplicate or invalid physical attempt identity")
            slots.add(slot)
            if row.get("state") not in LEDGER_STATES:
                raise MetricsError("unknown attempt state in measurement evidence")
            if row.get("measurement_source") != measurement_source:
                raise MetricsError("mixed measurement sources in one case; refusing comparison")
            if (row.get("price_revision") or "none") != pins["price_revision"]:
                raise MetricsError("mismatched price revision in measurement ledger")
            if row.get(LEDGER_COST_FIELD) is not None and pins["price_revision"] == "none":
                raise MetricsError("missing_price_provenance: cost without a pinned price revision")
            if row.get("usage_class", "product") not in USAGE_CLASSES:
                raise MetricsError("invalid usage class in measurement ledger")
            if type(row.get("hard_failure")) is not bool:
                raise MetricsError("invalid hard-failure marker in measurement ledger")
            for name in LEDGER_COUNTER_FIELDS:
                _ledger_counter(row.get(name), name)
            for name in (*LEDGER_LATENCY_FIELDS, LEDGER_COST_FIELD):
                _ledger_number(row.get(name), name)
        recomputed_hard = _ledger_hard_failure([row for row in ledger if isinstance(row, Mapping)])
        if case_measurement.get("hard_invariants") != recomputed_hard:
            raise MetricsError("measurement hard invariants disagree with the physical ledger")
        # The case state is the correctness verdict the vote layer decided
        # (a weekly 2-of-3 PASS legitimately carries a FAIL row; a missing
        # repeat yields BLOCKED with the present rows PASS), so it cannot be
        # reconciled against row states. It is shape-checked only: the
        # qualification gate recomputes repeat structure from the ledger, so
        # a claimed PASS cannot manufacture a cohort, and #2054 reconciles
        # attempts independently.
        if case_measurement.get("state") not in LEDGER_STATES:
            raise MetricsError("unknown case state in measurement payload")
        recomputed = _ledger_totals([dict(row) for row in ledger if isinstance(row, Mapping)])
        totals = case_measurement.get("totals")
        if not isinstance(totals, Mapping) or dict(totals) != recomputed["product"]:
            raise MetricsError("measurement totals disagree with the physical ledger")
        overhead = case_measurement.get("overhead")
        expected_overhead_totals = (
            None
            if recomputed["judge"]["attempts"] == 0 and recomputed["ci"]["attempts"] == 0
            else {name: recomputed[name] for name in ("judge", "ci")}
        )
        expected_overhead_state = (
            "NOT_SEPARATELY_MEASURED" if expected_overhead_totals is None else "MEASURED"
        )
        if not isinstance(overhead, Mapping):
            raise MetricsError("measurement overhead block is missing")
        if overhead.get("state") != expected_overhead_state or (
            overhead.get("totals") != expected_overhead_totals
        ):
            raise MetricsError("measurement overhead disagrees with the physical ledger")
        cohort = qualified_cohort(case_measurement)
        if (cohort is not None) != (case_measurement.get("qualified") is True):
            raise MetricsError("measurement qualification flag disagrees with the ledger")
        expected_metrics = cohort["medians"] if cohort is not None else {}
        if case_measurement.get("metrics") != expected_metrics:
            raise MetricsError("measurement metrics disagree with the physical ledger")
    json.dumps(payload, allow_nan=False)
    return dict(payload)


def _archive_member_paths(archive: Path) -> list[Path]:
    members: list[Path] = []
    for name in (*ARCHIVE_SUBDIRS, ARCHIVE_MARKER):
        path = archive / name
        if name == ARCHIVE_MARKER:
            if path.exists():
                members.append(path)
            continue
        directory = path
        if not directory.exists():
            continue  # An empty subtree archives as absent, never as invented.
        if directory.is_symlink() or not directory.is_dir():
            raise MetricsError(f"unsafe metric archive member in {name}")
        for file in sorted(directory.glob("*.json")):
            if file.is_symlink() or not file.is_file():
                raise MetricsError(f"unsafe metric archive member in {name}")
            members.append(file)
    return members


def export_history_archive(
    history: Path,
    archive_dir: Path,
    *,
    provenance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Snapshot the authenticated history as a portable, digest-sealed archive.

    The manifest lists the SHA-256 of every record, reference, bridge, reset
    and lane-binding file. A restore on another runner re-verifies every byte
    against the manifest: a local cache or an unverified copy is never a trust
    shortcut. Export holds the history lock so the snapshot is consistent.
    """
    _reject_unsafe_history_paths(history)
    if not history.is_dir():
        raise MetricsError("metric history directory unavailable")
    if archive_dir.is_symlink() or archive_dir.exists():
        raise MetricsError("metric archive output must be a new directory")
    if provenance is not None:
        for field in ("workflow", "actions_run_id", "attempt", "sha", "artifact_sha256"):
            if provenance.get(field) in (None, ""):
                raise MetricsError(f"archive provenance is missing {field}")
        if not isinstance(provenance.get("sha"), str) or not SHA_RE.fullmatch(provenance["sha"]):
            raise MetricsError("archive provenance needs a full lowercase commit SHA")
        if not isinstance(provenance.get("artifact_sha256"), str) or not HASH_RE.fullmatch(
            provenance["artifact_sha256"]
        ):
            raise MetricsError("archive provenance needs a SHA-256 artifact digest")
    with _history_lock(history):
        members = _archive_member_paths(history)
        if not members:
            raise MetricsError("metric history has no exportable content")
        digests: dict[str, str] = {}
        payload_sizes: dict[str, int] = {}
        staged: Path | None = None
        try:
            staged = Path(tempfile.mkdtemp(prefix=".metric-archive-", dir=archive_dir.parent))
            for member in members:
                relative = member.relative_to(history)
                destination = staged / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                data = member.read_bytes()
                digests[relative.as_posix()] = hashlib.sha256(data).hexdigest()
                payload_sizes[relative.as_posix()] = len(data)
                destination.write_bytes(data)
            manifest = {
                "format": ARCHIVE_FORMAT,
                "created_at": datetime.now(UTC).isoformat(),
                "history_files": len(digests),
                "digests": digests,
                "sizes": payload_sizes,
                "provenance": dict(provenance) if provenance is not None else None,
                "retention": (
                    "durable cross-runner copy of authenticated metric history; "
                    "restore re-verifies every digest before trusting content"
                ),
            }
            (staged / ARCHIVE_MANIFEST).write_text(
                json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            os.chmod(staged, 0o755)
            for sub in staged.rglob("*"):
                os.chmod(sub, 0o755 if sub.is_dir() else 0o644)
            os.rename(staged, archive_dir)
            staged = None
        except BaseException:
            if staged is not None and staged.exists():
                shutil.rmtree(staged, ignore_errors=True)
            raise
    return {
        "state": "ARCHIVE_EXPORTED",
        "archive": str(archive_dir),
        "files": len(digests),
        "mode": "durable-sanitized-history",
    }


def _verify_manifest(archive: Path) -> dict[str, Any]:
    if archive.is_symlink() or not archive.is_dir():
        raise MetricsError("metric archive directory unavailable")
    if (archive / ARCHIVE_MANIFEST).is_symlink():
        raise MetricsError("unsafe metric archive manifest")
    manifest = _read_json(archive / ARCHIVE_MANIFEST)
    if manifest.get("format") != ARCHIVE_FORMAT:
        raise MetricsError("unsupported metric archive format")
    digests = manifest.get("digests")
    if not isinstance(digests, dict) or not digests:
        raise MetricsError("metric archive manifest has no file digests")
    for name, digest in digests.items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise MetricsError("unsafe metric archive member name")
        if not isinstance(digest, str) or not HASH_RE.fullmatch(digest):
            raise MetricsError("invalid metric archive digest")
    return manifest


def _reject_unsafe_restore_destination(history: Path) -> None:
    """Reject symlinked or junction-backed restore targets, links included.

    A broken symlink fails ``exists()`` checks elsewhere, so the destination
    scan must look at the link itself before any read or write follows it.
    Member files inside the subtrees are checked too: a linked record would
    otherwise only fail later, at first read.
    """
    paths = [
        history,
        *(history / name for name in (*ARCHIVE_SUBDIRS, ARCHIVE_MARKER, RESTORE_RECEIPT)),
    ]
    if any(path.is_symlink() or path.is_junction() for path in paths):
        raise MetricsError("unsafe metric history restore path")
    for name in ARCHIVE_SUBDIRS:
        directory = history / name
        if directory.is_dir():
            for file in directory.glob("*.json"):
                if file.is_symlink() or file.is_junction():
                    raise MetricsError("unsafe metric history restore path")


def restore_history_archive(archive_dir: Path, history: Path) -> dict[str, Any]:
    """Restore a durable archive on this runner, verifying every byte first.

    Duplicate import of the same archive is idempotent; a tampered, partial or
    conflicting copy is BLOCKED, never merged into existing evidence. The
    destination may only contain byte-identical content from the same
    archive: mixing archives would mix provenance without a paired bridge.
    The destination scan and write run under the history lock, and symlinked
    roots, subtrees, markers and member files (broken links included) are
    refused before anything is followed. A successful restore writes a
    receipt naming the archive manifest digest; consumers only treat a
    restore as ARCHIVE_VERIFIED when the receipt is present and well-formed.
    """
    manifest = _verify_manifest(archive_dir)
    expected = cast(Mapping[str, str], manifest["digests"])
    members = _archive_member_paths(archive_dir)
    on_disk = {member.relative_to(archive_dir).as_posix() for member in members}
    if on_disk != set(expected) or ARCHIVE_MANIFEST in on_disk:
        raise MetricsError("metric archive contents disagree with its manifest")
    for member in members:
        relative = member.relative_to(archive_dir).as_posix()
        if hashlib.sha256(member.read_bytes()).hexdigest() != expected[relative]:
            raise MetricsError("metric archive digest mismatch; refusing restore")
    # Content shape is validated through the history readers, not the manifest:
    # the manifest proves the bytes, the readers prove they are metric evidence.
    records = _load_history(archive_dir)
    _reject_unsafe_restore_destination(history)
    with _history_lock(history):
        # The history may have been swapped while we waited for the lock.
        _reject_unsafe_restore_destination(history)
        preexisting = set()
        for name in (*ARCHIVE_SUBDIRS, ARCHIVE_MARKER):
            path = history / name
            if name == ARCHIVE_MARKER:
                if path.exists():
                    preexisting.add(path)
                continue
            if path.is_dir():
                for file in sorted(path.glob("*.json")):
                    preexisting.add(file)
            elif path.exists():
                raise MetricsError("metric history destination has unexpected content")
        member_destinations = {history / member.relative_to(archive_dir) for member in members}
        extra = preexisting - member_destinations
        if extra:
            # A destination may hold only byte-identical content of this
            # archive: anything else is another archive's provenance and a
            # merge would corrupt the durable history and its receipt.
            raise MetricsError("metric history destination holds evidence outside this archive")
        conflicting = [
            member
            for member in members
            if (history / member.relative_to(archive_dir)) in preexisting
        ]
        for member in conflicting:
            relative = member.relative_to(archive_dir).as_posix()
            destination = history / member.relative_to(archive_dir)
            if (
                destination.is_symlink()
                or hashlib.sha256(destination.read_bytes()).hexdigest() != (expected[relative])
            ):
                raise MetricsError("metric history already holds conflicting evidence")
        receipt = {
            "format": 1,
            "archive_manifest_sha256": hashlib.sha256(
                (archive_dir / ARCHIVE_MANIFEST).read_bytes()
            ).hexdigest(),
            "restored_files": len(members),
            "mode": RESTORE_RECEIPT_MODE,
        }
        receipt_path = history / RESTORE_RECEIPT
        if receipt_path.is_symlink() or receipt_path.is_junction():
            raise MetricsError("unsafe metric history restore receipt")
        # Fail closed while writing: any write, reader-level rejection or
        # receipt failure unlinks every newly written member, so a failed
        # restore never leaves partial evidence behind and the destination
        # stays retryable. Members are published from a staged sibling with a
        # hard link (atomic create-only): a kill between staging and linking
        # leaves only a private temp name, never a truncated member. The
        # receipt is published with os.replace (atomic rename) so a failed
        # re-import can never truncate the previous valid receipt.
        try:
            for member in members:
                destination = history / member.relative_to(archive_dir)
                if destination in preexisting:
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                fd, staged_name = tempfile.mkstemp(
                    prefix=f".{destination.name}.", dir=destination.parent
                )
                staged = Path(staged_name)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(member.read_bytes())
                        stream.flush()
                        os.fsync(stream.fileno())
                    # The staging inode starts 0600; publish it with the same
                    # explicit readable mode write_measurement and export use,
                    # so another runner UID can read the restored evidence.
                    os.chmod(staged, 0o644)
                    # link is atomic and refuses an existing destination, so
                    # no reader can ever observe a partially written member.
                    os.link(staged, destination)
                finally:
                    with contextlib.suppress(OSError):
                        staged.unlink()
            _load_history_unlocked(history)
            fd, staged_name = tempfile.mkstemp(prefix=f".{receipt_path.name}.", dir=history)
            staged = Path(staged_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(
                        json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False) + "\n"
                    )
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(staged, 0o644)
                os.replace(staged, receipt_path)
            finally:
                with contextlib.suppress(OSError):
                    staged.unlink()
        except BaseException:
            for member in members:
                destination = history / member.relative_to(archive_dir)
                if destination in preexisting:
                    continue
                with contextlib.suppress(OSError):
                    destination.unlink()
            raise
    return {
        "state": "ARCHIVE_RESTORED",
        "verified": True,
        "records": len(records),
        "restored_files": len(members) - len(conflicting),
        "duplicate_files": len(conflicting),
        "mode": "digest-verified; Actions provenance is not re-established offline",
    }


def write_measurement(path: Path, payload: Mapping[str, Any]) -> None:
    """Create one complete measurement file atomically, never overwriting another run."""
    validate_measurement_payload(payload)
    if path.is_symlink() or path.exists():
        raise MetricsError("measurement output must be a new file")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.link(temporary, path)
    except (OSError, TypeError, ValueError) as exc:
        message = f"measurement output could not be written ({type(exc).__name__})"
        raise MetricsError(message) from exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temporary)


def main(argv: list[str] | None = None) -> int:
    """Join trusted reports, or export/restore a durable benchmark history."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    join = sub.add_parser("join", help="join trusted scenario reports into measurement.json")
    join.add_argument("--out", type=Path, required=True)
    join.add_argument("--expected-sha", required=True)
    join.add_argument("--tier", required=True)
    join.add_argument("--run-id", required=True)
    join.add_argument("--started-at", required=True)
    join.add_argument("--finished-at", required=True)
    join.add_argument("--environment-id", required=True)
    join.add_argument("--os-version", required=True)
    join.add_argument("--architecture", required=True)
    join.add_argument("--runner-class", required=True)
    join.add_argument("--measurement-source", required=True)
    join.add_argument("--price-revision")
    join.add_argument(
        "--scenario",
        nargs=2,
        action="append",
        required=True,
        metavar=("ID", "REPORT"),
        help="scenario slug and its render_scenario JSON file; repeatable",
    )
    export = sub.add_parser("export-archive", help="seal the history as a portable archive")
    export.add_argument("--history", type=Path, required=True)
    export.add_argument("--out", type=Path, required=True)
    restore = sub.add_parser("restore-archive", help="digest-verify and restore an archive")
    restore.add_argument("--archive", type=Path, required=True)
    restore.add_argument("--history", type=Path, required=True)
    validate = sub.add_parser("validate", help="re-validate a joined measurement payload")
    validate.add_argument("--measurement", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "join":
            reports = [(sid, _read_json(Path(p))) for sid, p in args.scenario]
            payload = join_task_measurements(
                reports,
                sha=args.expected_sha,
                tier=args.tier,
                run_id=args.run_id,
                started_at=args.started_at,
                finished_at=args.finished_at,
                environment={
                    "os_version": args.os_version,
                    "architecture": args.architecture,
                    "runner_class": args.runner_class,
                },
                environment_id=args.environment_id,
                price_revision=args.price_revision,
                measurement_source=args.measurement_source,
            )
            validate_measurement_payload(payload)
            write_measurement(args.out, payload)
            result: dict[str, Any] = {
                "state": "READY",
                "sha": payload["sha"],
                "case_count": len(payload["cases"]),
                "qualified_cases": sum(1 for c in payload["cases"].values() if c["qualified"]),
                "mode": "advisory",
            }
        elif args.action == "export-archive":
            result = export_history_archive(args.history, args.out)
        elif args.action == "restore-archive":
            result = restore_history_archive(args.archive, args.history)
        else:
            payload = validate_measurement_payload(_read_json(args.measurement))
            result = {
                "state": "VALIDATED",
                "sha": payload["sha"],
                "case_count": len(payload["cases"]),
            }
    except (MetricsError, TypeError, KeyError, ValueError, OSError, AttributeError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
