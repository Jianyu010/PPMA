"""Promote the probation cases one green Weekly proved (§11.1, §3.1).

The standard's lifecycle table says a probation case enters ``active`` "after one green weekly …
the weekly job opens one PR promoting all of them". Until now nothing implemented that half, so
every case that landed stayed ``probation`` for ever and the counted verdicts rested on the few
seed cases that entered as ``active``.

The evidence is the Weekly's own ``scenario-execution.json``, one report per row it ran. A report
counts only when it comes from a green Weekly or biweekly lane and is bound to a full candidate
SHA. A case promotes only when

- it is ``probation`` in the tree,
- the report holds a verdict for it on a row it declares (``fake`` for a deterministic case, the
  report's own backend otherwise, and the report's platform in its platforms),
- that verdict is ``PASS``, still decided, and carries no hard-invariant failure (§13), and
- the digest the run executed is still the case's ``case_hash``: an edit that changes behaviour
  re-enters probation, and the old run proves nothing about the new case (§7.6).

Nothing here is a release or rollout claim: a promoted case counts toward the cadence verdicts,
which is exactly what a green Weekly proved about it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from scripts.ci_gate import GitHub
from tests.scenarios.schema import (
    Case,
    Scenario,
    ValidationProblem,
    fake_only,
    load_reservoir,
)

BRANCH = "scenario-promotion/weekly"
TITLE = "test(scenarios): promote the cases a green Weekly proved (§11.1)"

TREE = "main"
"""The PR's base: always ``main``'s head, as the nightly's status summary does."""

RESERVOIR = Path("tests/scenarios")
"""The reservoir's repository-relative path: the contents and trees APIs take no host path."""

STATUS_LINE = re.compile(r"(?m)^(status:[ \t]*)probation([ \t]*(?:#.*)?)$")
"""The one line a promotion rewrites; anything else in the file stays byte-for-byte."""

SHA = re.compile(r"[0-9a-f]{40}")
IDENTITY = "the report names a case that does not exist in the tree"


@dataclass(frozen=True)
class Promotion:
    """One case the Weekly proved and the tree still holds in probation."""

    scenario: str
    case: str
    path: Path
    digest: str
    backend: str

    @property
    def identity(self) -> str:
        return f"{self.scenario}/{self.case}"


@dataclass(frozen=True)
class Refusal:
    """A probation case this Weekly did not prove, and why."""

    scenario: str
    case: str
    reason: str

    @property
    def identity(self) -> str:
        return f"{self.scenario}/{self.case}"


def not_green(report: dict[str, Any]) -> str | None:
    """Why a report cannot promote anything, or ``None`` when the Weekly proves its rows.

    The runner's own report never says ``state: PASS``: it is a report-only receipt whose
    run-level state stays ``BLOCKED`` until a policy-approved verifier exists, and that verifier
    would authorize a *release*, which this is not. The lane's greenness is the Weekly job's own
    success — the job that calls this only does so when both lanes ended green — so what is
    checked here is that the report describes that same run: its tier, its candidate and that
    the operator did not cancel it.
    """
    tier = report.get("tier")
    if tier not in ("weekly", "biweekly"):
        return f"a {tier!r} report is not a Weekly"
    if not SHA.fullmatch(str(report.get("candidate_sha") or "")):
        return "the report is not bound to a candidate SHA"
    if report.get("cancelled") is True:
        return "the run was cancelled, so its rows are not decisions"
    if report.get("backend") == "fake" and report.get("platform") != "linux":
        return "a deterministic report must come from the Linux fake lane"
    return None


