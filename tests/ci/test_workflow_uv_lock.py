"""Every workflow asks uv for a lock the runner can actually honour (#1284).

`uv sync --locked` compares the lockfile's pypi.org URLs with a fresh resolve. The hp-laptop
runners install from a package mirror, where that comparison can never match, so they export
`PPMA_UV_LOCK=--frozen` and every workflow asks for the flag through
`uv sync ${PPMA_UV_LOCK:---locked}` (Makefile, #342). A job that hardcodes `--locked` fails on
those runners before it does any work: the nightly's `missions-fake` job did exactly that on
2026-10-26 and turned the whole night red, so no night tagged and the version stalled (#1284).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
# A literal flag straight after the subcommand. The swappable form spells the same text inside
# `${PPMA_UV_LOCK:---locked}`, which the subcommand never sees, so it cannot match here.
HARDCODED = re.compile(r"\buv (?:sync|run) (?P<flag>--locked|--frozen)\b")
SWAPPABLE = "${PPMA_UV_LOCK:---locked}"


def _workflows() -> list[Path]:
    return sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])


def test_every_uv_lock_flag_is_swappable() -> None:
    offenders = [
        f"{path.name}:{number}: {line.strip()}"
        for path in _workflows()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if HARDCODED.search(line)
    ]
    assert not offenders, (
        "these workflow lines hardcode a uv lock flag and fail on the package-mirror runners; "
        f"use {SWAPPABLE} instead:\n" + "\n".join(offenders)
    )


def test_the_nightly_and_weekly_jobs_still_pass_a_lock_flag() -> None:
    """The rule above is only safe if the swappable flag is actually present and used."""
    used = {path.name for path in _workflows() if SWAPPABLE in path.read_text(encoding="utf-8")}
    assert {"nightly.yml", "cadence-evidence.yml"} <= used, used
    nightly = (WORKFLOWS / "nightly.yml").read_text(encoding="utf-8")
    missions = nightly.split("  missions-fake:", 1)
    assert len(missions) == 2, "nightly.yml has no missions-fake job"
    assert f"uv sync {SWAPPABLE}" in missions[1], "missions-fake did not pass the swappable flag"
