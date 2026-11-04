"""A green full nightly tags its commit ``ppma-vX.Y.(Z+1)`` (ADR-0021 Amendment 14, #1303).

Runs last in ``.github/workflows/nightly.yml`` (main's code, a ``ppma-gate`` runner), from the
fetched scripts' root, through the REST API only (git to github.com stalls on hp-laptop, #518):

    python3 -m scripts.ci_nightly_tag --needs '<toJSON(needs)>' [--dry-run]

It tags the run's commit only when all of these hold, and otherwise says why and succeeds:

1. the run is on ``main`` and every job it needs succeeded (a red run tags nothing);
2. the night was full: the soak and the live tests ran and passed, the same proof a release
   candidate needs (``ci_release.proved``; a night with the soak off is partial). Every attempt
   of the run counts, each job's newest one: this job is ``continue-on-error``, so a transient
   failure here leaves it the only failed job, and "Re-run failed jobs" then runs it alone —
   the proof stays in the first attempt (#1316);
3. the commit has no ``ppma-v*`` tag yet (a re-run, or a release tag on it, leaves it alone);
4. the newest ``ppma-v*`` tag (stable or nightly) is an ancestor of the commit: compare status
   ``ahead``. ``behind`` or ``diverged`` means the run is stale, older than that tag, and a tag on
   it would number an older build higher.

The tag is the newest tag's next patch, ``X.Y.(Z+1)`` (``0.0.1`` before any tag), the version
``ppma.common.version`` gives every build after it. It is created once (``POST /git/refs``) and
never moved: when the name already exists, on this commit it is done, elsewhere it is left as
it is with a warning.

Every tag it creates also publishes a GitHub Release of the same version, as a **prerelease**
(ADR-0021 Amendment 18, #1896): the release page then shows the newest build, and the README's
install path, ``PPMA_CHANNEL=nightly``, installs it. ``prerelease: true`` and
``make_latest: false`` keep GitHub's *Latest* — and the dashboard's ``latest``, the first
non-prerelease — on the newest stable ``X.Y.0`` from ``scripts.ci_release``. A nightly has no
signed connectors: ``scripts.ci_connectors`` still attaches those to stable releases only. Both
installers resolve from the tags, not the releases, so the tag stays the source of truth.

Standard library only; the decision is a pure function, tested offline.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from scripts.ci_gate import GitHub
from scripts.ci_release import TAG_PREFIX, _newest_jobs, _text, proved, released

BASE_REF = "refs/heads/main"


@dataclass(frozen=True)
class Decision:
    """The tag to create (``None``: none) and why."""

    tag: str | None
    reason: str


@dataclass(frozen=True)
class Tagged:
    """What ``Tagger.create`` did: whether the tag now names this commit, and the log line."""

    here: bool
    line: str


def release_body(tag: str, sha: str, needs: dict[str, Any], run_id: str, repo: str) -> str:
    """The nightly release's description: what it is, the proof, and how to install it."""
    proof = ", ".join(f"`{name}` {job.get('result')}" for name, job in sorted(needs.items()))
    return (
        f"Nightly build `{tag}` at `{sha[:7]}`: every job of the night succeeded ({proof}).\n\n"
        f"Night run: https://github.com/{repo}/actions/runs/{run_id}\n\n"
        "This is a nightly build (prerelease). Stable releases are `ppma-vX.Y.0`, every other "
        "Friday. Install this build with `PPMA_CHANNEL=nightly`, or pin it with "
        f"`PPMA_REF={tag}`.\n"
    )


def next_tag(newest: tuple[int, int, int] | None) -> str:
    """The nightly tag after ``newest``: its next patch (``ppma-v0.0.1`` before any tag)."""
    major, minor, patch = newest or (0, 0, 0)
    return f"{TAG_PREFIX}{major}.{minor}.{patch + 1}"


