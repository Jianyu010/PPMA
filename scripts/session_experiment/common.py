"""Shared types for the #784 session-reuse experiment: lanes, tasks and verifiers."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

Files = dict[str, str]
# A verifier reads the workspace after a run and the snapshot it started from (`before`).
Verifier = Callable[[Path, Path], tuple[bool, str]]

GRADES = ("same_task", "same_project", "same_domain", "unrelated")


@dataclass(frozen=True)
class Task:
    """One prompt and the check that scores it."""

    id: str
    prompt: str
    verify: Verifier


@dataclass(frozen=True)
class Domain:
    """A self-contained project rooted at `base` (used for same_domain and unrelated)."""

    files: Files
    task: Task


@dataclass(frozen=True)
class Lane:
    """A topic lane: one seed task and one follow-up per relevance grade."""

    name: str
    files: Files
    seed: Task
    followups: dict[str, Task] = field(default_factory=dict)


def read_json(path: Path) -> tuple[Any, str]:
    """Parse a JSON file, returning (value, "") or (None, reason)."""
    if not path.is_file():
        return None, f"missing {path.name}"
    try:
        return json.loads(path.read_text(encoding="utf-8")), ""
    except (ValueError, UnicodeDecodeError) as exc:
        return None, f"bad json in {path.name}: {exc}"


def half_up(value: Decimal, places: str = "0.01") -> Decimal:
    """Round half away from zero to `places`."""
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def rebase(files: Files, base: str) -> Files:
    """Move a domain's files from `{base}`-templated paths to a concrete base directory."""
    return {path.replace("{base}", base): text for path, text in files.items()}
