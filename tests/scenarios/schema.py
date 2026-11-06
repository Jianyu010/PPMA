"""Strict, network-free validation and identity of PPMA regression scenarios."""

from __future__ import annotations

import ast
import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal, cast

import yaml  # type: ignore[import-untyped]  # PyYAML is supplied by the dev toolchain.
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from tests.scenarios.shapes import (
    PREDICATE_KINDS,
    ShapeError,
    validate_predicate,
    validate_step,
)

TIERS = ("nightly", "weekly", "biweekly", "manual")
FAMILIES = frozenset(
    {
        "core",
        "apps",
        "history",
        "backends",
        "missions",
        "install",
        "gui",
        "linking",
        "desktop",
        "contract",
        "runtime",
        "data",
        "trace",
    }
)
PLATFORMS = frozenset({"linux", "macos", "windows"})
# `fake` is the deterministic `ppma serve --profile fake` row (§13 D7); `any` never matches it.
BACKENDS = frozenset({"any", "openai-compat", "claude-code", "jiuwenswarm", "fake"})
# The live row the nightly and weekly run on (§1, §15); a nightly or weekly floor needs it,
# or a fake-only case on Linux (§11.1 item 4).
LIVE_ROW_BACKENDS = frozenset({"any", "openai-compat"})
STEP_KINDS = frozenset(
    {
        "event",
        "request",
        "import",
        "answer",
        "wait",
        "parallel",
        "gui",
        "link",
        "install",
        "restart",
        "reload",
        "engine",
        "sync",
        "perturb",
        # The plans/time row (#2043): a controlled clock, owner pins, the interruption
        # release poll and a mid-case assertion; ``plans_entrypoint`` executes them.
        "clock",
        "pin",
        "poll",
        "assert",
        "flow",
        # #2044 nightly data-safety row (``backup_entrypoint``): a copy step, a restore
        # step that may target another root or expect a refusal, and a budget-ledger op.
        "backup",
        "restore",
        "money",
        "outcome",
        "burst",
    }
)
NIGHTLY_CALL_BUDGET = 300
# 2026-11-06 (#2061): the M6 benchmark pack lands on the nightly row — two anchored pack
# cases at the four-repeat reserve (16 minutes) beside the retained anchors (44 minutes at
# 2x) — and spec §17.3's shadow-pool invariant needs one non-anchor live nightly case, which
# no remaining minute fits at 45 (the arithmetic is in the PR body; tests/ci/
# test_ci_scenario_select.py::test_the_checked_in_night_has_something_to_shadow fails with
# any 45-minute arrangement). By owner decision 2026-11-06 (relayed by the M6 orchestrator;
# flagged prominently in #2061's PR body, the same pattern as the fake budget's 45 -> 120 ->
# 140), the cap moves 45 -> 60 as a one-time, recorded exception to §17.3's "never raise the
# cap". Per-case budget.minutes stays le=45; the pack is the only content this lane admits
# without another owner budget.
NIGHTLY_MINUTE_BUDGET = 60
# Fake-only cases run in their own parallel nightly job, outside the live budget (§13 D7).
# 2026-11-04 (#2045, owner review in the PR): the M6 connector-smoke row adds one required
# nightly case per supported connector plus one revoked-grant row (3 min each, doubled for
# the one-retry reserve), so the fake job's admission cap moves 45 -> 120 — the coordinated
# target the parallel M6 sessions agreed in the shared notes (#2041-#2046 all add nightly
# fake rows; #2043 reserves 16 of the 75 added minutes, this PR 48). 2026-11-04 later
# (#2043 again, owner review in the PR): the day's remaining M6 merges (#2040-#2042,
# #2044-#2046 nightly rows) filled the 120 headroom to 118, so the cap moves 120 -> 140;
# the lane runs in parallel and every case still executes in seconds.
NIGHTLY_FAKE_MINUTE_BUDGET = 140
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class StrictModel(BaseModel):
    """Reject typos/unknown keys instead of silently dropping test expectations."""

    model_config = ConfigDict(extra="forbid", strict=True)


def slug(value: str) -> str:
    """Validate an immutable, path-safe identifier."""
    if len(value) > 48 or not SLUG_RE.fullmatch(value):
        raise ValueError("must be a lower-case slug, at most 48 chars")
    return value


class Budget(StrictModel):
    """Caps used for offline admission and future runtime enforcement."""

    calls: int = Field(ge=1, le=300)
    minutes: int = Field(ge=1, le=45)


