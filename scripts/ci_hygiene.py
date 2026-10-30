"""PR hygiene (CI tier 1): validate PR metadata, changed paths and scenario policy offline."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent

ISSUE_LINK = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|part of|refs?)\s+(?:[\w.-]+/[\w.-]+)?#\d+",
    re.IGNORECASE,
)
TITLE = re.compile(
    r"^(?:feat|fix|docs|refactor|test|ci|chore)"
    r"(?:\([a-z0-9][a-z0-9,/._-]*\))?!?: \S.*$"
)
CI_SENSITIVE = (
    ".github/",
    "Makefile",
    "scripts/ci_",
    "scripts/scenario_",
    "ci/",
    "uv.lock",
    "pnpm-lock.yaml",
    ".pre-commit-config.yaml",
)

# Issue #1370 is a permanent, canonical index view, not a feature implementation tracker.
PROTECTED_RESERVOIR_ISSUE = 1370
# #1283 D2 is undecided. Do not silently promote this to a failing release/PR gate.
SCENARIO_POLICY_MODE = "report-only"
CLOSING_REF = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+"
    r"(?:(?P<repo>[\w.-]+/[\w.-]+))?#(?P<issue>[1-9]\d*)\b",
    re.IGNORECASE,
)
USE_CASES_LINE = re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:\[[ xX]\]\s*)?Use cases\s*:\s*(.*?)\s*$")
CASE_REFERENCE = re.compile(r"[a-z0-9][a-z0-9_-]*/[a-z0-9][a-z0-9_-]*\Z")
YAML_STATUS_RETIRED = re.compile(r"(?m)^status:\s*[\"']?retired[\"']?\s*(?:#.*)?$")
YAML_REASON = re.compile(r"(?m)^retired_reason:\s*(.+?)\s*$")


@dataclass
class Report:
    """What the hygiene check found."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class ScenarioPolicyContext:
    """Trusted, already-fetched GitHub metadata; the evaluator never uses the network."""

    repository: str
    issue_labels: dict[int, set[str] | None]
    changed_statuses: dict[str, str] = field(default_factory=dict)
    maintainer_approved: bool = False
    mode: str = SCENARIO_POLICY_MODE
    # PR title and complete commit messages, bound to the current HEAD by ci_api.
    protected_sources: tuple[str, ...] = ()


def closing_issues(body: str | None, repository: str) -> set[int]:
    """Only GitHub closing keywords targeting this repository are policy inputs."""
    return {
        int(m.group("issue"))
        for m in CLOSING_REF.finditer(body or "")
        if not m.group("repo") or m.group("repo").casefold() == repository.casefold()
    }


def _checked_in_regular_file(root: Path, file: Path) -> bool:
    """Only ordinary checked-in files, never symlink aliases or paths outside the tree."""
    try:
        relative = file.relative_to(root)
    except ValueError:
        return False
    current = root
    for component in relative.parts:
        current = current / component
        if current.is_symlink():
            return False
    return file.is_file() and file.resolve().is_relative_to(root.resolve())


def _declared_fixture(case_yaml: str, relative_path: str) -> bool:
    """Conservatively recognize simple checked-in YAML fixture lists, not stray files.

    This stdlib-only hygiene check is advisory; the canonical YAML schema is still
    validated separately by ``python -m tests.scenarios check``.
    """
    lines = case_yaml.splitlines()
    for index, line in enumerate(lines):
        match = re.fullmatch(r"fixtures:\s*(.*)", line)
        if not match:
            continue
        # YAML flow lists may have trailing inline comments.
        value = match.group(1).split(" #", 1)[0].strip()
        if value.startswith("[") and value.endswith("]"):
            return relative_path in {item.strip().strip("\"'") for item in value[1:-1].split(",")}
        if value:
            return False
        for item in lines[index + 1 :]:
            if item.strip() and not item[0].isspace():
                break
            entry = re.fullmatch(r"\s+-\s+([^#]+?)\s*(?:#.*)?", item)
            if entry and entry.group(1).strip().strip("\"'") == relative_path:
                return True
        return False
    return False


