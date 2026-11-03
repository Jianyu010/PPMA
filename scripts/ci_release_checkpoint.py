"""The durable checkpoint manifest of a frozen biweekly candidate (#2100).

A ``biweekly-candidate-YYYY-MM-DD`` tag freezes the commit a stable release will name, and the
artifacts that prove it -- the matrix receipts, the owner's manual sign-off and the Nightly run
behind them -- live 30 days. :mod:`scripts.ci_checkpoint` can verify a checkpoint months later,
but only if something durable names what the tag proved. The Weekly observer publishes that
manifest for ``weekly-*`` tags (:mod:`scripts.ci_checkpoint_manifest`); this module is the same
publisher for the biweekly tier, driven by the only lane that holds a frozen candidate's
authenticated evidence: ``scripts.ci_release prepare``.

The receipt is built from sources the tag and the Actions API already authenticate:

- the canonical frozen-candidate annotation names the cutoff instant and the seven pinned
  inputs, and :mod:`scripts.ci_cadence_refs` has already recomputed its digest;
- ``scripts.ci_release_evidence`` accepts the matrix rows and the manual sign-off only from
  trusted ``main`` runs whose artifact digests match, and binds them to the frozen SHA; the
  backend and model pins are the ones the owner signed off;
- the runner environment is the fingerprint the proving Nightly recorded for the same commit
  (``preflight-<run>-<attempt>`` / ``env.json``), read back through the API and checked against
  the digest GitHub reported for that artifact.

The tag's tree comes from ``GET /git/trees/<sha>`` (``scripts.ci_checkpoint.api_tree``), so the
release lane runs no git (#518). Nothing here freezes a candidate, opens a release PR, tags a
commit or authorizes a release: it writes one local JSON file, one release asset and one comment
on the pinned reservoir index (#1370).
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts import ci_checkpoint, ci_checkpoint_manifest
from scripts.ci_cadence import CANDIDATE_PINS, DIGEST
from scripts.ci_cadence_audit import download_artifact
from scripts.ci_release_evidence import verify_digest
from scripts.ci_weekly_proof import _zip_json

CANDIDATE = re.compile(r"biweekly-candidate-\d{4}-\d{2}-\d{2}\Z")
ASSET_SUFFIX = ".json"
MAX_ASSET_BYTES = 1 << 20
MAX_SOURCES = 20
KIND = "Biweekly candidate"
API = "https://api.github.com"


class _KeepTokenOffTheRedirect(urllib.request.HTTPRedirectHandler):
    """Follow GitHub's signed redirect to the asset host without the bearer token.

    The download URL is pre-signed; sending the token on to another host is what we avoid.
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        if urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            req.remove_header("Authorization")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_asset(api: Any, asset_id: int) -> bytes:
    """One release asset's bytes, bounded; the bearer token stays on the API host."""
    request = urllib.request.Request(f"{API}/releases/assets/{asset_id}", method="GET")
    request.add_header("Authorization", f"Bearer {api.token}")
    request.add_header("Accept", "application/octet-stream")
    opener = urllib.request.build_opener(_KeepTokenOffTheRedirect)
    with opener.open(request, timeout=60) as response:
        return bytes(response.read(MAX_ASSET_BYTES + 1))


