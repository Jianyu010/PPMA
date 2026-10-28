"""Strict fake-only bridge from the scenario worker to real /app/ Chromium checks.

This entrypoint never talks to a live model, personal PPMA server, or an existing
browser context. Each language gets its own disposable fake backend and artifacts.
The scenario runner treats its receipt as an observation, not release evidence.

Each backend boots with :data:`SEED_SCRIPT`, the fake agent's own script (#1293): its
first decision answers the first thing the case submits with one fixed ``ui.ask``, so
the feed shows a question a case can click, while every later decision is silent. The
question and its option texts are that fixture, not localized GUI chrome — the case
clicks the same option in both languages, exactly as it types the same request text.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from tests.scenarios import gui_browser
from tests.scenarios.schema import Case

_SEEDED_OPTIONS = ("File it", "Not now")
"""The seeded question's answers: exact button names in the feed card (#1293)."""

SEED_SCRIPT: dict[str, Any] = {
    "command.decide": [
        {
            "review": "the seeded request needs the owner's own decision",
            "commands": [
                {
                    # The owner's space rewrites every ui.ask to PPMA's own inbox (#738), which
                    # is the one app the feed lists a question for.
                    "target": "inbox",
                    "type": "ui.ask",
                    "args": {
                        "question": "File the Atlas summary under Work?",
                        "options": list(_SEEDED_OPTIONS),
                        "allow_free_text": False,
                    },
                    "about": [],
                    "confidence": 0.8,
                    "reason": "the owner decides",
                    "expires_at": None,
                }
            ],
            "dispatch": None,
            "plans": [],
            "unmet": [],
            "silence": None,
        },
        {
            # Every later decision (the answer wakes the Commander again) issues nothing, so
            # answering the seeded question cannot seed another one.
            "review": "nothing to do",
            "commands": [],
            "dispatch": None,
            "plans": [],
            "unmet": [],
            "silence": "nothing worth doing",
        },
    ]
}
"""The fake agent's script for the GUI lane: one answerable question, then silence."""


def _digest(case: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(case, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _verified(result: dict[str, Any], case: dict[str, Any], language: str) -> bool:
    """A bare PASS label without the executed case/ledger identity is not proof."""
    predicates = [item["ledger"] for item in case["predicates"]]
    cursor = result.get("ledger_after")
    return (
        result.get("status") == "PASS"
        and result.get("language") == language
        and result.get("case_sha256") == _digest(case)
        and result.get("case_ledger") == predicates
        and type(cursor) is int
        and cursor >= 0
        and "error" not in result
        and "failure" not in result
    )


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Execute both locales and report *actual* full-case assertions, never placeholders."""
    if (
        context.get("backend") != "fake"
        or context.get("agent") != "fake"
        or context.get("model") != "fake"
        or context.get("platform") != "linux"
    ):
        raise ValueError("GUI scenario execution requires the isolated Linux fake row")
    checked = Case.model_validate(case)
    if (
        checked.backends != ["fake"]
        or checked.setup != {"profile": "fake", "ui": "web", "languages": ["en", "zh"]}
        or any(set(step) != {"gui"} and step != {"wait": "settled"} for step in checked.steps)
        or any(set(predicate) != {"ledger"} for predicate in checked.predicates)
    ):
        raise ValueError("unsupported GUI case contract")
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("GUI case artifact directory is required")
    output = Path(artifact_dir)
    # The parent supplied this controlled per-case directory; never read an
    # ambient HOME, port, base URL, provider key or existing PPMA data profile.
    checked_case = checked.model_dump(mode="json", exclude_none=True)
    successful = True
    for language in ("en", "zh"):
        with gui_browser.isolated_fake_server(fake_script=SEED_SCRIPT) as origin:
            result = gui_browser.run(origin, checked_case, output / language, language=language)
        successful = _verified(result, checked_case, language) and successful
    # A PASS means gui_browser.run executed every declared action and checked all
    # ledger predicates in *both* languages. Any failed action/route is a FAIL.
    return {
        "steps": [successful for _ in checked.steps],
        "predicates": [successful for _ in checked.predicates],
        "hard_invariants": successful,
        "calls_used": 0,
    }
