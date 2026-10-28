"""#1708: runner-only Obsidian preflight must not forge an E2E receipt."""

from __future__ import annotations

import json
import shutil
import socket
import sys
import tempfile
from pathlib import Path

import pytest

from scripts import ci_obsidian_e2e_probe as probe
from scripts.ci_live_app_e2e import _explain_probe_blocker, evaluate
from scripts.ci_obsidian_e2e_probe import EXECUTABLE_ENV, MARKER, MARKER_TEXT, inspect, main


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "isolated-vault"
    vault.mkdir()
    (vault / ".obsidian").mkdir()
    return vault


def _executable(tmp_path: Path) -> str:
    """A path only counts as installed when it names a real executable file (#1708 review F1)."""
    path = tmp_path / "obsidian"
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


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


def test_installed_app_and_gui_are_separate_prerequisites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    (vault / MARKER).write_text(MARKER_TEXT, encoding="utf-8")
    monkeypatch.setattr(probe, "_discover", lambda: None)
    absent = inspect(enabled=True, vault=str(vault), executable="", gui_available=True)
    assert absent["code"] == "obsidian_not_installed"
    executable = _executable(tmp_path)
    headless = inspect(enabled=True, vault=str(vault), executable=executable, gui_available=False)
    assert headless["code"] == "gui_unavailable"
    ready = inspect(enabled=True, vault=str(vault), executable=executable, gui_available=True)
    assert ready["ready"] is True
    assert ready["real_app_execution_verified"] is False
    assert "readback" in ready["reason"]
    assert ready["vault_path_redacted"] is True
    assert str(tmp_path) not in json.dumps(ready)


def test_a_symlinked_ancestor_is_a_layout_not_a_redirect(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    vault = _vault(real)
    (vault / MARKER).write_text(MARKER_TEXT, encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    through = inspect(
        enabled=True,
        vault=str(link / "isolated-vault"),
        executable=_executable(tmp_path),
        gui_available=True,
    )
    assert through["code"] == "prerequisites_present"


def test_a_live_display_socket_is_proof_even_without_a_display_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A Unix-domain socket path is capped at ~104 bytes on macOS, and pytest's ``tmp_path`` embeds
    # this test's 71-character name - ``pytest-of-edge/pytest-N/<name>0/X7`` - so the bind fails
    # with ``OSError: AF_UNIX path too long`` before anything about the probe is exercised. The
    # proof needs no per-test directory, only a short one to point the probe at: ``mkdtemp`` in
    # TMPDIR is ~55 bytes here, well inside the cap.
    short = Path(tempfile.mkdtemp(prefix="x11-"))
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(short / "X7"))
        monkeypatch.setattr(probe, "X11_SOCKET_DIR", str(short))
        monkeypatch.setenv("DISPLAY", ":7")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        assert probe._display() == "ready"
        monkeypatch.delenv("DISPLAY")
        assert probe._display() == "elsewhere"
    finally:
        server.close()
        shutil.rmtree(short, ignore_errors=True)


def test_the_probe_says_why_a_live_display_is_not_in_the_runner_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path)
    (vault / MARKER).write_text(MARKER_TEXT, encoding="utf-8")
    executable = _executable(tmp_path)
    monkeypatch.setattr(probe, "_named_display", lambda: False)
    monkeypatch.setattr(probe, "_display_sockets", lambda: True)
    elsewhere = inspect(enabled=True, vault=str(vault), executable=executable)
    assert elsewhere["code"] == "gui_not_in_environment"
    assert "export" in elsewhere["reason"]
    monkeypatch.setattr(probe, "_display_sockets", lambda: False)
    absent = inspect(enabled=True, vault=str(vault), executable=executable)
    assert absent["code"] == "gui_unavailable"


def test_an_installed_executable_is_found_off_the_runner_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "obsidian"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(probe, "INSTALL_LOCATIONS", (str(executable),))
    monkeypatch.setattr(probe, "APPIMAGE_GLOB", str(tmp_path / "none" / "*.AppImage"))
    assert probe._discover() == str(executable)


def test_the_owner_can_pin_the_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path)
    (vault / MARKER).write_text(MARKER_TEXT, encoding="utf-8")
    output = tmp_path / "preflight.json"
    monkeypatch.setattr(probe, "_named_display", lambda: True)
    monkeypatch.setenv(EXECUTABLE_ENV, _executable(tmp_path))
    monkeypatch.setattr(
        sys,
        "argv",
        ["probe", "--enabled", "true", "--vault", str(vault), "--out", str(output)],
    )
    assert main() == 0
    assert json.loads(output.read_text(encoding="utf-8"))["code"] == "prerequisites_present"


@pytest.mark.parametrize("pin", ["/opt/obsidian/obsidian", "obsidian", "."])
def test_a_stale_pin_falls_back_to_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pin: str
) -> None:
    """A wrong pin must not decide the answer in either direction (#1708 review F1)."""
    vault = _vault(tmp_path)
    (vault / MARKER).write_text(MARKER_TEXT, encoding="utf-8")
    monkeypatch.setattr(probe, "_discover", lambda: "/opt/real/obsidian")
    assert (
        inspect(enabled=True, vault=str(vault), executable=pin, gui_available=True)["code"]
        == "prerequisites_present"
    )
    monkeypatch.setattr(probe, "_discover", lambda: None)
    assert (
        inspect(enabled=True, vault=str(vault), executable=pin, gui_available=True)["code"]
        == "obsidian_not_installed"
    )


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
    # A fresh refusal: an already-explained one keeps its first answer (#1708 review).
    again = evaluate(enabled=True, sha="a" * 40, run_id="123", attempt="1", runner="run")
    _explain_probe_blocker(again, probe_path)
    assert again["status"] == "BLOCKED"
    assert "cannot attest" in again["reason"]


def test_a_preflight_never_explains_the_lanes_own_defect(tmp_path: Path) -> None:
    probe_path = tmp_path / "preflight.json"
    probe_path.write_text(
        json.dumps({"app": "obsidian", "code": "gui_unavailable"}), encoding="utf-8"
    )
    wrong_runner = evaluate(
        enabled=True, sha="a" * 40, run_id="123", attempt="1", runner="bad runner"
    )
    assert wrong_runner["status"] == "BLOCKED"
    defect = wrong_runner["reason"]
    _explain_probe_blocker(wrong_runner, probe_path)
    assert wrong_runner["reason"] == defect
    assert "Obsidian" not in wrong_runner["reason"]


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
