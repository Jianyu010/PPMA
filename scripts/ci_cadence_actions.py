"""Read-only, fail-closed GitHub Actions evidence for #1284.

Only call this with an authenticated GitHub REST client, never with artifact-supplied
metadata. No tags, release decisions, or network access are performed at import.
"""

from __future__ import annotations

import hashlib
import io
import ntpath
import re
import struct
import zipfile
from collections.abc import Mapping
from typing import Any, cast

from scripts.ci_cadence import Decision, nightly

try:
    import lzma
except ImportError:  # CPython may be built without the optional _lzma extension.
    _LZMA_ERRORS: tuple[type[Exception], ...] = ()
else:
    _LZMA_ERRORS = (lzma.LZMAError,)

try:
    import zlib
except ImportError:  # Stored ZIP members remain readable without _zlib.
    _ZLIB_ERRORS: tuple[type[Exception], ...] = ()
else:
    _ZLIB_ERRORS = (zlib.error,)

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})\Z")
_NIGHTLY_PATH = ".github/workflows/nightly.yml"
# The Actions API reports a job's *display* name, so these must equal nightly.yml's job names
# rather than its job keys. #1708 renamed `live` to "Live model (synthetic inputs, real engine)"
# and left the audit reading a job that no longer existed: every later Nightly was BLOCKED as
# "missing or duplicate live job", so `latest_proven_nightly` froze and the Weekly lane kept
# running an old candidate. tests/ci/test_ci_cadence_actions.py re-reads that workflow now.
_REQUIRED_JOBS = {
    "check": "check / check",
    "soak": "soak",
    "live": "Live model (synthetic inputs, real engine)",
}
_PROOF_STEPS = {"soak": "Soak night (make soak)", "live": "Live tests (make live)"}
_MAX_ZIP = 32 * 1024 * 1024
_MAX_UNCOMPRESSED = 64 * 1024 * 1024
_ZIP_READ_ERRORS: tuple[type[BaseException], ...] = (
    KeyError,
    ValueError,
    TypeError,
    OSError,
    EOFError,
    NotImplementedError,
    RuntimeError,
    OverflowError,
    struct.error,
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    *_ZLIB_ERRORS,
    *_LZMA_ERRORS,
)


def _positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def _completed_nightly_identity(run: Any, *, run_id: int, attempt: int, sha: str) -> bool:
    """Check every identity field again after a race-prone evidence read."""
    return (
        isinstance(run, Mapping)
        and _positive_int(run.get("id"))
        and run["id"] == run_id
        and _positive_int(run.get("run_attempt"))
        and run["run_attempt"] == attempt
        and run.get("head_sha") == sha
        and run.get("head_branch") == "main"
        and run.get("path") == _NIGHTLY_PATH
        and run.get("event") in ("schedule", "workflow_dispatch")
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
    )


def _job_state(job: Mapping[str, Any], proof_step: str | None) -> str:
    """A job's green conclusion is insufficient if the real proof step was skipped."""
    if job.get("status") != "completed":
        return "pending"
    if job.get("conclusion") in ("failure", "cancelled"):
        return str(job["conclusion"])
    if job.get("conclusion") != "success":
        return "skipped"
    if proof_step is None:
        return "success"
    steps = job.get("steps")
    if not isinstance(steps, list):
        return "pending"
    matches = [
        step for step in steps if isinstance(step, Mapping) and step.get("name") == proof_step
    ]
    if len(matches) != 1:
        return "pending"
    step = matches[0]
    if step.get("status") != "completed":
        return "pending"
    conclusion = step.get("conclusion")
    return str(conclusion) if conclusion in ("success", "failure", "cancelled") else "skipped"


