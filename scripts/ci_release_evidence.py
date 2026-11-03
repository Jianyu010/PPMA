"""Authenticated release evidence for a frozen candidate (#1288, #1284).

``collected_evidence`` in ``scripts/ci_release.py`` is the seam the release gate calls; this
module is its reader. It fetches the two documents a release needs -- bounded E2E receipts
(``#988``) and the owner's manual sign-off -- from GitHub Actions artifacts, authenticates each
one against the API's own ``digest``, judges them with the checked-in matrix
(``scripts/ci_release_matrix.evaluate``) and returns the rows ``ci_cadence.release_evidence``
accepts.

Sign-offs are produced only by ``.github/workflows/manual-signoff.yml``: one owner dispatch per
case, uploaded as an artifact named ``manual-signoff-<sha>-<platform>``. A document is evidence
only when GitHub reports a digest matching the downloaded bytes **and** the artifact's Actions
run resolves to the trusted main workflow (and owner for a sign-off). A PR workflow's matching
digest is never sufficient to authenticate the producer.

Fail-closed: anything missing, unauthenticated, unparseable or bound to another SHA is dropped,
and a candidate with no authenticated document at all reports no rows rather than a partial
verdict. Nothing here writes, merges or tags.

Standard library only.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from scripts import ci_release_matrix as matrix

RECEIPT_PREFIX = "e2e-evidence-"
SECONDARY_PREFIX = "secondary-evidence-"
SIGNOFF_PREFIX = "manual-signoff-"
SIGNOFF_SCHEMA = "ppma-manual-signoff-v1"
MAX_ARTIFACTS = 400
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
TRUSTED_REPOSITORY = "Jianyu010/PPMA"
TRUSTED_NIGHTLY = ".github/workflows/nightly.yml"
TRUSTED_SIGNOFF = ".github/workflows/manual-signoff.yml"

Download = Callable[[str], bytes]
RunMetadata = Callable[[int], Mapping[str, Any]]
"""Fetches an Actions artifact archive by its ``archive_download_url``."""


def signoff_name(sha: str, platform: str) -> str:
    """The artifact the owner's sign-off workflow uploads: the reader finds evidence by name."""
    return f"{SIGNOFF_PREFIX}{sha}-{platform}"


def _same_platform(signoff: Mapping[str, Any], platform: str) -> bool:
    named = signoff.get("platform")
    return isinstance(named, Mapping) and named.get("os") == platform


SUFFIX_RUN = re.compile(r"-(\d+)-(\d+)\Z")


def _artifact_run(name: str, producer: Mapping[str, Any]) -> tuple[Any, Any]:
    """The run and attempt that produced ``name``.

    The run object's ``run_attempt`` is the run's *latest* attempt, not the artifact's: after a
    partial "Re-run failed jobs", a receipt uploaded by attempt 1 would otherwise be paired with
    an environment attempt 2 never recorded. Artifacts end their name with the run and attempt
    that uploaded them (``...-<run_id>-<run_attempt>``), so the name is read first (#2100).
    """
    run_id = producer.get("id")
    match = SUFFIX_RUN.search(name)
    if match is not None and int(match.group(1)) == run_id:
        return run_id, int(match.group(2))
    return run_id, producer.get("run_attempt")


def verify_digest(payload: bytes, claimed: Any) -> bool:
    """Whether ``payload`` hashes to the ``sha256:`` digest the Actions API reported."""
    if not isinstance(claimed, str) or not claimed.startswith("sha256:"):
        return False
    return hashlib.sha256(payload).hexdigest() == claimed.removeprefix("sha256:")


def documents(payload: bytes, *, yaml_suffix: bool) -> list[Any]:
    """Every JSON/YAML document in an artifact archive; a broken entry is skipped, never fatal."""
    found: list[Any] = []
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for name in sorted(archive.namelist()):
                wanted = name.endswith((".yaml", ".yml")) if yaml_suffix else name.endswith(".json")
                if not wanted or archive.getinfo(name).file_size > MAX_DOWNLOAD_BYTES:
                    continue
                try:
                    text = archive.read(name).decode("utf-8")
                except (UnicodeError, KeyError):
                    continue
                try:
                    value = _load(text, yaml_suffix)
                except ValueError:
                    continue
                if isinstance(value, Mapping):
                    found.append(dict(value))
    except (zipfile.BadZipFile, OSError):
        return []
    return found


