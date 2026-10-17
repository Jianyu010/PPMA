"""WSL credential transport uses native vault operations and never argv secrets."""

import json
import subprocess
from typing import Any

import pytest

from ppma.hyper_agent.adapters.credentials.windows import WindowsKeychain


def test_secret_uses_stdin_and_a_native_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        assert "offline-secret" not in str(argv)
        request = json.loads(kwargs["input"])
        answer = "offline-secret" if request["operation"] == "get" else None
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

    monkeypatch.setattr(subprocess, "run", run)
    vault = WindowsKeychain("/mnt/c/python.exe")
    vault.set_password("test", "main", "offline-secret")
    assert vault.get_password("test", "main") == "offline-secret"
    vault.delete_password("test", "main")
    assert [json.loads(k["input"])["operation"] for _, k in calls] == ["set", "get", "delete"]


def test_vault_failure_never_exposes_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 1, "", "private credential"),
    )
    with pytest.raises(RuntimeError, match="refused") as error:
        WindowsKeychain("python.exe").get_password("test", "main")
    assert "private credential" not in str(error.value)