def _scenario_case_change(path: str, status: str, root: Path) -> bool:
    """Only a real, non-retired case or one of its fixtures counts as coverage."""
    if status == "removed":
        return False
    parts = PurePosixPath(path).parts
    if (
        len(parts) < 6
        or parts[:2] != ("tests", "scenarios")
        or parts[3] != "cases"
        or ".." in parts
    ):
        return False
    file = root / path
    if not _checked_in_regular_file(root, file):
        # Neither absent paths nor symlinks (even into the repository) prove a real case.
        return False
    case_dir = root.joinpath(*parts[:5])
    # The current #1285 schema validates case.yaml only. Do not count case.md until
    # #1291 adds offline validation for manual cases (otherwise an arbitrary Markdown
    # file could satisfy a feature's regression obligation).
    case_file = case_dir / "case.yaml"
    if not _checked_in_regular_file(root, case_file):
        return False
    case_yaml = case_file.read_text(encoding="utf-8")
    if YAML_STATUS_RETIRED.search(case_yaml):
        return False
    if len(parts) == 6 and parts[-1] == "case.yaml":
        return True
    # An arbitrary new file below fixtures/ is not a new/updated regression case:
    # it must be referenced by this case's canonical fixture list.
    return (
        len(parts) >= 7
        and parts[5] == "fixtures"
        and _declared_fixture(case_yaml, "/".join(parts[5:]))
    )


def _reason_is_meaningful(reason: str) -> bool:
    """A template placeholder or generic waiver cannot count as a reviewed reason."""
    clean = reason.strip().strip("\"' .")
    folded = clean.casefold()
    placeholders = {"todo", "tbd", "<reason>", "<concrete reason>", "...", "…"}
    # Do not accept unfinished template tokens padded with explanatory text.
    if re.search(r"<\s*(?:concrete\s+)?reason\s*>", clean, re.IGNORECASE):
        return False
    if re.match(r"^(?:todo|tbd)\b", clean, re.IGNORECASE):
        return False
    return (
        len(clean) >= 8
        and folded not in placeholders
        and folded not in {"because", "not needed", "n/a", "none", "no tests"}
        and not re.fullmatch(r"<(?:[^<>]+)>", clean)
    )


# The weekly case audit (#2104) applies the same waiver and fixture rules; keep one definition.
reason_is_meaningful = _reason_is_meaningful
declared_fixture = _declared_fixture


def use_case_declaration(body: str) -> tuple[str | None, str | None]:
    """Parse exactly one canonical Use cases line, rejecting unfinished templates."""
    matches = list(USE_CASES_LINE.finditer(body or ""))
    if len(matches) != 1:
        return None, "PR body needs exactly one 'Use cases:' declaration (no duplicates)."
    value = matches[0].group(1).strip()
    waiver = re.fullmatch(r"not needed\s*,\s*because\s+(.+)", value, re.IGNORECASE)
    if waiver:
        if _reason_is_meaningful(waiver.group(1)):
            return "not needed", None
        return None, "Use cases: not needed, because needs a concrete non-placeholder reason."
    cases = re.fullmatch(r"(added|updated)\s+(.+)", value, re.IGNORECASE)
    if cases and all(CASE_REFERENCE.fullmatch(item.strip()) for item in cases.group(2).split(",")):
        return cases.group(1).lower(), None
    return None, (
        "Use cases must be 'added <scenario/case>', 'updated <scenario/case>', "
        "or 'not needed, because <concrete reason>'; TODO/placeholders are invalid."
    )


def use_case_action(body: str) -> str | None:
    """Return the trusted syntax category, never a second Scenarios waiver token."""
    return use_case_declaration(body)[0]


def _policy_problem(report: Report, message: str, mode: str) -> None:
    if mode == "enforce":
        report.errors.append(message)
    else:
        report.warnings.append("scenario policy (report-only): " + message)


def _retirement_problems(
    report: Report, changed: list[str], root: Path, statuses: dict[str, str], mode: str
) -> None:
    for path in changed:
        parts = PurePosixPath(path).parts
        if not (
            (
                len(parts) == 4
                and parts[:2] == ("tests", "scenarios")
                and parts[-1] == "scenario.yaml"
            )
            or (
                len(parts) == 6
                and parts[:2] == ("tests", "scenarios")
                and parts[3] == "cases"
                and parts[-1] == "case.yaml"
            )
        ):
            continue
        if statuses.get(path) == "removed":
            _policy_problem(
                report,
                f"{path}: deletion loses retirement history; retain the YAML with status: retired "
                "and retired_reason (and preserve the floor-tier case).",
                mode,
            )
            continue
        file = root / path
        if not _checked_in_regular_file(root, file):
            _policy_problem(
                report,
                f"{path}: changed scenario YAML is absent from the checked-out tree "
                "or is a symlink; verify the PR head and changed-file metadata match.",
                mode,
            )
            continue
        content = file.read_text(encoding="utf-8")
        if YAML_STATUS_RETIRED.search(content):
            reason = YAML_REASON.search(content)
            value = reason.group(1).strip().strip("\"' .") if reason else ""
            if (
                not value
                or value.startswith("#")
                or value.casefold() in {"null", "none", "~", "todo", "tbd"}
            ):
                _policy_problem(report, f"{path}: retired entry needs retired_reason.", mode)