def check_gui_evidence(needs: dict[str, Any], jobs: list[dict[str, Any]]) -> tuple[bool, str]:
    """Ensure required GUI/product evidence ran, was not skipped, and did not fail (#2039)."""
    gui_needs = {name: job for name, job in needs.items() if "gui" in name.lower()}
    for name, job in sorted(gui_needs.items()):
        if job.get("result") == "skipped":
            return False, f"GUI evidence is skipped: {name} was skipped"
        if job.get("result") != "success":
            return False, f"the night is red: {name} did not succeed"

    gui_prefixes = ("gui-fake", "gui controls", "gui-report", "gui /")
    gui_jobs = [
        job
        for job in _newest_jobs(jobs)
        if any(prefix in str(job.get("name")).lower() for prefix in gui_prefixes)
    ]
    if not gui_jobs and not gui_needs:
        return False, "GUI evidence is absent: nightly requires GUI controls evidence"
    for job in gui_jobs:
        conclusion = job.get("conclusion")
        if conclusion == "skipped":
            return False, f"GUI evidence is skipped: {job.get('name')} was skipped"
        if conclusion != "success":
            return False, f"the night is red: {job.get('name')} did not succeed"
        for step in job.get("steps") or []:
            step_name = str(step.get("name", "")).lower()
            step_conclusion = step.get("conclusion")
            is_evidence = any(
                k in step_name for k in ("test", "run", "gui", "evidence", "check", "playwright")
            )
            if is_evidence and step_conclusion == "skipped":
                return False, f"GUI evidence is skipped: step {step.get('name')} was skipped"
            if step_conclusion in ("failure", "cancelled"):
                return False, f"the night is red: step {step.get('name')} did not succeed"
    return True, ""


def check_scenario_coverage(
    scenario_receipt: Any, sha: str, *, receipt_required: bool
) -> tuple[bool, str]:
    """Ensure the lane's required-coverage receipt is present, SHA-bound and PASS (#2039).

    F17: exactly ``PASS`` verifies; a FAIL/BLOCKED verdict, a missing or null verdict
    (an older runner, an omitted field) and a missing/unreadable receipt (F25) all
    refuse. F18: the receipt must name the commit being tagged, or another night's
    PASS evidence could tag a commit whose own coverage failed.
    """
    if not isinstance(scenario_receipt, dict):
        if receipt_required:
            return False, "the scenario receipt is missing or unreadable"
        return True, ""
    receipt_sha = scenario_receipt.get("candidate_sha")
    if receipt_sha != sha:
        return False, (
            "the scenario receipt is not for this commit: "
            f"candidate {str(receipt_sha)[:7]}, tagging {sha[:7]}"
        )
    cov_verdict = scenario_receipt.get("required_coverage_verdict")
    if cov_verdict != "PASS":
        reason = scenario_receipt.get("required_coverage_reason") or cov_verdict or "missing"
        return False, f"required coverage is {cov_verdict or 'missing'}: {reason}"
    # F37: a PASS verdict must name the reviewed coverage manifest it was evaluated
    # against; the receipt step additionally compares the digest with the coverage.yaml
    # at the tagged SHA before this gate ever sees the receipt.
    manifest_digest = scenario_receipt.get("coverage_manifest_sha256")
    if re.fullmatch(r"[0-9a-f]{64}", str(manifest_digest or "")) is None:
        return False, "required coverage manifest digest is missing or malformed"
    return True, ""


