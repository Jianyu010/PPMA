"""Import SHA-bound, redacted regression metric artifacts from trusted Actions (#1287).

Read-only with respect to GitHub: no refs, releases, approvals or model calls.
The caller must use authenticated GitHub API responses, never artifact-supplied
metadata. The producer/upload workflow is a separate, still-unimplemented step.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from scripts.ci_cadence_actions import _ZIP_READ_ERRORS
from scripts.ci_regression_metrics import (
    MetricsError,
    _envelope,
    _format_metrics_error,
    _history_lock,
    _identity,
    _load_history,
    _read_json,
    _write_once,
)

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})\Z")
_MEMBER = re.compile(r"records/[0-9a-f]{64}\.json\Z")
_WORKFLOW = ".github/workflows/nightly.yml"
# A metric artifact is trusted only from a lane that observes main in its own workflow file:
# the Nightly and the Weekly observation lane (#1287). Any other path is refused, so a PR
# workflow cannot mint a green sample by copying the artifact name.
WORKFLOWS = frozenset({_WORKFLOW, ".github/workflows/cadence-evidence.yml"})
_MAX_ZIP = 32 * 1024 * 1024
_MAX_UNCOMPRESSED = 32 * 1024 * 1024
_MAX_RECORDS = 256


def collect(
    gh: Any,
    download: Callable[[int], bytes],
    *,
    run_id: int,
    expected_sha: str,
    history: Path,
    workflow: str = _WORKFLOW,
) -> dict[str, Any]:
    """Verify the current main run/attempt and import metric-only records.

    ``workflow`` is one of ``WORKFLOWS`` (Nightly, or the Weekly observation lane for
    cross-runner retrieval). A content hash alone is not provenance: both run and artifact
    identity come from authenticated Actions API calls. Recheck the attempt before
    publishing. No partial history is published when any archive member is invalid.
    """
    if (
        type(run_id) is not int
        or run_id <= 0
        or not isinstance(expected_sha, str)
        or not _SHA.fullmatch(expected_sha)
        or workflow not in WORKFLOWS
        or history.is_symlink()
        or (history / "records").is_symlink()
    ):
        raise MetricsError("invalid run, SHA, workflow or history path")
    try:
        run = gh.call("GET", f"/actions/runs/{run_id}")
        if (
            not isinstance(run, Mapping)
            or run.get("id") != run_id
            or run.get("head_sha") != expected_sha
            or run.get("head_branch") != "main"
            or run.get("path") != workflow
            or run.get("event") not in ("schedule", "workflow_dispatch")
            or run.get("status") != "completed"
            or run.get("conclusion") != "success"
        ):
            raise MetricsError("run is not a completed trusted main workflow on the requested SHA")
        ancestry = gh.call("GET", f"/compare/{expected_sha}...main?per_page=1")
        if not isinstance(ancestry, Mapping) or ancestry.get("status") not in (
            "ahead",
            "identical",
        ):
            raise MetricsError("run SHA is not on current main ancestry")
        attempt = run.get("run_attempt")
        if type(attempt) is not int or attempt <= 0:
            raise MetricsError("missing Actions run attempt")
        name = f"regression-metrics-{run_id}-{attempt}"
        items = gh.pages(f"/actions/runs/{run_id}/artifacts", key="artifacts", limit=100)
        if not isinstance(items, list):
            raise MetricsError("incomplete Actions artifact listing")
        matches = [item for item in items if isinstance(item, Mapping) and item.get("name") == name]
        if len(matches) != 1:
            raise MetricsError("missing or ambiguous regression metrics artifact")
        artifact = matches[0]
        origin = artifact.get("workflow_run")
        artifact_id = artifact.get("id")
        digest = _DIGEST.fullmatch(str(artifact.get("digest") or ""))
        if (
            artifact.get("expired") is not False
            or type(artifact_id) is not int
            or artifact_id <= 0
            or not isinstance(origin, Mapping)
            or origin.get("id") != run_id
            or origin.get("head_sha") != expected_sha
            or origin.get("head_branch") != "main"
            or digest is None
        ):
            raise MetricsError("untrusted, expired or incomplete artifact provenance")
        archive = download(artifact_id)
        if (
            not isinstance(archive, bytes)
            or not archive
            or len(archive) > _MAX_ZIP
            or hashlib.sha256(archive).hexdigest() != digest.group(1)
        ):
            raise MetricsError("artifact ZIP bytes do not match authenticated digest")

        with tempfile.TemporaryDirectory(prefix="ppma-metrics-") as temp:
            staged = Path(temp)
            (staged / "records").mkdir()
            try:
                with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
                    members = zipped.infolist()
                    if not 1 <= len(members) <= _MAX_RECORDS:
                        raise MetricsError("empty or oversized metric record set")
                    if sum(member.file_size for member in members) > _MAX_UNCOMPRESSED:
                        raise MetricsError("uncompressed metric artifact too large")
                    seen: set[str] = set()
                    for member in members:
                        path = member.filename
                        if (
                            not _MEMBER.fullmatch(path)
                            or path in seen
                            or member.is_dir()
                            or member.flag_bits & 1
                            or member.external_attr >> 16 & 0o170000 == 0o120000
                            or not 0 < member.file_size <= 2_000_000
                        ):
                            raise MetricsError("unsafe or unexpected metric artifact member")
                        seen.add(path)
                        with zipped.open(member) as stream:
                            payload = stream.read(2_000_001)
                        if len(payload) != member.file_size:
                            raise MetricsError("truncated metric artifact member")
                        (staged / path).write_bytes(payload)
            except Exception as exc:
                if isinstance(exc, MetricsError):
                    raise
                if isinstance(exc, _ZIP_READ_ERRORS):
                    raise MetricsError("unreadable metric artifact ZIP") from exc
                raise
            records = _load_history(staged)
            if any(
                record["sha"] != expected_sha or record["run_id"] != f"actions-{run_id}-{attempt}"
                for record in records
            ):
                raise MetricsError("metric record is not bound to this Actions run/attempt")
            # The lock covers collision preflight, publish, recheck and rollback.
            # It prevents another importer from trusting a soon-to-be-rolled-back file.
            with _history_lock(history):
                marker = history / ".import-incomplete"
                if marker.exists():
                    raise MetricsError("incomplete metric history import; quarantine and inspect")
                # A portable history is bound to exactly one authenticated Actions
                # lane. The comparator has no workflow selector, so sharing it
                # between Nightly and Weekly would silently mix baselines.
                lane_marker = history / ".actions-workflow.json"
                if lane_marker.is_symlink():
                    raise MetricsError("unsafe metric history workflow marker")
                if lane_marker.exists():
                    if _read_json(lane_marker) != {"workflow": workflow}:
                        raise MetricsError("metric history workflow mismatch")
                elif any((history / "records").glob("*.json")):
                    raise MetricsError("unmarked metric history cannot be trusted for a lane")
                latest = gh.call("GET", f"/actions/runs/{run_id}")
                if (
                    not isinstance(latest, Mapping)
                    or latest.get("run_attempt") != attempt
                    or latest.get("head_sha") != expected_sha
                    or latest.get("status") != "completed"
                    or latest.get("conclusion") != "success"
                ):
                    raise MetricsError("Actions rerun raced with metrics collection")
                # Preflight every collision before publishing any new record.
                for record in records:
                    destination = history / "records" / f"{_identity(record)}.json"
                    if destination.exists() and _read_json(destination) != _envelope(record):
                        raise MetricsError("conflicting metric history identity")
                # The marker survives process termination or failed rollback, so
                # compare refuses to consume a potentially partial history.
                marker.touch(exist_ok=False)
                inserted_paths: list[Path] = []
                try:
                    for record in records:
                        destination = history / "records" / f"{_identity(record)}.json"
                        existed = destination.exists()
                        try:
                            if _write_once(destination, _envelope(record)):
                                inserted_paths.append(destination)
                        except BaseException:
                            # _write_once can publish via hardlink then fail to
                            # remove its temporary file before returning.
                            if (
                                not existed
                                and destination.exists()
                                and _read_json(destination) == _envelope(record)
                            ):
                                inserted_paths.append(destination)
                            raise
                    after = gh.call("GET", f"/actions/runs/{run_id}")
                    if (
                        not isinstance(after, Mapping)
                        or after.get("run_attempt") != attempt
                        or after.get("head_sha") != expected_sha
                        or after.get("status") != "completed"
                        or after.get("conclusion") != "success"
                    ):
                        raise MetricsError("Actions rerun raced with metrics publication")
                    # Commit the lane binding under the same lock and rollback
                    # marker as the records; never leave a mixed history on
                    # failed publication. Existing bindings are immutable.
                    lane_payload = {"workflow": workflow}
                    lane_existed = lane_marker.exists()
                    try:
                        if _write_once(lane_marker, lane_payload):
                            inserted_paths.append(lane_marker)
                    except BaseException:
                        if (
                            not lane_existed
                            and lane_marker.exists()
                            and _read_json(lane_marker) == lane_payload
                        ):
                            inserted_paths.append(lane_marker)
                        raise
                except BaseException as error:
                    rollback_failed = False
                    for destination in reversed(inserted_paths):
                        try:
                            destination.unlink(missing_ok=True)
                        except OSError:
                            rollback_failed = True
                    if rollback_failed:
                        # Leave marker: no subsequent baseline may consume this
                        # history until the failed batch is quarantined.
                        raise MetricsError(
                            "metric rollback incomplete; history quarantined for inspection"
                        ) from error
                    marker.unlink(missing_ok=True)
                    raise
                marker.unlink(missing_ok=True)
                # The lane marker is metadata, not an imported metric record.
                inserted = sum(path.parent == history / "records" for path in inserted_paths)
        return {
            "state": "PASS",
            "sha": expected_sha,
            "actions_run_id": run_id,
            "attempt": attempt,
            "artifact_sha256": digest.group(1),
            "workflow": workflow,
            "eligible": len(records),
            "inserted": inserted,
            "duplicate": len(records) - inserted,
            "mode": "advisory",
        }
    except (OSError, TypeError, KeyError, ValueError) as exc:
        if isinstance(exc, MetricsError):
            raise
        raise MetricsError("authenticated Actions metric evidence unavailable") from exc


def main() -> int:
    """Import one authenticated run; missing evidence is an error, never PASS."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--workflow", choices=sorted(WORKFLOWS), default=_WORKFLOW)
    args = parser.parse_args()
    try:
        repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
        token = (os.environ.get("GITHUB_TOKEN") or "").strip()
        if not repo or not token:
            raise MetricsError("GITHUB_REPOSITORY and GITHUB_TOKEN are required")
        from scripts.ci_cadence_audit import download_artifact
        from scripts.ci_gate import GitHub

        result = collect(
            GitHub(repo, token),
            lambda artifact_id: download_artifact(repo, token, artifact_id),
            run_id=args.run_id,
            expected_sha=args.expected_sha,
            history=args.history,
            workflow=args.workflow,
        )
    except MetricsError as exc:
        parser.exit(1, f"BLOCKED: {_format_metrics_error(exc)}\n")
    except Exception:
        # Avoid leaking token values or raw API response bodies in tracebacks.
        parser.exit(1, "BLOCKED: authenticated Actions metric evidence unavailable\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