def check_scenarios(
    body: str, changed: list[str], root: Path, context: ScenarioPolicyContext
) -> Report:
    """Offline feature-close/partial-PR/declaration/retirement checks.

    The reservoir closing-keyword guard is always an error. All other new rules are warnings
    until the owner decides #1283 D2. Schema floor validation stays in ``make check``.
    """
    report = Report()
    # A merge can close issues from the PR title or commit messages too.
    # The API adapter provides the complete HEAD-bound source set.
    closing = closing_issues(body, context.repository)
    for source in context.protected_sources:
        closing.update(closing_issues(source, context.repository))
    if PROTECTED_RESERVOIR_ISSUE in closing:
        report.errors.append(
            f"Protected scenario reservoir #{PROTECTED_RESERVOIR_ISSUE} must never be closed "
            "by PR keywords. Replace Closes/Fixes/Resolves with Refs/Part of."
        )
    _retirement_problems(report, changed, root, context.changed_statuses, context.mode)
    feature_closings = {
        n
        for n in closing
        if context.issue_labels.get(n) is not None
        and "type/feature" in (context.issue_labels[n] or set())
    }
    unknown = closing - context.issue_labels.keys() | {
        n for n in closing if context.issue_labels.get(n) is None
    }
    unknown.discard(PROTECTED_RESERVOIR_ISSUE)
    if unknown:
        _policy_problem(
            report,
            f"cannot verify linked issue labels for {sorted(unknown)}; do not infer non-feature.",
            context.mode,
        )
    action, declaration_problem = use_case_declaration(body)
    if declaration_problem:
        _policy_problem(report, declaration_problem, context.mode)
    if feature_closings:
        declaration = USE_CASES_LINE.search(body)
        declared = (
            {item.strip() for item in declaration.group(1).split(None, 1)[1].split(",")}
            if declaration and action in {"added", "updated"}
            else set()
        )
        has_case = any(
            _scenario_case_change(p, context.changed_statuses.get(p, "modified"), root)
            and f"{PurePosixPath(p).parts[2]}/{PurePosixPath(p).parts[4]}" in declared
            for p in changed
        )
        if not (
            (has_case and action in {"added", "updated"})
            or (action == "not needed" and context.maintainer_approved)
        ):
            _policy_problem(
                report,
                f"Closing feature issue(s) {sorted(feature_closings)} requires a changed "
                "tests/scenarios case and a matching added/updated declaration, or "
                "'Use cases: not needed, because <reason>' plus a maintainer APPROVED "
                "review on the current PR HEAD.",
                context.mode,
            )
    return report


