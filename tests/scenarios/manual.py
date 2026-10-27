"""Manual `case.md` checklists, their sign-offs and staleness (#1291, spec §6, §13 D1/D10).

A manual case is a checklist a person runs when a script cannot hold the trace. Every run leaves
one sign-off per case, platform and backend row; a sign-off naming another SHA, `case_hash`,
platform, backend, agent or model is `STALE` and counts as missing. Windows rows are required;
macOS rows are optional (D10). Nothing here runs a browser, a model or a server: parsing,
hashing and verdicts are offline so PR CI stays free of paid calls.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml  # type: ignore[import-untyped]
from pydantic import Field, ValidationError, field_validator, model_validator

from tests.scenarios.schema import (
    BACKENDS,
    PLATFORMS,
    Quarantine,
    Scenario,
    StrictModel,
    ValidationProblem,
    slug,
)

SECTIONS = ("Goal", "Setup", "Steps", "Pass when", "Fail when")
"""Every manual checklist carries these headings (spec §6); a missing one is invalid."""

IGNORED_FIELDS = frozenset({"title", "status", "quarantine", "retired_reason"})
"""Administrative edits never change a `case_hash` (spec §5.4)."""

FRONT_MATTER = re.compile(r"\A---\r?\n(?P<meta>.*?)\r?\n---\r?\n(?P<body>.*)\Z", re.S)
HEADING = re.compile(r"^##[ \t]+(?P<title>.+?)[ \t\r]*$", re.M)
SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class _UniqueKeysLoader(yaml.SafeLoader):  # type: ignore[misc]  # PyYAML has no stubs.
    """Front matter with a repeated key is ambiguous, so it is rejected, not merged."""


def _unique_mapping(loader: _UniqueKeysLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key, _ in node.value:
        name = loader.construct_object(key)
        if name in seen:
            raise ValidationProblem(f"duplicate key in case.md front matter: {name!r}")
        seen.add(name)
    mapping: dict[Any, Any] = yaml.SafeLoader.construct_mapping(loader, node)
    return mapping


_UniqueKeysLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


class ManualCase(StrictModel):
    """Front matter of a `case.md`: a checklist, never something the runner executes."""

    id: str
    title: str = Field(min_length=1)
    tier: Literal["manual"]
    status: Literal["probation", "active", "quarantined", "retired"] = "probation"
    differs_by: Literal["wording", "state", "route"]
    platforms: list[str] = Field(min_length=1)
    backends: list[str] = Field(min_length=1)
    estimate_minutes: int = Field(ge=1, le=600)
    fixtures: list[str] = Field(default_factory=list)
    # Administrative fields the `case_hash` ignores, so they must also be accepted here.
    quarantine: Quarantine | None = None
    retired_reason: str | None = None

    @model_validator(mode="after")
    def valid_lifecycle(self) -> ManualCase:
        if self.status == "retired" and not self.retired_reason:
            raise ValueError("a retired manual case needs retired_reason")
        return self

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
        if len(value) != len(set(value)) or set(value) - BACKENDS:
            raise ValueError("duplicate or unsupported backends")
        return value


class Platform(StrictModel):
    """Where the tester ran: OS, its version, and the candidate build string."""

    os: str
    version: str = Field(min_length=1)
    build: str = Field(min_length=1)

    @field_validator("os")
    @classmethod
    def valid_os(cls, value: str) -> str:
        if value not in PLATFORMS:
            raise ValueError(f"platform must be one of {sorted(PLATFORMS)}")
        return value


class Signoff(StrictModel):
    """One tester's record of one manual row (spec §6)."""

    case: str
    case_hash: str
    candidate_sha: str
    tester: str = Field(min_length=2)
    platform: Platform
    backend: str
    agent: str
    model: str
    verdict: Literal["PASS", "FAIL"]
    checked: list[int] = Field(default_factory=list)
    notes: str = ""
    recording: str = Field(min_length=1)
    signed_at: datetime

    @field_validator("case_hash")
    @classmethod
    def valid_case_hash(cls, value: str) -> str:
        if not HASH_RE.fullmatch(value):
            raise ValueError("case_hash must be a lower-case SHA-256")
        return value

    @field_validator("candidate_sha")
    @classmethod
    def valid_candidate_sha(cls, value: str) -> str:
        if not SHA_RE.fullmatch(value):
            raise ValueError("candidate_sha must be a full hexadecimal commit SHA")
        return value

    @field_validator("backend")
    @classmethod
    def valid_backend(cls, value: str) -> str:
        if value not in BACKENDS:
            raise ValueError(f"backend must be one of {sorted(BACKENDS)}")
        return value

    @field_validator("checked")
    @classmethod
    def valid_checked(cls, value: list[int]) -> list[int]:
        if any(isinstance(item, bool) or item < 1 for item in value):
            raise ValueError("checked holds the positive 'Pass when' box numbers")
        return value


