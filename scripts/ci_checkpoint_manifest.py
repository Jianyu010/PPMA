"""Publish a checkpoint's durable manifest as a release asset (#2100).

Actions artifacts live 30 days, the Weekly evidence artifact a year; a rollback point may still
need re-verifying after that. :mod:`scripts.ci_checkpoint` can build and verify one small JSON
manifest offline, but nothing in the lanes called it. This module is that caller, for the
``weekly-YYYY-MM-DD`` tags ``scripts.ci_cadence_checkpoint`` creates (and, through
:func:`publish_receipt`, for the ``biweekly-candidate-YYYY-MM-DD`` tags
:mod:`scripts.ci_release_checkpoint` records):

1. it reads the checkpoint decision that observer just wrote (a PASS already authenticated the
   Weekly run, its three artifacts, the proven Nightly and the runner environment);
2. it builds the manifest with :func:`scripts.ci_checkpoint.build` against the tag's own tree, so
   every tree digest describes the commit the tag names;
3. it refuses to publish anything the verifier does not call ``VERIFIED``;
4. it attaches ``<tag>.json`` to the GitHub Release for that tag and records the digest on the
   pinned reservoir index (#1370), where the weekly evidence already lives; a rerun that replaces
   the asset repins that one comment instead of leaving a digest no file matches.

Nothing here creates a ref, moves a tag, freezes a candidate or authorizes a stable release: it
writes one local JSON file, one release asset and one comment. The tag's tree is read through the
GitHub REST API (``GET /git/trees/<sha>``), so no checkout, no clone and no checkpoint code runs —
the lane's runners cannot reach github.com for git (#518).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts import ci_checkpoint
from scripts.ci_cadence import DIGEST, SHA
from scripts.ci_gate import GitHub

WEEKLY_TAG = re.compile(r"weekly-\d{4}-\d{2}-\d{2}\Z")
INDEX_ISSUE = 1370
COMMENT_MARKER = "<!-- ppma-checkpoint-manifest: "
RELEASE_NAME = "Checkpoint manifest "
RELEASE_BODY = (
    "Durable evidence for the `{tag}` {kind} checkpoint (#2100).\n\n"
    "The asset `{tag}.json` names the commit, the case-tree, dependency-lock and fixture "
    "digests, the backend/model/judge and runner-environment pins, the authenticated artifact "
    "digests and the aggregate verdict. It verifies offline, with no network and no token:\n\n"
    "    python -m scripts.ci_checkpoint verify {tag}\n\n"
    "This is not a software release and authorizes nothing: the tag is a rollback point, never a "
    "candidate freeze or a stable release.\n"
)
# The Weekly lane runs no answer-text judge, so no judge model scored a case. The pin records that
# fact explicitly: a missing pin would make the manifest unbuildable, a made-up model would lie.
NO_JUDGE = "none"
MAX_LABEL = 120
MAX_VERSION = 40
ASSET_TYPE = "application/json"
UPLOADS = "https://uploads.github.com"
_FORBIDDEN_ROW = re.compile(r"gh[pousr]_|github_pat_|[0-9a-f]{40,}")


def _moment(value: Any) -> datetime | None:
    """A UTC instant from ISO text, or ``None`` when the text is not one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() == UTC.utcoffset(None) else None


def label(value: Any, name: str, *, limit: int = MAX_LABEL) -> str:
    """One bounded printable ASCII label, or ``ValueError`` when it names nothing."""
    if not isinstance(value, str):
        raise ValueError(f"decision has no {name}")
    text = " ".join(value.split())
    if (
        not text
        or len(text) > limit
        or not text.isascii()
        or not text.isprintable()
        or _FORBIDDEN_ROW.search(text)
    ):
        raise ValueError(f"decision {name} is not a printable label")
    return text


