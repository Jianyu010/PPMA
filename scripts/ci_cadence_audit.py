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

from scripts.ci_cadence_actions import artifact_from_actions, nightly_from_actions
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
                if (
                    not isinstance(refreshed, Mapping)
                    or refreshed.get("run_attempt") != attempt
                    or refreshed.get("status") != "completed"
                    or refreshed.get("conclusion") != "success"
                    or refreshed.get("head_sha") != sha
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
    if latest["state"] != "PASS":
        lines.append(f"- Latest observed reason: {latest['reason']}")
    if night["state"] != "PASS":
        lines.append(f"- Latest proven reason: {night['reason']}")
    if night["state"] == "PASS":
        lines += [
            f"- SHA: {night['sha']}",
            f"- Run / attempt: {night['run_id']} / {night['attempt']}",
            f"- Soak artifact SHA-256: {night['artifact_sha256']['soak']}",
            f"- Live artifact SHA-256: {night['artifact_sha256']['live']}",
        ]
    lines += [
        "- Weekly rollback checkpoint: BLOCKED (no full Weekly suite evidence)",
        "- Tuesday candidate: BLOCKED (#1283 owner policy pending)",
        "- Friday stable release: NOT AUTHORIZED (existing #527 untouched)",
        "",
    ]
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
