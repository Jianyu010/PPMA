"""Read-only, redacted Nightly provenance audit for the future Weekly lane (#1284).

This deliberately cannot create tags, select a stable-release candidate, or approve a
release. A PASS here concerns Nightly evidence only, never Weekly or Biweekly.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from scripts.ci_cadence_actions import (
    _completed_nightly_identity,
    artifact_from_actions,
    nightly_from_actions,
)
from scripts.ci_gate import API, GitHub

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_MAX_ARCHIVE = 32 * 1024 * 1024
_MAX_RUNS = 20


class _PrivateRedirect(urllib.request.HTTPRedirectHandler):
    """A signed artifact redirect must not receive the GitHub bearer token."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if urllib.parse.urlsplit(resolved).scheme != "https":
            raise ValueError("insecure artifact redirect")
        result = super().redirect_request(req, fp, code, msg, headers, resolved)
        if result is not None:
            result.remove_header("Authorization")
        return result


def download_artifact(repo: str, token: str, artifact_id: int) -> bytes:
    """Read bounded ZIP bytes from GitHub; strip credentials on signed redirects."""
    if type(artifact_id) is not int or artifact_id <= 0:
        raise ValueError("invalid artifact ID")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("invalid repository")
    url = f"{API}/repos/{repo}/actions/artifacts/{artifact_id}/zip"
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError("insecure API URL")
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    opener = urllib.request.build_opener(_PrivateRedirect())
    with opener.open(request, timeout=45) as response:
        data: bytes = response.read(_MAX_ARCHIVE + 1)
    if not data or len(data) > _MAX_ARCHIVE:
        raise ValueError("empty or oversized artifact")
    return data


def audit(gh: Any, download: Callable[[int], bytes]) -> dict[str, Any]:
    """Inspect bounded recent runs; never infer Weekly proof from Nightly success."""
    result: dict[str, Any] = {
        "schema_version": 1,
        "mode": "read-only; release policy not approved",
        "latest_observed": {"state": "BLOCKED", "reason": "no run observed"},
        "latest_proven_nightly": {
            "state": "BLOCKED",
            "reason": "no Nightly with complete authenticated proof in search window",
        },
        "weekly_checkpoint": {"state": "BLOCKED", "reason": "full Weekly lane not run"},
        "biweekly_candidate": {"state": "BLOCKED", "reason": "owner policy not approved"},
        "stable_release": {"state": "BLOCKED", "reason": "no release authorization"},
    }
    try:
        items = gh.pages(
            "/actions/workflows/nightly.yml/runs?branch=main",
            key="workflow_runs",
            limit=1,
        )
        if not isinstance(items, list):
            raise ValueError("invalid Nightly listing")
        # Preserve listing positions: silently filtering a malformed newest
        # record would make an older green run appear to be the latest one.
        runs = items[:_MAX_RUNS]
        if not runs:
            return result
        for index, run in enumerate(runs):
            if not isinstance(run, Mapping):
                if index == 0:
                    result["latest_observed"] = {
                        "state": "BLOCKED",
                        "reason": "invalid newest Nightly run record",
                    }
                continue
            run_id, sha, attempt = run.get("id"), run.get("head_sha"), run.get("run_attempt")
            if (
                type(run_id) is not int
                or run_id <= 0
                or not isinstance(sha, str)
                or not _SHA.fullmatch(sha)
                or type(attempt) is not int
                or attempt <= 0
            ):
                if index == 0:
                    result["latest_observed"] = {
                        "state": "BLOCKED",
                        "reason": "invalid run identity",
                    }
                continue
            if index == 0:
                result["latest_observed"] = {
                    "state": "BLOCKED",
                    "reason": "Nightly proof collection incomplete",
                    "run_id": run_id,
                    "attempt": attempt,
                    "sha": sha,
                }
            try:
                night = nightly_from_actions(gh, run_id=run_id, sha=sha)
                if index == 0:
                    # A green job receipt is not yet a green observation: both
                    # ZIPs and the final attempt must still be authenticated.
                    result["latest_observed"] = {
                        "state": "BLOCKED" if night.state == "PASS" else night.state,
                        "reason": (
                            "Nightly artifact proof incomplete"
                            if night.state == "PASS"
                            else night.reason
                        ),
                        "run_id": run_id,
                        "attempt": attempt,
                        "sha": sha,
                    }
                if night.state != "PASS":
                    continue
                artifacts = gh.pages(f"/actions/runs/{run_id}/artifacts", key="artifacts", limit=2)
                if not isinstance(artifacts, list):
                    raise ValueError("invalid artifact listing")
                digests: dict[str, str] = {}
                for kind in ("soak", "live"):
                    wanted = f"{kind}-{run_id}-{attempt}"
                    matches = [
                        item
                        for item in artifacts
                        if isinstance(item, Mapping)
                        and item.get("name") == wanted
                        and item.get("expired") is False
                    ]
                    if len(matches) != 1:
                        break
                    artifact_id = matches[0].get("id")
                    if type(artifact_id) is not int or artifact_id <= 0:
                        break
                    blob = download(artifact_id)
                    proof = artifact_from_actions(
                        gh,
                        run_id=run_id,
                        attempt=attempt,
                        sha=sha,
                        name=wanted,
                        archive=blob,
                    )
                    if proof.state != "PASS" or proof.manifest_digest is None:
                        break
                    digests[kind] = proof.manifest_digest
                if len(digests) != 2:
                    if index == 0:
                        result["latest_observed"]["reason"] = (
                            "Nightly artifacts missing, expired or invalid"
                        )
                    continue
                # A concurrent rerun must not leave an old successful attempt as latest.
                refreshed = gh.call("GET", f"/actions/runs/{run_id}")
                if not _completed_nightly_identity(
                    refreshed, run_id=run_id, attempt=attempt, sha=sha
                ):
                    if index == 0:
                        result["latest_observed"]["reason"] = (
                            "Nightly rerun or state changed during artifact verification"
                        )
                    continue
                if index == 0:
                    result["latest_observed"]["state"] = "PASS"
                    result["latest_observed"]["reason"] = (
                        "complete authenticated Nightly and artifact proof"
                    )
                result["latest_proven_nightly"] = {
                    "state": "PASS",
                    "sha": sha,
                    "run_id": run_id,
                    "attempt": attempt,
                    "artifact_sha256": digests,
                }
                break
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                RuntimeError,
                http.client.HTTPException,
                zipfile.BadZipFile,
                zipfile.LargeZipFile,
                EOFError,
                NotImplementedError,
                OverflowError,
            ) as exc:
                if index == 0:
                    result["latest_observed"]["state"] = "BLOCKED"
                    result["latest_observed"]["reason"] = (
                        f"Nightly proof collection unavailable ({type(exc).__name__})"
                    )
                continue
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        http.client.HTTPException,
    ) as exc:
        result["latest_proven_nightly"] = {
            "state": "BLOCKED",
            "reason": f"authenticated audit unavailable ({type(exc).__name__})",
        }
    return result


