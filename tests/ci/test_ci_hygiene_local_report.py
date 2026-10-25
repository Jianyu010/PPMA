"""Local --from-gh still runs scenario declaration/retirement checks (#1292)."""

from __future__ import annotations

from typing import Any

import pytest

from scripts import ci_hygiene


def test_local_path_warns_on_missing_use_cases(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(
        ci_hygiene,
        "_from_gh",
        lambda: ("ci(hygiene): local", "Part of #1292", "origin/main"),
    )
    monkeypatch.setattr(ci_hygiene, "changed_files", lambda _base: [])
    assert ci_hygiene.main(["--from-gh"]) == 0
    assert "Use cases" in capsys.readouterr().out


def test_local_path_keeps_reservoir_hard_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(
        ci_hygiene,
        "_from_gh",
        lambda: (
            "ci(hygiene): local",
            "Closes #1370\nUse cases: not needed, because metadata only",
            "origin/main",
        ),
    )
    monkeypatch.setattr(ci_hygiene, "changed_files", lambda _base: [])
    assert ci_hygiene.main(["--from-gh"]) == 1
    assert "must never be closed" in capsys.readouterr().out