@dataclass(frozen=True)
class Row:
    """One required or optional manual row and the sign-off that proved it, if any."""

    platform: str
    backend: str
    state: Literal["CURRENT", "STALE", "MISSING"]
    required: bool
    signoff: Signoff | None = None


@dataclass(frozen=True)
class Verdict:
    """The manual half of a candidate verdict (spec §9, §13.1)."""

    state: Literal["PASS", "FAIL", "BLOCKED", "STALE"]
    reason: str
    rows: tuple[Row, ...]


def parse_manual_case(path: Path) -> tuple[ManualCase, str]:
    """Parse and validate a `case.md`; the returned body is hashed as written."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValidationProblem(f"{path}: unreadable manual case: {exc}") from exc
    match = FRONT_MATTER.match(text)
    if match is None:
        raise ValidationProblem(f"{path}: case.md needs '---' YAML front matter and a body")
    try:
        meta = yaml.load(match.group("meta"), Loader=_UniqueKeysLoader)
    except yaml.YAMLError as exc:
        raise ValidationProblem(f"{path}: invalid front matter: {exc}") from exc
    if not isinstance(meta, dict):
        raise ValidationProblem(f"{path}: front matter must be a YAML mapping")
    try:
        case = ManualCase.model_validate(meta)
    except ValidationError as exc:
        raise ValidationProblem(f"{path}: {exc}") from exc
    body = match.group("body")
    headings = set(HEADING.findall(body))
    missing = [name for name in SECTIONS if name not in headings]
    if missing:
        raise ValidationProblem(f"{path}: manual case lacks sections {missing}")
    return case, body


def manual_case_hash(
    scenario: Scenario,
    case: ManualCase,
    body: str,
    fixtures: list[Path],
    root: Path,
) -> str:
    """Spec §5.4: the scenario's semantics, the case's meaning, the body, and its fixtures."""
    scenario_part = {"goal": scenario.goal, "hard_invariants": scenario.hard_invariants}
    case_part = case.model_dump(mode="json", exclude=set(IGNORED_FIELDS))
    case_part["body"] = body.strip()
    digest = hashlib.sha256(
        json.dumps([scenario_part, case_part], sort_keys=True, separators=(",", ":")).encode()
    )
    for path in sorted(fixtures):
        digest.update(path.relative_to(root.resolve()).as_posix().encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _fixtures(case_dir: Path, names: list[str], root: Path, identity: str) -> list[Path]:
    """Resolve each declared fixture and refuse one that leaves the reservoir tree (F4).

    `Path.is_relative_to` is lexical, so a `../..` name or a symlink would otherwise let a
    checklist hash a file outside the repository, and a missing fixture would only fail as an
    opaque `OSError`.
    """
    fixtures: list[Path] = []
    for name in names:
        fixture = (case_dir / name).resolve()
        if not fixture.is_relative_to(root):
            raise ValidationProblem(f"{identity}: fixture {name!r} leaves the scenario tree")
        if not fixture.is_file():
            raise ValidationProblem(f"{identity}: missing fixture {name!r}")
        fixtures.append(fixture)
    return fixtures


def load_manual_cases(root: Path) -> list[tuple[Scenario, ManualCase, str]]:
    """Every checked-in `case.md`, fail-closed on bad data or a duplicate identity."""
    root = root.resolve()
    errors: list[str] = []
    seen: set[str] = set()
    result: list[tuple[Scenario, ManualCase, str]] = []
    for scenario_path in sorted(root.glob("*/scenario.yaml")):
        try:
            meta = yaml.safe_load(scenario_path.read_text(encoding="utf-8"))
            scenario = Scenario.model_validate(meta)
        except (OSError, UnicodeError, ValidationError, yaml.YAMLError) as exc:
            errors.append(f"{scenario_path}: {exc}")
            continue
        for case_path in sorted(scenario_path.parent.glob("cases/*/case.md")):
            try:
                case, body = parse_manual_case(case_path)
                identity = f"{scenario.id}/{case.id}"
                if (
                    case.id != case_path.parent.name
                    or identity in seen
                    or (case_path.parent / "case.yaml").exists()
                ):
                    raise ValidationProblem(f"{identity}: duplicate/mismatched manual case ID")
                seen.add(identity)
                fixtures = _fixtures(case_path.parent, case.fixtures, root, identity)
                digest = manual_case_hash(scenario, case, body, fixtures, root)
                result.append((scenario, case, digest))
            except (ValidationProblem, OSError) as exc:
                errors.append(f"{case_path}: {exc}")
    if errors:
        raise ValidationProblem("\n".join(errors))
    return result


def load_signoff(path: Path) -> Signoff:
    """Read one sign-off file; timestamps arrive as ISO 8601 strings from YAML."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ValidationProblem(f"{path}: unreadable sign-off: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValidationProblem(f"{path}: sign-off must be a YAML mapping")
    signed_at = raw.get("signed_at")
    if isinstance(signed_at, str):
        try:
            raw = {**raw, "signed_at": datetime.fromisoformat(signed_at.replace("Z", "+00:00"))}
        except ValueError as exc:
            raise ValidationProblem(f"{path}: invalid signed_at: {exc}") from exc
    try:
        return Signoff.model_validate(raw)
    except ValidationError as exc:
        raise ValidationProblem(f"{path}: {exc}") from exc