def _moment(value: Any) -> datetime | None:
    """A UTC instant from ISO text, or ``None`` when the text is not one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() == UTC.utcoffset(None) else None


def _frozen_annotation(
    tree: ci_checkpoint.Tree, tag: str, sha: str
) -> tuple[datetime, Mapping[str, Any]]:
    """The cutoff instant and pinned inputs of the canonical freeze ``tag`` carries."""
    if not CANDIDATE.fullmatch(tag):
        raise ValueError("not a biweekly candidate tag")
    message = tree.annotation(tag)
    if not isinstance(message, str):
        raise ValueError(f"{tag} carries no annotated freeze")
    try:
        document = json.loads(message)
    except ValueError as err:
        raise ValueError(f"{tag} carries no canonical freeze") from err
    if not isinstance(document, Mapping) or document.get("sha") != sha:
        raise ValueError(f"{tag}'s freeze names another SHA")
    cutoff = _moment(document.get("cutoff"))
    pins = document.get("pins")
    if cutoff is None or not isinstance(pins, Mapping) or set(pins) != set(CANDIDATE_PINS):
        raise ValueError(f"{tag}'s freeze is not canonical")
    return cutoff, pins


def _receipt_run(provenance: Sequence[Mapping[str, Any]]) -> tuple[int, int] | None:
    """The newest receipt run of the evidence: the Nightly whose artifact recorded the environment.

    The manual sign-off is evidence too, but its run is not a Nightly and uploaded no
    ``preflight-`` artifact, so only the receipt artifacts can name the environment: a later
    sign-off run says nothing about which environment proved the candidate.
    """
    found: list[tuple[int, int]] = []
    for source in provenance:
        if source.get("receipt") is not True:
            continue
        ident, attempt = source.get("run_id"), source.get("run_attempt")
        if type(ident) is int and type(attempt) is int and ident > 0 and attempt > 0:
            found.append((ident, attempt))
    return max(found) if found else None


def environment(
    api: Any,
    *,
    run_id: int,
    attempt: int,
    download: Callable[[int], bytes],
) -> str | None:
    """The environment digest the Nightly ``run_id`` recorded, or ``None`` when it recorded none.

    ``env.json`` is one member of the run's ``preflight-<run>-<attempt>`` artifact; the artifact
    counts only when the bytes match the digest the Actions API reported for it. A partial
    "Re-run failed jobs" may not have run the preflight job again, so when that attempt has no
    artifact the run's only other ``preflight-<run>-*`` artifact stands in: one artifact is one
    recorded environment. Two or more are ambiguous, and an unverifiable one is never evidence.
    """
    name = f"preflight-{run_id}-{attempt}"
    listed = [
        artifact
        for artifact in api.pages(f"/actions/runs/{run_id}/artifacts", key="artifacts", limit=2)
        if isinstance(artifact, Mapping)
        and str(artifact.get("name", "")).startswith(f"preflight-{run_id}-")
    ]
    exact = [artifact for artifact in listed if artifact.get("name") == name]
    found = [
        digest
        for digest in (_environment_of(artifact, download) for artifact in exact or listed)
        if digest is not None
    ]
    return found[0] if len(found) == 1 else None


def _environment_of(artifact: Mapping[str, Any], download: Callable[[int], bytes]) -> str | None:
    """The digest one ``preflight-`` artifact records, if the API's digest of it matches."""
    if artifact.get("expired") is True or type(artifact.get("id")) is not int:
        return None
    claimed = artifact.get("digest")
    try:
        blob = download(artifact["id"])
    except (OSError, ValueError, urllib.error.URLError):
        return None
    if not isinstance(claimed, str) or not verify_digest(blob, claimed):
        return None
    try:
        document = _zip_json(blob, "env.json")
    except (ValueError, KeyError):
        return None
    value = document.get("environment_digest")
    return value if isinstance(value, str) and DIGEST.fullmatch(value) else None


