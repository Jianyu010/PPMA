"""Read-only before/after stable-tag inventory for the #1284 release audit.

The two REST observations are not an atomic snapshot or proof that this release
run authored a tag. In particular, a failed publish with zero observed additions
is *not* a verified failing-candidate rehearsal. No release decision reads this.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scripts.ci_gate import GitHub

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_TAG = re.compile(r"ppma-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")


def _digest(refs: Mapping[str, str]) -> str:
    return hashlib.sha256(
        json.dumps(sorted(refs.items()), separators=(",", ":")).encode("utf-8")
    ).hexdigest()


# GitHub's matching-refs endpoint does not expose a reliable pagination contract.
# The REST tags listing does; a full final page is NOT proof of completeness.
_PAGE_SIZE = 100
_MAX_TAGS = 10_000  # count actual tags, not pages (servers may clamp per_page)
_MAX_REQUESTS = _MAX_TAGS + 1  # one tag/page plus explicit empty confirmation


def _scan_tags(gh: Any) -> tuple[dict[str, str], dict[str, str]]:
    """Read every page, refusing duplicates, malformed entries or a hard tag cap."""
    all_tags: dict[str, str] = {}
    ppma_tags: dict[str, str] = {}
    stable: dict[str, str] = {}
    # A short page may be caused by a server-side per_page clamp. Require an
    # explicit empty page; bound both total tags and requests to avoid runaway
    # pagination even if the server returns just one tag per page.
    for page in range(1, _MAX_REQUESTS + 1):
        items = gh.call("GET", f"/tags?per_page={_PAGE_SIZE}&page={page}")
        if not isinstance(items, list) or len(items) > _PAGE_SIZE:
            raise ValueError("invalid tag page")
        if not items:
            return stable, ppma_tags
        if len(all_tags) + len(items) > _MAX_TAGS:
            raise ValueError("tag listing exceeded explicit tag cap")
        for item in items:
            if not isinstance(item, Mapping):
                raise ValueError("invalid tag")
            name, obj = item.get("name"), item.get("commit")
            if not isinstance(name, str) or not name or not isinstance(obj, Mapping):
                raise ValueError("invalid tag entry")
            commit = obj.get("sha")
            if (
                not isinstance(commit, str)
                or _SHA.fullmatch(commit) is None
                or name in all_tags
            ):
                raise ValueError("invalid or duplicate tag")
            all_tags[name] = commit
            if name.startswith("ppma-v"):
                ppma_tags[name] = commit
                match = _TAG.fullmatch(name)
                if match is None:
                    raise ValueError("invalid PPMA version tag")
                if match.group(3) == "0":
                    # REST /tags dereferences annotated tags to commits and has no
                    # object.type. Check the exact Git ref before accepting a
                    # stable tag; an annotated or moved ref must fail closed.
                    ref = gh.call("GET", f"/git/ref/tags/{name}")
                    target = ref.get("object") if isinstance(ref, Mapping) else None
                    if (
                        not isinstance(ref, Mapping)
                        or ref.get("ref") != f"refs/tags/{name}"
                        or not isinstance(target, Mapping)
                        or target.get("type") != "commit"
                        or target.get("sha") != commit
                    ):
                        raise ValueError("invalid stable tag ref")
                    stable[f"refs/tags/{name}"] = commit
    raise ValueError("tag listing exceeded explicit tag cap")


def inventory(gh: Any, *, run_id: int, attempt: int, sha: str) -> dict[str, Any]:
    """Require a complete well-shaped stable namespace; never infer PASS from tags."""
    result: dict[str, Any] = {
        "schema_version": 1,
        "mode": "read-only stable-tag inventory; not release authorization",
        "run_id": run_id,
        "attempt": attempt,
        "source_sha": sha,
        "state": "BLOCKED",
        "reason": "stable tag inventory unavailable",
        "stable_refs": {},
        "inventory_sha256": None,
    }
    if (
        type(run_id) is not int
        or run_id <= 0
        or type(attempt) is not int
        or attempt <= 0
        or not isinstance(sha, str)
        or _SHA.fullmatch(sha) is None
    ):
        result["reason"] = "invalid source run identity"
        return result
    try:
        # Two complete scans detect page shifts and ref drift during collection.
        # They do not turn the REST listing into an atomic snapshot.
        stable, ppma_tags = _scan_tags(gh)
        stable_again, ppma_tags_again = _scan_tags(gh)
        if stable != stable_again or ppma_tags != ppma_tags_again:
            raise ValueError("tag namespace changed during observation")
        result.update(
            state="OBSERVED", reason="read-only namespace observation", stable_refs=stable
        )
        result["inventory_sha256"] = _digest(stable)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        # API exception messages may contain credentials or private URLs.
        pass
    return result


def compare(
    before: object, after: object, *, publish_outcome: str, prepare_outcome: str = "unknown"
) -> dict[str, Any]:
    """Compare exact run/attempt-bound observations; never assert candidate proof."""
    report: dict[str, Any] = {
        "schema_version": 1,
        "mode": "read-only before/after release audit; no release authorization",
        "state": "BLOCKED",
        "reason": "trusted before/after stable inventories unavailable",
        "publish_outcome": (
            publish_outcome if publish_outcome in {"success", "failure", "skipped"} else "unknown"
        ),
        "prepare_outcome": (
            prepare_outcome if prepare_outcome in {"success", "failure", "skipped"} else "unknown"
        ),
        "run_id": None,
        "attempt": None,
        "source_sha": None,
        "before_sha256": None,
        "after_sha256": None,
        "new_stable_tags": [],
        "removed_or_moved_tags": [],
        "candidate_failure_proven": False,
        "stable_release_authorized": False,
    }
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return report
    fields = ("run_id", "attempt", "source_sha")
    if (
        before.get("schema_version") != 1
        or after.get("schema_version") != 1
        or before.get("mode") != "read-only stable-tag inventory; not release authorization"
        or after.get("mode") != "read-only stable-tag inventory; not release authorization"
        or before.get("state") != "OBSERVED"
        or after.get("state") != "OBSERVED"
        or any(before.get(k) != after.get(k) for k in fields)
        or type(before.get("run_id")) is not int
        or before["run_id"] <= 0
        or type(before.get("attempt")) is not int
        or before["attempt"] <= 0
        or not isinstance(before.get("source_sha"), str)
        or _SHA.fullmatch(before["source_sha"]) is None
    ):
        return report
    old, new = before.get("stable_refs"), after.get("stable_refs")
    if not isinstance(old, Mapping) or not isinstance(new, Mapping):
        return report
    for snap, refs in ((before, old), (after, new)):
        if any(
            not isinstance(k, str)
            or (m := _TAG.fullmatch(k.removeprefix("refs/tags/"))) is None
            or not k.startswith("refs/tags/")
            or m.group(3) != "0"
            or not isinstance(v, str)
            or _SHA.fullmatch(v) is None
            for k, v in refs.items()
        ) or snap.get("inventory_sha256") != _digest(refs):
            return report
    added = sorted(
        ({"ref": k, "sha": v} for k, v in new.items() if k not in old),
        key=lambda x: x["ref"],
    )
    changed = sorted(
        ({"ref": k, "before": v, "after": new.get(k)} for k, v in old.items() if new.get(k) != v),
        key=lambda x: x["ref"],
    )
    report.update(
        run_id=before["run_id"],
        attempt=before["attempt"],
        source_sha=before["source_sha"],
        before_sha256=before["inventory_sha256"],
        after_sha256=after["inventory_sha256"],
        new_stable_tags=added,
        removed_or_moved_tags=changed,
    )
    if changed:
        report.update(state="ALERT", reason="stable ref removed or moved; investigate")
    elif added and publish_outcome != "success":
        report.update(
            state="ALERT", reason="stable ref added without successful publish; investigate"
        )
    elif publish_outcome == "failure" or (
        publish_outcome == "success" and prepare_outcome == "failure" and not added
    ):
        report.update(
            state="NO_NEW_STABLE_TAGS_OBSERVED",
            reason=(
                "failed release step added no stable ref in two observations; "
                "candidate proof still required"
            ),
        )
    elif publish_outcome == "success":
        # Only publish writes stable tags; a failed prepare cannot make an
        # observed addition anomalous. Two reads do not establish authorship.
        report.update(
            state="OBSERVED",
            reason=(
                "stable ref added; release proof assessed elsewhere"
                if added
                else "no stable ref changed during this run"
            ),
        )
    else:
        report.update(state="BLOCKED", reason="publish outcome unavailable")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("before", "after"))
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--publish-outcome", default="unknown")
    parser.add_argument("--prepare-outcome", default="unknown")
    args = parser.parse_args()
    try:
        run_id = int(os.environ.get("GITHUB_RUN_ID", "0"))
        attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "0"))
    except ValueError:
        run_id, attempt = 0, 0
    sha = os.environ.get("GITHUB_SHA", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    if token and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        snapshot = inventory(GitHub(repo, token), run_id=run_id, attempt=attempt, sha=sha)
    else:
        snapshot = inventory(None, run_id=0, attempt=0, sha="")
    if args.mode == "before":
        result = snapshot
    else:
        try:
            prior = json.loads(args.before.read_text(encoding="utf-8")) if args.before else None
        except (OSError, ValueError, UnicodeError):
            prior = None
        result = compare(
            prior,
            snapshot,
            publish_outcome=args.publish_outcome,
            prepare_outcome=args.prepare_outcome,
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(f"Stable release audit: {result['state']} ({result['reason']})")
    return 0  # Report-only; release gating is unchanged.


if __name__ == "__main__":
    raise SystemExit(main())