class Quarantine(StrictModel):
    """Time-limited, owner-accountable exclusion from votes."""

    owner: str = Field(min_length=2)
    since: date
    until: date
    reason: str = Field(min_length=4)

    @model_validator(mode="after")
    def valid_window(self) -> Quarantine:
        if self.since > date.today() or not self.since <= self.until <= self.since + timedelta(
            days=14
        ):
            raise ValueError("quarantine needs a non-future since and an at-most-14-day window")
        return self


class Scenario(StrictModel):
    """Scenario-level semantics and the minimum coverage floor."""

    id: str
    title: str = Field(min_length=1, max_length=80)
    goal: str = Field(min_length=8)
    family: str
    feature_issue: int | None = None
    owner: str = Field(min_length=2)
    status: Literal["active", "retired"] = "active"
    retired_reason: str | None = None
    floor: Literal["nightly", "weekly", "biweekly", "manual"]
    floor_reason: str | None = None
    hard_invariants: Literal["default"] | list[str] = "default"
    activated_at: date | None = None

    @field_validator("id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        return slug(value)

    @field_validator("family")
    @classmethod
    def valid_family(cls, value: str) -> str:
        if value not in FAMILIES:
            raise ValueError(f"family must be one of {sorted(FAMILIES)}")
        return value

    @model_validator(mode="after")
    def valid_lifecycle(self) -> Scenario:
        if self.status == "retired" and not self.retired_reason:
            raise ValueError("retired scenario requires retired_reason")
        if self.floor != "nightly" and not self.floor_reason:
            raise ValueError("non-nightly floor requires floor_reason")
        if isinstance(self.hard_invariants, list) and "default" not in self.hard_invariants:
            raise ValueError("hard_invariants list must include default")
        return self


class Case(StrictModel):
    """Executable intent; documented cases are never mistaken for passing runs."""

    id: str
    title: str = Field(min_length=1)
    tier: Literal["nightly", "weekly", "biweekly"]
    status: Literal["probation", "active", "quarantined", "retired"]
    implementation: Literal["documented", "automated", "in-suite"] = "documented"
    differs_by: Literal["wording", "state", "route"]
    platforms: list[str] = Field(min_length=1)
    backends: list[str] = Field(min_length=1)
    budget: Budget
    setup: dict[str, Any]
    steps: list[dict[str, Any]] = Field(min_length=1)
    predicates: list[dict[str, Any]] = Field(min_length=1)
    source_tests: list[str] = Field(default_factory=list)
    entrypoint: str | None = None
    quarantine: Quarantine | None = None
    retired_reason: str | None = None
    fixtures: list[str] = Field(default_factory=list)
    # #2095: the protected core the nightly impact selection always runs. Selection metadata,
    # not case semantics, so it never changes ``case_hash`` below.
    anchor: bool = False
    # #2098: cases whose validity depends on the exact execution environment (GUI, performance,
    # install). When the environment drifts, these cases are marked NOT_COMPARABLE.
    env_sensitive: bool = False
    # #2039: repeat count declared by the case (1 default; 3 for pack cases).
    repeats: int = 1
    # #2039: performance metrics fed by this case (e.g. wall_seconds, cost_usd).
    metrics: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        return slug(value)

    @field_validator("platforms")
    @classmethod
    def valid_platforms(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)) or set(value) - PLATFORMS:
            raise ValueError("duplicate or unsupported platforms")
        return value

    @field_validator("backends")
    @classmethod
    def valid_backends(cls, value: list[str]) -> list[str]:
        if (
            len(value) != len(set(value))
            or set(value) - BACKENDS
            or ("any" in value and len(value) != 1)
        ):
            raise ValueError("duplicate, incompatible or unsupported backends")
        return value

    @field_validator("steps", "predicates")
    @classmethod
    def valid_checks(cls, value: list[dict[str, Any]], info: Any) -> list[dict[str, Any]]:
        if any(len(item) != 1 or not next(iter(item.values())) for item in value):
            raise ValueError("each step/predicate must contain one nonempty operation")
        allowed = STEP_KINDS if info.field_name == "steps" else PREDICATE_KINDS
        if any(next(iter(item)) not in allowed for item in value):
            raise ValueError(f"unsupported {info.field_name} operation")
        for item in value:
            kind, operation = next(iter(item.items()))
            try:
                if info.field_name == "steps":
                    validate_step(kind, operation)
                else:
                    validate_predicate(kind, operation)
            except ShapeError as exc:
                raise ValueError(f"invalid {kind} {info.field_name[:-1]}: {exc}") from exc
        if info.field_name == "steps":
            # Validate GUI selectors at manifest-load time, not only after Chromium starts.
            # This import is browser-free: gui_browser imports Playwright lazily in run().
            from tests.scenarios.gui_browser import GuiCaseError, validate_gui_step

            for item in value:
                if "gui" in item:
                    try:
                        validate_gui_step(item["gui"])
                    except GuiCaseError as exc:
                        raise ValueError(f"invalid gui step: {exc}") from exc
        return value

    @model_validator(mode="after")
    def valid_lifecycle(self) -> Case:
        if (self.quarantine is None) != (self.status != "quarantined"):
            raise ValueError("quarantine metadata required iff status is quarantined")
        if self.status == "retired" and not self.retired_reason:
            raise ValueError("retired case requires retired_reason")
        if self.implementation != "documented" and not self.entrypoint:
            raise ValueError("automated/in-suite cases require an entrypoint")
        for step in self.steps:
            if "import" not in step:
                continue
            names = step["import"]
            if (
                not isinstance(names, list)
                or not names
                or any(not isinstance(name, str) or name not in self.fixtures for name in names)
            ):
                raise ValueError("every import must reference a declared fixture")
        return self