def decide(
    *,
    ref: str,
    sha: str,
    needs: dict[str, Any],
    jobs: list[dict[str, Any]],
    tags: dict[str, str],
    compare: Callable[[str], str],
    scenario_receipt: dict[str, Any] | None = None,
    receipt_required: bool = False,
) -> Decision:
    """Whether this nightly run tags ``sha``; ``tags`` maps every ``ppma-v*`` tag to its commit
    and ``compare(tag)`` is the compare API's status of ``tag...sha``."""
    if ref != BASE_REF:
        return Decision(None, f"not main ({ref})")
    gui_ok, gui_reason = check_gui_evidence(needs, jobs)
    if not gui_ok:
        return Decision(None, gui_reason)
    cov_ok, cov_reason = check_scenario_coverage(
        scenario_receipt, sha, receipt_required=receipt_required
    )
    if not cov_ok:
        return Decision(None, cov_reason)
    # F27: scenarios-live runs only with the soak (SOAK_NIGHTLY); a 'skipped' lane means
    # the coverage gate stays off tonight, never a red night -- and a night without the
    # lane has no soak either, so proved() refuses it as partial regardless.
    failed = sorted(
        name
        for name, job in needs.items()
        if job.get("result") != "success"
        and not (name == "scenarios-live" and job.get("result") == "skipped")
    )
    if failed:
        return Decision(None, f"the night is red: {', '.join(failed)} did not succeed")
    if not proved(jobs):
        return Decision(None, "the night was partial: the soak and the live tests did not both run")
    here = sorted(tag for tag, tagged in tags.items() if tagged == sha and released([tag]))
    if here:
        return Decision(None, f"{sha[:7]} is already tagged {', '.join(here)}")
    versions = released(list(tags))
    if not versions:
        return Decision(next_tag(None), "the first tag")
    newest = TAG_PREFIX + _text(versions[-1])
    status = compare(newest)
    if status != "ahead":
        return Decision(None, f"the run is stale: {sha[:7]} is {status} of {newest}")
    tag = next_tag(versions[-1])
    if tag in tags:  # cannot happen while `newest` is the highest; never move it if it does
        return Decision(None, f"{tag} already exists on {tags[tag][:7]}; left as it is")
    return Decision(tag, f"the night is green and full; {sha[:7]} follows {newest}")


class Tagger:
    """The API calls of the job, on one repository."""

    def __init__(self, gh: GitHub) -> None:
        self.gh = gh

    def tags(self) -> dict[str, str]:
        """Every ``ppma-v*`` tag and the commit it names (lightweight tags: the ref's object)."""
        refs = self.gh.call("GET", f"/git/matching-refs/tags/{TAG_PREFIX}") or []
        found = {}
        for item in refs:
            obj = item.get("object") or {}
            sha = str(obj.get("sha"))
            if obj.get("type") == "tag":  # an annotated tag: the commit it points at
                sha = str((self.gh.call("GET", f"/git/tags/{sha}") or {})["object"]["sha"])
            found[str(item["ref"]).removeprefix("refs/tags/")] = sha
        return found

    def compare(self, tag: str, sha: str) -> str:
        """The compare API's status of ``tag...sha`` (``ahead``: ``tag`` is an ancestor)."""
        data = self.gh.call("GET", f"/compare/{tag}...{sha}?per_page=1") or {}
        return str(data.get("status"))

    def jobs(self, run_id: str) -> list[dict[str, Any]]:
        """Every attempt's jobs of this run, with their steps and ``run_attempt`` (#1316).

        The default, ``latest``, holds only the attempt whose jobs last ran, and a "Re-run
        failed jobs" of the ``tag`` job alone makes that attempt hold nothing but itself.
        """
        return self.gh.pages(f"/actions/runs/{run_id}/jobs?filter=all", key="jobs", limit=2)

    def create(self, tag: str, sha: str) -> Tagged:
        """Create ``tag`` on ``sha`` once; never move an existing one."""
        try:
            self.gh.call("POST", "/git/refs", {"ref": f"refs/tags/{tag}", "sha": sha})
        except urllib.error.HTTPError as exc:
            if exc.code != 422:
                raise
            existing = self.tags().get(tag)
            if existing == sha:
                return Tagged(True, f"{tag} was already on {sha[:7]}")
            print(f"::warning::{tag} already exists on {str(existing)[:7]}; not moved")
            return Tagged(False, f"{tag} exists on {str(existing)[:7]}; left as it is")
        return Tagged(True, f"tagged {tag} on {sha[:7]}")

    def published(self, tag: str) -> bool:
        """Whether ``tag`` already has a release (a read; a 404 is the answer "no")."""
        try:
            return bool(self.gh.call("GET", f"/releases/tags/{tag}"))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            return False

    def publish(self, tag: str, sha: str, *, needs: dict[str, Any], run_id: str) -> str:
        """Publish the tag's prerelease once. Never raises: the tag is already made and must be
        reported even when the release call fails (the job is ``continue-on-error``)."""
        body = release_body(tag, sha, needs, run_id, self.gh.repo)
        try:
            self.gh.call(
                "POST",
                "/releases",
                {
                    "tag_name": tag,
                    "target_commitish": sha,
                    "name": tag,
                    "body": body,
                    "prerelease": True,
                    "make_latest": "false",
                },
            )
        except urllib.error.HTTPError as exc:
            if exc.code != 422:  # 422: a release on this tag is already there
                print(f"::warning::nightly release {tag} was refused ({exc.code}); the tag stands")
                return f"{tag} release not published ({exc.code}); the tag stands"
            try:
                already = self.published(tag)
            except urllib.error.URLError:  # the read-back fails too: the tag still stands
                already = False
            if already:
                return f"{tag} release already exists"
            print(f"::warning::nightly release {tag} was refused (422) and is not readable")
            return f"{tag} release not published (422); the tag stands"
        except urllib.error.URLError as exc:
            print(f"::warning::nightly release {tag}: {exc}; the tag stands")
            return f"{tag} release not published (offline); the tag stands"
        return f"published {tag} as a prerelease"