def _load(text: str, yaml_suffix: bool) -> Any:
    # Owner sign-offs are JSON documents with a .yaml filename. They must remain
    # readable on the stdlib-only release runner, which need not have PyYAML.
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        if not yaml_suffix:
            return None
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return None
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        return None


def bound(docs: Iterable[Mapping[str, Any]], *, sha: str, key: str) -> list[dict[str, Any]]:
    """Only the documents that name this candidate; another SHA's evidence is not evidence."""
    return [dict(doc) for doc in docs if doc.get(key) == sha]


def _name_matches(name: str, sha: str) -> bool:
    return name.startswith(SIGNOFF_PREFIX) and name.split("-")[2:3] == [sha]


def _trusted_producer(
    artifact: Mapping[str, Any],
    *,
    is_receipt: bool,
    run_metadata: RunMetadata | None,
    allow_failure: bool = False,
) -> Mapping[str, Any] | None:
    """The authenticated trusted-main run behind an artifact, or ``None``.

    A caller reads only this run's metadata, so an artifact that fails any check has no run to
    hand back, and its digest never becomes evidence (#2100: the manifest pins the run identity).
    """
    source = artifact.get("workflow_run")
    if not isinstance(source, Mapping) or run_metadata is None:
        return None
    run_id = source.get("id")
    if type(run_id) is not int:
        return None
    try:
        run = run_metadata(run_id)
    except (OSError, ValueError, urllib.error.URLError):
        return None
    if not isinstance(run, Mapping):
        return None
    repository = run.get("repository")
    head_repository = run.get("head_repository")
    if not isinstance(repository, Mapping) or not isinstance(head_repository, Mapping):
        return None
    if (
        run.get("id") != run_id
        or run.get("head_branch") != "main"
        or source.get("head_branch") != "main"
        or run.get("head_sha") != source.get("head_sha")
        or run.get("status") != "completed"
        or (
            run.get("conclusion") != "success"
            and not (allow_failure and run.get("conclusion") in ("failure", "timed_out"))
        )
        or repository.get("full_name") != TRUSTED_REPOSITORY
        or head_repository.get("full_name") != TRUSTED_REPOSITORY
        or repository.get("id") != source.get("repository_id")
        or head_repository.get("id") != source.get("head_repository_id")
    ):
        return None
    if is_receipt:
        trusted = run.get("path") == TRUSTED_NIGHTLY and run.get("event") in {
            "schedule",
            "workflow_dispatch",
        }
        return run if trusted else None
    actor = run.get("actor")
    trusted = (
        run.get("path") == TRUSTED_SIGNOFF
        and run.get("event") == "workflow_dispatch"
        and isinstance(actor, Mapping)
        and actor.get("login") == "Jianyu010"
    )
    return run if trusted else None