class ImpactEntry(StrictModel):
    """One impact rule: repository path globs and the reservoir identities they select.

    An entry with no ``scenarios`` or ``cases`` records a path that is known to need no
    selection (documentation, for example), so a change there is not an unknown path.
    """

    paths: list[str] = Field(min_length=1)
    scenarios: list[str] = Field(default_factory=list)
    cases: list[str] = Field(default_factory=list)

    @field_validator("paths")
    @classmethod
    def valid_paths(cls, value: list[str]) -> list[str]:
        """Keep globs repository-relative and free of traversal or platform separators."""
        if len(value) != len(set(value)):
            raise ValueError("duplicate path globs")
        for pattern in value:
            if (
                not pattern.strip()
                or pattern.startswith("/")
                or "\\" in pattern
                or "\x00" in pattern
                or any(part == ".." for part in pattern.split("/"))
            ):
                raise ValueError(f"invalid repository path glob: {pattern!r}")
        return value


class ImpactMap(StrictModel):
    """The checked-in map from changed repository paths to scenario and case IDs (#2095)."""

    version: Literal[1]
    entries: list[ImpactEntry] = Field(min_length=1)


class RequiredRow(StrictModel):
    """A required execution platform and backend row for a capability."""

    platform: Literal["linux", "macos", "windows"]
    backend: Literal["any", "openai-compat", "claude-code", "jiuwenswarm", "fake"]


class CaseBinding(StrictModel):
    """Binding of one scenario case to a required capability."""

    case: str
    hash: str | None = None
    replacement: str | None = None
    replacement_hash: str | None = None

    @field_validator("case", "replacement")
    @classmethod
    def valid_case_slug(cls, value: str | None) -> str | None:
        if value is None:
            return None
        scenario_id, sep, case_id = value.partition("/")
        if not sep or not scenario_id or not case_id:
            raise ValueError(f"case must be 'scenario_id/case_id', got {value!r}")
        slug(scenario_id)
        slug(case_id)
        return value

    @field_validator("hash", "replacement_hash")
    @classmethod
    def valid_hash(cls, value: str | None) -> str | None:
        if value is not None and not (
            isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
        ):
            raise ValueError(f"case hash must be a 64-char hex sha256, got {value!r}")
        return value