def receipt(decision: Mapping[str, Any]) -> dict[str, Any]:
    """The :func:`scripts.ci_checkpoint.build` receipt a PASS decision already carries.

    Only a PASS reaches here: every other state either never authenticated the run or never
    created the tag, so a manifest built from it would describe evidence nobody proved.
    """
    if not isinstance(decision, Mapping):
        raise ValueError("decision is not an object")
    checkpoint = decision.get("checkpoint")
    if not isinstance(checkpoint, Mapping) or checkpoint.get("state") != "PASS":
        raise ValueError("only a PASS checkpoint publishes a manifest")
    tag = checkpoint.get("ref")
    if not isinstance(tag, str) or not WEEKLY_TAG.fullmatch(tag):
        raise ValueError("decision names no weekly checkpoint tag")
    sha = decision.get("proven_nightly_sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError("decision has no proven Nightly SHA")
    environment = decision.get("environment_digest")
    if not isinstance(environment, str) or not DIGEST.fullmatch(environment):
        raise ValueError("decision has no runner environment digest")
    created = decision.get("source_completed_at")
    if _moment(created) is None:
        raise ValueError("decision has no UTC completion time")
    artifacts = decision.get("artifact_sha256")
    if (
        not isinstance(artifacts, Mapping)
        or not artifacts
        or any(
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(value, str)
            or not DIGEST.fullmatch(value)
            for name, value in artifacts.items()
        )
    ):
        raise ValueError("decision artifact digests are incomplete")
    return {
        "version": label(decision.get("version"), "version", limit=MAX_VERSION),
        "created_at": created,
        "pins": {
            "runner_environment": environment,
            "backend": label(decision.get("backend"), "backend pin"),
            "model": label(decision.get("model"), "model pin"),
            "judge": label(decision.get("judge"), "judge pin"),
        },
        "artifacts": {name: str(artifacts[name]) for name in sorted(artifacts)},
        "verdict": "PASS",
        "provenance": {
            "authenticated": True,
            "run_id": decision.get("source_run_id"),
            "run_attempt": decision.get("source_attempt"),
        },
    }


def _existing_release(gh: GitHub, tag: str) -> Mapping[str, Any] | None:
    """The release already naming ``tag``, or ``None`` when there is none."""
    try:
        found = gh.call("GET", f"/releases/tags/{tag}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return found if isinstance(found, Mapping) and type(found.get("id")) is int else None


def _release(gh: GitHub, *, tag: str, sha: str, kind: str = "Weekly rollback") -> Mapping[str, Any]:
    """The one release that carries this checkpoint's manifest, created only when absent.

    ``make_latest: false`` keeps a checkpoint from claiming the repository's "Latest release"
    badge: this release publishes evidence, not software.
    """
    existing = _existing_release(gh, tag)
    if existing is not None:
        return existing
    created = gh.call(
        "POST",
        "/releases",
        {
            "tag_name": tag,
            "target_commitish": sha,
            "name": f"{RELEASE_NAME}{tag}",
            "body": RELEASE_BODY.format(tag=tag, kind=kind),
            "draft": False,
            "prerelease": False,
            "make_latest": "false",
        },
    )
    if not isinstance(created, Mapping) or type(created.get("id")) is not int:
        raise RuntimeError("the manifest release was not created")
    return created


def _upload(gh: GitHub, *, release_id: int, name: str, data: bytes) -> Mapping[str, Any]:
    """One asset upload to the uploads host; the bearer token never reaches argv."""
    query = urllib.parse.urlencode({"name": name})
    request = urllib.request.Request(
        f"{UPLOADS}/repos/{gh.repo}/releases/{release_id}/assets?{query}",
        data=data,
        method="POST",
    )
    request.add_header("Authorization", f"Bearer {gh.token}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("Content-Type", ASSET_TYPE)
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    with urllib.request.urlopen(request, timeout=60) as response:
        body = json.loads(response.read())
    if not isinstance(body, Mapping) or body.get("name") != name:
        raise RuntimeError("the manifest asset was not attached")
    return body


def _attach(gh: GitHub, *, release: Mapping[str, Any], name: str, data: bytes) -> str:
    """Attach the manifest once; a rerun with the same bytes changes nothing."""
    digest = hashlib.sha256(data).hexdigest()
    assets = gh.pages(f"/releases/{release['id']}/assets", limit=2)
    found = next(
        (item for item in assets if isinstance(item, Mapping) and item.get("name") == name), None
    )
    if found is not None and found.get("digest") == f"sha256:{digest}":
        return "unchanged"
    if found is not None and type(found.get("id")) is int:
        # A different manifest for the same tag is a real disagreement; replacing the asset
        # keeps the published copy identical to what the tag and the decision compute today.
        gh.call("DELETE", f"/releases/assets/{found['id']}")
    _upload(gh, release_id=release["id"], name=name, data=data)
    return "attached"


def _comment(
    gh: GitHub, *, tag: str, digest: str, verdict: str, kind: str = "Weekly checkpoint"
) -> str:
    """Record the digest on the reservoir index once, and keep it the published asset's.

    The marker carries the digest, so a rerun with the same manifest adds nothing, while a
    rerun that replaced the asset (different bytes for the same tag) repins the one comment
    instead of leaving a digest that no longer names the published file (#2286 F2).
    """
    body = "\n".join(
        [
            f"{COMMENT_MARKER}{tag} {digest} -->",
            f"{kind} `{tag}` now carries its durable manifest (#2100).",
            "",
            f"- Asset: `{tag}.json` on the release named `{tag}`",
            f"- manifest-sha256: `{digest}`",
            f"- Self-verification at publication: {verdict}",
            "",
            "Offline check: `python -m scripts.ci_checkpoint verify "
            f"{tag}`. A checkpoint is a rollback point; this record authorizes nothing.",
        ]
    )
    prefix = f"{COMMENT_MARKER}{tag} "
    for comment in gh.pages(f"/issues/{INDEX_ISSUE}/comments"):
        if not isinstance(comment, Mapping):
            continue
        text = str(comment.get("body") or "")
        if not text.startswith(prefix):
            continue
        if text.startswith(f"{prefix}{digest} -->"):
            return "present"
        ident = comment.get("id")
        if type(ident) is not int:
            raise RuntimeError("the reservoir index comment cannot be repinned")
        gh.call("PATCH", f"/issues/comments/{ident}", {"body": body})
        return "updated"
    gh.call("POST", f"/issues/{INDEX_ISSUE}/comments", {"body": body})
    return "posted"


def publish(
    gh: GitHub,
    *,
    decision: Mapping[str, Any],
    tree: ci_checkpoint.Tree,
    out: Path,
    today: datetime | None = None,
) -> dict[str, Any]:
    """Build, self-verify and attach the manifest for one PASS checkpoint decision.

    Raises ``ValueError`` when the decision cannot make a manifest and ``RuntimeError`` when the
    built manifest does not verify: a published asset is always one the verifier accepted here.
    """
    said = receipt(decision)
    return publish_receipt(
        gh,
        tag=str(decision["checkpoint"]["ref"]),
        sha=str(decision["proven_nightly_sha"]),
        said=said,
        tree=tree,
        out=out,
        today=today,
    )


def publish_receipt(
    gh: GitHub,
    *,
    tag: str,
    sha: str,
    said: Mapping[str, Any],
    tree: ci_checkpoint.Tree,
    out: Path,
    kind: str = "Weekly rollback",
    today: datetime | None = None,
) -> dict[str, Any]:
    """Build, self-verify and attach the manifest one receipt describes (#2100).

    The Weekly observer reaches this through :func:`publish`; the biweekly candidate's release
    lane reaches it through :mod:`scripts.ci_release_checkpoint`. ``kind`` only words the release
    and the index comment: both tiers publish the same manifest, verified by the same reader.
    """
    manifest = ci_checkpoint.build(tag, tree=tree, receipt=said, sha=sha)
    verdict = ci_checkpoint.verify(tag, tree=tree, manifest=manifest, today=today)
    if verdict.state != "VERIFIED":
        raise RuntimeError(f"built manifest does not verify ({verdict.state}: {verdict.reason})")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    release = _release(gh, tag=tag, sha=sha, kind=kind)
    # The asset name is the tag's own, whatever the caller called its local copy: the release
    # body promises `<tag>.json`, and a rerun must replace the file it promised.
    name = f"{tag}.json"
    asset = _attach(gh, release=release, name=name, data=out.read_bytes())
    return {
        "tag": tag,
        "sha": sha,
        "manifest_sha256": manifest["manifest_sha256"],
        "release": release.get("html_url"),
        "asset": name,
        "asset_state": asset,
        "index_comment": _comment(
            gh,
            tag=tag,
            digest=manifest["manifest_sha256"],
            verdict=verdict.state,
            kind="Weekly checkpoint" if kind == "Weekly rollback" else f"{kind} checkpoint",
        ),
        "verdict": verdict.state,
    }


def main() -> int:
    """Build and publish the manifest for the decision file a checkpoint observer wrote."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decision", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument(
        "--root",
        type=Path,
        help="read the tag from this clone instead of the API (offline use; the lanes never do)",
    )
    args = parser.parse_args()
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise SystemExit("BLOCKED: missing GitHub token or repository")
    try:
        decision = json.loads(args.decision.read_text(encoding="utf-8"))
        gh = GitHub(repo, token)
        tree = (
            ci_checkpoint.git_tree(args.root)
            if args.root is not None
            else ci_checkpoint.api_tree(gh)
        )
        result = publish(gh, decision=decision, tree=tree, out=args.out)
    except (OSError, ValueError, TypeError, RuntimeError) as err:
        print(f"BLOCKED: {' '.join(str(err).split())[:200]}")
        return 1
    if args.receipt is not None:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    print(
        f"published {result['asset']} manifest-sha256={result['manifest_sha256']} "
        f"({result['verdict']}, asset {result['asset_state']}, comment {result['index_comment']})"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
