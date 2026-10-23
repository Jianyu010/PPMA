"""Offline structure checks for the supported Windows GitHub setup path (#1256).

These tests never touch a real GitHub account, keyring, task, registry or network.
Runtime fallbacks and HTTP auth behavior are covered by the code connector's own tests.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_windows_connector_install_does_not_require_task_scheduler_binary() -> None:
    source = (ROOT / "scripts" / "install-connectors.ps1").read_text(encoding="utf-8")
    assert "if (Test-Path -LiteralPath $schtasks)" in source
    assert 'throw "Task Scheduler CLI was not found' not in source
    assert "$taskWasInstalled = $false" in source
    assert "if ($taskWasInstalled)" in source


def test_windows_setup_checks_github_identity_before_start_and_pair() -> None:
    source = (ROOT / "scripts" / "setup-github.ps1").read_text(encoding="utf-8")
    identity_check = "Invoke-Native $connectorPython @('-m','ppma_code.main','--check-auth')"
    start = "Invoke-Native $connectorPython @('-m','ppma_code.main','--repo'"
    pairing = "Invoke-RestMethod -Method Post -Uri"
    assert identity_check in source
    assert source.index("--set-token") < source.index(identity_check)
    assert source.index(identity_check) < source.index(start) < source.index(pairing)
    assert "Invoke-Native $connectorPython @('-m','ppma_code.main','--check')" not in source
    assert "PPMA_OWNER_TOKEN" in source
    assert 'Bearer $owner' in source
    assert 'Bearer $owner" }' in source
    assert "Write-Host $owner" not in source


def test_github_setup_never_persists_or_echoes_a_token() -> None:
    source = (ROOT / "scripts" / "setup-github.ps1").read_text(encoding="utf-8")
    assert "auth token --hostname github.com | & $connectorPython" in source
    assert "Set-Content $owner" not in source
    assert "Set-Content $token" not in source
    assert "Out-File $token" not in source
    assert "Write-Host $owner" not in source
