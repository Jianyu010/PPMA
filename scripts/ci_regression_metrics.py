"""Offline, privacy-safe cross-run scenario metric baselines (#1287).

The future scenario runner writes ``run.json``; this tool ingests only an allowlisted
numeric projection. It never invokes a model, reads an application's data directory,
or changes release eligibility. Artifacts can be copied between runners and combined.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

try:
    import fcntl
except ImportError:  # Windows has no POSIX advisory file locking.
    fcntl = None  # type: ignore[assignment]  # Windows lacks this stdlib module.

FORMAT = 1
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
CASE_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*/[a-z0-9]+(?:-[a-z0-9]+)*\Z")
IDENTIFIER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:+@() -]{0,127}\Z")
# Require realistic token lengths, not token boundaries: identifiers can have
# credentials directly concatenated to other words. A short ``sk-model-v2``
# substring in a benign model ID is not an API key.
SECRET_RE = re.compile(
    r"(?:sk-(?:[A-Za-z0-9_]{32,}|"
    r"(?:proj|svcacct|admin|ant-api[0-9]{2}|or-v[0-9]+)-[A-Za-z0-9_-]{24,}|"
    r"(?:[A-Za-z0-9]+-)*[A-Za-z0-9]{32,})|"
    r"gh[pousr]_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|AIza[A-Za-z0-9_-]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{20,}|AKIA[0-9A-Z]{16}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r")",
    re.IGNORECASE,
)
REQUIRED = ("model_calls", "input_tokens", "output_tokens", "wall_seconds")
OPTIONAL = (
    "cache_read_tokens",
    "cache_write_tokens",
    "cost_usd",
    "capture_seconds",
    "first_token_seconds",
    "complete_seconds",
    "accuracy_score",
    "peak_rss_bytes",
    "rss_growth_bytes",
    "cpu_active_seconds",
    "cpu_idle_seconds",
)
METRICS = (*REQUIRED, *OPTIONAL)
TOKEN_METRICS = frozenset(
    ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
)
LATENCY_METRICS = frozenset(
    ("wall_seconds", "capture_seconds", "first_token_seconds", "complete_seconds")
)
RESOURCE_METRICS = frozenset(
    ("peak_rss_bytes", "rss_growth_bytes", "cpu_active_seconds", "cpu_idle_seconds")
)
KEY_FIELDS = (
    "case_id",
    "case_hash",
    "platform",
    "backend",
    "agent",
    "model",
    "judge_model",
    "rubric_version",
    "environment_id",
    "os_version",
    "architecture",
    "runner_class",
    "cost_model_revision",
)
ADVISORY_POLICY = "ADVISORY: #1283 has not authorized a release-blocking metric gate"
"""Every comparison says this: no measured breach blocks a release until #1283 decides."""
MEASURED_BASIS = "deterministic_measurement"
"""Every value in a report comes from the allowlisted numeric fields of an exported run.

A #594 nightly soft finding is an issue written from log prose; it has no path into this history
and is never a metric breach, so a reader never has to tell the two apart inside a report.
"""
MAX_BYTES = 2_000_000
MAX_RESET_IDENTITIES = 20_000
MAX_STORED_REPEATS = 1000
RECORD_FIELDS = frozenset(
    ("format", "run_id", "sha", "finished_at", "key", "repeat_count", "medians", "samples")
)


class MetricsError(ValueError):
    """Invalid, incomparable, or suspicious metric evidence."""


def _format_metrics_error(exc: BaseException) -> str:
    """Expose safe lock-cleanup diagnostics without masking the first failure."""
    message = str(exc)
    node: BaseException | None = exc
    visited: set[int] = set()
    while node is not None and id(node) not in visited and len(visited) < 16:
        visited.add(id(node))
        if any(
            str(note).startswith("metric history lock release failed")
            for note in getattr(node, "__notes__", ())
        ):
            message += " [metric history lock release failed; inspect the lock before retrying]"
            break
        node = node.__cause__ if node.__cause__ is not None else node.__context__
    return message


def _reject_unsafe_history_paths(history: Path) -> None:
    """Reject symlinks and Windows junctions before reading or mutating history."""
    paths = (
        history,
        history / "records",
        history / "resets",
        history / "references",
        history / "bridges",
    )
    # Path.is_symlink() does not identify Windows NTFS directory junctions.
    # The project pins Python 3.12, where is_junction() is available.
    if any(path.is_symlink() or path.is_junction() for path in paths):
        raise MetricsError("unsafe metric history path")


@contextmanager
def _history_directory_lock(history: Path) -> Iterator[None]:
    """Serialize portable history readers and writers across processes.

    A stale lock is never removed automatically; an active import can make
    authenticated API requests, so a short timeout is not evidence of abandonment.
    """
    try:
        history.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MetricsError("metric history directory unavailable") from exc
    _reject_unsafe_history_paths(history)
    lock = history / ".import-lock"
    deadline = time.monotonic() + 60
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError as exc:
            if time.monotonic() >= deadline:
                raise MetricsError(
                    "metric history busy (60 s timeout); check for a live writer before recovery"
                ) from exc
            time.sleep(0.05)
        except OSError as exc:
            raise MetricsError("metric history lock unavailable") from exc
    try:
        # A writer may have waited for another process to release the lock.
        # Never trust only the path validation performed before that wait.
        _reject_unsafe_history_paths(history)
        yield
    except BaseException as primary:
        # Keep the evidence/rollback failure as the primary exception. A
        # second failure while releasing the lock is diagnostic, not a reason
        # to hide the original failure (including cancellation).
        try:
            lock.rmdir()
        except OSError as cleanup:
            primary.add_note(
                "metric history lock release failed "
                f"({type(cleanup).__name__}); inspect the lock before retrying"
            )
        raise
    else:
        # Never report a successful operation when exclusive-lock cleanup is
        # uncertain: a non-cooperating writer may have changed the lock.
        try:
            lock.rmdir()
        except OSError as exc:
            raise MetricsError("metric history lock release failed") from exc


@contextmanager
def _history_flock(history: Path, *, shared: bool) -> Iterator[None]:
    """Cross-process POSIX directory lock, readable without write permission.

    Fail closed on unsupported filesystems; never fall back to unlocked reads.
    Windows writers continue to use the directory lock below.
    """
    if fcntl is None:
        if shared:
            raise MetricsError("read-only POSIX history locking unavailable")
        yield
        return
    try:
        fd = os.open(history, os.O_RDONLY)
    except OSError as exc:
        raise MetricsError("metric history shared lock unavailable") from exc
    try:
        deadline = time.monotonic() + 60
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise MetricsError("metric history busy (60 s POSIX lock timeout)") from exc
                time.sleep(0.05)
            except OSError as exc:
                raise MetricsError("metric history POSIX lock unavailable") from exc
        yield
    except BaseException as primary:
        try:
            os.close(fd)
        except OSError as cleanup:
            primary.add_note(
                "metric history lock release failed "
                f"({type(cleanup).__name__}); inspect the lock before retrying"
            )
        raise
    else:
        try:
            os.close(fd)
        except OSError as exc:
            raise MetricsError("metric history lock release failed") from exc