def _verdicts(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = report.get("case_verdicts") or []
    return {
        f"{row.get('scenario_id')}/{row.get('case_id')}": row
        for row in rows
        if isinstance(row, dict)
    }


def _digests(report: dict[str, Any]) -> dict[str, set[str]]:
    """Every digest the report executed, per case: a case's attempts must agree on one tree."""
    found: dict[str, set[str]] = {}
    for row in report.get("cases") or []:
        if not isinstance(row, dict):
            continue
        identity = f"{row.get('scenario_id')}/{row.get('case_id')}"
        digest = str(row.get("case_sha256") or "")
        if digest:
            found.setdefault(identity, set()).add(digest)
    return found


def _applies(case: Case, report: dict[str, Any]) -> bool:
    """Whether ``report`` executed a row the case declares (§7.1)."""
    backend = str(report.get("backend") or "")
    platform = str(report.get("platform") or "")
    if platform not in case.platforms:
        return False
    if fake_only(case):
        return backend == "fake"
    return backend != "fake" and (backend in case.backends or "any" in case.backends)


def promotable(
    entries: Iterable[tuple[Scenario, list[tuple[Case, str]]]],
    reports: Sequence[dict[str, Any]],
) -> tuple[list[Promotion], list[Refusal]]:
    """The cases one green Weekly proved, and the probation cases it did not."""
    usable = [report for report in reports if not_green(report) is None]
    promoted: list[Promotion] = []
    refused: list[Refusal] = []
    for scenario, cases in entries:
        for case, digest in cases:
            if case.status != "probation":
                continue
            identity = f"{scenario.id}/{case.id}"
            matching = [report for report in usable if _applies(case, report)]
            if not matching:
                refused.append(Refusal(scenario.id, case.id, "no green Weekly ran its row"))
                continue
            report = matching[0]
            verdict = _verdicts(report).get(identity)
            if verdict is None:
                refused.append(Refusal(scenario.id, case.id, "the Weekly holds no verdict for it"))
                continue
            if verdict.get("state") != "PASS":
                refused.append(
                    Refusal(scenario.id, case.id, f"the Weekly said {verdict.get('state')}")
                )
                continue
            if verdict.get("hard_invariant_failed"):
                refused.append(Refusal(scenario.id, case.id, "a hard invariant failed under it"))
                continue
            if not isinstance(verdict.get("decided"), int) or verdict["decided"] < 1:
                refused.append(Refusal(scenario.id, case.id, "the verdict decided no attempt"))
                continue
            executed = _digests(report).get(identity, set())
            if executed != {digest}:
                refused.append(
                    Refusal(scenario.id, case.id, "the case changed since the Weekly ran it")
                )
                continue
            promoted.append(
                Promotion(
                    scenario=scenario.id,
                    case=case.id,
                    # Repository-relative: this value is handed to the contents and trees APIs,
                    # which reject an absolute host path (§11.1).
                    path=RESERVOIR / scenario.id / "cases" / case.id / "case.yaml",
                    digest=digest,
                    backend=str(report.get("backend")),
                )
            )
    return promoted, refused


def verified(
    promoted: Sequence[Promotion],
    head_entries: Iterable[tuple[Scenario, list[tuple[Case, str]]]],
) -> tuple[list[Promotion], list[Refusal]]:
    """The promotions ``main``'s head still holds exactly as the Weekly ran them (§7.6).

    The plan is built from the candidate tree the run executed, but the PR rewrites ``main``'s
    head: a case edited or already promoted there is not the case that PASSed, and flipping it
    would let an edit inherit an old verdict. Such a case is skipped, never raised on — one
    stale case must not cost the others their promotion.
    """
    at_head = {
        f"{scenario.id}/{case.id}": (case, digest)
        for scenario, cases in head_entries
        for case, digest in cases
    }
    kept: list[Promotion] = []
    skipped: list[Refusal] = []
    for item in promoted:
        current = at_head.get(item.identity)
        if current is None:
            skipped.append(Refusal(item.scenario, item.case, f"no longer in {TREE}"))
            continue
        case, digest = current
        if case.status != "probation":
            skipped.append(Refusal(item.scenario, item.case, f"already {case.status} on {TREE}"))
            continue
        if digest != item.digest:
            skipped.append(
                Refusal(item.scenario, item.case, f"changed on {TREE} since the Weekly ran it")
            )
            continue
        kept.append(item)
    return kept, skipped


def promote_text(text: str) -> str | None:
    """The file with its one ``status: probation`` line made ``active``, or ``None``."""
    rewritten, count = STATUS_LINE.subn(r"\g<1>active\g<2>", text)
    return rewritten if count == 1 else None


def plan(
    root: Path, reports: Sequence[dict[str, Any]]
) -> tuple[list[Promotion], list[Refusal], list[str]]:
    """The promotion set, the refusals, and why each report was unusable (if it was).

    These are the cases the *candidate* tree proves; ``verified`` narrows them to what ``main``'s
    head still holds once the PR's base is known.
    """
    problems = [
        f"{report.get('backend')}: {why}" for report in reports if (why := not_green(report))
    ]
    promoted, refused = promotable(load_reservoir(root), reports)
    return promoted, refused, problems


def body(promoted: Sequence[Promotion]) -> str:
    """The PR body: what promoted, on what evidence, and what did not."""
    lines = [
        "One green Weekly proved these probation cases (§11.1), so they enter `active`: a case",
        "that counts toward the cadence verdicts, not only runs. Each row names the run's own",
        "verdict and the backend that proved it.",
        "",
        "| case | backend | verdict |",
        "|---|---|---|",
    ]
    lines += [f"| `{item.identity}` | `{item.backend}` | PASS |" for item in promoted]
    lines += [
        "",
        "A case whose digest changed since the Weekly ran stays in probation: the run proved the",
        "old case, not the new one (§7.6). Quarantined and retired cases are untouched.",
        "",
        "Made from `main`'s head; if it has not merged by the next Weekly, that Weekly remakes it.",
        "",
    ]
    return "\n".join(lines)


class Repo:
    """The REST calls a promotion PR needs, on one repository."""

    def __init__(self, gh: GitHub) -> None:
        self.gh = gh

    def head(self) -> str:
        return str(self.gh.call("GET", f"/git/ref/heads/{TREE}")["object"]["sha"])

    def file(self, path: str, ref: str) -> str | None:
        import base64
        import urllib.error

        try:
            data = self.gh.call("GET", f"/contents/{path}?ref={ref}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        if data.get("encoding") != "base64":
            data = self.gh.call("GET", f"/git/blobs/{data['sha']}")
        if data.get("encoding") != "base64":
            raise ValueError(f"{path} at {ref}: no base64 content ({data.get('encoding')!r})")
        return base64.b64decode(data["content"]).decode("utf-8")

    def commit(self, parent: str, files: dict[str, str], message: str) -> str:
        """One commit on ``parent`` that writes each file."""
        tree = self.gh.call("GET", f"/git/commits/{parent}")["tree"]["sha"]
        entries: list[dict[str, Any]] = []
        for path, content in files.items():
            blob = self.gh.call("POST", "/git/blobs", {"content": content, "encoding": "utf-8"})
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        new_tree = self.gh.call("POST", "/git/trees", {"base_tree": tree, "tree": entries})
        made = self.gh.call(
            "POST",
            "/git/commits",
            {"message": message, "tree": new_tree["sha"], "parents": [parent]},
        )
        return str(made["sha"])

    def point(self, sha: str) -> None:
        import urllib.error

        try:
            self.gh.call("PATCH", f"/git/refs/heads/{BRANCH}", {"sha": sha, "force": True})
        except urllib.error.HTTPError as exc:
            if exc.code not in (404, 422):
                raise
            self.gh.call("POST", "/git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": sha})

    def open_pull(self) -> dict[str, Any] | None:
        for pull in self.gh.pages(f"/pulls?state=open&base={TREE}"):
            repo = str(((pull["head"].get("repo") or {}).get("full_name")) or "")
            if pull["head"]["ref"] == BRANCH and repo == self.gh.repo:
                return pull
        return None

    def create_pull(self, text: str) -> int:
        made = self.gh.call(
            "POST", "/pulls", {"title": TITLE, "head": BRANCH, "base": TREE, "body": text}
        )
        return int(made["number"])

    def update_pull(self, number: int, text: str) -> None:
        self.gh.call("PATCH", f"/pulls/{number}", {"title": TITLE, "body": text})

    def close_pull(self, number: int) -> None:
        self.gh.call("PATCH", f"/pulls/{number}", {"state": "closed"})


class Publisher(Protocol):
    """The calls ``open_pr`` makes; ``Repo`` is the real one, a test answers without REST."""

    def open_pull(self) -> dict[str, Any] | None: ...

    def head(self) -> str: ...

    def file(self, path: str, ref: str) -> str | None: ...

    def commit(self, parent: str, files: dict[str, str], message: str) -> str: ...

    def point(self, sha: str) -> None: ...

    def create_pull(self, text: str) -> int: ...

    def update_pull(self, number: int, text: str) -> None: ...

    def close_pull(self, number: int) -> None: ...


def open_pr(repo: Publisher, promoted: Sequence[Promotion], *, dry_run: bool = False) -> str:
    """Commit the promotions to ``BRANCH`` and open or update the PR; close it when empty.

    A case whose ``case.yaml`` is missing or no longer says ``probation`` at ``main``'s head is
    skipped and named, never raised on: the verified plan and the head can still race, and one
    case moving must not cost the others their promotion.
    """
    pull = repo.open_pull()
    head = repo.head()
    writes: dict[str, str] = {}
    skipped: list[str] = []
    for item in promoted:
        current = repo.file(item.path.as_posix(), head)
        if current is None:
            skipped.append(f"{item.identity} missing on {TREE}")
            continue
        changed = promote_text(current)
        if changed is None:
            skipped.append(f"{item.identity} has no single `status: probation` line")
            continue
        writes[item.path.as_posix()] = changed
    note = f"; skipped {len(skipped)}: {', '.join(skipped)}" if skipped else ""
    if not writes:
        if pull is not None and not dry_run:
            repo.close_pull(int(pull["number"]))
            return f"pr: nothing to promote; closed #{pull['number']}{note}"
        return f"pr: nothing to promote{note}"
    if dry_run:
        return f"pr: would promote {len(writes)} cases on {head[:7]}{note}"
    sha = repo.commit(head, writes, TITLE)
    repo.point(sha)
    text = body([item for item in promoted if item.path.as_posix() in writes])
    if pull is None:
        return f"pr: #{repo.create_pull(text)} promotes {len(writes)} cases{note}"
    repo.update_pull(int(pull["number"]), text)
    return f"pr: #{pull['number']} promotes {len(writes)} cases (updated){note}"


def token_from_env(explicit: str | None) -> str:
    """The PR token: the flag, else the runner's ``GH_TOKEN``, else ``GITHUB_TOKEN``.

    GitHub Actions does not export ``GITHUB_TOKEN`` on its own, and the promotion step hands the
    owner's token to the script as ``GH_TOKEN`` (a PR that should start checks needs it, #2159),
    so reading only ``GITHUB_TOKEN`` would leave the ``pr`` command without a credential.
    """
    return explicit or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for ``cadence-evidence.yml`` and for a local run."""
    parser = argparse.ArgumentParser(description="promote the cases a green Weekly proved")
    parser.add_argument("command", choices=("plan", "pr"))
    parser.add_argument(
        "--report", type=Path, action="append", required=True, help="a scenario-execution.json"
    )
    parser.add_argument("--root", type=Path, default=RESERVOIR)
    parser.add_argument(
        "--head-root",
        type=Path,
        help=f"pr: a checkout of {TREE}'s head; the plan is re-verified against its tree",
    )
    parser.add_argument("--out", type=Path, help="plan: write the decision JSON here")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--token", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    reports: list[dict[str, Any]] = []
    for path in args.report:
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"scenario promote: {path} unreadable: {exc}", file=sys.stderr)
            return 2
        if not isinstance(loaded, dict):
            print(f"scenario promote: {path} is not a report", file=sys.stderr)
            return 2
        reports.append(loaded)
    promoted, refused, problems = plan(args.root, reports)
    summary = {
        "promoted": [
            {"case": item.identity, "backend": item.backend, "digest": item.digest}
            for item in promoted
        ],
        "refused": [{"case": item.identity, "reason": item.reason} for item in refused],
        "problems": problems,
    }
    if args.out is not None:
        args.out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for problem in problems:
        print(f"::warning::promotion report unusable: {problem}", file=sys.stderr)
    print(
        f"scenario promote: {len(promoted)} to promote, {len(refused)} refused "
        f"({', '.join(item.identity for item in refused) or 'none'})"
    )
    if args.command == "plan":
        return 0
    token = token_from_env(args.token)
    if not args.repo or not token or args.head_root is None:
        print(
            "scenario promote: --repo, a token and --head-root are required for `pr`",
            file=sys.stderr,
        )
        return 2
    try:
        head_entries = load_reservoir(args.head_root)
    except ValidationProblem as exc:
        print(f"scenario promote: {TREE}'s tree unreadable: {exc}", file=sys.stderr)
        return 2
    verified_items, skipped = verified(promoted, head_entries)
    for item in skipped:
        print(f"::warning::promotion skipped {item.identity}: {item.reason}", file=sys.stderr)
    result = open_pr(Repo(GitHub(args.repo, token)), verified_items, dry_run=args.dry_run)
    print(f"scenario promote: {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