def run(
    gh: GitHub,
    *,
    ref: str,
    sha: str,
    run_id: str,
    needs: dict[str, Any],
    dry: bool,
    scenario_receipt: dict[str, Any] | None = None,
    receipt_required: bool = False,
) -> str:
    """Decide and, unless ``dry``, tag and publish; the line for the log and the run summary."""
    tagger = Tagger(gh)
    jobs = tagger.jobs(run_id) if ref == BASE_REF and needs else []
    tags = tagger.tags()
    decision = decide(
        ref=ref,
        sha=sha,
        needs=needs,
        jobs=jobs,
        tags=tags,
        compare=lambda tag: tagger.compare(tag, sha),
        scenario_receipt=scenario_receipt,
        receipt_required=receipt_required,
    )
    if decision.tag is None:
        return f"nightly tag: none ({decision.reason})"
    if dry:
        return (
            f"nightly tag: would tag {decision.tag} on {sha[:7]} and publish its prerelease "
            f"({decision.reason})"
        )
    tagged = tagger.create(decision.tag, sha)
    if not tagged.here:  # the name is on another commit: its release is not ours to publish
        return f"nightly tag: {tagged.line} ({decision.reason})"
    published = tagger.publish(decision.tag, sha, needs=needs, run_id=run_id)
    return f"nightly tag: {tagged.line}; {published} ({decision.reason})"


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``nightly.yml``'s ``tag`` job."""
    parser = argparse.ArgumentParser(prog="ci_nightly_tag", description=__doc__)
    parser.add_argument("--needs", required=True, help="toJSON(needs) of the tag job")
    parser.add_argument("--dry-run", action="store_true", help="read only, tag nothing")
    parser.add_argument(
        "--scenario-receipt",
        type=str,
        default=None,
        help="path to scenario execution receipt JSON",
    )
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    # F25: parse inside the job and fail closed. A malformed, unreadable or non-object
    # receipt must refuse the tag with a reason, not crash with a traceback or pass as
    # an empty dict.
    receipt_required = bool(args.scenario_receipt)
    receipt_data: Any = None
    if args.scenario_receipt:
        try:
            with open(args.scenario_receipt, encoding="utf-8") as f:
                receipt_data = json.load(f)
        except (OSError, ValueError) as exc:
            print(f"::warning::scenario receipt unreadable: {exc}", file=sys.stderr)
    try:
        line = run(
            gh,
            ref=os.environ.get("GITHUB_REF", ""),
            sha=os.environ["GITHUB_SHA"],
            run_id=os.environ["GITHUB_RUN_ID"],
            needs=json.loads(args.needs),
            dry=args.dry_run,
            scenario_receipt=receipt_data,
            receipt_required=receipt_required,
        )
    except (ValueError, KeyError, urllib.error.URLError) as exc:
        print(f"::error::nightly tag: {exc}", file=sys.stderr)
        return 1
    print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"## Nightly tag\n\n{line}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
