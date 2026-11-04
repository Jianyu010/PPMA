"""Strict fake-only bridge from the scenario worker to real /app/ Chromium checks.

This entrypoint never talks to a live model, personal PPMA server, or an existing
browser context. Each language gets its own disposable fake backend and artifacts.
The scenario runner treats its receipt as an observation, not release evidence.

Each backend boots with one of :mod:`tests.scenarios.gui_seed`'s scripts: the default
seed's first decision answers the first thing the case submits with one fixed ``ui.ask``,
while the journey seed (#2046) also answers the request's converse turn substantively and
asks a second question after the first is answered. The question and option texts are that
fixture, not localized GUI chrome — the case clicks the same option in both languages,
exactly as it types the same request text.

A case whose setup marks ``gateway: true`` runs against the journey's server instead of the
plain fake: a scenario-owned double answers the engine-settings surface (the fake row does
not mount it, and the sanitized environment has no keychain) in front of the same real
``ppma serve --profile fake --agent fake`` child, and a controlled loopback stub plays the
OpenAI-compatible gateway the case configures the engine against.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from tests.scenarios import gui_browser, gui_gateway
from tests.scenarios.gui_seed import JOURNEY_SCRIPT, SEED_SCRIPT
from tests.scenarios.schema import Case


def _digest(case: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(case, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _verified(result: dict[str, Any], case: dict[str, Any], language: str) -> bool:
    """A bare PASS label without the executed case/ledger identity is not proof."""
    predicates = [item["ledger"] for item in case["predicates"] if "ledger" in item]
    saved = [item["local"] for item in case["predicates"] if "local" in item]
    feed = [item["feed"] for item in case["predicates"] if "feed" in item]
    cursor = result.get("ledger_after")
    return (
        result.get("status") == "PASS"
        and result.get("language") == language
        and result.get("case_sha256") == _digest(case)
        and result.get("case_ledger") == predicates
        and result.get("case_local") == saved
        and result.get("case_feed") == feed
        and type(cursor) is int
        and cursor >= 0
        and "error" not in result
        and "failure" not in result
    )


@contextmanager
def _no_gateway() -> Iterator[None]:
    yield None


def _journey_setup(setup: dict[str, Any]) -> tuple[Any, bool, bool]:
    """Resolve the case's declared seed, gateway need and console strictness."""
    seed_name = setup.get("seed")
    if seed_name is not None and seed_name != "journey":
        raise ValueError(f"unsupported GUI case seed: {seed_name!r}")
    for flag in ("gateway", "strict_console"):
        if flag in setup and setup[flag] is not True:
            raise ValueError(f"GUI case {flag} flag must be true when present")
    return (
        JOURNEY_SCRIPT if seed_name == "journey" else SEED_SCRIPT,
        setup.get("gateway") is True,
        setup.get("strict_console") is True,
    )


def _allowed_step(step: dict[str, Any]) -> bool:
    return set(step) == {"gui"} or step == {"wait": "settled"} or step == {"reload": True}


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
    setup = dict(checked.setup)
    allowed_setup = {"profile", "ui", "languages", "seed", "gateway", "strict_console"}
    unknown_setup = sorted(set(setup) - allowed_setup)
    if (
        checked.backends != ["fake"]
        or setup.get("profile") != "fake"
        or setup.get("ui") != "web"
        or setup.get("languages") != ["en", "zh"]
        or unknown_setup
        or any(not _allowed_step(step) for step in checked.steps)
        or any(
            set(predicate) not in ({"ledger"}, {"local"}, {"feed"})
            for predicate in checked.predicates
        )
    ):
        raise ValueError("unsupported GUI case contract")
    script, use_gateway, strict_console = _journey_setup(setup)
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("GUI case artifact directory is required")
    output = Path(artifact_dir)
    # The parent supplied this controlled per-case directory; never read an
    # ambient HOME, port, base URL, provider key or existing PPMA data profile.
    checked_case = checked.model_dump(mode="json", exclude_none=True)
    spawn = gui_browser.isolated_proxy_server if use_gateway else gui_browser.isolated_fake_server
    successful = True
    # The stateless stub may serve both locales, but each language gets its own disposable
    # backend: the fake agent's script and the gateway double's settings are per-server state,
    # and the second locale must start as untouched as the first (F1, opencode #2302).
    with gui_gateway.stub_gateway() if use_gateway else _no_gateway() as gateway:
        for language in ("en", "zh"):
            with spawn(fake_script=script) as origin:
                result = gui_browser.run(
                    origin,
                    checked_case,
                    output / language,
                    language=language,
                    gateway=gateway,
                    strict_console=strict_console,
                )
            successful = _verified(result, checked_case, language) and successful
    # A PASS means gui_browser.run executed every declared action and checked all
    # declared predicates in *both* languages. Any failed action/route is a FAIL.
    return {
        "steps": [successful for _ in checked.steps],
        "predicates": [successful for _ in checked.predicates],
        "hard_invariants": successful,
        "calls_used": 0,
    }
