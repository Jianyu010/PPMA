"""Exercise the public CLI's fail-closed scanner error contract offline."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from ppma_obsidian.main import main


def test_cli_missing_vault_reports_usage_error_without_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "argv", ["ppma-obsidian", "--vault", str(tmp_path / "missing")])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "selected vault does not exist" in stderr
    assert "Traceback" not in stderr


def test_cli_over_limit_check_reports_usage_error_without_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "one.md").write_text("one", encoding="utf-8")
    (root / "two.md").write_text("two", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["ppma-obsidian", "--vault", str(root), "--max-files", "1", "--check"],
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "no cursor advanced" in stderr
    assert "Traceback" not in stderr
