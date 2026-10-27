"""Reconcile trusted E2E evidence into an idempotent Issue summary (#988).

This coordinator runs trusted code from ``main``.  It reads Stage-B artifacts, validates their
binding and digests, asks Stage A to classify acceptance, and may create or update exactly one
bot-authored comment.  It never closes an Issue or changes labels, milestones, assignees, Issue
text, pull requests, statuses, or checks.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import lzma
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any, Protocol, cast

from scripts.ci_api import Api, ApiError
from scripts.ci_e2e_closure import (
    ASSERTION,
    MAX_PAGES,
    PER_PAGE,
    PullLink,
    Result,
    State,
    _merged_at,
    analyze,
    collect,
    pr_links,
)

MARKER = "<!-- ppma-e2e-closure:v1 -->"
BOT_LOGIN = "github-actions[bot]"
EVIDENCE_SCHEMA = "ppma-e2e-evidence-v1"
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
ARTIFACT = re.compile(
    r"e2e-evidence-(?P<issue>[1-9][0-9]*)-(?P<route>[a-z-]+)-(?P<run>[1-9][0-9]*)-(?P<attempt>[1-9][0-9]*)\Z"
)
RUN_TITLE = re.compile(r"E2E #(?P<issue>[1-9][0-9]*) (?P<route>[a-z-]+)\Z")
ROUTES = {
    "offline-check": "offline",
    "synthetic-soak": "soak",
    "live-suite": "live",
    "health-live-smoke": "health-live-smoke",
    "windows-native": "windows-native",
    "gui-windows": "gui",
}
RESULTS = {"PASS", "FAIL", "BLOCKED", "NOT_RUN", "SKIPPED", "STALE"}
ALLOWED_FILES = {"receipt.json", "redacted.log", "soak-report.redacted.json"}
MAX_RUNS = 100
MAX_ARTIFACT_BYTES = 2_000_000
MAX_UNPACKED_BYTES = 1_000_000
PROTECTED_LABELS = {"ready", "pr/ready", "pr/hold", "agent/human-only", "blocker"}


class Writer(Protocol):
    def write(self, method: str, path: str, body: dict[str, Any]) -> Any: ...


@dataclass(frozen=True)
class Evidence:
    issue: int
    route: str
    result: str
    tested_sha: str
    fingerprint: str
    workflow_url: str
    runner: str
    assertions: tuple[str, ...]
    run_id: int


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
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _bounded_read(response: Any) -> bytes:
    raw = cast(bytes, response.read(MAX_ARTIFACT_BYTES + 1))
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError("artifact archive exceeds the compressed size bound")
    return raw


def _download_artifact(api: Api, artifact_id: int) -> bytes:
    """Follow GitHub's signed redirect without forwarding its bearer token."""
    url = f"{api.base}/repos/{api.repo}/actions/artifacts/{artifact_id}/zip"
    request = urllib.request.Request(url)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("Authorization", f"Bearer {api.token}")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=30) as response:
            return _bounded_read(response)
    except urllib.error.HTTPError as exc:
        if exc.code not in {301, 302, 303, 307, 308}:
            raise ApiError(f"GET artifact {artifact_id}: HTTP {exc.code}", exc.code) from exc
        location = exc.headers.get("Location")
    parsed = urllib.parse.urlsplit(location or "")
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ApiError(f"GET artifact {artifact_id}: unsafe redirect")
    clean_request = urllib.request.Request(cast(str, location))
    clean_request.add_header("Accept", "application/zip")
    try:
        with urllib.request.urlopen(clean_request, timeout=30) as response:
            return _bounded_read(response)
    except urllib.error.HTTPError as exc:
        raise ApiError(f"GET artifact {artifact_id}: HTTP {exc.code}", exc.code) from exc