def nightly_from_actions(gh: Any, *, run_id: int, sha: str, attempt: int | None = None) -> Decision:
    """Authenticate run/attempt/job identities through the Actions API (no tag writes)."""
    if not _positive_int(run_id) or not isinstance(sha, str) or not _SHA.fullmatch(sha):
        return Decision("BLOCKED", "invalid requested run ID or full SHA")
    # A caller that already authenticated an attempt must not accept a rerun.
    expected = attempt
    if expected is not None and (type(expected) is not int or expected <= 0):
        return Decision("BLOCKED", "invalid expected Actions attempt")
    try:
        run = gh.call("GET", f"/actions/runs/{run_id}")
        if not isinstance(run, Mapping) or not _positive_int(run.get("id")) or run["id"] != run_id:
            return Decision("BLOCKED", "run API identity mismatch", sha)
        if (
            run.get("path") != _NIGHTLY_PATH
            or run.get("head_branch") != "main"
            or run.get("event") not in ("schedule", "workflow_dispatch")
        ):
            return Decision("BLOCKED", "not the main Nightly workflow", sha)
        if run.get("head_sha") != sha:
            return Decision("STALE", "Nightly SHA differs from requested SHA", sha)
        attempt = run.get("run_attempt")
        if not _positive_int(attempt):
            return Decision("BLOCKED", "invalid Actions attempt", sha)
        if expected is not None and attempt != expected:
            return Decision("BLOCKED", "Nightly attempt differs from the proven attempt", sha)
        if run.get("status") != "completed":
            return Decision("BLOCKED", "Nightly still pending", sha)
        if run.get("conclusion") != "success":
            state = "FAIL" if run.get("conclusion") in ("failure", "cancelled") else "BLOCKED"
            return Decision(state, "Nightly workflow not successful", sha)
        # SHA...main is ahead or identical only when the proved SHA is on main's ancestry.
        ancestry = gh.call("GET", f"/compare/{sha}...main?per_page=1")
        if not isinstance(ancestry, Mapping) or ancestry.get("status") not in (
            "ahead",
            "identical",
        ):
            return Decision("STALE", "Nightly SHA is no longer on main's ancestry", sha)
        jobs = gh.pages(f"/actions/runs/{run_id}/attempts/{attempt}/jobs", key="jobs", limit=100)
        if not isinstance(jobs, list) or len(jobs) > 10000:
            return Decision("BLOCKED", "invalid or incomplete job list", sha)
        states: dict[str, str] = {}
        for key, job_name in _REQUIRED_JOBS.items():
            matching = [j for j in jobs if isinstance(j, Mapping) and j.get("name") == job_name]
            if len(matching) != 1:
                return Decision("BLOCKED", f"missing or duplicate {key} job", sha)
            job = matching[0]
            if job.get("run_id") != run_id or job.get("run_attempt") != attempt:
                return Decision("BLOCKED", "job belongs to another run/attempt", sha)
            states[key] = _job_state(job, _PROOF_STEPS.get(key))
        # A concurrent rerun invalidates earlier green proof, even mid-collection.
        latest = gh.call("GET", f"/actions/runs/{run_id}")
        if not _completed_nightly_identity(
            latest, run_id=run_id, attempt=cast(int, attempt), sha=sha
        ):
            return Decision("BLOCKED", "Nightly rerun or identity changed during collection", sha)
        receipt = {
            "sha": sha,
            "verified": True,
            "run_id": run_id,
            "attempt": attempt,
            "completed_at": run.get("updated_at"),
            "source_branch": "main",
            "main_ancestor": True,
            "steps": states,
        }
        return nightly(receipt, sha=sha)
    except (KeyError, ValueError, TypeError, OSError) as exc:
        return Decision("BLOCKED", f"Actions API evidence unavailable ({type(exc).__name__})", sha)


