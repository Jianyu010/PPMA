"""Shared fixtures: no test touches the owner's real connector data directory."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The CLI's default ``--data-dir`` is a temporary directory in every test.

    Since #1702 a start or ``--login on`` saves the given vaults there, so a test that runs
    ``main()`` without ``--data-dir`` would otherwise write into ``~/.local/share/.../obsidian``.
    """
    monkeypatch.setattr(
        "ppma_obsidian.main.app_data_dir", lambda app: tmp_path / "default-data" / app
    )