def required_platform(platform: str) -> bool:
    """D10: Windows rows are required; macOS rows are optional and never block a release."""
    return platform != "macos"


def signoff_state(
    signoff: Signoff,
    *,
    case_id: str,
    case_hash: str,
    candidate_sha: str,
    backend: str,
    agent: str,
    model: str,
) -> Literal["CURRENT", "STALE"]:
    """A sign-off proves only the exact row it names; anything else counts as missing."""
    current = (
        signoff.case == case_id
        and signoff.case_hash == case_hash
        and signoff.candidate_sha == candidate_sha
        and signoff.backend == backend
        and signoff.agent == agent
        and signoff.model == model
    )
    return "CURRENT" if current else "STALE"


def evaluate_signoffs(
    case: ManualCase,
    case_hash: str,
    *,
    case_id: str,
    candidate_sha: str,
    agent: str,
    model: str,
    signoffs: list[Signoff],
) -> Verdict:
    """The manual verdict for one candidate: FAIL > STALE > BLOCKED > PASS (spec §13.1)."""
    rows: list[Row] = []
    for platform in case.platforms:
        for backend in case.backends:
            found: Signoff | None = None
            state: Literal["CURRENT", "STALE"] | None = None
            for signoff in signoffs:
                if signoff.platform.os != platform or signoff.backend != backend:
                    continue
                current = signoff_state(
                    signoff,
                    case_id=case_id,
                    case_hash=case_hash,
                    candidate_sha=candidate_sha,
                    backend=backend,
                    agent=agent,
                    model=model,
                )
                if current == "CURRENT":
                    found, state = signoff, "CURRENT"
                    break
                found, state = signoff, "STALE"
            required = required_platform(platform)
            rows.append(
                Row(
                    platform=platform,
                    backend=backend,
                    state=state or "MISSING",
                    required=required,
                    signoff=found,
                )
            )
    required_rows = [row for row in rows if row.required]
    if not required_rows:
        return Verdict("PASS", "only optional manual rows are declared", tuple(rows))
    failed = [
        row
        for row in required_rows
        if row.state == "CURRENT" and row.signoff is not None and row.signoff.verdict == "FAIL"
    ]
    if failed:
        return Verdict("FAIL", f"manual sign-off failed on {failed[0].platform}", tuple(rows))
    stale = [row for row in required_rows if row.state == "STALE"]
    if stale:
        return Verdict("STALE", f"manual sign-off is stale on {stale[0].platform}", tuple(rows))
    missing = [row for row in required_rows if row.state == "MISSING"]
    if missing:
        return Verdict(
            "BLOCKED", f"manual sign-off is missing on {missing[0].platform}", tuple(rows)
        )
    return Verdict("PASS", "every required manual row is current", tuple(rows))