def artifact_from_actions(
    gh: Any, *, run_id: int, attempt: int, sha: str, name: str, archive: bytes
) -> Decision:
    """Verify an API-listed artifact against its actual downloaded ZIP bytes.

    The caller must download the ZIP through the authenticated Actions artifact API;
    untrusted input cannot assert an artifact's metadata or verified flag.
    """
    if (
        not _positive_int(run_id)
        or not _positive_int(attempt)
        or not isinstance(sha, str)
        or not _SHA.fullmatch(sha)
        or not isinstance(name, str)
        or name not in (f"soak-{run_id}-{attempt}", f"live-{run_id}-{attempt}")
        or not isinstance(archive, bytes)
        or len(archive) > _MAX_ZIP
    ):
        return Decision("BLOCKED", "invalid artifact request or oversized archive", sha)
    try:
        run = gh.call("GET", f"/actions/runs/{run_id}")
        if not _completed_nightly_identity(run, run_id=run_id, attempt=attempt, sha=sha):
            return Decision("BLOCKED", "artifact does not match latest completed Nightly", sha)
        artifacts = gh.pages(f"/actions/runs/{run_id}/artifacts", key="artifacts", limit=100)
        if not isinstance(artifacts, list):
            return Decision("BLOCKED", "artifact listing incomplete", sha)
        matches = [a for a in artifacts if isinstance(a, Mapping) and a.get("name") == name]
        if len(matches) != 1:
            return Decision("BLOCKED", "missing or ambiguous artifact", sha)
        item = matches[0]
        source = item.get("workflow_run")
        if (
            item.get("expired") is not False
            or not _positive_int(item.get("id"))
            or not isinstance(source, Mapping)
            or source.get("id") != run_id
            or source.get("head_sha") != sha
            or source.get("head_branch") != "main"
        ):
            return Decision("BLOCKED", "artifact provenance missing or stale", sha)
        match = _DIGEST.fullmatch(str(item.get("digest") or ""))
        if match is None or hashlib.sha256(archive).hexdigest() != match.group(1):
            return Decision("BLOCKED", "downloaded artifact SHA-256 mismatch", sha)
        with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
            infos = zipped.infolist()
            total = sum(info.file_size for info in infos)
            if not infos or len(infos) > 1024 or total == 0 or total > _MAX_UNCOMPRESSED:
                return Decision("BLOCKED", "empty or oversized artifact content", sha)
            seen: set[str] = set()
            for info in infos:
                # ZIP member names are untrusted, including when the archive hash is valid.
                # Reject Windows drive/UNC/ADS names and ambiguous normalized paths before
                # any downstream consumer can attempt to extract these bytes.
                name = info.filename.replace("\\", "/")
                parts = name.split("/")
                canonical = name.casefold()
                if (
                    info.is_dir()
                    or info.flag_bits & 1
                    or info.external_attr >> 16 & 0o170000 == 0o120000
                    or name.startswith("/")
                    or ntpath.splitdrive(name)[0]
                    or ":" in name
                    or canonical in seen
                    or any(
                        part in ("", ".", "..")
                        or part.endswith((".", " "))
                        or any(ord(char) < 32 for char in part)
                        for part in parts
                    )
                ):
                    return Decision("BLOCKED", "unsafe or ambiguous artifact member", sha)
                seen.add(canonical)
                with zipped.open(info) as stream:
                    if len(stream.read(_MAX_UNCOMPRESSED + 1)) != info.file_size:
                        return Decision("BLOCKED", "artifact member truncated", sha)
        latest = gh.call("GET", f"/actions/runs/{run_id}")
        if not _completed_nightly_identity(latest, run_id=run_id, attempt=attempt, sha=sha):
            return Decision("BLOCKED", "Nightly identity changed during artifact proof", sha)
        return Decision(
            "PASS",
            "authenticated Actions artifact ZIP bytes verified",
            sha,
            manifest_digest=match.group(1),
        )
    except Exception as exc:
        # A dynamically built exception tuple is not valid mypy except syntax.
        # Propagate unrelated programmer errors; only expected decoder/API errors block.
        if not isinstance(exc, _ZIP_READ_ERRORS):
            raise
        return Decision("BLOCKED", f"artifact verification unavailable ({type(exc).__name__})", sha)