def _objects(value: Any, name: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError(f"{name} must be a list of objects")
    return cast(list[dict[str, Any]], value)


def _keyed_page(
    api: Api,
    path: str,
    key: str,
    *,
    pages: int = 1,
    allow_truncated: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    total: int | None = None
    for page in range(1, pages + 1):
        sep = "&" if "?" in path else "?"
        value = api.json(f"{path}{sep}per_page={PER_PAGE}&page={page}")
        if not isinstance(value, dict):
            raise ValueError(f"{path} is malformed")
        batch = _objects(value.get(key, []), key)
        raw_total = value.get("total_count")
        if type(raw_total) is int and raw_total >= 0:
            total = raw_total
        rows.extend(batch)
        if len(batch) < PER_PAGE or (total is not None and len(rows) >= total):
            return rows
    if not allow_truncated and total is not None and len(rows) < total:
        raise ValueError(f"{path} exceeds its safety bound")
    return rows


def _is_summary(row: dict[str, Any]) -> bool:
    user = row.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    return login == BOT_LOGIN and str(row.get("body") or "").startswith(MARKER)


def _comment_page(api: Api, number: int, *, pages: int = 10) -> list[dict[str, Any]]:
    """Read an Issue's comments up to a hard page bound.

    The whole window is scanned so a second coordinator summary anywhere inside it still fails
    closed; a window that is full but contains the single summary is accepted, so a long-lived
    tracker keeps reconciling, while a full window with no summary at all is a bound breach
    (#1081 F12).
    """
    rows: list[dict[str, Any]] = []
    found = False
    for page in range(1, pages + 1):
        value = api.json(f"/issues/{number}/comments?per_page={PER_PAGE}&page={page}")
        batch = _objects(value, "comments")
        rows.extend(batch)
        found = found or any(_is_summary(row) for row in batch)
        if len(batch) < PER_PAGE:
            return rows
    if found:
        return rows
    raise ValueError(f"Issue #{number} comments exceed the {pages * PER_PAGE}-comment scan bound")


def _unpack(raw: bytes) -> dict[str, bytes]:
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError("artifact archive exceeds the compressed size bound")
    files: dict[str, bytes] = {}
    try:
        archive = zipfile.ZipFile(BytesIO(raw))
        infos = archive.infolist()
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError("artifact is not a valid zip") from exc
    if len(infos) > len(ALLOWED_FILES):
        raise ValueError("artifact has too many entries")
    total = 0
    for info in infos:
        path = PurePosixPath(info.filename)
        if info.is_dir() or path.is_absolute() or len(path.parts) != 1 or ".." in path.parts:
            raise ValueError("artifact has an unsafe path")
        if info.filename not in ALLOWED_FILES or info.filename in files:
            raise ValueError("artifact has an unknown or duplicate file")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError("artifact contains a symbolic link")
        # The declared size is only a cheap pre-check: a forged central directory can understate
        # it, so the bytes actually produced are bounded too (#1081 F13).
        if info.file_size > MAX_UNPACKED_BYTES - total:
            raise ValueError("artifact exceeds the unpacked size bound")
        try:
            with archive.open(info) as handle:
                body = handle.read(MAX_UNPACKED_BYTES - total + 1)
        except (
            EOFError,
            NotImplementedError,
            OSError,
            RuntimeError,
            zipfile.BadZipFile,
            lzma.LZMAError,
            zlib.error,
        ) as exc:
            # A truncated, unsupported or corrupt compression stream is a bad artifact, not a
            # crash (#1081 F3).
            raise ValueError("artifact entry cannot be decompressed") from exc
        total += len(body)
        if total > MAX_UNPACKED_BYTES:
            raise ValueError("artifact exceeds the unpacked size bound")
        files[info.filename] = body
    if "receipt.json" not in files:
        raise ValueError("artifact has no receipt")
    return files


def _runner(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    fields = [value.get(name) for name in ("name", "os", "arch", "environment")]
    if not all(isinstance(item, str) and 0 < len(item) <= 80 for item in fields):
        return None
    labels = value.get("expected_labels")
    if labels != ["self-hosted", "ppma-gate"]:
        return None
    return "/".join(cast(list[str], fields))


def validate_artifact(
    raw: bytes, *, run: dict[str, Any], artifact: dict[str, Any], repo: str
) -> Evidence:
    files = _unpack(raw)
    try:
        value = json.loads(files["receipt.json"])
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("receipt is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("receipt is not an object")
    receipt = cast(dict[str, Any], value)
    match = ARTIFACT.fullmatch(str(artifact.get("name") or ""))
    if match is None or int(match.group("run")) != run.get("id"):
        raise ValueError("artifact name is not bound to its run")
    issue = receipt.get("issue")
    route = receipt.get("route")
    result = receipt.get("result")
    tested_sha = receipt.get("tested_sha")
    fingerprint = receipt.get("acceptance_fingerprint")
    source_digest = receipt.get("source_digest")
    if receipt.get("schema") != EVIDENCE_SCHEMA:
        raise ValueError("receipt schema is unsupported")
    if type(issue) is not int or issue <= 0 or issue != int(match.group("issue")):
        raise ValueError("receipt Issue binding is invalid")
    if not isinstance(route, str) or route not in ROUTES or route != match.group("route"):
        raise ValueError("receipt route binding is invalid")
    if not isinstance(result, str) or result not in RESULTS:
        raise ValueError("receipt result is invalid")
    # Standalone historical evidence used the run title to bind a single target. Nightly
    # can carry several Stage-B artifacts, so its exact trusted workflow name and real-night
    # title replace that title binding; the artifact name and receipt still bind Issue/route.
    nightly = run.get("name") == "Nightly" and run.get("display_title") == "Nightly"
    if not nightly:
        title = RUN_TITLE.fullmatch(str(run.get("display_title") or ""))
        if title is None:
            raise ValueError("workflow run title is not bound to a target")
        if int(title.group("issue")) != issue or title.group("route") != route:
            raise ValueError("workflow run title has a different target")
    if not isinstance(tested_sha, str) or SHA.fullmatch(tested_sha) is None:
        raise ValueError("receipt commit binding is invalid")
    if not isinstance(fingerprint, str) or DIGEST.fullmatch(fingerprint) is None:
        raise ValueError("receipt acceptance fingerprint is invalid")
    if not isinstance(source_digest, str) or DIGEST.fullmatch(source_digest) is None:
        raise ValueError("receipt source digest is invalid")
    run_id = run.get("id")
    workflow_url = str(receipt.get("workflow_url") or "")
    expected_url = f"https://github.com/{repo}/actions/runs/{run_id}"
    if workflow_url != expected_url or run.get("html_url") != expected_url:
        raise ValueError("receipt workflow binding is invalid")
    valid_event = (
        run.get("event") in {"schedule", "workflow_dispatch"}
        if nightly
        else run.get("event") == "workflow_dispatch"
    )
    if (
        not valid_event
        or run.get("head_branch") != "main"
        or run.get("head_sha") != tested_sha
        or run.get("status") != "completed"
    ):
        raise ValueError("workflow run is not completed trusted-main evidence")
    if result == "PASS" and run.get("conclusion") != "success":
        raise ValueError("PASS receipt came from a non-successful run")
    runner = _runner(receipt.get("runner"))
    if runner is None:
        raise ValueError("receipt runner is invalid")
    assertions_raw = receipt.get("assertions")
    if not isinstance(assertions_raw, list):
        raise ValueError("receipt assertions are invalid")
    assertions: list[str] = []
    for row in assertions_raw:
        if not isinstance(row, dict) or row.get("passed") is not True:
            if result == "PASS":
                raise ValueError("PASS receipt contains a non-passing assertion")
            continue
        identifier = row.get("id")
        if not isinstance(identifier, str) or ASSERTION.fullmatch(identifier) is None:
            raise ValueError("receipt assertion ID is invalid")
        assertions.append(identifier)
    if result == "PASS" and not assertions:
        raise ValueError("PASS receipt has no passing assertions")
    if len(assertions) != len(set(assertions)):
        raise ValueError("receipt contains duplicate assertion IDs")
    if receipt.get("check_digest") != _digest(_canonical(assertions_raw)):
        raise ValueError("receipt assertion digest does not match")
    budget = receipt.get("budget")
    if not isinstance(budget, dict):
        raise ValueError("receipt budget is invalid")
    max_calls = budget.get("max_calls")
    timeout = budget.get("timeout_seconds")
    expected_calls = 0 if route != "synthetic-soak" else max_calls
    if (
        type(max_calls) is not int
        or not 0 <= max_calls <= 60
        or expected_calls != max_calls
        or (route == "synthetic-soak" and max_calls < 1)
        or type(timeout) is not int
        or not 60 <= timeout <= 10_800
        or budget.get("retries") != 0
    ):
        raise ValueError("receipt exceeds or misstates the execution budget")
    reason = receipt.get("reason")
    if not isinstance(reason, str) or not reason or len(reason) > 1000:
        raise ValueError("receipt reason is invalid")
    artifact_files = receipt.get("artifact_files")
    if not isinstance(artifact_files, dict):
        raise ValueError("receipt artifact file map is invalid")
    expected_files = {name: _digest(body) for name, body in files.items() if name != "receipt.json"}
    if artifact_files != expected_files:
        raise ValueError("artifact file digests do not match")
    if receipt.get("artifact_digest") != _digest(_canonical(artifact_files)):
        raise ValueError("receipt artifact digest does not match")
    if receipt.get("issue_acceptance_verified") is not False:
        raise ValueError("executor improperly claims Issue acceptance")
    attempt = run.get("run_attempt")
    if type(attempt) is int and attempt != int(match.group("attempt")):
        raise ValueError("artifact name has the wrong run attempt")
    return Evidence(
        issue=issue,
        route=ROUTES[route],
        result=result,
        tested_sha=tested_sha,
        fingerprint=fingerprint,
        workflow_url=workflow_url,
        runner=runner,
        assertions=tuple(assertions),
        run_id=cast(int, run_id),
    )


def _artifact_attempt(artifact: dict[str, Any]) -> int:
    match = ARTIFACT.fullmatch(str(artifact.get("name") or ""))
    return int(match.group("attempt")) if match is not None else 0


def collect_evidence(
    api: Api,
    repo: str,
    *,
    wanted: set[tuple[int, str]] | None = None,
    include_nightly: bool = False,
) -> tuple[dict[tuple[int, str], Evidence], dict[tuple[int, str], str]]:
    """Read the newest artifact per Issue/route; never fall back past a malformed newer run.

    ``wanted`` narrows the scan to the Issue/route pairs that are actually required: runs for
    other targets are skipped and the scan stops once every wanted pair has been considered
    (#1081 F9). Problems are keyed by (Issue, route) so one route's failure cannot mask or
    block another's (#1081 F1).
    """
    # Production reads only trusted Nightly runs; legacy standalone manual evidence is
    # deliberately not a fallback once the Nightly-only policy goes live.
    path = (
        "/actions/workflows/nightly.yml/runs?status=completed"
        if include_nightly
        else "/actions/workflows/e2e-evidence.yml/runs?event=workflow_dispatch&status=completed"
    )
    runs = _keyed_page(
        api, path, "workflow_runs", pages=3 if include_nightly else 1, allow_truncated=True
    )
    runs.sort(
        key=lambda row: (str(row.get("created_at") or ""), int(row.get("id") or 0)),
        reverse=True,
    )
    selected: dict[tuple[int, str], Evidence] = {}
    problems: dict[tuple[int, str], str] = {}
    considered: set[tuple[int, str]] = set()
    for run in runs[:MAX_RUNS]:
        run_id = run.get("id")
        if type(run_id) is not int or run_id <= 0:
            continue
        title = RUN_TITLE.fullmatch(str(run.get("display_title") or ""))
        title_key: tuple[int, str] | None = None
        if title is not None:
            title_key = (int(title.group("issue")), ROUTES.get(title.group("route"), ""))
            if wanted is not None and title_key[1] and title_key not in wanted:
                continue
        try:
            artifacts = _keyed_page(api, f"/actions/runs/{run_id}/artifacts", "artifacts")
        except (ApiError, KeyError, OSError, TypeError, ValueError) as exc:
            # An unreadable run listing is a problem for that run's target, never a reason to
            # abandon the sweep (#1081 F3).
            if title_key is not None and title_key[1]:
                considered.add(title_key)
                problems[title_key] = f"{title_key[1]}: newest evidence run is unreadable ({exc})"
            continue
        # A re-run leaves an artifact per attempt beside the newest one; the newest attempt is
        # the evidence, whatever order the API lists them in (#1081 F2).
        artifacts.sort(
            key=lambda row: (
                _artifact_attempt(row),
                str(row.get("created_at") or ""),
                int(row["id"]) if type(row.get("id")) is int else 0,
            ),
            reverse=True,
        )
        for artifact in artifacts:
            match = ARTIFACT.fullmatch(str(artifact.get("name") or ""))
            if match is None:
                continue
            key = (int(match.group("issue")), ROUTES.get(match.group("route"), ""))
            if not key[1] or key in considered:
                continue
            if wanted is not None and key not in wanted:
                continue
            considered.add(key)
            artifact_id = artifact.get("id")
            if type(artifact_id) is not int or artifact_id <= 0 or artifact.get("expired") is True:
                problems[key] = f"{key[1]}: newest evidence artifact is unavailable"
                continue
            try:
                raw = _download_artifact(api, artifact_id)
                evidence = validate_artifact(raw, run=run, artifact=artifact, repo=repo)
            except (
                ApiError,
                EOFError,
                NotImplementedError,
                OSError,
                TypeError,
                ValueError,
                http.client.HTTPException,
                lzma.LZMAError,
                zipfile.BadZipFile,
                zlib.error,
            ) as exc:
                # A truncated signed-URL download raises http.client.IncompleteRead, which is
                # an HTTPException rather than an OSError (#1081 F11).
                problems[key] = f"{key[1]}: newest evidence artifact is invalid ({exc})"
                continue
            selected[key] = evidence
        if title_key is not None and title_key[1] and title_key not in considered:
            considered.add(title_key)
            problems[title_key] = f"{title_key[1]}: newest evidence run produced no artifact"
        if wanted is not None and wanted <= considered:
            break
    return selected, problems


def _latest_closing_sha(snapshot: dict[str, Any], result: Result) -> str | None:
    pulls = {
        row.get("number"): row
        for row in _objects(snapshot.get("pulls"), "pulls")
        if type(row.get("number")) is int
    }
    candidates: list[tuple[str, int, PullLink]] = []
    for link in result.linked_pulls:
        row = pulls.get(link.number)
        if link.relation == "closing" and link.merged and row and _merged_at(row) is not None:
            candidates.append((str(row.get("merged_at") or ""), link.number, link))
    return max(candidates)[2].sha if candidates else None


def verified_receipts(
    snapshot: dict[str, Any],
    inventory: list[Result],
    evidence: dict[tuple[int, str], Evidence],
    trusted_sha: str,
) -> list[dict[str, Any]]:
    by_issue = {result.number: result for result in inventory}
    rows: list[dict[str, Any]] = []
    for item in evidence.values():
        result = by_issue.get(item.issue)
        if result is None:
            continue
        acceptance_sha = _latest_closing_sha(snapshot, result) or item.tested_sha
        rows.append(
            {
                "trusted": True,
                "issue": item.issue,
                "route": item.route,
                "result": item.result if item.tested_sha == trusted_sha else "STALE",
                "sha": acceptance_sha,
                "fingerprint": item.fingerprint,
                "workflow_url": item.workflow_url,
                "runner": item.runner,
                "assertions": list(item.assertions),
            }
        )
    return rows


def _label_names(issue: dict[str, Any]) -> set[str]:
    labels = issue.get("labels")
    if not isinstance(labels, list):
        return set()
    return {
        str(item.get("name"))
        for item in labels
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }


def render_summary(
    result: Result,
    *,
    issue: dict[str, Any],
    evidence: dict[tuple[int, str], Evidence],
    trusted_sha: str,
    problem: str | None = None,
) -> str:
    labels = _label_names(issue)
    human_gate = "agent/human-only" in labels
    recommend = result.state == State.VERIFIED_PASSED and not human_gate and problem is None
    state = State.BLOCKED if problem else result.state
    lines = [
        MARKER,
        "## E2E closure coordination",
        "",
        f"**State:** `{state}`  ",
        "**Recommendation:** "
        + ("ready for maintainer closure" if recommend else "keep open")
        + " — this workflow never closes Issues.",
        "",
        f"Acceptance fingerprint: `{result.fingerprint}`",
        "",
        "| Required route | Newest validated evidence |",
        "|---|---|",
    ]
    for route in result.routes:
        item = evidence.get((result.number, route))
        if item is None:
            detail = "none"
        else:
            current = item.tested_sha == trusted_sha and item.fingerprint == result.fingerprint
            shown = item.result if current else f"STALE (recorded {item.result})"
            detail = f"[{shown}]({item.workflow_url}) at `{item.tested_sha[:12]}`"
        lines.append(f"| `{route}` | {detail} |")
    blockers = ([problem] if problem else []) + list(result.reasons)
    if human_gate:
        blockers.append("agent/human-only requires an explicit human decision")
    lines.extend(["", "**Why / next step**"])
    lines.extend(f"- {reason}" for reason in blockers[:6])
    protected = sorted(labels & PROTECTED_LABELS)
    if protected:
        lines.extend(
            ["", "Protected labels observed and left unchanged: " + ", ".join(protected) + "."]
        )
    lines.extend(
        [
            "",
            "This comment is idempotently updated from trusted-main code. It does not alter "
            "labels, PR gates, or Issue state.",
        ]
    )
    return "\n".join(lines) + "\n"


def upsert_comment(api: Api, writer: Writer, number: int, body: str) -> str:
    comments = _comment_page(api, number)
    mine = [row for row in comments if _is_summary(row)]
    if len(mine) > 1:
        raise ValueError(f"Issue #{number} has duplicate coordinator comments")
    if mine:
        comment = mine[0]
        if comment.get("body") == body:
            return "unchanged"
        comment_id = comment.get("id")
        if type(comment_id) is not int or comment_id <= 0:
            raise ValueError("coordinator comment ID is invalid")
        writer.write("PATCH", f"/issues/comments/{comment_id}", {"body": body})
        return "updated"
    writer.write("POST", f"/issues/{number}/comments", {"body": body})
    return "created"


class CommentWriter:
    """Minimal write client whose public method permits comment endpoints only."""

    def __init__(self, token: str, repo: str, base: str = "https://api.github.com") -> None:
        self.token = token
        self.repo = repo
        self.base = base.rstrip("/")

    def write(self, method: str, path: str, body: dict[str, Any]) -> Any:
        create = method == "POST" and re.fullmatch(r"/issues/[1-9][0-9]*/comments", path)
        update = method == "PATCH" and re.fullmatch(r"/issues/comments/[1-9][0-9]*", path)
        if not (create or update):
            raise ValueError("coordinator may write only Issue comments")
        if set(body) != {"body"} or not isinstance(body["body"], str) or len(body["body"]) > 20_000:
            raise ValueError("coordinator comment body is invalid")
        request = urllib.request.Request(
            f"{self.base}/repos/{self.repo}{path}",
            json.dumps(body).encode(),
            method=method,
        )
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise ApiError(f"{method} {path}: HTTP {exc.code}: {detail}", exc.code) from exc
        return json.loads(raw) if raw else None


def _issue_map(snapshot: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {
        row["number"]: row
        for row in _objects(snapshot.get("issues"), "issues")
        if type(row.get("number")) is int
    }


def target_numbers(
    snapshot: dict[str, Any],
    results: list[Result],
    evidence: dict[tuple[int, str], Evidence],
    *,
    target_issue: int,
    target_pr: int,
) -> list[int]:
    available = {result.number for result in results}
    if target_issue:
        return [target_issue] if target_issue in available else []
    if target_pr:
        pulls = _objects(snapshot.get("pulls"), "pulls")
        pull = next((row for row in pulls if row.get("number") == target_pr), None)
        if pull is None:
            return []
        linked = set(pr_links(str(pull.get("body") or ""), str(snapshot["repository"])))
        return sorted(linked & available)
    linked = {result.number for result in results if result.linked_pulls}
    return sorted((linked | {number for number, _ in evidence}) & available)


def run(
    api: Api,
    writer: Writer,
    repo: str,
    *,
    trusted_sha: str,
    target_issue: int = 0,
    target_pr: int = 0,
    max_pages: int = MAX_PAGES,
) -> dict[int, str]:
    snapshot = collect(api, repo, max_pages)
    inventory = analyze(snapshot)
    by_inventory = {result.number: result for result in inventory}
    # A targeted event knows its scope before any artifact is read, so the evidence scan is
    # narrowed to that Issue rather than every open one (#1081 F9).
    targeted = target_numbers(
        snapshot,
        inventory,
        {},
        target_issue=target_issue,
        target_pr=target_pr,
    )
    scope = targeted if (target_issue or target_pr) else list(by_inventory)
    wanted = {(number, route) for number in scope for route in by_inventory[number].routes}
    evidence, problems = collect_evidence(api, repo, wanted=wanted, include_nightly=True)
    receipts = verified_receipts(snapshot, inventory, evidence, trusted_sha)
    results = analyze(snapshot, verified_evidence=receipts)
    issues = _issue_map(snapshot)
    selected = target_numbers(
        snapshot,
        results,
        evidence,
        target_issue=target_issue,
        target_pr=target_pr,
    )
    outcomes: dict[int, str] = {}
    by_number = {result.number: result for result in results}
    for number in selected:
        result = by_number[number]
        # Only a required route's problem blocks this Issue; a stray artifact for a route its
        # acceptance text does not ask for is not evidence against it (#1081 F1).
        problem = "; ".join(
            problems[(number, route)] for route in result.routes if (number, route) in problems
        )
        try:
            body = render_summary(
                result,
                issue=issues[number],
                evidence=evidence,
                trusted_sha=trusted_sha,
                problem=problem or None,
            )
            outcomes[number] = upsert_comment(api, writer, number, body)
        except (
            ApiError,
            KeyError,
            OSError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            # One unreachable or unusual Issue must not stop a sweep before the others
            # (#1081 F8); the failure is reported in the outcome map and by the exit status.
            outcomes[number] = f"failed: {exc}"
    return outcomes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--trusted-sha", required=True)
    parser.add_argument("--target-issue", type=int, default=0)
    parser.add_argument("--target-pr", type=int, default=0)
    parser.add_argument(
        "--target-title",
        default="",
        help="an E2E evidence run title; its Issue becomes the target",
    )
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES)
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repo):
            raise ValueError("--repo must be owner/repo")
        if SHA.fullmatch(args.trusted_sha) is None:
            raise ValueError("--trusted-sha must be a full commit SHA")
        if args.target_issue < 0 or args.target_pr < 0:
            raise ValueError("targets cannot be negative")
        if args.target_issue and args.target_pr:
            raise ValueError("select at most one target")
        target_issue = args.target_issue
        if not args.target_pr:
            # A completed evidence run names its Issue in its title; narrowing to it keeps that
            # event from scanning every open Issue (#1081 F9).
            title = RUN_TITLE.fullmatch(args.target_title.strip())
            if title is not None:
                from_title = int(title.group("issue"))
                if target_issue and target_issue != from_title:
                    raise ValueError("--target-title names a different Issue")
                target_issue = from_title
        if not 1 <= args.max_pages <= MAX_PAGES:
            raise ValueError(f"--max-pages must be between 1 and {MAX_PAGES}")
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            raise ValueError("GITHUB_TOKEN is required")
        api = Api(token, args.repo, os.environ.get("GITHUB_API_URL", "https://api.github.com"))
        writer = CommentWriter(
            token, args.repo, os.environ.get("GITHUB_API_URL", "https://api.github.com")
        )
        outcomes = run(
            api,
            writer,
            args.repo,
            trusted_sha=args.trusted_sha,
            target_issue=target_issue,
            target_pr=args.target_pr,
            max_pages=args.max_pages,
        )
        print(json.dumps(outcomes, sort_keys=True))
        if any(value.startswith("failed: ") for value in outcomes.values()):
            return 1
    except (ApiError, KeyError, OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        print(f"e2e-reconcile: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