# One line per promotion stage; each names its own evidence, so the summary cannot claim a
# checkpoint or candidate the report does not carry (#1284 item 7).
STAGE_LABELS = {
    "weekly_checkpoint": "Weekly rollback checkpoint",
    "biweekly_candidate": "Tuesday candidate",
    "stable_release": "Friday stable release",
}
_TAG = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
_MAX_TEXT = 200


def _flat(value: Any, limit: int = _MAX_TEXT) -> str:
    """One bounded single-line value: reasons are our own text or an exception type, never raw."""
    return " ".join(str(value).split())[:limit]


def _stage(report: Mapping[str, Any], key: str) -> str:
    """Render one promotion stage from the report's own state, SHA/tag and reason."""
    label = STAGE_LABELS[key]
    stage = report.get(key)
    if not isinstance(stage, Mapping):
        return f"- {label}: BLOCKED (no evidence recorded)"
    line = f"- {label}: {_flat(stage.get('state') or 'BLOCKED', 32)}"
    details = []
    sha = stage.get("sha")
    if isinstance(sha, str) and _SHA.fullmatch(sha):
        details.append(f"sha {sha}")
    tag = stage.get("tag")
    if isinstance(tag, str) and _TAG.fullmatch(tag):
        details.append(f"tag {tag}")
    if details:
        line += " (" + ", ".join(details) + ")"
    if str(stage.get("reason") or "").strip():
        line += f" — {_flat(stage['reason'])}"
    return line


def summary(report: Mapping[str, Any]) -> str:
    """Deterministic Markdown from fixed-field values; no prompts or credentials."""
    latest = report["latest_observed"]
    night = report["latest_proven_nightly"]
    lines = [
        "## Cadence evidence (report-only; #1284)",
        "",
        "This audit does not execute the full Weekly suite or authorize release tags.",
        "",
        f"- Latest observed Nightly: {latest['state']}",
        f"- Latest proven Nightly: {night['state']}",
    ]
    observed_run = (latest.get("run_id"), latest.get("attempt"))
    if all(type(part) is int for part in observed_run):
        lines.append(f"- Latest observed run / attempt: {observed_run[0]} / {observed_run[1]}")
    if latest["state"] != "PASS":
        lines.append(f"- Latest observed reason: {_flat(latest['reason'])}")
    if night["state"] != "PASS":
        lines.append(f"- Latest proven reason: {_flat(night['reason'])}")
    if night["state"] == "PASS":
        lines += [
            f"- SHA: {night['sha']}",
            f"- Run / attempt: {night['run_id']} / {night['attempt']}",
            f"- Soak artifact SHA-256: {night['artifact_sha256']['soak']}",
            f"- Live artifact SHA-256: {night['artifact_sha256']['live']}",
        ]
    lines += [_stage(report, key) for key in STAGE_LABELS]
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    """Write a redacted JSON artifact and job summary; no release side effects."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GITHUB_TOKEN"]
    report = audit(
        GitHub(repo, token),
        lambda artifact_id: download_artifact(repo, token, artifact_id),
    )
    destination = Path(args.output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(summary(report))
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(summary(report))
    return 0 if report["latest_proven_nightly"]["state"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