def check(
    title: str,
    body: str,
    changed: list[str],
    root: Path = ROOT,
    *,
    scenario_context: ScenarioPolicyContext | None = None,
) -> Report:
    """Apply every rule to one PR's title, body and changed paths."""
    report = Report()
    body = body or ""
    if not ISSUE_LINK.search(body):
        report.errors.append(
            "The PR body links no issue. Add `Closes #n` (or `Part of #n`): issue first, PR next."
        )
    if not TITLE.match(title.strip()):
        report.errors.append(
            f"The title {title!r} is not a Conventional Commit: "
            "`feat|fix|docs|refactor|test|ci|chore(<scope>): summary`."
        )
    sensitive = sorted({p for p in changed if p.startswith(CI_SENSITIVE)})
    if sensitive:
        report.warnings.append(
            "CI-sensitive files changed; they decide what the gate runs, review them first: "
            + ", ".join(sensitive)
        )
    if (root / "contracts" / "generated").is_dir():
        generated = any(p.startswith("contracts/generated/") for p in changed)
        source = any(p.startswith("contracts/src/") for p in changed)
        version_input = "contracts/pyproject.toml" in changed
        if generated and not (source or version_input):
            report.errors.append(
                "contracts/generated/ changed without a contracts/src/ or contracts/pyproject.toml "
                "change: generated files are never hand-edited; change the inputs and run "
                "`make contracts`."
            )
        if source and "docs/contract.md" not in changed:
            report.warnings.append("contracts/src/ changed without docs/contract.md (§6 step 3).")
    # The protected index is never closable, including local CLI runs without API metadata.
    if scenario_context is None:
        if PROTECTED_RESERVOIR_ISSUE in (
            closing_issues(body, "Jianyu010/PPMA") | closing_issues(title, "Jianyu010/PPMA")
        ):
            report.errors.append(
                f"Protected scenario reservoir #{PROTECTED_RESERVOIR_ISSUE} must never be closed."
            )
    else:
        policy_report = check_scenarios(body, changed, root, scenario_context)
        report.errors.extend(policy_report.errors)
        report.warnings.extend(policy_report.warnings)
    return report


def changed_files(base: str) -> list[str]:
    """Paths changed on this branch since it left ``base`` (three-dot diff)."""
    result = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"hygiene: git diff {base}...HEAD failed: {result.stderr.strip()}")
    return [line for line in result.stdout.splitlines() if line]


def _from_event(path: str) -> tuple[str, str, str]:
    event = json.loads(Path(path).read_text(encoding="utf-8"))
    pr = event["pull_request"]
    return pr.get("title") or "", pr.get("body") or "", "origin/" + pr["base"]["ref"]


def _from_gh() -> tuple[str, str, str]:
    result = subprocess.run(
        ["gh", "pr", "view", "--json", "title,body,baseRefName"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"hygiene: gh pr view failed: {result.stderr.strip()}")
    pr = json.loads(result.stdout)
    return pr["title"], pr["body"], "origin/" + pr["baseRefName"]


def main(
    argv: list[str] | None = None, *, scenario_context: ScenarioPolicyContext | None = None
) -> int:
    """Run the rules for the PR in the event, from gh, or from flags; 1 on errors."""
    parser = argparse.ArgumentParser(prog="ci_hygiene", description="PR hygiene (CI tier 1)")
    parser.add_argument("--from-gh", action="store_true", help="read the current branch's PR")
    parser.add_argument("--title")
    parser.add_argument("--body", default="")
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args(argv)
    if args.title is not None:
        title, body, base = args.title, args.body, args.base
    elif args.from_gh:
        title, body, base = _from_gh()
    elif os.environ.get("GITHUB_EVENT_PATH"):
        title, body, base = _from_event(os.environ["GITHUB_EVENT_PATH"])
    else:
        parser.error("give --title/--body, --from-gh, or run in a pull_request workflow")
    local_without_api = args.from_gh and scenario_context is None
    if local_without_api:
        # gh pr view lacks complete commit messages, issue labels and approval
        # provenance. Do not certify an enforce-mode PR from partial metadata.
        scenario_context = ScenarioPolicyContext(
            repository=os.environ.get("GITHUB_REPOSITORY", "Jianyu010/PPMA"),
            issue_labels={},
            protected_sources=(title,),
            mode=SCENARIO_POLICY_MODE,
        )
    report = check(title, body, changed_files(base), scenario_context=scenario_context)
    if local_without_api and scenario_context is not None:
        _policy_problem(
            report,
            "local --from-gh lacks complete commit, issue-label and approval metadata; "
            "use scripts/ci_api.py hygiene --pr N for authoritative validation.",
            scenario_context.mode,
        )
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    for warning in report.warnings:
        print(f"::warning title=PR hygiene::{warning}" if in_ci else f"hygiene: warning: {warning}")
    for error in report.errors:
        print(f"::error title=PR hygiene::{error}" if in_ci else f"hygiene: error: {error}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        lines = ["## PR hygiene", ""]
        lines += [f"- ❌ {e}" for e in report.errors] + [f"- ⚠️ {w}" for w in report.warnings]
        lines += ["- ✅ all rules hold"] if not (report.errors or report.warnings) else []
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    if not report.errors:
        print("hygiene: ok" + (f" ({len(report.warnings)} warning(s))" if report.warnings else ""))
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
