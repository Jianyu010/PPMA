"""Tests for the pinned, fail-closed Bandit invocation."""

from __future__ import annotations

import subprocess

import pytest

from scripts import security_gate


def test_security_scan_uses_version_pinned_uv_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def run(args: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        commands.append(args)
        assert check is False
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(security_gate.subprocess, "run", run)
    assert security_gate.main() == 0
    assert commands == [
        ["uvx", "--from", "bandit==1.8.6", "bandit", "-r", "src", "-c", ".bandit.yaml"]
    ]


def test_security_findings_fail_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(args: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 7)

    monkeypatch.setattr(security_gate.subprocess, "run", fail)
    assert security_gate.main() == 7


def test_missing_uv_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(args: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("uvx not installed")

    monkeypatch.setattr(security_gate.subprocess, "run", fail)
    assert security_gate.main() == 1