def collect(
    *,
    frozen_sha: str,
    frozen_digest: str,
    frozen_day: Any,
    manifest: Any,
    listed: Sequence[Mapping[str, Any]],
    fetch: Download,
    run_metadata: RunMetadata | None = None,
    report_sink: Callable[[matrix.Report], None] | None = None,
    provenance_sink: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Judge a frozen candidate from authenticated artifacts and return the release rows.

    ``report_sink`` observes the same checked-in-matrix verdict the rows come from, so the
    release job can publish it as report-only evidence (#1288). A candidate with no
    authenticated document returns before the matrix runs, and the sink is not called.

    ``provenance_sink`` observes every artifact whose digest was accepted, with the trusted run
    that produced it and whether it was a receipt: the checkpoint manifest pins that run identity,
    and reads the runner environment its Nightly recorded (#2100). It is called only for accepted
    artifacts.
    """
    if (
        not matrix.SHA.fullmatch(frozen_sha)
        or not matrix.DIGEST.fullmatch(frozen_digest)
        or not isinstance(manifest, Mapping)
    ):
        return [], None
    receipts: list[dict[str, Any]] = []
    signoffs: list[dict[str, Any]] = []
    digests: list[str] = []
    # Filter by name before the cap: a repository's recent artifacts are mostly other lanes',
    # and truncating first would quietly hide a candidate's own evidence.
    named = [
        artifact
        for artifact in listed
        if isinstance(artifact.get("name"), str)
        and (
            artifact["name"].startswith(RECEIPT_PREFIX)
            or _name_matches(artifact["name"], frozen_sha)
        )
    ]
    for artifact in named[:MAX_ARTIFACTS]:
        name = str(artifact["name"])
        url = artifact.get("archive_download_url")
        claimed = artifact.get("digest")
        if not isinstance(url, str) or artifact.get("expired") is True:
            continue
        is_receipt = name.startswith(RECEIPT_PREFIX)
        producer = _trusted_producer(artifact, is_receipt=is_receipt, run_metadata=run_metadata)
        if producer is None:
            continue
        try:
            payload = fetch(url)
        except (urllib.error.URLError, OSError, TimeoutError):
            continue
        if len(payload) > MAX_DOWNLOAD_BYTES or not verify_digest(payload, claimed):
            continue
        docs = documents(payload, yaml_suffix=not is_receipt)
        if not docs:
            continue
        digests.append(str(claimed))
        if is_receipt:
            kept = bound(docs, sha=frozen_sha, key="tested_sha")
            receipts.extend(kept)
        else:
            kept = [
                doc
                for doc in bound(docs, sha=frozen_sha, key="candidate_sha")
                # The sign-off names the frozen candidate's own manifest digest: one copied from
                # another cycle, or signed before the freeze, never binds to this release.
                if doc.get("schema") == SIGNOFF_SCHEMA
                and doc.get("manifest_sha256") == frozen_digest
            ]
            signoffs.extend(kept)
        # Only an artifact whose documents bind to this candidate is provenance: a later Nightly
        # of another commit uploads a receipt whose digest is just as valid, and pinning its run
        # would credit this candidate with an environment that never proved it (#2100).
        if kept and provenance_sink is not None:
            run_id, attempt = _artifact_run(name, producer)
            provenance_sink(
                {
                    "name": name,
                    "run_id": run_id,
                    "run_attempt": attempt,
                    "digest": str(claimed),
                    "receipt": is_receipt,
                }
            )
    if not receipts and not signoffs:
        return [], None
    frozen_at = _day_start(frozen_day)
    report = matrix.evaluate(
        manifest=manifest,
        receipts=receipts,
        signoffs=signoffs,
        candidate_sha=frozen_sha,
        frozen_at=frozen_at,
    )
    if report_sink is not None:
        report_sink(report)
    rows, _ = matrix.parse_manifest(manifest)
    evidence_sha256 = hashlib.sha256(
        "\n".join(sorted(digests)).encode() + b"\0" + frozen_sha.encode()
    ).hexdigest()
    by_id = {row.id: row for row in rows}
    # Optional matrix rows remain visible in the report, but cannot become release
    # gate inputs or affect the required human sign-off aggregate (D10).
    required_signoffs = [
        signoff
        for signoff in signoffs
        if any(
            row.required
            and row.evidence_kind == "manual-signoff"
            and signoff.get("case") == row.case
            and signoff.get("case_hash") == row.case_hash
            and _same_platform(signoff, row.platform)
            and signoff.get("backend") == row.backend
            and signoff.get("agent") == row.agent
            and signoff.get("model") == row.model
            for row in rows
        )
    ]
    return (
        [
            {
                "id": result.id,
                "sha": frozen_sha,
                "manifest_sha256": frozen_digest,
                "verified": True,
                "artifact_sha256": evidence_sha256,
                "result": result.status,
                "native_gui_required": bool(by_id[result.id].native_display),
                "real_desktop": _real_desktop(by_id[result.id], receipts, signoffs),
            }
            for result in report.rows
            if result.id in by_id and by_id[result.id].required
        ],
        _signoff_binding(required_signoffs, frozen_sha, frozen_digest),
    )


def _day_start(day: Any) -> datetime | None:
    """The freeze day, at midnight UTC: a sign-off must not predate the candidate."""
    try:
        return datetime(day.year, day.month, day.day, tzinfo=UTC)
    except (AttributeError, TypeError, ValueError):
        return None


def _real_desktop(
    row: matrix.Row,
    receipts: Sequence[Mapping[str, Any]],
    signoffs: Sequence[Mapping[str, Any]],
) -> bool:
    """Whether the document that proved this row showed a real desktop, never inferred.

    A receipt passes only when the executor's own probe matched the row's session
    (``matrix._receipt_status``), so its PASS carries the claim. A sign-off states its session
    itself; one that stays silent, or names a headless session, cannot prove a desktop row.
    """
    if row.session != "interactive-desktop":
        return False
    if row.evidence_kind == "e2e-receipt":
        return any(receipt.get("route") == row.route for receipt in receipts)
    named = [
        signoff
        for signoff in signoffs
        if signoff.get("case") == row.case and _same_platform(signoff, row.platform)
    ]
    return bool(named) and all(
        isinstance(signoff.get("platform"), Mapping)
        and signoff["platform"].get("session") == "interactive-desktop"
        for signoff in named
    )


def _signoff_binding(
    signoffs: Sequence[Mapping[str, Any]], frozen_sha: str, frozen_digest: str
) -> dict[str, Any] | None:
    """The one verdict the release gate wants: any FAIL wins, then any incomplete sign-off.

    The binding also carries the pins the owner actually signed (backend, agent, model), but
    only the ones every required sign-off names identically: the durable checkpoint manifest
    pins them (#2100), and it must never invent a pin the evidence does not state. Sign-offs
    that disagree leave the key out, and a manifest that cannot name it is not published.
    """
    if not signoffs:
        return None
    verdicts = {str(signoff.get("verdict")) for signoff in signoffs}
    result = "FAIL" if "FAIL" in verdicts else "PASS" if verdicts == {"PASS"} else "BLOCKED"
    binding: dict[str, Any] = {
        "verified": True,
        "sha": frozen_sha,
        "manifest_sha256": frozen_digest,
        "result": result,
    }
    for key in ("backend", "agent", "model"):
        named = {signoff.get(key) for signoff in signoffs}
        pinned = next(iter(named)) if len(named) == 1 else None
        if isinstance(pinned, str) and pinned:
            binding[key] = pinned
    return binding


def collect_secondary_receipts(
    *,
    frozen_sha: str,
    listed: Sequence[Mapping[str, Any]],
    fetch: Download,
    run_metadata: RunMetadata | None = None,
) -> list[dict[str, Any]]:
    """Collect authenticated secondary-row receipts bound to frozen_sha (#2102)."""
    if not matrix.SHA.fullmatch(frozen_sha):
        return []
    prefix = f"{SECONDARY_PREFIX}{frozen_sha}-"
    results: list[dict[str, Any]] = []
    for artifact in listed:
        name = artifact.get("name")
        if not isinstance(name, str) or not name.startswith(prefix):
            continue
        url = artifact.get("archive_download_url")
        claimed = artifact.get("digest")
        if not isinstance(url, str) or artifact.get("expired") is True:
            continue
        if not _trusted_producer(
            artifact, is_receipt=True, run_metadata=run_metadata, allow_failure=True
        ):
            continue
        try:
            payload = fetch(url)
        except (urllib.error.URLError, OSError, TimeoutError):
            continue
        if len(payload) > MAX_DOWNLOAD_BYTES or not verify_digest(payload, claimed):
            continue
        docs = documents(payload, yaml_suffix=False)
        for doc in docs:
            if doc.get("sha") == frozen_sha:
                results.append(doc)
    latest_by_row: dict[str, dict[str, Any]] = {}
    for doc in results:
        key = str(doc.get("id") or doc.get("platform") or "unknown")
        if key not in latest_by_row:
            latest_by_row[key] = doc
        else:
            prev_ts = str(latest_by_row[key].get("completed_at") or "")
            curr_ts = str(doc.get("completed_at") or "")
            if curr_ts >= prev_ts:
                latest_by_row[key] = doc
    return list(latest_by_row.values())