@contextmanager
def _history_lock(history: Path) -> Iterator[None]:
    """Writers take the POSIX exclusive lock and the portable directory lock."""
    try:
        history.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MetricsError("metric history directory unavailable") from exc
    _reject_unsafe_history_paths(history)
    try:
        before = history.stat(follow_symlinks=False)
    except OSError as exc:
        raise MetricsError("metric history directory unavailable") from exc
    # Wait for the portable lock *before* holding the POSIX exclusive lock.
    # A stale/busy .import-lock must not prevent read-only baseline snapshots.
    # No records are touched until both locks have been acquired.
    with (
        _history_directory_lock(history),
        _history_flock(history, shared=False),
    ):
        # Recheck *after both locks*: a directory can become a link while a
        # writer waits, and a normal directory can be replaced altogether.
        _reject_unsafe_history_paths(history)
        try:
            after = history.stat(follow_symlinks=False)
        except OSError as exc:
            raise MetricsError("metric history directory changed during lock acquisition") from exc
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise MetricsError("metric history directory changed during lock acquisition")
        yield


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise MetricsError("missing UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise MetricsError("invalid timestamp") from exc
    if parsed.utcoffset() != UTC.utcoffset(None):
        raise MetricsError("timestamps must be in UTC")
    return parsed


def _nonempty(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise MetricsError(f"missing or invalid {field}")
    return value


def _identifier(value: Any, field: str) -> str:
    string = _nonempty(value, field)
    if not IDENTIFIER_RE.fullmatch(string) or SECRET_RE.search(string):
        raise MetricsError(f"unsafe {field} in publishable metrics")
    return string


def _metric(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MetricsError(f"{name} must be numeric")
    try:
        number = float(value)
    except OverflowError as exc:
        raise MetricsError(f"{name} exceeds supported range") from exc
    if not math.isfinite(number):
        raise MetricsError(f"{name} must be finite")
    if number < 0 and name != "rss_growth_bytes":
        raise MetricsError(f"{name} must not be negative")
    if name == "accuracy_score" and number > 1:
        raise MetricsError("accuracy_score must be between 0 and 1")
    return number


def _finite_computed(value: float) -> float:
    """Never emit non-finite values calculated from individually finite evidence."""
    if not math.isfinite(value):
        raise MetricsError("derived metric arithmetic exceeds supported range")
    return value


def _finite_median(values: list[float]) -> float:
    """Calculate a finite median without overflowing an even pair's sum."""
    if not values:
        raise MetricsError("empty metric sample")
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return _finite_computed(ordered[middle])
    left, right = ordered[middle - 1], ordered[middle]
    # Halving each first can underflow subnormal inputs to zero. Prefer the
    # direct sum when representable; only split the operands on overflow.
    total = left + right
    if math.isfinite(total):
        return _finite_computed(total / 2)
    return _finite_computed(left / 2 + right / 2)


def _read_json(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise MetricsError("missing, linked or oversized artifact")

    def reject_nonfinite(value: str) -> None:
        raise ValueError(f"invalid JSON number {value}")

    def finite_float(value: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite JSON number")
        return number

    try:
        data = json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=reject_nonfinite,
            parse_float=finite_float,
        )
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise MetricsError("unreadable JSON artifact") from exc
    if not isinstance(data, dict):
        raise MetricsError("expected JSON object")
    return data


def _checked_sha(value: Any) -> str:
    if not isinstance(value, str) or not SHA_RE.fullmatch(value):
        raise MetricsError("requires a full lowercase commit SHA")
    return value


def extract(run: dict[str, Any], expected_sha: str) -> list[dict[str, Any]]:
    """Project a scenario run to verifiable metric-only records; no raw input survives."""
    if run.get("schema_version") != FORMAT:
        raise MetricsError("unsupported run.json schema_version")
    sha = _checked_sha(run.get("sha"))
    if sha != _checked_sha(expected_sha):
        raise MetricsError("stale run SHA: evidence belongs to a different commit")
    run_id = _identifier(run.get("run_id"), "run_id")
    started, finished = _timestamp(run.get("started_at")), _timestamp(run.get("finished_at"))
    if started > finished:
        raise MetricsError("run finishes before it starts")
    environment = run.get("environment")
    if not isinstance(environment, dict):
        raise MetricsError("environment fingerprint is mandatory")
    env_id = _identifier(environment.get("id"), "environment.id")
    environment_fields = {
        field: _identifier(environment.get(field), f"environment.{field}")
        for field in ("os_version", "architecture", "runner_class")
    }
    cost_model = run.get("cost_model")
    if cost_model is not None and not isinstance(cost_model, dict):
        raise MetricsError("invalid cost_model")
    cost_revision = cost_model.get("revision") if cost_model else None
    if cost_revision is not None:
        _identifier(cost_revision, "cost_model.revision")
    judge = run.get("judge")
    if not isinstance(judge, dict):
        raise MetricsError("judge identification is mandatory (null fields allowed)")
    key_common = {
        "platform": _identifier(run.get("platform"), "platform"),
        "backend": _identifier(run.get("backend"), "backend"),
        "agent": _identifier(run.get("agent"), "agent"),
        "model": _identifier(run.get("model"), "model"),
        "judge_model": judge.get("model"),
        "rubric_version": judge.get("rubric_version"),
        "environment_id": env_id,
        **environment_fields,
        "cost_model_revision": cost_revision,
    }
    for field in ("judge_model", "rubric_version"):
        if key_common[field] is not None:
            _identifier(key_common[field], field)
    if not isinstance(run.get("scenarios"), list):
        raise MetricsError("missing scenarios")
    if run.get("verdict") != "PASS":
        return []  # Failed, blocked or stale runs cannot train a green baseline.

    records: list[dict[str, Any]] = []
    seen_cases: set[str] = set()
    for scenario in run["scenarios"]:
        if not isinstance(scenario, dict) or not isinstance(scenario.get("cases"), list):
            raise MetricsError("invalid scenario structure")
        scenario_id = _nonempty(scenario.get("id"), "scenario.id")
        if scenario.get("verdict") != "PASS":
            continue
        for case in scenario["cases"]:
            if not isinstance(case, dict):
                raise MetricsError("invalid case")
            case_id = f"{scenario_id}/{_nonempty(case.get('id'), 'case.id')}"
            if not CASE_RE.fullmatch(case_id) or SECRET_RE.search(case_id) or case_id in seen_cases:
                raise MetricsError("invalid or duplicate case identity")
            seen_cases.add(case_id)
            if case.get("verdict") != "PASS" or case.get("status") != "active":
                continue  # Probation, quarantine and failures are not baseline evidence.
            declared_key = case.get("baseline_key")
            if declared_key is not None and (
                not isinstance(declared_key, dict)
                or any(
                    declared_key.get(field) != key_common[field]
                    for field in (
                        "platform",
                        "backend",
                        "agent",
                        "model",
                        "judge_model",
                        "rubric_version",
                    )
                )
            ):
                raise MetricsError("case baseline_key disagrees with run identity")
            case_hash = case.get("case_hash")
            if not isinstance(case_hash, str) or not HASH_RE.fullmatch(case_hash):
                raise MetricsError("case_hash must be SHA-256 of executable case and fixtures")
            attempts = case.get("attempts")
            if not isinstance(attempts, list) or not attempts:
                raise MetricsError("passing case has no completed attempts")
            if len(attempts) > MAX_STORED_REPEATS:
                raise MetricsError("too many repeats for portable history")
            projected: list[dict[str, float | None]] = []
            repeats: set[int] = set()
            for attempt in attempts:
                if not isinstance(attempt, dict) or attempt.get("verdict") != "PASS":
                    raise MetricsError("incomplete or non-passing repeat")
                repeat = attempt.get("repeat")
                if not isinstance(repeat, int) or isinstance(repeat, bool) or repeat < 1:
                    raise MetricsError("invalid repeat number")
                if repeat in repeats:
                    raise MetricsError("duplicate repeat number")
                repeats.add(repeat)
                values = attempt.get("metrics")
                if not isinstance(values, dict):
                    raise MetricsError("missing attempt metrics")
                clean = {name: _metric(values.get(name), name) for name in METRICS}
                if any(clean[name] is None for name in REQUIRED):
                    raise MetricsError("required attempt metric missing")
                if clean["cost_usd"] is not None and cost_revision is None:
                    raise MetricsError("cost_usd needs an identifiable cost_model revision")
                projected.append(clean)
            if repeats != set(range(1, len(attempts) + 1)):
                raise MetricsError("repeat numbers must be contiguous")
            key = {"case_id": case_id, "case_hash": case_hash, **key_common}
            medians = {
                name: _finite_median(numbers) if len(numbers) == len(projected) else None
                for name in METRICS
                if (numbers := [cast(float, a[name]) for a in projected if a[name] is not None])
            }
            samples = {name: [a[name] for a in projected] for name in METRICS}
            records.append(
                {
                    "format": FORMAT,
                    "run_id": run_id,
                    "sha": sha,
                    "finished_at": finished.isoformat(),
                    "key": key,
                    "repeat_count": len(projected),
                    "medians": medians,
                    "samples": samples,
                }
            )
    return records


def _identity(record: dict[str, Any]) -> str:
    return _digest({name: record[name] for name in ("run_id", "sha", "key")})


def _envelope(record: dict[str, Any]) -> dict[str, Any]:
    return {"format": FORMAT, "digest": _digest(record), "record": record}


def _write_once(path: Path, data: dict[str, Any]) -> bool:
    """Never overwrite a conflicting result from another runner."""
    payload = _canonical(data) + b"\n"
    if path.exists():
        if _read_json(path) != data:
            raise MetricsError("logical run collision with different evidence")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write completely before publishing; O_EXCL alone could expose partial JSON.
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)  # atomic, never overwrites an existing artifact
            return True
        except FileExistsError:
            if _read_json(path) != data:
                raise MetricsError("concurrent conflicting evidence") from None
            return False
    finally:
        os.unlink(temporary)


def ingest(history: Path, run_file: Path, expected_sha: str) -> dict[str, int]:
    """Persist sanitized records as one rollback-safe, locked offline batch."""
    records = extract(_read_json(run_file), expected_sha)
    with _history_lock(history):
        marker = history / ".import-incomplete"
        if marker.exists():
            raise MetricsError("metric history has an incomplete import; quarantine and inspect")
        # Offline run.json is not authenticated Actions evidence. Do not allow
        # local ingest to seed a history already bound to a trusted lane.
        lane_marker = history / ".actions-workflow.json"
        if lane_marker.exists() or lane_marker.is_symlink():
            raise MetricsError("offline ingest cannot modify authenticated Actions history")
        # Detect conflicting identities before publishing the first record.
        for record in records:
            destination = history / "records" / f"{_identity(record)}.json"
            if destination.exists() and _read_json(destination) != _envelope(record):
                raise MetricsError("logical run collision with different evidence")
        if not records:
            return {"eligible": 0, "inserted": 0, "duplicate": 0}
        try:
            marker.touch(exist_ok=False)
        except OSError as exc:
            raise MetricsError("metric history quarantine marker unavailable") from exc
        inserted_paths: list[Path] = []
        rollback_uncertain = False
        try:
            for record in records:
                destination = history / "records" / f"{_identity(record)}.json"
                envelope = _envelope(record)
                existed = destination.exists()
                try:
                    if _write_once(destination, envelope):
                        inserted_paths.append(destination)
                except BaseException:
                    # _write_once may have linked a complete record before
                    # failing to clean up its temporary file.
                    if not existed and destination.exists():
                        try:
                            if _read_json(destination) == envelope:
                                inserted_paths.append(destination)
                            else:
                                rollback_uncertain = True
                        except (OSError, MetricsError):
                            rollback_uncertain = True
                    raise
        except BaseException as error:
            rollback_failed = rollback_uncertain
            for destination in reversed(inserted_paths):
                try:
                    destination.unlink(missing_ok=True)
                except OSError:
                    rollback_failed = True
            if rollback_failed:
                raise MetricsError(
                    "metric rollback incomplete; history quarantined for inspection"
                ) from error
            try:
                marker.unlink(missing_ok=True)
            except OSError as exc:
                raise MetricsError("metric history quarantine marker could not be cleared") from exc
            if isinstance(error, OSError):
                raise MetricsError("metric history write failed") from error
            raise
        try:
            marker.unlink(missing_ok=True)
        except OSError as exc:
            raise MetricsError("metric history quarantine marker could not be cleared") from exc
        inserted = len(inserted_paths)
    return {"eligible": len(records), "inserted": inserted, "duplicate": len(records) - inserted}


def _validate_stored_record(record: Any) -> None:
    """Validate a portable record independently of its self-reported digest.

    A digest catches accidental damage, but an imported archive may have a
    consistently rewritten payload and digest. Never let arbitrary JSON,
    unvalidated numbers or private fields pass through the history reader.
    Actions provenance is a separate requirement at the collection boundary.
    """
    if not isinstance(record, dict) or record.keys() != RECORD_FIELDS:
        raise MetricsError("invalid historical record fields")
    if type(record["format"]) is not int or record["format"] != FORMAT:
        raise MetricsError("invalid historical record format")
    _identifier(record["run_id"], "historical run_id")
    _checked_sha(record["sha"])
    _timestamp(record["finished_at"])
    key = record["key"]
    if not isinstance(key, dict) or key.keys() != set(KEY_FIELDS):
        raise MetricsError("historical schema or baseline key drift")
    if (
        not isinstance(key["case_id"], str)
        or not CASE_RE.fullmatch(key["case_id"])
        or SECRET_RE.search(key["case_id"])
    ):
        raise MetricsError("invalid historical case_id")
    if not isinstance(key["case_hash"], str) or not HASH_RE.fullmatch(key["case_hash"]):
        raise MetricsError("invalid historical case_hash")
    for field in KEY_FIELDS:
        if field in ("case_id", "case_hash"):
            continue
        value = key[field]
        if value is None and field in ("judge_model", "rubric_version", "cost_model_revision"):
            continue
        _identifier(value, f"historical {field}")
    count = record["repeat_count"]
    if type(count) is not int or not 1 <= count <= MAX_STORED_REPEATS:
        raise MetricsError("invalid historical repeat count")
    samples, medians = record["samples"], record["medians"]
    if (
        not isinstance(samples, dict)
        or samples.keys() != set(METRICS)
        or not isinstance(medians, dict)
        or not medians.keys() <= set(METRICS)
    ):
        raise MetricsError("invalid historical metric names")
    expected: dict[str, float | None] = {}
    for name in METRICS:
        series = samples[name]
        if not isinstance(series, list) or len(series) != count:
            raise MetricsError("historical metric sample count mismatch")
        valid = [_metric(value, name) for value in series]
        if name in REQUIRED and any(value is None for value in valid):
            raise MetricsError("missing required historical metric")
        if (
            name == "cost_usd"
            and any(value is not None for value in valid)
            and key["cost_model_revision"] is None
        ):
            raise MetricsError("historical cost needs cost model revision")
        observed = [value for value in valid if value is not None]
        if observed:
            expected[name] = _finite_median(observed) if len(observed) == count else None
    if medians.keys() != expected.keys():
        raise MetricsError("historical medians missing or extra metrics")
    for name, value in expected.items():
        if value is None:
            if medians[name] is not None:
                raise MetricsError("historical partial metric median forged")
        elif _metric(medians[name], name) != value:
            raise MetricsError("historical metric median disagrees with samples")


def _load_history_unlocked(history: Path) -> list[dict[str, Any]]:
    """Read validated history while the caller holds the portable history lock."""
    _reject_unsafe_history_paths(history)
    if (history / ".import-incomplete").exists():
        raise MetricsError("metric history has an incomplete import; quarantine and inspect")
    records: list[dict[str, Any]] = []
    for file in sorted((history / "records").glob("*.json")):
        envelope = _read_json(file)
        if envelope.keys() != {"format", "digest", "record"}:
            raise MetricsError("invalid historical envelope fields")
        record = envelope.get("record")
        if (
            not isinstance(record, dict)
            or type(envelope.get("format")) is not int
            or envelope["format"] != FORMAT
        ):
            raise MetricsError("invalid historical envelope")
        if record.keys() != RECORD_FIELDS:
            raise MetricsError("invalid historical record fields")
        if envelope.get("digest") != _digest(record) or file.stem != _identity(record):
            raise MetricsError("historical metric artifact integrity mismatch")
        _validate_stored_record(record)
        records.append(record)
    return records


def _load_history(history: Path) -> list[dict[str, Any]]:
    """Read a consistent snapshot; never observe an importer before rollback."""
    _reject_unsafe_history_paths(history)
    if not history.exists():
        return []
    if fcntl is not None:
        # POSIX readers can hold a shared lock even on read-only archives.
        # All cooperating writers hold the corresponding exclusive lock.
        with _history_flock(history, shared=True):
            return _load_history_unlocked(history)
    with _history_lock(history):
        # No POSIX flock on Windows: require the portable writable dir lock.
        return _load_history_unlocked(history)


def _reset_cutoff(history: Path, key: dict[str, Any]) -> tuple[datetime | None, set[str]]:
    cutoffs: list[datetime] = []
    excluded: set[str] = set()
    key_digest = _digest(key)
    for file in (history / "resets").glob(f"{key_digest}-*.json"):
        data = _read_json(file)
        if (
            data.get("format") != FORMAT
            or data.get("key") != key
            or file.name != f"{key_digest}-{_digest(data)}.json"
        ):
            raise MetricsError("tampered reset audit")
        _nonempty(data.get("reason"), "reset reason")
        _nonempty(data.get("actor"), "reset actor")
        created = _timestamp(data.get("created_at"))
        # Validate historical evidence timestamps, but never use untrusted runner
        # clocks as admission bounds. Existing records are excluded by identity.
        if "cutoff_at" in data:
            _timestamp(data["cutoff_at"])
        cutoffs.append(created)
        identities = data.get("excluded_record_ids", [])
        if (
            not isinstance(identities, list)
            or len(identities) > MAX_RESET_IDENTITIES
            or any(not isinstance(item, str) or not HASH_RE.fullmatch(item) for item in identities)
            or len(set(identities)) != len(identities)
        ):
            raise MetricsError("tampered reset audit identities")
        excluded.update(identities)
    return (max(cutoffs) if cutoffs else None), excluded


def reset(
    history: Path,
    record: dict[str, Any],
    reason: str,
    actor: str,
    *,
    old_bound: Any = None,
    new_bound: Any = None,
    changed_scope: Any = None,
) -> str:
    """Auditably restart a key's history without deleting earlier evidence."""
    reason, actor = _nonempty(reason, "reason"), _nonempty(actor, "actor")
    if len(reason) < 12:
        raise MetricsError("reset requires a specific reason (at least 12 characters)")

    old_bound_val: float | None = None
    new_bound_val: float | None = None
    changed_scope_str: str | None = None

    if old_bound is not None or new_bound is not None or changed_scope is not None:
        if old_bound is None or new_bound is None or changed_scope is None:
            raise MetricsError("reset requires explicit old_bound, new_bound, and changed_scope")
        try:
            old_bound_val = _finite_computed(float(old_bound))
            new_bound_val = _finite_computed(float(new_bound))
        except (ValueError, TypeError, OverflowError) as exc:
            raise MetricsError("reset requires finite numeric old_bound and new_bound") from exc
        changed_scope_str = _nonempty(str(changed_scope), "changed_scope")

    key = record["key"]
    # The reset's record identities and marker must be one atomic history
    # transition with respect to both importers and comparison snapshots.
    with _history_lock(history):
        stamp = datetime.now(UTC).isoformat()
        identities = sorted(
            {_identity(item) for item in _load_history_unlocked(history) if item["key"] == key}
            | {_identity(record)}
        )
        if len(identities) > MAX_RESET_IDENTITIES:
            raise MetricsError("too many records for an auditable reset snapshot")
        # Keep runner time for audit only: collector creation time and the identity
        # snapshot (including the selected record) govern reset admission.
        data = {
            "format": FORMAT,
            "key": key,
            "created_at": stamp,
            "cutoff_at": _timestamp(record["finished_at"]).isoformat(),
            "excluded_record_ids": identities,
            "reason": reason,
            "actor": actor,
        }
        if old_bound_val is not None:
            data["old_bound"] = old_bound_val
            data["new_bound"] = new_bound_val
            data["changed_scope"] = changed_scope_str
        name = f"{_digest(key)}-{_digest(data)}.json"
        _write_once(history / "resets" / name, data)
        return name


def _validate_bridge_envelope_and_approval(
    inherited_envelope: dict[str, Any],
    owner_approval: dict[str, Any] | None,
) -> None:
    if not isinstance(inherited_envelope, dict) or not inherited_envelope:
        raise MetricsError("corrupt bridge evidence: missing inherited_envelope")
    for m_name, m_spec in inherited_envelope.items():
        if not isinstance(m_spec, dict):
            raise MetricsError(f"corrupt bridge spec for {m_name}")
        is_signed = m_name == "rss_growth_bytes" or m_spec.get("direction") == "signed_growth"
        limit = m_spec.get("limit")
        if (
            type(limit) is bool
            or not isinstance(limit, (int, float))
            or not math.isfinite(limit)
            or (not is_signed and limit < 0)
        ):
            raise MetricsError(f"corrupt bridge evidence: invalid limit for {m_name}")
        ref = m_spec.get("reference")
        if (
            type(ref) is bool
            or not isinstance(ref, (int, float))
            or not math.isfinite(ref)
            or (not is_signed and ref < 0)
        ):
            raise MetricsError(f"corrupt bridge evidence: invalid reference for {m_name}")
        tol = m_spec.get("tolerance")
        if (
            type(tol) is bool
            or not isinstance(tol, (int, float))
            or not math.isfinite(tol)
            or not (0 <= tol <= 1.0)
        ):
            raise MetricsError(f"corrupt bridge evidence: invalid tolerance for {m_name}")
    if owner_approval is not None:
        if not isinstance(owner_approval, dict):
            raise MetricsError("corrupt bridge evidence: invalid owner_approval")
        for req in (
            "approved_by",
            "reason",
            "old_bound",
            "replacement_bound",
            "changed_scope",
            "retained_history",
        ):
            val = owner_approval.get(req)
            if val is None or val == "":
                raise MetricsError(f"corrupt bridge evidence: missing {req} in owner_approval")
        for num_field in ("old_bound", "replacement_bound"):
            val = owner_approval.get(num_field)
            if type(val) is bool:
                raise MetricsError(
                    f"corrupt bridge evidence: invalid {num_field} in owner_approval"
                )
            if isinstance(val, str):
                try:
                    val = float(val)
                except (ValueError, TypeError) as exc:
                    raise MetricsError(
                        f"corrupt bridge evidence: invalid {num_field} in owner_approval"
                    ) from exc
            if not isinstance(val, (int, float)) or not math.isfinite(val):
                raise MetricsError(
                    f"corrupt bridge evidence: invalid {num_field} in owner_approval"
                )


def register_bridge(
    history: Path,
    *,
    from_key: dict[str, Any],
    to_key: dict[str, Any],
    retained_workload: str,
    inherited_envelope: dict[str, Any],
    owner_approval: dict[str, Any] | None = None,
) -> str:
    """Register an audited paired bridge carrying the inherited performance envelope."""
    _reject_unsafe_history_paths(history)
    with _history_lock(history):
        if not isinstance(from_key, dict) or not isinstance(to_key, dict):
            raise MetricsError("invalid stratum keys for bridge")
        if not isinstance(retained_workload, str) or not retained_workload:
            raise MetricsError("bridge requires an explicit retained workload case_id")
        _validate_bridge_envelope_and_approval(inherited_envelope, owner_approval)

        # Successive bridges must inherit prior stratum envelopes (F17)
        existing = _load_bridges(history)
        prior_bridges = [b for b in existing if b.get("to_key") == from_key]
        if prior_bridges:
            prior_bridge = prior_bridges[0]
            prior_env = prior_bridge.get("inherited_envelope", {})
            for m_name, p_spec in prior_env.items():
                if m_name in inherited_envelope:
                    supp_lim = float(inherited_envelope[m_name]["limit"])
                    prior_lim = float(p_spec["limit"])
                    if m_name == "accuracy_score":
                        if supp_lim < prior_lim - 1e-12 and not owner_approval:
                            raise MetricsError(
                                f"supplied envelope for {m_name} relaxes inherited limit "
                                f"({supp_lim} < {prior_lim}) without owner approval"
                            )
                    else:
                        if supp_lim > prior_lim + 1e-12 and not owner_approval:
                            raise MetricsError(
                                f"supplied envelope for {m_name} relaxes inherited limit "
                                f"({supp_lim} > {prior_lim}) without owner approval"
                            )

        bridge_data = {
            "format": FORMAT,
            "from_key": from_key,
            "to_key": to_key,
            "retained_workload": retained_workload,
            "inherited_envelope": inherited_envelope,
            "owner_approval": owner_approval,
            "created_at": datetime.now(UTC).isoformat(),
        }
        name = f"{_digest(to_key)}-{_digest(bridge_data)}.json"
        _write_once(history / "bridges" / name, bridge_data)
        return name


def _load_bridges(history: Path) -> list[dict[str, Any]]:
    bridges_dir = history / "bridges"
    if not bridges_dir.is_dir():
        return []
    _reject_unsafe_history_paths(history)
    bridges = []
    for path in sorted(bridges_dir.glob("*.json")):
        if path.is_symlink() or path.is_junction():
            raise MetricsError("unsafe metric history path")
        data = _read_json(path)
        if not isinstance(data, dict):
            raise MetricsError("corrupt bridge evidence: not an object")
        if data.get("format") != FORMAT:
            raise MetricsError("corrupt bridge evidence: invalid format")
        if not isinstance(data.get("from_key"), dict) or not isinstance(data.get("to_key"), dict):
            raise MetricsError("corrupt bridge evidence: invalid stratum keys")
        if not isinstance(data.get("retained_workload"), str) or not data["retained_workload"]:
            raise MetricsError("corrupt bridge evidence: missing retained_workload")
        expected_name = f"{_digest(data['to_key'])}-{_digest(data)}.json"
        if path.name != expected_name:
            raise MetricsError(f"tampered or mismatched bridge filename: {path.name}")
        _validate_bridge_envelope_and_approval(
            data.get("inherited_envelope", {}), data.get("owner_approval")
        )
        bridges.append(data)
    return bridges


def _load_persisted_reference(history: Path | None, key: dict[str, Any]) -> dict[str, Any] | None:
    if history is None:
        return None
    _reject_unsafe_history_paths(history)
    ref_file = history / "references" / f"{_digest(key)}.json"
    if not ref_file.is_file():
        return None
    data = _read_json(ref_file)
    if not isinstance(data, dict) or data.get("format") != FORMAT or data.get("key") != key:
        raise MetricsError("corrupt persisted reference: invalid format or key")

    expected_digest = data.get("digest")
    if not expected_digest or not isinstance(expected_digest, str):
        raise MetricsError("corrupt persisted reference: missing or invalid digest")
    payload_without_digest = {k: v for k, v in data.items() if k != "digest"}
    if _digest(payload_without_digest) != expected_digest:
        raise MetricsError("corrupt persisted reference: digest mismatch")

    metrics = data.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        raise MetricsError("corrupt persisted reference: missing metrics")

    for m_name, m_spec in metrics.items():
        if not isinstance(m_spec, dict):
            raise MetricsError(f"corrupt persisted reference: metric spec for {m_name}")
        is_signed = m_name == "rss_growth_bytes" or m_spec.get("direction") == "signed_growth"
        ref = m_spec.get("reference")
        if (
            type(ref) is bool
            or not isinstance(ref, (int, float))
            or not math.isfinite(ref)
            or (not is_signed and ref < 0)
        ):
            raise MetricsError(f"corrupt persisted reference: invalid reference for {m_name}")
        limit = m_spec.get("limit")
        if (
            type(limit) is bool
            or not isinstance(limit, (int, float))
            or not math.isfinite(limit)
            or (not is_signed and limit < 0)
        ):
            raise MetricsError(f"corrupt persisted reference: invalid limit for {m_name}")
        tol = m_spec.get("tolerance")
        if (
            type(tol) is bool
            or not isinstance(tol, (int, float))
            or not math.isfinite(tol)
            or not (0 <= tol <= 1.0)
        ):
            raise MetricsError(f"corrupt persisted reference: invalid tolerance for {m_name}")
        nc = m_spec.get("noise_calibration")
        if (
            not isinstance(nc, dict)
            or "mad" not in nc
            or "variability_allowance" not in nc
            or "tuned_threshold" not in nc
        ):
            raise MetricsError(
                f"corrupt persisted reference: invalid noise_calibration for {m_name}"
            )
        for subk in ("mad", "variability_allowance", "tuned_threshold"):
            subval = nc.get(subk)
            if (
                type(subval) is bool
                or not isinstance(subval, (int, float))
                or not math.isfinite(subval)
            ):
                raise MetricsError(
                    f"corrupt persisted reference: invalid noise_calibration for {m_name}"
                )
    return data


def _persist_reference(history: Path | None, key: dict[str, Any], payload: dict[str, Any]) -> None:
    if history is None:
        return
    try:
        _reject_unsafe_history_paths(history)
        ref_dir = history / "references"
        ref_dir.mkdir(parents=True, exist_ok=True)
        ref_file = ref_dir / f"{_digest(key)}.json"
        with _history_lock(history):
            cutoff, excluded = _reset_cutoff(history, key)
            if cutoff is not None or excluded:
                # Reject payload derived from cohorts invalidated by reset (cutoff or identity)
                for rev in payload.get("revisions", []):
                    for c in rev.get("cohorts", []):
                        f_at = c.get("finished_at")
                        if f_at and cutoff is not None and _timestamp(f_at) <= cutoff:
                            return
                        c_id = _digest({"run_id": c.get("run_id"), "sha": c.get("sha"), "key": key})
                        if c_id in excluded:
                            return
                    conf_c = rev.get("confirmation_cohort")
                    if conf_c:
                        if (
                            conf_c.get("finished_at")
                            and cutoff is not None
                            and _timestamp(conf_c["finished_at"]) <= cutoff
                        ):
                            return
                        conf_id = _digest(
                            {
                                "run_id": conf_c.get("run_id"),
                                "sha": conf_c.get("sha"),
                                "key": key,
                            }
                        )
                        if conf_id in excluded:
                            return

            if ref_file.exists():
                try:
                    existing = _read_json(ref_file)
                    existing_stamp = existing.get("updated_at") or existing.get("created_at")
                    existing_pre_reset = (
                        cutoff is not None
                        and existing_stamp
                        and _timestamp(existing_stamp) <= cutoff
                    )
                    if not existing_pre_reset and excluded:
                        for rev in existing.get("revisions", []):
                            for c in rev.get("cohorts", []):
                                c_id = _digest(
                                    {
                                        "run_id": c.get("run_id"),
                                        "sha": c.get("sha"),
                                        "key": key,
                                    }
                                )
                                if c_id in excluded:
                                    existing_pre_reset = True
                                    break
                            conf_c = rev.get("confirmation_cohort")
                            if conf_c:
                                conf_id = _digest(
                                    {
                                        "run_id": conf_c.get("run_id"),
                                        "sha": conf_c.get("sha"),
                                        "key": key,
                                    }
                                )
                                if conf_id in excluded:
                                    existing_pre_reset = True
                            if existing_pre_reset:
                                break
                    if existing.get("state") == "CONFIRMED" and not existing_pre_reset:
                        if existing.get("revision", 0) > payload.get("revision", 0):
                            return
                        existing_metrics = existing.get("metrics", {})
                        payload_metrics = payload.get("metrics", {})
                        for m_name, e_spec in existing_metrics.items():
                            p_spec = payload_metrics.get(m_name)
                            if p_spec:
                                direction = e_spec.get("direction", "lower")
                                e_ref = float(e_spec["reference"])
                                p_ref = float(p_spec["reference"])
                                if (
                                    direction in ("lower", "signed_growth")
                                    and p_ref > e_ref + 1e-12
                                ) or (direction == "higher" and p_ref < e_ref - 1e-12):
                                    return
                except (MetricsError, ValueError, OSError):
                    pass

            ref_body = {
                "format": FORMAT,
                "key": key,
                **payload,
                "updated_at": datetime.now(UTC).isoformat(),
            }
            data = {
                "digest": _digest(ref_body),
                **ref_body,
            }
            _atomic_report(ref_file, data)
    except (OSError, PermissionError, MetricsError):
        return


def resolve_best_verified_reference(
    history: Path | None,
    key: dict[str, Any],
    eligible_cohorts: list[dict[str, Any]],
    *,
    bridges: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Derive non-drifting best-verified reference from eligible cohorts and bridges."""
    inherited_envelope: dict[str, Any] = {}
    owner_approval: dict[str, Any] | None = None
    all_bridges = (
        bridges if bridges is not None else (_load_bridges(history) if history is not None else [])
    )
    # Direct bridge into current stratum (F24: approval belongs ONLY to direct bridge)
    direct_bridges = [b for b in all_bridges if b.get("to_key") == key]
    if direct_bridges:
        sorted_direct = sorted(
            direct_bridges, key=lambda b: str(b.get("created_at", "")), reverse=True
        )
        owner_approval = sorted_direct[0].get("owner_approval")

    # Trace the full bridge chain into `key` backwards to inherit prior strata envelopes (F17)
    cur_stratum: dict[str, Any] | None = key
    visited_strata: set[str] = set()
    while cur_stratum is not None:
        k_str = json.dumps(cur_stratum, sort_keys=True)
        if k_str in visited_strata:
            break
        visited_strata.add(k_str)
        matching = [b for b in all_bridges if b.get("to_key") == cur_stratum]
        if not matching:
            break
        sorted_matching = sorted(matching, key=lambda b: str(b.get("created_at", "")), reverse=True)
        b = sorted_matching[0]
        b_env = b.get("inherited_envelope", {})
        for m_name, m_spec in b_env.items():
            if m_name not in inherited_envelope:
                inherited_envelope[m_name] = dict(m_spec)
            else:
                cur_lim = float(inherited_envelope[m_name]["limit"])
                new_lim = float(m_spec["limit"])
                if m_name == "accuracy_score":
                    inherited_envelope[m_name]["limit"] = max(cur_lim, new_lim)
                else:
                    inherited_envelope[m_name]["limit"] = min(cur_lim, new_lim)
        cur_stratum = b.get("from_key")
        if not cur_stratum or not isinstance(cur_stratum, dict):
            break

    # Check for persisted reference under history/references (F15)
    persisted_ref: dict[str, Any] | None = None
    if history is not None:
        cutoff, _ = _reset_cutoff(history, key)
        loaded_ref = _load_persisted_reference(history, key)
        if loaded_ref is not None:
            ref_stamp_str = loaded_ref.get("updated_at") or loaded_ref.get("created_at")
            if cutoff is None or (ref_stamp_str and _timestamp(ref_stamp_str) > cutoff):
                persisted_ref = loaded_ref

    n = len(eligible_cohorts)
    if persisted_ref is not None and persisted_ref.get("state") == "CONFIRMED":
        confirmed_metrics = {k: dict(v) for k, v in persisted_ref["metrics"].items()}
        revisions = list(persisted_ref.get("revisions", []))
        last_conf = revisions[-1].get("confirmation_cohort") if revisions else None
        start_idx = n
        if last_conf:
            for idx, c in enumerate(eligible_cohorts):
                if c.get("run_id") == last_conf.get("run_id") and c.get("sha") == last_conf.get(
                    "sha"
                ):
                    start_idx = idx + 1
                    break
            else:
                last_time = _timestamp(last_conf.get("finished_at"))
                for idx, c in enumerate(eligible_cohorts):
                    if _timestamp(c.get("finished_at")) > last_time:
                        start_idx = idx
                        break
        else:
            start_idx = 0
    else:
        if n < 5:
            return {
                "state": "NO_BASELINE",
                "cohort_count": n,
                "reference": None,
                "revisions": [],
                "metrics": {},
            }

        provisional_metrics: dict[str, Any] = {}
        for name in METRICS:
            values = [
                c["medians"].get(name)
                for c in eligible_cohorts[:5]
                if c["medians"].get(name) is not None
            ]
            if len(values) < 5:
                continue
            numeric = [float(v) for v in values]
            middle = _finite_median(numeric)
            spread = _variability(numeric)
            mad = float(spread["mad"])
            if middle == 0:
                relative_mad = None
            else:
                try:
                    relative_mad = _finite_computed(100 * mad / abs(middle))
                except (OverflowError, ValueError, MetricsError):
                    relative_mad = None
            threshold = 5.0
            if name in LATENCY_METRICS and relative_mad is not None and relative_mad > 5:
                # The persisted reference and bridge validators require 0 <= tolerance <= 1,
                # so the tuned bar caps at 100% no matter how large the measured variance is.
                threshold = min(100.0, max(5.0, _finite_computed(3 * relative_mad)))
            allowance = threshold / 100.0
            if name == "accuracy_score":
                direction = "higher"
            elif name == "rss_growth_bytes":
                direction = "signed_growth"
            else:
                direction = "lower"
            if direction == "lower":
                limit = _finite_computed(middle * (1 + allowance)) if middle > 0 else 0.0
            elif direction == "higher":
                limit = _finite_computed(middle * (1 - allowance))
            else:  # signed_growth
                limit = _finite_computed(middle + 3 * mad)
            provisional_metrics[name] = {
                "reference": middle,
                "tolerance": allowance,
                "limit": limit,
                "direction": direction,
                "zero_allowance": 0.0 if middle == 0 else None,
                "growth_limit": 3 * mad if direction == "signed_growth" else None,
                "noise_calibration": {
                    "mad": mad,
                    "relative_mad": relative_mad,
                    "variability_allowance": allowance,
                    "tuned_threshold": threshold,
                },
            }

        if n == 5:
            return {
                "state": "PROVISIONAL",
                "cohort_count": 5,
                "revisions": [],
                "metrics": provisional_metrics,
                "inherited_envelope": inherited_envelope or None,
                "owner_approval": owner_approval,
            }

        # At least 6 cohorts: evaluate confirmation of provisional baseline (anchor start=0, F16)
        c6 = eligible_cohorts[5]
        candidate_confirmed: dict[str, Any] = {}
        bootstrap_confirmed = True

        for name, prov in provisional_metrics.items():
            v6 = c6["medians"].get(name)
            if v6 is None:
                if name in REQUIRED:
                    bootstrap_confirmed = False
                    break
                continue
            v6_f = float(v6)
            middle = prov["reference"]
            allowance = prov["noise_calibration"]["variability_allowance"]
            direction = prov["direction"]
            if direction == "lower":
                valid = (
                    v6_f <= middle * (1 + allowance) + 1e-12 if middle > 0 else v6_f <= 0.0 + 1e-12
                )
                pair_reduced = max(middle, v6_f)
                limit = (
                    _finite_computed(pair_reduced * (1 + allowance)) if pair_reduced > 0 else 0.0
                )
            elif direction == "higher":
                valid = v6_f >= middle * (1 - allowance) - 1e-12
                pair_reduced = min(middle, v6_f)
                limit = _finite_computed(pair_reduced * (1 - allowance))
            else:  # signed_growth
                valid = v6_f <= middle + 3 * prov["noise_calibration"]["mad"] + 1e-12
                pair_reduced = max(middle, v6_f)
                limit = _finite_computed(pair_reduced + 3 * prov["noise_calibration"]["mad"])

            if not valid:
                if name in REQUIRED:
                    bootstrap_confirmed = False
                    break
                # Optional metric failed confirmation: omit from confirmed reference!
                continue

            growth_limit = (
                3 * prov["noise_calibration"]["mad"] if direction == "signed_growth" else None
            )
            candidate_confirmed[name] = {
                "reference": pair_reduced,
                "tolerance": allowance,
                "limit": limit,
                "direction": direction,
                "zero_allowance": None,
                "growth_limit": growth_limit,
                "noise_calibration": prov["noise_calibration"],  # PINNED noise calibration!
            }

        if not bootstrap_confirmed or not all(req in candidate_confirmed for req in REQUIRED):
            return {
                "state": "NO_BASELINE",
                "cohort_count": n,
                "reason": "bootstrap_confirmation_failed",
                "revisions": [],
                "metrics": {},
            }

        confirmed_metrics = candidate_confirmed
        revisions = [
            {
                "revision": 1,
                "created_at": c6["finished_at"],
                "cohorts": [
                    {
                        "sha": c["sha"],
                        "run_id": c["run_id"],
                        "finished_at": c["finished_at"],
                    }
                    for c in eligible_cohorts[:5]
                ],
                "confirmation_cohort": {
                    "sha": c6["sha"],
                    "run_id": c6["run_id"],
                    "finished_at": c6["finished_at"],
                },
                "reducer": "conservative_pair",
                "quality_checks": {
                    "verdict": "PASS",
                    "repeats": 3,
                    "hard_invariants": "PASS",
                },
                "metrics": {k: dict(v) for k, v in confirmed_metrics.items()},
            }
        ]
        start_idx = 6

    current_ref = {k: dict(v) for k, v in confirmed_metrics.items()}
    pending_improvement: dict[str, Any] | None = None

    for idx in range(start_idx, n):
        cohort = eligible_cohorts[idx]
        if pending_improvement is not None:
            prev_cohort = pending_improvement["cohort"]
            prev_values = pending_improvement["values"]
            confirms = True
            improved_any = False
            candidate_updates: dict[str, Any] = {}
            for name, cur in current_ref.items():
                vp = prev_values.get(name)
                vk = cohort["medians"].get(name)
                if vp is None or vk is None:
                    continue
                vp_f, vk_f = float(vp), float(vk)
                allowance = cur["noise_calibration"]["variability_allowance"]
                direction = cur["direction"]
                if direction == "lower":
                    if vk_f > vp_f * (1 + allowance) + 1e-12:
                        confirms = False
                        break
                    pair_reduced = max(vp_f, vk_f)
                    if pair_reduced < cur["reference"] - 1e-12:
                        improved_any = True
                        new_limit = (
                            _finite_computed(pair_reduced * (1 + allowance))
                            if pair_reduced > 0
                            else 0.0
                        )
                        candidate_updates[name] = {
                            **cur,
                            "reference": pair_reduced,
                            "limit": new_limit,
                        }
                elif direction == "higher":
                    if vk_f < vp_f * (1 - allowance) - 1e-12:
                        confirms = False
                        break
                    pair_reduced = min(vp_f, vk_f)
                    if pair_reduced > cur["reference"] + 1e-12:
                        improved_any = True
                        new_limit = _finite_computed(pair_reduced * (1 - allowance))
                        candidate_updates[name] = {
                            **cur,
                            "reference": pair_reduced,
                            "limit": new_limit,
                        }
                else:  # signed_growth
                    mad = cur["noise_calibration"]["mad"]
                    growth_band = max(3 * mad, abs(vp_f) * allowance)
                    if vk_f > vp_f + growth_band + 1e-12:
                        confirms = False
                        break
                    pair_reduced = max(vp_f, vk_f)
                    if pair_reduced < cur["reference"] - 1e-12:
                        improved_any = True
                        new_limit = _finite_computed(pair_reduced + 3 * mad)
                        candidate_updates[name] = {
                            **cur,
                            "reference": pair_reduced,
                            "limit": new_limit,
                            "growth_limit": 3 * mad,
                        }

            if confirms and improved_any:
                current_ref.update(candidate_updates)
                revisions.append(
                    {
                        "revision": len(revisions) + 1,
                        "created_at": cohort["finished_at"],
                        "cohorts": [
                            {
                                "sha": prev_cohort["sha"],
                                "run_id": prev_cohort["run_id"],
                                "finished_at": prev_cohort["finished_at"],
                            }
                        ],
                        "confirmation_cohort": {
                            "sha": cohort["sha"],
                            "run_id": cohort["run_id"],
                            "finished_at": cohort["finished_at"],
                        },
                        "reducer": "conservative_pair",
                        "quality_checks": {
                            "verdict": "PASS",
                            "repeats": 3,
                            "hard_invariants": "PASS",
                        },
                        "metrics": {k: dict(v) for k, v in current_ref.items()},
                    }
                )
                pending_improvement = None
            else:
                pending_improvement = None
                is_app = False
                for name, cur in current_ref.items():
                    val = cohort["medians"].get(name)
                    if val is not None and (
                        (
                            cur["direction"] in ("lower", "signed_growth")
                            and float(val) < cur["reference"] - 1e-12
                        )
                        or (cur["direction"] == "higher" and float(val) > cur["reference"] + 1e-12)
                    ):
                        is_app = True
                        break
                if is_app:
                    pending_improvement = {
                        "index": idx,
                        "cohort": cohort,
                        "values": cohort["medians"],
                    }
        else:
            is_app = False
            for name, cur in current_ref.items():
                val = cohort["medians"].get(name)
                if val is not None and (
                    (
                        cur["direction"] in ("lower", "signed_growth")
                        and float(val) < cur["reference"] - 1e-12
                    )
                    or (cur["direction"] == "higher" and float(val) > cur["reference"] + 1e-12)
                ):
                    is_app = True
                    break
            if is_app:
                pending_improvement = {
                    "index": idx,
                    "cohort": cohort,
                    "values": cohort["medians"],
                }

    # Apply inherited envelope checks:
    if inherited_envelope:
        breached_metrics: list[str] = []
        for name, cur in current_ref.items():
            if name in inherited_envelope:
                inherited_limit = float(inherited_envelope[name]["limit"])
                ref_val = cur["reference"]
                if (
                    cur["direction"] in ("lower", "signed_growth")
                    and ref_val > inherited_limit + 1e-12
                ) or (cur["direction"] == "higher" and ref_val < inherited_limit - 1e-12):
                    breached_metrics.append(name)

        if breached_metrics:
            if owner_approval and all(
                owner_approval.get(k) is not None and owner_approval.get(k) != ""
                for k in (
                    "approved_by",
                    "reason",
                    "old_bound",
                    "replacement_bound",
                    "changed_scope",
                    "retained_history",
                )
            ):
                try:
                    replacement_limit = float(owner_approval["replacement_bound"])
                    old_bound_val = float(owner_approval["old_bound"])
                except (ValueError, TypeError) as exc:
                    raise MetricsError(f"corrupt owner approval bounds: {exc}") from exc

                approved_metric: str | None = None
                for m_name in breached_metrics:
                    inh_lim = float(inherited_envelope[m_name]["limit"])
                    if owner_approval.get("metric") == m_name or math.isclose(
                        inh_lim, old_bound_val, rel_tol=1e-7, abs_tol=1e-7
                    ):
                        approved_metric = m_name
                        break

                unapproved_breaches = [m for m in breached_metrics if m != approved_metric]
                if approved_metric is None or unapproved_breaches:
                    return {
                        "state": "BLOCKED",
                        "cohort_count": n,
                        "reason": "inherited_envelope_breached",
                        "revisions": revisions,
                        "metrics": current_ref,
                        "inherited_envelope": inherited_envelope,
                        "owner_approval": owner_approval,
                    }

                cur = current_ref[approved_metric]
                cur["limit"] = replacement_limit
                inherited_envelope[approved_metric] = {
                    **inherited_envelope[approved_metric],
                    "limit": replacement_limit,
                }
                for name, c_metric in current_ref.items():
                    if name != approved_metric and name in inherited_envelope:
                        inh_lim = float(inherited_envelope[name]["limit"])
                        if c_metric["direction"] in ("lower", "signed_growth"):
                            c_metric["limit"] = min(c_metric["limit"], inh_lim)
                        elif c_metric["direction"] == "higher":
                            c_metric["limit"] = max(c_metric["limit"], inh_lim)
            else:
                return {
                    "state": "BLOCKED",
                    "cohort_count": n,
                    "reason": "inherited_envelope_breached",
                    "revisions": revisions,
                    "metrics": current_ref,
                    "inherited_envelope": inherited_envelope,
                    "owner_approval": owner_approval,
                }
        else:
            for name, cur in current_ref.items():
                if name in inherited_envelope:
                    inherited_limit = float(inherited_envelope[name]["limit"])
                    if cur["direction"] in ("lower", "signed_growth"):
                        cur["limit"] = min(cur["limit"], inherited_limit)
                    elif cur["direction"] == "higher":
                        cur["limit"] = max(cur["limit"], inherited_limit)

    final_payload = {
        "state": "CONFIRMED",
        "cohort_count": max(persisted_ref.get("cohort_count", 6) if persisted_ref else 6, n),
        "revision": len(revisions),
        "revisions": revisions,
        "metrics": current_ref,
        "inherited_envelope": inherited_envelope or None,
        "owner_approval": owner_approval,
    }
    _persist_reference(history, key, final_payload)
    return final_payload


def export_confirmed_reference(
    history: Path,
    case_ids: list[str] | None = None,
    *,
    expected_key: dict[str, Any] | None = None,
    source_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export confirmed reference payload conforming to #2054 complete cadence contract."""
    _reject_unsafe_history_paths(history)
    if source_metadata is None:
        raise MetricsError("export_confirmed_reference requires explicit source_metadata")
    for req in ("artifact_id", "artifact_sha256", "sha", "workflow", "run_id", "attempt"):
        if source_metadata.get(req) is None or source_metadata.get(req) == "":
            raise MetricsError(f"source_metadata missing required field: {req}")

    records = _load_history(history)
    by_case: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        cid = r["key"]["case_id"]
        if case_ids is None or cid in case_ids:
            by_case.setdefault(cid, []).append(r)

    if not by_case:
        raise MetricsError("no records found in history for requested case(s)")
    if case_ids is not None:
        for cid in case_ids:
            if cid not in by_case:
                raise MetricsError(f"case {cid} not found in history")

    cases_payload: dict[str, Any] = {}
    cohort_counts: list[int] = []
    for cid, case_records in by_case.items():
        if expected_key is not None:
            stratum_records = [r for r in case_records if r["key"] == expected_key]
            if not stratum_records:
                raise MetricsError(f"case {cid} has no records matching expected_key")
        else:
            distinct_keys = {json.dumps(r["key"], sort_keys=True) for r in case_records}
            if len(distinct_keys) > 1:
                raise MetricsError(
                    f"case {cid} has multiple strata in history; specify expected_key"
                )
            stratum_records = case_records

        key = stratum_records[0]["key"]
        cutoff, excluded = _reset_cutoff(history, key)
        eligible = [
            r
            for r in stratum_records
            if r.get("repeat_count") == 3
            and _identity(r) not in excluded
            and (cutoff is None or _timestamp(r["finished_at"]) > cutoff)
        ]
        by_run: dict[tuple[str, str], dict[str, Any]] = {}
        for rec in eligible:
            by_run[(rec["sha"], rec["run_id"])] = rec
        chronological = sorted(
            by_run.values(), key=lambda r: (_timestamp(r["finished_at"]), r["run_id"])
        )
        best_ref = resolve_best_verified_reference(history, key, chronological)
        if best_ref.get("state") != "CONFIRMED" or best_ref.get("cohort_count", 0) < 6:
            raise MetricsError(f"case {cid} lacks a confirmed best-verified reference")
        cohort_counts.append(best_ref["cohort_count"])

        for req_pin in ("case_hash", "backend", "model"):
            if not key.get(req_pin):
                raise MetricsError(f"case {cid} missing required pin: {req_pin}")
        env = key.get("environment")
        env_id = key.get("environment_id") or (env.get("id") if isinstance(env, dict) else None)
        if not env_id:
            raise MetricsError(f"case {cid} missing required environment pin")

        price_rev = key.get("cost_model_revision")
        if not price_rev:
            raise MetricsError(f"case {cid} missing required pin: price_revision")

        judge = key.get("judge")
        rubric = key.get("rubric_version") or (
            judge.get("rubric_version") if isinstance(judge, dict) else None
        )
        if not rubric:
            raise MetricsError(f"case {cid} missing required pin: rubric_revision")

        meas_source = source_metadata.get("measurement_source") or key.get("measurement_source")
        if not meas_source:
            raise MetricsError(f"case {cid} missing required pin: measurement_source")

        pins = {
            "case_hash": key["case_hash"],
            "backend": key["backend"],
            "model": key["model"],
            "environment": env_id,
            "price_revision": price_rev,
            "measurement_source": meas_source,
            "rubric_revision": rubric,
            "reference_revision": f"rev-{best_ref.get('revision', 1)}",
        }
        cases_payload[cid] = {
            "pins": pins,
            "metrics": {name: m["reference"] for name, m in best_ref["metrics"].items()},
        }

    return {
        "source": source_metadata,
        "state": "CONFIRMED",
        "cohort_count": min(cohort_counts) if cohort_counts else 0,
        "cases": cases_payload,
    }


def _variability(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"n": 0, "min": 0.0, "max": 0.0, "median": 0.0, "mad": 0.0}
    middle = _finite_median(values)
    deviations = [_finite_computed(abs(v - middle)) for v in values]
    return {
        "n": len(values),
        "min": min(values),
        "max": max(values),
        "median": middle,
        "mad": _finite_median(deviations),
    }


def _escalates(
    *,
    current: float,
    percent: float | None,
    limit: float | None,
    threshold: float,
    direction: str = "lower",
) -> bool:
    """Whether a warning is far enough past *its own* bar to be critical (#1287 F1, F29).

    The bar that raised the warning is what escalation is measured from, not a raw 20% delta:
    a latency bar tuned above 20% (or a resource limit wider than 20% of its baseline) would
    otherwise escalate every warning at once, leaving WARN unreachable for exactly the noisy
    metrics the calibration exists for. A resource escalates 20% of its limit past it, a tuned
    latency bar 20% past itself, and the default 5% bar keeps the historical 20-point rule.
    """
    if limit is not None and limit != 0:
        if direction == "higher":
            return current < limit - 0.2 * abs(limit)
        return current > limit + 0.2 * abs(limit)
    if percent is None:
        return False
    if direction == "higher":
        return percent < -20
    if threshold != 5.0:
        return percent > threshold * 1.2
    return abs(percent) > 20


def _comparison_snapshot(
    history: Path, keys: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, tuple[datetime | None, set[str]]]]:
    """Capture validated records and all requested reset markers under one lock."""
    _reject_unsafe_history_paths(history)
    if not history.exists():
        return [], {_digest(key): (None, set()) for key in keys}
    if fcntl is not None:
        # POSIX supports shared locks on read-only imported histories.
        with _history_flock(history, shared=True):
            return _comparison_snapshot_unlocked(history, keys)
    with _history_lock(history):
        return _comparison_snapshot_unlocked(history, keys)


def _comparison_snapshot_unlocked(
    history: Path, keys: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, tuple[datetime | None, set[str]]]]:
    """Read all comparison inputs while the caller owns the history lock."""
    _reject_unsafe_history_paths(history)
    records = _load_history_unlocked(history)
    resets = {_digest(key): _reset_cutoff(history, key) for key in keys}
    return records, resets


def compare(history: Path, candidate: dict[str, Any]) -> dict[str, Any]:
    """Compare candidate repeat medians to one consistent five-run history snapshot."""
    records, resets = _comparison_snapshot(history, [candidate["key"]])
    bridges = _load_bridges(history)
    return _compare_from_snapshot(
        candidate, records, resets[_digest(candidate["key"])], bridges=bridges, history=history
    )


def _compare_from_snapshot(
    candidate: dict[str, Any],
    records: list[dict[str, Any]],
    reset_info: tuple[datetime | None, set[str]],
    bridges: list[dict[str, Any]] | None = None,
    history: Path | None = None,
) -> dict[str, Any]:
    """Compare one candidate without rereading records or reset markers."""
    if candidate.get("repeat_count") != 3:
        raise MetricsError("candidate requires exactly three completed repeats")
    key = candidate["key"]
    candidate_time = _timestamp(candidate["finished_at"])
    cutoff, excluded = reset_info
    eligible = [
        r
        for r in records
        if r["key"] == key
        and r.get("repeat_count") == 3
        and _identity(r) not in excluded
        and (cutoff is None or _timestamp(r["finished_at"]) > cutoff)
        and _timestamp(r["finished_at"]) < candidate_time
        and not (r["sha"] == candidate["sha"] and r["run_id"] == candidate["run_id"])
    ]
    # One logical run counts only once, even if multiple runners uploaded it.
    by_run: dict[tuple[str, str], dict[str, Any]] = {}
    for record in eligible:
        run_key = (record["sha"], record["run_id"])
        if run_key in by_run and by_run[run_key] != record:
            raise MetricsError("conflicting copies of a logical run")
        by_run[run_key] = record
    ordered = sorted(by_run.values(), key=lambda r: (r["finished_at"], r["run_id"]), reverse=True)
    prior = ordered[:5]
    chronological = sorted(
        by_run.values(), key=lambda r: (_timestamp(r["finished_at"]), r["run_id"])
    )
    best_ref = resolve_best_verified_reference(history, key, chronological, bridges=bridges)

    report_state = "NO_BASELINE" if len(prior) < 5 else "ADVISORY"
    if best_ref.get("state") == "BLOCKED":
        report_state = "BLOCKED"
    elif len(prior) >= 5 and best_ref.get("state") not in ("CONFIRMED", "PROVISIONAL"):
        report_state = "NO_BASELINE"

    report: dict[str, Any] = {
        "format": FORMAT,
        "basis": MEASURED_BASIS,
        "policy": ADVISORY_POLICY,
        "case_id": key["case_id"],
        "key": key,
        "candidate": {"sha": candidate["sha"], "run_id": candidate["run_id"]},
        "baseline_runs": [{"sha": r["sha"], "run_id": r["run_id"]} for r in prior],
        "baseline_count": len(prior),
        "state": report_state,
        "best_verified": best_ref,
        "metrics": {},
    }
    if len(prior) < 5:
        return report

    if report_state == "NO_BASELINE":
        for name in METRICS:
            values = [r["medians"].get(name) for r in prior if r["medians"].get(name) is not None]
            numeric = [float(v) for v in values]
            spread = (
                _variability(numeric)
                if numeric
                else {"n": 0, "min": 0.0, "max": 0.0, "median": 0.0, "mad": 0.0}
            )
            sample = _variability(
                [float(x) for x in candidate["samples"].get(name, []) if x is not None]
            )
            report["metrics"][name] = {
                "state": "NO_BASELINE",
                "baseline": spread,
                "candidate": sample,
                "delta": None,
                "delta_percent": None,
                "direction": "unchanged",
                "threshold_percent": None,
                "limit": None,
                "best_verified": best_ref,
            }
        return report

    for name in METRICS:
        current = candidate["medians"].get(name)
        values = [r["medians"].get(name) for r in prior]
        if current is None or any(v is None for v in values):
            report["metrics"][name] = {"state": "NO_BASELINE", "sample_size": len(values)}
            continue
        numeric = [float(v) for v in values]
        spread = _variability(numeric)
        sample = _variability([float(x) for x in candidate["samples"][name] if x is not None])

        b_metric = best_ref.get("metrics", {}).get(name)
        if b_metric is None:
            report["metrics"][name] = {
                "state": "NO_BASELINE",
                "baseline": spread,
                "candidate": sample,
                "delta": None,
                "delta_percent": None,
                "direction": "unchanged",
                "threshold_percent": None,
                "limit": None,
            }
            continue

        ref_val = float(b_metric["reference"])
        base = ref_val
        mad = float(b_metric["noise_calibration"]["mad"])
        threshold = float(b_metric["noise_calibration"]["tuned_threshold"])
        is_resource = name in RESOURCE_METRICS or name in {"model_calls", "cpu_idle_seconds"}
        limit = _finite_computed(base + 3 * mad) if is_resource else None

        # Apply inherited envelope limit to candidate acceptance (F3):
        envelope_limit = None
        if best_ref.get("inherited_envelope") and name in best_ref["inherited_envelope"]:
            envelope_limit = float(best_ref["inherited_envelope"][name]["limit"])
            if limit is not None:
                limit = min(limit, envelope_limit)

        direction = b_metric["direction"]
        delta = _finite_computed(float(current) - base)
        if base == 0:
            percent = 0.0 if delta == 0 else None
        else:
            denominator = abs(base) if name == "rss_growth_bytes" else base
            percent = _finite_computed(delta / denominator * 100)

        state = "OK"
        if limit is not None:
            if direction == "lower" or direction == "signed_growth":
                state = "OK" if float(current) <= limit else "WARN"
            elif direction == "higher":
                state = "OK" if float(current) >= limit else "WARN"
        elif percent is None:
            if b_metric.get("zero_allowance") is not None:
                zero_allowance = float(b_metric["zero_allowance"])
                if direction == "higher":
                    state = "OK" if float(current) >= zero_allowance else "WARN"
                else:
                    state = "OK" if float(current) <= zero_allowance else "WARN"
            elif direction == "higher":
                state = "OK" if delta >= 0 else "WARN"
            else:
                state = "WARN" if delta != 0 else "OK"
        elif direction == "higher":
            state = "WARN" if percent < -threshold else "OK"
        elif name in TOKEN_METRICS:
            state = "WARN" if abs(percent) > threshold else "OK"
        else:
            state = "WARN" if percent > threshold else "OK"

        # Check envelope limit for non-resource metrics (e.g. tokens/latency/cost)
        if envelope_limit is not None and state == "OK":
            breached = (direction == "lower" and float(current) > envelope_limit) or (
                direction == "higher" and float(current) < envelope_limit
            )
            if breached:
                state = "WARN"

        # Escalation is measured from the bar that raised the warning. A non-resource metric
        # with an inherited envelope escalates from the tighter of its own calibrated limit
        # and that envelope — never the looser envelope alone (F37).
        own_limit = b_metric.get("limit")
        escalation_limit = limit
        if escalation_limit is None and envelope_limit is not None and own_limit is not None:
            own_limit_f = float(own_limit)
            if direction == "higher":
                escalation_limit = max(own_limit_f, envelope_limit)
            else:
                escalation_limit = min(own_limit_f, envelope_limit)

        if state == "WARN" and _escalates(
            current=float(current),
            percent=percent,
            limit=escalation_limit,
            threshold=threshold,
            direction=direction,
        ):
            state = "CRITICAL"

        report["metrics"][name] = {
            "state": state,
            "baseline": spread,
            "candidate": sample,
            "delta": delta,
            "delta_percent": percent,
            "direction": "increase" if delta > 0 else "decrease" if delta < 0 else "unchanged",
            "threshold_percent": None if limit is not None else threshold,
            "limit": limit,
            "best_verified": {
                "reference": ref_val,
                "tolerance_percent": threshold,
                "limit": b_metric.get("limit"),
                "state": best_ref["state"],
                "cohort_count": best_ref["cohort_count"],
                "revision": best_ref.get("revision", 1),
                "direction": b_metric["direction"],
            },
            "note": (
                "a sharp token decrease may mean truncation"
                if name in TOKEN_METRICS and delta < 0 and percent is not None and percent < -5
                else "threshold tuned from the baseline's measured variance"
                if name in LATENCY_METRICS and threshold != 5.0
                else "limit calibrated from the baseline's measured spread"
                if limit is not None
                else None
            ),
        }
    return report


def markdown_summary(report: dict[str, Any]) -> str:
    """A compact trend and signed-delta table without private case inputs."""
    lines = [
        f"## {report['case_id']} — {report['state']}",
        "",
        (
            f"Candidate SHA: `{report['candidate']['sha']}`; "
            f"case hash: `{report['key']['case_hash']}`; "
            f"cost model: `{report['key']['cost_model_revision'] or 'unreported'}`."
        ),
        (
            f"Eligible preceding runs: {report['baseline_count']}/5. "
            "Policy: advisory, never a release gate (#1283)."
        ),
        "Basis: deterministic measurements of the exported run; a #594 nightly soft finding is a",
        "separate issue and never a metric breach.",
        "",
    ]
    if report["state"] == "NO_BASELINE":
        lines.append("NO_BASELINE: fewer than five comparable green earlier runs.")
    else:
        lines.extend(
            (
                "| Metric | Reference | Prior median (n=5) | Candidate median "
                "| Signed Δ | Δ% | Result |",
                "|---|---:|---:|---:|---:|---:|---|",
            )
        )
        for name, item in report["metrics"].items():
            if item["state"] == "NO_BASELINE":
                continue
            percent = item["delta_percent"]
            percentage = f"{percent:+.2f}%" if percent is not None else "n/a (zero base)"
            lines.append(
                f"| `{name}` | {item['best_verified']['reference']:.3f} | "
                f"{item['baseline']['median']:.3f} | "
                f"{item['candidate']['median']:.3f} | {item['delta']:+.3f} | "
                f"{percentage} | {item['state']} |"
            )
    lines.extend(("", "Historical run SHA and IDs (newest first):"))
    lines.extend(f"- `{r['sha']}` / `{r['run_id']}`" for r in report["baseline_runs"])
    return "\n".join(lines) + "\n"


def _scenario_id(case_id: str) -> str:
    """The scenario a case belongs to: ``scenario`` in ``scenario/case``."""
    return case_id.split("/", 1)[0]


SCENARIO_METRIC_STATES = ("BLOCKED", "CRITICAL", "WARN", "NOISY")
"""Metric states that make a compared scenario anything other than ``OK``, worst first.

``NOISY`` is retained so a report written before #1287 item 11 still reads correctly; current
reports judge a noisy latency metric against a threshold tuned from its measured variance.
``NO_BASELINE`` cannot decide the scenario's state.
"""


def _scenario_state(cases: list[dict[str, Any]]) -> str:
    """One scenario state from its cases: a missing baseline outranks every metric state."""
    judged = [case for case in cases if case["state"] != "NO_BASELINE"]
    if not judged:
        return "NO_BASELINE"
    if any(case["state"] == "BLOCKED" for case in cases):
        return "BLOCKED"
    if len(judged) != len(cases):
        return "INCOMPLETE"
    states = {item["state"] for case in cases for item in case["metrics"].values()}
    return next((state for state in SCENARIO_METRIC_STATES if state in states), "OK")


def compare_scenario(history: Path, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare every case of one scenario in one candidate run to its own five-run baseline.

    Each case keeps its own baseline: cases of a scenario have different fixtures, so pooling
    their medians would compare unlike measurements. The scenario state is therefore a summary of
    its cases, not a new measurement — ``INCOMPLETE`` when at least one case lacks its five
    earlier runs and ``NO_BASELINE`` when none has them.
    """
    if not candidates:
        raise MetricsError("select at least one passing active case of the scenario")
    scenarios = {_scenario_id(candidate["key"]["case_id"]) for candidate in candidates}
    if len(scenarios) != 1:
        raise MetricsError("a scenario report needs cases of exactly one scenario")
    case_ids = [candidate["key"]["case_id"] for candidate in candidates]
    if len(set(case_ids)) != len(case_ids):
        raise MetricsError("a scenario report needs distinct cases")
    runs = {(candidate["sha"], candidate["run_id"]) for candidate in candidates}
    if len(runs) != 1:
        raise MetricsError("a scenario report needs cases from one candidate run")
    ordered_candidates = sorted(candidates, key=lambda item: item["key"]["case_id"])
    records, resets = _comparison_snapshot(history, [item["key"] for item in ordered_candidates])
    bridges = _load_bridges(history)
    reports = [
        _compare_from_snapshot(
            candidate, records, resets[_digest(candidate["key"])], bridges=bridges, history=history
        )
        for candidate in ordered_candidates
    ]
    scenario_id = scenarios.pop()
    sha, run_id = runs.pop()
    with_baseline = sum(1 for case in reports if case["state"] != "NO_BASELINE")
    return {
        "format": FORMAT,
        "basis": MEASURED_BASIS,
        "policy": ADVISORY_POLICY,
        "scenario_id": scenario_id,
        "candidate": {"sha": sha, "run_id": run_id},
        "state": _scenario_state(reports),
        "summary": {
            "cases": len(reports),
            "with_baseline": with_baseline,
            "without_baseline": len(reports) - with_baseline,
        },
        "cases": reports,
    }


def scenario_markdown(report: dict[str, Any]) -> str:
    """A compact per-scenario trend: each case's identity, state and only the flagged deltas."""
    summary = report["summary"]
    lines = [
        f"## {report['scenario_id']} — {report['state']}",
        "",
        (
            f"Candidate SHA: `{report['candidate']['sha']}`; "
            f"{summary['with_baseline']}/{summary['cases']} cases have a five-run baseline. "
            "Policy: advisory, never a release gate (#1283)."
        ),
        "Basis: deterministic measurements of the exported run; a #594 nightly soft finding is a",
        "separate issue and never a metric breach.",
        "",
        "| Case | Fixture hash | Cost model | Baseline | State |",
        "|---|---|---|---:|---|",
    ]
    for case in report["cases"]:
        lines.append(
            f"| `{case['case_id']}` | `{case['key']['case_hash']}` | "
            f"`{case['key']['cost_model_revision'] or 'unreported'}` | "
            f"{case['baseline_count']}/5 | {case['state']} |"
        )
    flagged = [
        (case["case_id"], name, item)
        for case in report["cases"]
        for name, item in case["metrics"].items()
        if item["state"] in {"WARN", "CRITICAL", "NOISY"}
    ]
    lines.append("")
    missing_baseline = report["state"] in {"NO_BASELINE", "INCOMPLETE"}
    if report["state"] == "BLOCKED":
        lines.append(
            "SCENARIO BLOCKED: an inherited performance envelope was breached without "
            "owner approval, or invalid baseline evidence prevents comparison."
        )
    elif missing_baseline:
        missing = summary["without_baseline"]
        lines.append(
            f"NO_BASELINE for {missing}/{summary['cases']} cases: fewer than five comparable green "
            "earlier runs, so nothing is judged for them."
        )
        if flagged:
            # A case with its own baseline is still judged inside an INCOMPLETE scenario, so its
            # deltas must be shown; the note above explains only the cases they cannot cover.
            lines.append("")
    if flagged:
        lines.extend(
            (
                "| Case | Metric | Reference | Prior median | Candidate median "
                "| Signed Δ | Δ% | State |",
                "|---|---|---|---:|---:|---:|---:|---|",
            )
        )
        for case_id, name, item in flagged:
            percent = item["delta_percent"]
            shown = f"{percent:+.2f}%" if percent is not None else "n/a (zero base)"
            lines.append(
                f"| `{case_id}` | `{name}` | {item['best_verified']['reference']:.3f} | "
                f"{item['baseline']['median']:.3f} | "
                f"{item['candidate']['median']:.3f} | {item['delta']:+.3f} | {shown} | "
                f"{item['state']} |"
            )
    elif not missing_baseline and report["state"] != "BLOCKED":
        lines.append("No metric breached the advisory bar.")
    unjudged = sorted(
        {
            name
            for case in report["cases"]
            for name, item in case["metrics"].items()
            if item["state"] == "NO_BASELINE"
        }
    )
    if unjudged:
        lines.extend(
            (
                "",
                "Not judged: "
                + ", ".join(f"`{name}`" for name in unjudged)
                + " (without a baseline).",
            )
        )
    baseline_refs: list[str] = []
    for case in report["cases"]:
        for run_ref in case["baseline_runs"]:
            text = f"`{run_ref['sha']}` / `{run_ref['run_id']}`"
            if text not in baseline_refs:
                baseline_refs.append(text)
    if baseline_refs:
        lines.extend(("", "Baseline runs (newest first, per case):"))
        lines.extend(f"- {text}" for text in baseline_refs)
    return "\n".join(lines) + "\n"


def _atomic_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".metric-report-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(_canonical(report) + b"\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv: list[str] | None = None) -> int:
    """Run an offline history ingest, advisory comparison, or audited reset."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("ingest", "compare", "reset", "reference", "bridge"))
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True, help="scenario runner's run.json")
    parser.add_argument("--expected-sha", required=True, help="exact, trusted tested commit SHA")
    parser.add_argument("--case", help="scenario/case; needed when the run has multiple cases")
    parser.add_argument("--scenario", help="compare every case of this scenario together")
    parser.add_argument("--out", type=Path, help="optional advisory JSON report file")
    parser.add_argument("--markdown-out", type=Path, help="optional safe Markdown diff")
    parser.add_argument("--reason", help="audited reset reason")
    parser.add_argument("--actor", help="audited reset actor")
    parser.add_argument("--old-bound", help="quantified old performance bound for reset/bridge")
    parser.add_argument(
        "--new-bound", help="quantified replacement performance bound for reset/bridge"
    )
    parser.add_argument("--changed-scope", help="documented scope change for reset/bridge")
    parser.add_argument("--from-run", type=Path, help="prior stratum runner's run.json for bridge")
    parser.add_argument(
        "--from-expected-sha",
        help="exact, trusted tested commit SHA of --from-run; bridges normally span commits",
    )
    parser.add_argument("--retained-workload", help="retained workload case_id for bridge")
    parser.add_argument(
        "--inherited-envelope", help="path to JSON file or raw JSON for inherited envelope"
    )
    args = parser.parse_args(argv)
    try:
        if args.action == "ingest":
            result: dict[str, Any] = ingest(args.history, args.run, args.expected_sha)
        else:
            records = extract(_read_json(args.run), args.expected_sha)
            if args.action == "reset":
                if args.scenario is not None:
                    raise MetricsError("reset acts on one case: pass --case, not --scenario")
                selected = [
                    r for r in records if args.case is None or r["key"]["case_id"] == args.case
                ]
                if len(selected) != 1:
                    raise MetricsError("select exactly one passing active case with --case")
                result = {
                    "audit_file": reset(
                        args.history,
                        selected[0],
                        args.reason,
                        args.actor,
                        old_bound=args.old_bound,
                        new_bound=args.new_bound,
                        changed_scope=args.changed_scope,
                    )
                }
            elif args.action == "bridge":
                retained_workload = args.retained_workload or args.case
                if not retained_workload:
                    raise MetricsError("bridge requires --retained-workload or --case")
                if not args.inherited_envelope:
                    raise MetricsError("bridge requires --inherited-envelope")
                raw_env = args.inherited_envelope
                if raw_env.strip().startswith("{"):
                    try:
                        envelope = json.loads(raw_env)
                    except (json.JSONDecodeError, ValueError) as exc:
                        raise MetricsError(f"invalid JSON envelope: {exc}") from exc
                else:
                    env_path = Path(raw_env)
                    if not env_path.is_file():
                        raise MetricsError(f"envelope file not found: {raw_env}")
                    envelope = _read_json(env_path)
                if not args.from_run:
                    raise MetricsError("bridge requires --from-run")
                from_sha = args.from_expected_sha or args.expected_sha
                from_records = extract(_read_json(args.from_run), from_sha)
                from_selected = [
                    r for r in from_records if r["key"]["case_id"] == retained_workload
                ]
                if len(from_selected) != 1:
                    raise MetricsError(
                        f"select exactly one case matching {retained_workload} in --from-run"
                    )
                to_selected = [r for r in records if r["key"]["case_id"] == retained_workload]
                if len(to_selected) != 1:
                    raise MetricsError(
                        f"select exactly one case matching {retained_workload} in --run"
                    )
                owner_approval = None
                if (
                    args.old_bound is not None
                    or args.new_bound is not None
                    or args.changed_scope is not None
                ):
                    try:
                        old_b = float(args.old_bound) if args.old_bound is not None else None
                        new_b = float(args.new_bound) if args.new_bound is not None else None
                    except (ValueError, TypeError) as exc:
                        raise MetricsError(f"invalid old_bound or new_bound: {exc}") from exc
                    owner_approval = {
                        "approved_by": args.actor,
                        "reason": args.reason,
                        "old_bound": old_b,
                        "replacement_bound": new_b,
                        "changed_scope": args.changed_scope,
                        "retained_history": True,
                    }
                bridge_file = register_bridge(
                    args.history,
                    from_key=from_selected[0]["key"],
                    to_key=to_selected[0]["key"],
                    retained_workload=retained_workload,
                    inherited_envelope=envelope,
                    owner_approval=owner_approval,
                )
                result = {"bridge_file": bridge_file}
                if args.out:
                    _atomic_report(args.out, result)
            elif args.action == "reference":
                selected = [
                    r for r in records if args.case is None or r["key"]["case_id"] == args.case
                ]
                if len(selected) != 1:
                    raise MetricsError("select exactly one passing active case with --case")
                rep = compare(args.history, selected[0])
                result = rep.get("best_verified", {})
                if args.out:
                    _atomic_report(args.out, result)
            elif args.scenario is not None:
                if args.case is not None:
                    raise MetricsError("compare takes --case or --scenario, not both")
                selected = [
                    r for r in records if _scenario_id(r["key"]["case_id"]) == args.scenario
                ]
                result = compare_scenario(args.history, selected)
                if args.out:
                    _atomic_report(args.out, result)
                if args.markdown_out:
                    args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
                    args.markdown_out.write_text(scenario_markdown(result), encoding="utf-8")
            else:
                selected = [
                    r for r in records if args.case is None or r["key"]["case_id"] == args.case
                ]
                if len(selected) != 1:
                    raise MetricsError("select exactly one passing active case with --case")
                result = compare(args.history, selected[0])
                if args.out:
                    _atomic_report(args.out, result)
                if args.markdown_out:
                    args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
                    args.markdown_out.write_text(markdown_summary(result), encoding="utf-8")
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0
    except (MetricsError, KeyError, TypeError, OverflowError, OSError) as exc:
        print(f"metrics: invalid evidence ({_format_metrics_error(exc)})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