class Capability(StrictModel):
    """One declared capability obligation (#2039, regression-scenarios §17)."""

    id: str
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1)
    cadence: Literal["nightly", "weekly", "biweekly"]
    critical: bool = False
    proof_kind: list[str] = Field(min_length=1)
    rows: list[RequiredRow] = Field(min_length=1)
    cases: list[CaseBinding] = Field(default_factory=list)
    in_suite: list[str] = Field(default_factory=list)
    required_invariants: list[str] = Field(default_factory=list)
    required_metrics: list[str] = Field(default_factory=list)
    expected_outcome: str = "PASS"

    @field_validator("id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        return slug(value)

    @field_validator("cases", mode="before")
    @classmethod
    def normalize_cases(cls, value: Any) -> Any:
        if isinstance(value, list):
            normalized = []
            for item in value:
                if isinstance(item, str):
                    normalized.append({"case": item})
                else:
                    normalized.append(item)
            return normalized
        return value

    @field_validator("proof_kind")
    @classmethod
    def valid_proof_kind(cls, value: list[str]) -> list[str]:
        valid_kinds = {"F", "L", "R", "M", "fake", "live", "real_provider", "manual"}
        for k in value:
            if k not in valid_kinds:
                raise ValueError(f"proof_kind must be in {sorted(valid_kinds)}, got {k!r}")
        return value

    @model_validator(mode="after")
    def validate_capability_invariants(self) -> Capability:
        if self.critical and self.cadence != "nightly":
            raise ValueError(f"critical capability requires nightly cadence, got {self.cadence}")
        if self.id != "short-task-performance-pack" and not self.cases and not self.in_suite:
            raise ValueError("capability must declare at least one case or in-suite selector")
        case_ids = [b.case for b in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError(f"duplicate case selector in capability {self.id!r}")
        if len(self.in_suite) != len(set(self.in_suite)):
            raise ValueError(f"duplicate in-suite selector in capability {self.id!r}")
        return self


class CoverageManifest(StrictModel):
    """The reviewed required-capability manifest (tests/scenarios/coverage.yaml, #2039)."""

    version: Literal[1]
    capabilities: list[Capability] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_manifest(self) -> CoverageManifest:
        ids = [cap.id for cap in self.capabilities]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate capability IDs in coverage manifest")
        return self


class ValidationProblem(ValueError):
    """Malformed, missing or unsafe reservoir input."""


class _UniqueKeysLoader(yaml.SafeLoader):  # type: ignore[misc]  # PyYAML has no type stubs.
    """Reject duplicate YAML keys (safe_load silently keeps only the last value)."""


def _unique_mapping(loader: _UniqueKeysLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in mapping:
            raise ValidationProblem(f"duplicate YAML key: {key}")
        mapping[key] = loader.construct_object(value_node)
    return mapping


_UniqueKeysLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        value: Any = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeysLoader)
    except (OSError, yaml.YAMLError, ValidationProblem) as exc:
        raise ValidationProblem(f"{path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValidationProblem(f"{path}: expected YAML mapping")
    return cast(dict[str, Any], value)


def load_impact(
    root: Path, entries: list[tuple[Scenario, list[tuple[Case, str]]]]
) -> tuple[ImpactMap, str]:
    """Read and validate ``impact.yaml`` against the reservoir (#2095).

    The mapping is validated offline like every other reservoir file: unknown IDs and a
    scenario with no mapping are errors, so a rename or a new scenario cannot silently
    fall out of the nightly's impact selection. The returned digest is over the exact
    checked-in bytes, so a run can name the mapping it used.
    """
    path = root / "impact.yaml"
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValidationProblem(f"{path}: {exc}") from exc
    try:
        mapping = ImpactMap.model_validate(_read_yaml(path))
    except ValidationError as exc:
        raise ValidationProblem(f"{path}: {exc}") from exc
    known_scenarios = {scenario.id for scenario, _ in entries}
    known_cases = {f"{scenario.id}/{case.id}" for scenario, cases in entries for case, _ in cases}
    problems: list[str] = []
    covered: set[str] = set()
    for entry in mapping.entries:
        for scenario_id in entry.scenarios:
            if scenario_id not in known_scenarios:
                problems.append(f"unknown scenario {scenario_id!r}")
            else:
                covered.add(scenario_id)
        for identity in entry.cases:
            if identity not in known_cases:
                problems.append(f"unknown case {identity!r}")
            else:
                covered.add(identity.partition("/")[0])
    missing = [
        scenario.id
        for scenario, _ in entries
        if scenario.status != "retired" and scenario.id not in covered
    ]
    if missing:
        problems.append("scenarios with no impact mapping: " + ", ".join(sorted(missing)))
    if problems:
        raise ValidationProblem(f"{path}: " + "; ".join(sorted(problems)))
    return mapping, hashlib.sha256(raw).hexdigest()


def validate_performance_pack(
    coverage: CoverageManifest,
    entries: list[tuple[Scenario, list[tuple[Case, str]]]],
) -> tuple[bool, set[str]]:
    """Validate whether the short-task-performance-pack capability is valid
    and return pack case identities."""
    cap = next((c for c in coverage.capabilities if c.id == "short-task-performance-pack"), None)
    if cap is None or not cap.cases:
        return False, set()
    cases_by_id = {
        f"{scenario.id}/{case.id}": (case, scenario)
        for scenario, cases in entries
        for case, _ in cases
    }
    pack_cases: set[str] = set()
    for binding in cap.cases:
        target_id = binding.case
        if target_id not in cases_by_id:
            return False, set()
        case, scenario = cases_by_id[target_id]
        if (
            case.tier != "nightly"
            or not ("linux" in case.platforms and bool(LIVE_ROW_BACKENDS & set(case.backends)))
            or fake_only(case)
            or getattr(case, "repeats", 1) != 3
            or not getattr(case, "metrics", [])
            or case.status != "active"
            or scenario.status != "active"
        ):
            return False, set()
        pack_cases.add(target_id)
    return True, pack_cases


def load_coverage(
    root: Path,
    entries: list[tuple[Scenario, list[tuple[Case, str]]]] | None = None,
    *,
    require_active: bool = False,
) -> tuple[CoverageManifest, str]:
    """Read and validate tests/scenarios/coverage.yaml against the reservoir (#2039)."""
    cov_path = (
        root / "coverage.yaml"
        if (root / "coverage.yaml").is_file()
        else (
            root / "tests" / "scenarios" / "coverage.yaml"
            if (root / "tests" / "scenarios" / "coverage.yaml").is_file()
            else root / "coverage.yaml"
        )
    )
    try:
        raw = cov_path.read_bytes()
    except OSError as exc:
        raise ValidationProblem(f"{cov_path}: {exc}") from exc
    try:
        manifest = CoverageManifest.model_validate(_read_yaml(cov_path))
    except ValidationError as exc:
        raise ValidationProblem(f"{cov_path}: {exc}") from exc

    if entries is None:
        entries = load_reservoir(cov_path.parent)

    cases_map: dict[str, tuple[Case, str, Scenario]] = {
        f"{scenario.id}/{case.id}": (case, digest, scenario)
        for scenario, cases in entries
        for case, digest in cases
    }

    problems: list[str] = []
    repo_root = root
    for candidate in (root, root.parent, root.parent.parent, Path(__file__).resolve().parents[2]):
        if (candidate / "pyproject.toml").is_file():
            repo_root = candidate
            break

    for cap in manifest.capabilities:
        has_nightly_anchor = False

        for binding in cap.cases:
            target_id = binding.case
            if target_id not in cases_map:
                problems.append(f"{cap.id}: unknown case {target_id!r}")
                continue
            case, actual_hash, scenario = cases_map[target_id]

            if case.implementation == "documented":
                problems.append(
                    f"{cap.id}: case {target_id!r} is documented-only and cannot provide coverage"
                )
                continue

            if not case.entrypoint:
                problems.append(
                    f"{cap.id}: case {target_id!r} lacks an entrypoint and is unexecutable"
                )
                continue

            if binding.hash is not None and binding.hash != actual_hash:
                problems.append(
                    f"{cap.id}: stale hash for case {target_id!r} "
                    f"(expected {binding.hash[:16]}, got {actual_hash[:16]})"
                )
            elif binding.hash is None:
                # F24: without a pinned hash, changed case content could satisfy required
                # coverage with no manifest change; the exact-content pin is mandatory.
                problems.append(f"{cap.id}: case {target_id!r} must pin the case hash")

            effective_case = case
            if case.status in ("quarantined", "retired") or scenario.status == "retired":
                if not binding.replacement:
                    problems.append(
                        f"{cap.id}: case {target_id!r} is {case.status} "
                        "without a reviewed replacement"
                    )
            elif case.status == "probation" and require_active and not binding.replacement:
                problems.append(
                    f"{cap.id}: case {target_id!r} is probation without a reviewed replacement"
                )

            if case.status == "active" and scenario.status != "retired" and binding.replacement:
                # F36: a replacement is a lifecycle-transition mechanism. Declaring one
                # on an active case lets a deselected original be satisfied by an
                # unreviewed, unpinned substitute.
                problems.append(
                    f"{cap.id}: case {target_id!r} is active; a replacement is only "
                    "for probation, quarantine or retirement"
                )

            if (
                case.status in ("probation", "quarantined", "retired")
                or scenario.status == "retired"
            ) and binding.replacement:
                repl_id = binding.replacement
                if repl_id not in cases_map:
                    problems.append(f"{cap.id}: replacement case {repl_id!r} unknown")
                else:
                    repl_case, repl_hash, repl_scenario = cases_map[repl_id]
                    if repl_case.status != "active" or repl_scenario.status != "active":
                        problems.append(
                            f"{cap.id}: replacement case {repl_id!r} is "
                            f"{repl_case.status}, must be active"
                        )
                    elif repl_case.implementation == "documented" or not repl_case.entrypoint:
                        problems.append(
                            f"{cap.id}: replacement case {repl_id!r} is documented/unexecutable"
                        )
                    else:
                        if binding.replacement_hash is None:
                            # F24: the reviewed replacement must pin its content too.
                            problems.append(
                                f"{cap.id}: replacement case {repl_id!r} "
                                "must pin the replacement hash"
                            )
                        elif binding.replacement_hash != repl_hash:
                            problems.append(
                                f"{cap.id}: stale replacement_hash for case {repl_id!r} "
                                f"(expected {binding.replacement_hash[:16]}, got {repl_hash[:16]})"
                            )
                        effective_case = repl_case

            for row in cap.rows:
                if row.platform not in effective_case.platforms or not backend_applies(
                    effective_case.backends, row.backend
                ):
                    problems.append(
                        f"{cap.id}: unsupported row {row.platform}/{row.backend} "
                        f"for case {target_id!r}"
                    )

            if effective_case.tier == "nightly" and effective_case.status != "retired":
                has_nightly_anchor = True

        for selector in cap.in_suite:
            file_part, _, _ = selector.partition("::")
            if not (repo_root / file_part).is_file():
                problems.append(f"{cap.id}: in-suite selector file {file_part!r} does not exist")
            else:
                has_nightly_anchor = True

        if cap.critical and not has_nightly_anchor:
            problems.append(f"critical capability {cap.id!r} lacks a nightly anchor")

    # F23: an empty pack stays a stub (awaiting #2061 content), but a populated pack
    # binding must satisfy the pack rules offline, not fail at runtime as BLOCKED.
    pack = next((c for c in manifest.capabilities if c.id == "short-task-performance-pack"), None)
    if pack is not None and pack.cases:
        pack_valid, _ = validate_performance_pack(manifest, entries)
        if not pack_valid:
            problems.append("short-task-performance-pack: invalid performance pack declaration")

    if problems:
        raise ValidationProblem(f"{cov_path}: " + "; ".join(problems))

    return manifest, hashlib.sha256(raw).hexdigest()


def _within(root: Path, source: Path, name: str) -> Path:
    """Prevent paths from leaking private data outside the checked-in tree."""
    candidate = (source / name).resolve()
    if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
        raise ValidationProblem(f"invalid or missing checked-in file: {name}")
    return candidate


def _entrypoint_file(repository_root: Path, entrypoint: str) -> Path:
    """Verify a Python entrypoint's checked-in file, without importing or executing it."""
    path, separator, selector = entrypoint.partition("::")
    if (
        not separator
        or not path.endswith(".py")
        or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*(?:::[A-Za-z_][A-Za-z_0-9]*)*", selector)
    ):
        raise ValidationProblem(f"invalid Python entrypoint: {entrypoint!r}")
    source = _within(repository_root, repository_root, path)
    try:
        nodes = ast.parse(source.read_text(encoding="utf-8"), filename=str(source)).body
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise ValidationProblem(f"invalid Python entrypoint source: {entrypoint!r}: {exc}") from exc
    parts = selector.split("::")
    for depth, name in enumerate(parts):
        matched = next(
            (
                node
                for node in nodes
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.name == name
            ),
            None,
        )
        if matched is None:
            raise ValidationProblem(f"missing Python entrypoint selector: {entrypoint!r}")
        if depth < len(parts) - 1:
            if not isinstance(matched, ast.ClassDef):
                raise ValidationProblem(f"non-class entrypoint selector: {entrypoint!r}")
            nodes = matched.body
        elif not isinstance(matched, (ast.FunctionDef, ast.AsyncFunctionDef)):
            raise ValidationProblem(f"entrypoint must select a function: {entrypoint!r}")
    return source


def _semantic_hash(
    scenario: Scenario,
    case: Case,
    fixtures: list[Path],
    root: Path,
    *,
    without_identity: bool,
) -> str:
    """Use a separate identity-free fingerprint for distinct-case validation."""
    scenario_part = {"goal": scenario.goal, "hard_invariants": scenario.hard_invariants}
    ignored = {
        "title",
        "status",
        "quarantine",
        "retired_reason",
        "implementation",
        "source_tests",
        # #2095: an anchor only says the nightly always runs the case; it is not behaviour.
        "anchor",
        # #2098: env_sensitive marks environmental sensitivity, not case execution steps.
        "env_sensitive",
        # #2039: repeats and metrics are execution and reporting metadata, not behaviour.
        "repeats",
        "metrics",
    }
    if without_identity:
        # A second case is not independent merely because its label, cadence,
        # declared difference kind, fixture name, or budget was changed.
        ignored.update({"id", "tier", "differs_by", "budget", "fixtures"})
    case_part = case.model_dump(mode="json", exclude=ignored)
    digest = hashlib.sha256(
        json.dumps([scenario_part, case_part], sort_keys=True, separators=(",", ":")).encode()
    )
    if without_identity:
        # Renaming an otherwise identical checked-in fixture cannot manufacture
        # a new independent case. Sort digests to ignore declaration order.
        fixture_digests = sorted(hashlib.sha256(path.read_bytes()).digest() for path in fixtures)
        for fixture_digest in fixture_digests:
            digest.update(fixture_digest)
    else:
        # Existing identity-bound public case hashes must remain byte-for-byte stable.
        for path in sorted(fixtures):
            digest.update(path.relative_to(root.resolve()).as_posix().encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def case_hash(scenario: Scenario, case: Case, fixtures: list[Path], root: Path) -> str:
    """Hash semantic fields and fixtures with the case's stable identity."""
    return _semantic_hash(scenario, case, fixtures, root, without_identity=False)


def fake_only(case: Case) -> bool:
    """A case the deterministic fake job runs, never a live one (`any` excludes `fake`)."""
    return set(case.backends) == {"fake"}


def backend_applies(backends: list[str], backend: str) -> bool:
    """§7.1 item 4: `any` covers every live backend and never `fake`."""
    if backend == "fake":
        return "fake" in backends
    return backend in backends or "any" in backends


def on_floor_row(case: Case, floor: str) -> bool:
    """Whether a case runs on a row its scenario's floor cadence actually runs (§11.1 item 4).

    Nightly and weekly run Linux on the live row and, in parallel, the Linux fake job; the
    biweekly and manual floors accept any supported matrix row.
    """
    if floor not in ("nightly", "weekly"):
        return True
    return "linux" in case.platforms and (
        fake_only(case) or bool(LIVE_ROW_BACKENDS & set(case.backends))
    )


def _manual_case_role(path: Path) -> str:
    """How one `case.md` counts: floor coverage (§11.1) and the 14-day three-case rule.

    `counted` is a non-retired checklist that names a required row (D10); `optional` is a
    non-retired one whose rows are all optional, so it is a case but never stands in for floor
    coverage; `retired` is lifecycle metadata and `malformed` an unreadable checklist. The model
    lives in `tests.scenarios.manual`, so the import is function-local (that module imports this
    one) and `load_manual_cases` reports the malformed file with its own message.
    """
    from tests.scenarios.manual import parse_manual_case, required_platform

    try:
        case, _ = parse_manual_case(path)
    except ValidationProblem:
        return "malformed"
    if case.status == "retired":
        return "retired"
    return "counted" if any(required_platform(row) for row in case.platforms) else "optional"


def load_reservoir(root: Path) -> list[tuple[Scenario, list[tuple[Case, str]]]]:
    """Fail closed on bad data, duplicated identities, or missing mandatory coverage."""
    root = root.resolve()
    errors: list[str] = []
    result: list[tuple[Scenario, list[tuple[Case, str]]]] = []
    seen: set[str] = set()
    nightly_calls = 0
    nightly_minutes = 0
    fake_minutes = 0
    for scenario_path in sorted(root.glob("*/scenario.yaml")):
        try:
            scenario = Scenario.model_validate(_read_yaml(scenario_path))
            if scenario.id != scenario_path.parent.name or scenario.id in seen:
                raise ValidationProblem("scenario ID must be unique and match directory")
            seen.add(scenario.id)
            entries: list[tuple[Case, str]] = []
            hashes: set[str] = set()
            for case_path in sorted(scenario_path.parent.glob("cases/*/case.yaml")):
                case = Case.model_validate(_read_yaml(case_path))
                identity = f"{scenario.id}/{case.id}"
                if case.id != case_path.parent.name or identity in seen:
                    raise ValidationProblem(f"{identity}: duplicate/mismatched case ID")
                seen.add(identity)
                assets = [_within(root, case_path.parent, name) for name in case.fixtures]
                for name in case.source_tests:
                    # Relative paths from the repository root, never from the case directory.
                    _within(root.parent.parent, root.parent.parent, name)
                if case.entrypoint is not None:
                    _entrypoint_file(root.parent.parent, case.entrypoint)
                digest = case_hash(scenario, case, assets, root)
                fingerprint = _semantic_hash(scenario, case, assets, root, without_identity=True)
                if fingerprint in hashes:
                    raise ValidationProblem(f"{identity}: same semantic hash as a sibling case")
                hashes.add(fingerprint)
                entries.append((case, digest))
            checklists = list(scenario_path.parent.glob("cases/*/case.md"))
            roles = {path: _manual_case_role(path) for path in checklists}
            manual = [path for path in checklists if roles[path] == "counted"]
            # A checklist that is not retired is a case of its own, even when it can only run
            # optional rows, so the three-case rule counts it (#1291 review F15).
            live_manual = sum(role in ("counted", "optional") for role in roles.values())
            if not entries and not checklists:
                raise ValidationProblem(f"{scenario.id}: no cases")
            if scenario.status != "retired":
                covered = [
                    case
                    for case, _ in entries
                    if case.status != "retired"
                    and TIERS.index(case.tier) <= TIERS.index(scenario.floor)
                    and on_floor_row(case, scenario.floor)
                ]
                # §11.1 item 4: a manual floor is met only by a manual case; an automated
                # sibling never stands in for human coverage. A scenario may hold both, but the
                # automated one is not what meets the floor (`case.md` cases are #1291).
                if scenario.floor == "manual" and covered and not manual:
                    raise ValidationProblem(
                        f"{scenario.id}: automated case(s) "
                        f"{sorted(case.id for case in covered)} cannot meet a manual floor; "
                        "manual coverage needs case.md cases (#1291)"
                    )
                if scenario.floor == "manual" and not manual:
                    raise ValidationProblem(
                        f"{scenario.id}: no non-retired case meets {scenario.floor} floor"
                    )
                # A biweekly floor is also met by a manual case, because manual sign-offs are
                # collected at the biweekly (§11.1 item 4).
                biweekly_manual = scenario.floor == "biweekly" and bool(manual)
                if scenario.floor != "manual" and not covered and not biweekly_manual:
                    raise ValidationProblem(
                        f"{scenario.id}: no non-retired case meets {scenario.floor} floor"
                    )
            distinct = sum(case.status != "retired" for case, _ in entries) + live_manual
            if (
                scenario.activated_at
                and (date.today() - scenario.activated_at).days >= 14
                and scenario.status == "active"
                and distinct < 3
            ):
                raise ValidationProblem(f"{scenario.id}: active 14 days without 3 distinct cases")
            result.append((scenario, entries))
        except (ValidationError, ValidationProblem, ValueError) as exc:
            errors.append(f"{scenario_path}: {exc}")
    if not result and not errors:
        errors.append(f"{root}: no scenarios found")

    pack_cases: set[str] = set()
    cov_file = root / "coverage.yaml"
    if cov_file.is_file():
        try:
            cov = CoverageManifest.model_validate(_read_yaml(cov_file))
            is_valid, pack_cases = validate_performance_pack(cov, result)
            if not is_valid:
                pack_cases = set()
        except Exception:
            pack_cases = set()

    for scenario, case_entries in result:
        if scenario.status == "retired":
            continue
        for case, _ in case_entries:
            if case.status != "retired" and case.tier == "nightly":
                is_pack = f"{scenario.id}/{case.id}" in pack_cases
                r = 3 if is_pack else 1
                reserve = r + 1
                if fake_only(case):
                    fake_minutes += reserve * case.budget.minutes
                else:
                    nightly_calls += reserve * case.budget.calls
                    nightly_minutes += reserve * case.budget.minutes

    if nightly_calls > NIGHTLY_CALL_BUDGET or nightly_minutes > NIGHTLY_MINUTE_BUDGET:
        calls = f"{nightly_calls}/{NIGHTLY_CALL_BUDGET}"
        minutes = f"{nightly_minutes}/{NIGHTLY_MINUTE_BUDGET}"
        errors.append(f"nightly budget exceeded: {calls} calls, {minutes} minutes (retry included)")
    if fake_minutes > NIGHTLY_FAKE_MINUTE_BUDGET:
        minutes = f"{fake_minutes}/{NIGHTLY_FAKE_MINUTE_BUDGET}"
        errors.append(f"nightly fake budget exceeded: {minutes} minutes (retry included)")
    if errors:
        raise ValidationProblem("\n".join(errors))
    return result