def receipt(
    *,
    version: str,
    created_at: datetime,
    signoff: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    run: tuple[int, int],
    environment_digest: str,
    sources: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The :func:`scripts.ci_checkpoint.build` receipt a frozen candidate's evidence supports."""
    if not DIGEST.fullmatch(environment_digest):
        raise ValueError("no authenticated runner environment digest")
    digests = {row.get("artifact_sha256") for row in rows}
    if len(digests) != 1:
        raise ValueError("the release evidence has no single authenticated digest")
    binding = next(iter(digests))
    if not isinstance(binding, str) or not DIGEST.fullmatch(binding):
        raise ValueError("the release evidence has no authenticated digest")
    return {
        "version": ci_checkpoint_manifest.label(version, "version", limit=40),
        "created_at": created_at.isoformat(),
        "pins": {
            "runner_environment": environment_digest,
            "backend": ci_checkpoint_manifest.label(signoff.get("backend"), "backend pin"),
            "model": ci_checkpoint_manifest.label(signoff.get("model"), "model pin"),
            # The matrix proves behaviour; no answer-text judge scored a case, and inventing a
            # judge model would claim a check nobody ran (the Weekly tier records the same fact).
            "judge": ci_checkpoint_manifest.NO_JUDGE,
        },
        "artifacts": {"release-evidence": binding},
        "verdict": "PASS",
        "provenance": {
            "authenticated": True,
            "run_id": run[0],
            "run_attempt": run[1],
            "sources": [
                {
                    "name": str(source.get("name")),
                    "run_id": source.get("run_id"),
                    "run_attempt": source.get("run_attempt"),
                }
                for source in list(sources)[:MAX_SOURCES]
            ],
        },
    }


def publish(
    api: Any,
    *,
    frozen: Any,
    version: str,
    signoff: Mapping[str, Any] | None,
    rows: Sequence[Mapping[str, Any]],
    provenance: Sequence[Mapping[str, Any]],
    out: Path,
    download: Callable[[int], bytes] | None = None,
    today: datetime | None = None,
) -> dict[str, Any]:
    """Build, self-verify and attach the frozen candidate's manifest; returns the receipt.

    Raises ``ValueError`` when the tag, the evidence or the environment cannot make a manifest:
    ``scripts.ci_release prepare`` turns that into "no release PR", never into an asset the
    verifier would reject later.
    """
    if not isinstance(signoff, Mapping):
        raise ValueError("the candidate has no authenticated manual sign-off")
    run = _receipt_run(provenance)
    if run is None:
        raise ValueError("the release evidence has no authenticated run identity")
    reader = download or (lambda artifact_id: download_artifact(api.repo, api.token, artifact_id))
    digest = environment(api, run_id=run[0], attempt=run[1], download=reader)
    if digest is None:
        raise ValueError(f"the Nightly run {run[0]} recorded no authenticated environment")
    tree = ci_checkpoint.api_tree(api)
    cutoff, _ = _frozen_annotation(tree, frozen.ref, frozen.sha)
    said = receipt(
        version=version,
        created_at=cutoff,
        signoff=signoff,
        rows=rows,
        run=run,
        environment_digest=digest,
        sources=provenance,
    )
    return ci_checkpoint_manifest.publish_receipt(
        api,
        tag=frozen.ref,
        sha=frozen.sha,
        said=said,
        tree=tree,
        out=out,
        kind=KIND,
        today=today,
    )


def attached(api: Any, tag: str) -> Any:
    """The parsed manifest asset the release for ``tag`` carries, or ``None`` when there is none."""
    try:
        release = api.call("GET", f"/releases/tags/{tag}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(release, Mapping) or type(release.get("id")) is not int:
        return None
    name = f"{tag}{ASSET_SUFFIX}"
    for asset in api.pages(f"/releases/{release['id']}/assets", limit=2):
        if not isinstance(asset, Mapping) or asset.get("name") != name:
            continue
        if type(asset.get("id")) is not int:
            return None
        try:
            raw = _read_asset(api, asset["id"])
        except (OSError, ValueError, urllib.error.URLError):
            return None
        if len(raw) > MAX_ASSET_BYTES:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            # A truncated or re-encoded asset is an unreadable manifest, not a missing one:
            # the verifier answers BLOCKED for it rather than pretending the tag has none.
            return {}
    return None


def verify(
    api: Any,
    *,
    tag: str,
    tree: ci_checkpoint.Tree | None = None,
    today: datetime | None = None,
) -> ci_checkpoint.Verdict:
    """Whether the candidate's published checkpoint still stands, from the API alone."""
    reader = tree if tree is not None else ci_checkpoint.api_tree(api)
    return ci_checkpoint.verify(tag, tree=reader, manifest=attached(api, tag), today=today)
