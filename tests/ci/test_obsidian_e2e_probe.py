"""#1708: runner-only Obsidian preflight must not forge an E2E receipt."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from scripts.ci_live_app_e2e import _explain_probe_blocker, evaluate
from scripts.ci_obsidian_e2e_probe import MARKER, MARKER_TEXT, inspect, main


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "isolated-vault"
    vault.mkdir()
    (vault / ".obsidian").mkdir()
    return vault


def test_disabled_lane_does_not_probe_a_real_vault(tmp_path: Path) -> None:
    assert inspect(enabled=False, vault=str(tmp_path / "nonexistent"))["code"] == "disabled"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("", "vault_unconfigured"),
        ("relative/vault", "vault_not_absolute"),
        ("/", "vault_not_absolute"),
    ],
)
def test_path_admission_is_fail_closed(path: str, expected: str) -> None:
    result = inspect(enabled=True, vault=path, executable="obsidian", gui_available=True)
    assert result["code"] == expected
    assert result["ready"] is False


def test_vault_must_exist_and_be_explicitly_owner_marked(tmp_path: Path) -> None:
    path = tmp_path / "missing"
    assert inspect(enabled=True, vault=str(path))["code"] == "vault_missing"
    path = _vault(tmp_path)
    assert inspect(enabled=True, vault=str(path))["code"] == "vault_not_marked"
    (path / MARKER).write_text("not-authorized\n", encoding="utf-8")
    assert inspect(enabled=True, vault=str(path))["code"] == "vault_not_marked"


def test_symlinks_cannot_redirect_the_test_to_a_real_vault(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / MARKER).write_text(MARKER_TEXT, encoding="utf-8")
    link = tmp_path / "redirect"
    link.symlink_to(vault, target_is_directory=True)
    assert inspect(enabled=True, vault=str(link))["code"] == "vault_symlink"
    (vault / MARKER).unlink()
    (vault / MARKER).symlink_to(tmp_path / "elsewhere")
    assert inspect(enabled=True, vault=str(vault))["code"] == "vault_not_marked"


def test_installed_app_and_gui_are_separate_prerequisites(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / MARKER).write_text(MARKER_TEXT, encoding="utf-8")
    absent = inspect(enabled=True, vault=str(vault), executable="", gui_available=True)
    assert absent["code"] == "obsidian_not_installed"
    headless = inspect(enabled=True, vault=str(vault), executable="obsidian", gui_available=False)
    assert headless["code"] == "gui_unavailable"
    ready = inspect(enabled=True, vault=str(vault), executable="obsidian", gui_available=True)
    assert ready["ready"] is True
    assert ready["real_app_execution_verified"] is False
    assert "readback" in ready["reason"]
    assert ready["vault_path_redacted"] is True
    assert str(tmp_path) not in json.dumps(ready)


def test_probe_output_can_only_explain_blocked_not_make_pass(tmp_path: Path) -> None:
    probe_path = tmp_path / "preflight.json"
    probe_path.write_text(
        json.dumps(
            {
                "app": "obsidian",
                "code": "prerequisites_present",
                "real_app_execution_verified": False,
            }
        ),
        encoding="utf-8",
    )
    missing = evaluate(enabled=True, sha="a" * 40, run_id="123", attempt="1", runner="run")
    _explain_probe_blocker(missing, probe_path)
    assert missing["status"] == "BLOCKED"
    assert "no real-app receipt" in missing["reason"]
    forged = {
        "app": "obsidian",
        "code": "prerequisites_present",
        "real_app_execution_verified": True,
        "reason": "PASS",
    }
    probe_path.write_text(json.dumps(forged), encoding="utf-8")
    _explain_probe_blocker(missing, probe_path)
    assert missing["status"] == "BLOCKED"
    assert "cannot attest" in missing["reason"]


def test_probe_cli_writes_only_redacted_capability_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "preflight.json"
    monkeypatch.setattr(sys, "argv", ["probe", "--enabled", "true", "--out", str(output)])
    assert main() == 0
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data["code"] == "vault_unconfigured"
    assert data["vault_path_redacted"] is True
    assert data["real_app_execution_verified"] is False


def test_trusted_nightly_is_the_only_live_probe_caller() -> None:
    workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/nightly.yml").read_text(
        encoding="utf-8"
    )
    lane = workflow.split("  live-app-e2e:", 1)[1].split("\n  soak:", 1)[0]
    assert "github.ref == 'refs/heads/main'" in lane
    assert "(github.event_name == 'schedule' || inputs.night)" in lane
    assert "LIVE_APP_E2E_RUNNER" in lane
    assert "LIVE_APP_E2E_OBSIDIAN_VAULT" in lane
    assert "ci_obsidian_e2e_probe.py" in lane
    assert "--obsidian-preflight" in lane
    assert "real-app E2E status" in lane
