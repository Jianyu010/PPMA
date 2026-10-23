"""Offline GitHub link diagnostics: one /user request, no issue scanning or token disclosure."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from ppma_code import credentials
from ppma_code import main as code_main
from ppma_code.github import GitHub


def _cli(
    monkeypatch: pytest.MonkeyPatch,
    response: Callable[[httpx.Request], httpx.Response],
    *,
    token: str | None = "secret-credential-that-must-not-appear",
) -> list[str]:
    paths: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        assert request.url.host == "api.github.com"
        assert request.headers.get("authorization") == f"Bearer {token}"
        return response(request)

    monkeypatch.setattr(credentials, "get_token", lambda **kwargs: token)
    monkeypatch.setattr(
        code_main,
        "GitHub",
        lambda value: GitHub(value, transport=httpx.MockTransport(reply)),
    )
    monkeypatch.setattr(sys, "argv", ["ppma-code", "--check-auth"])
    return paths


def test_auth_check_uses_only_github_user_and_no_repo_scan(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    paths = _cli(
        monkeypatch,
        lambda _: httpx.Response(200, json={"login": "developer"}),
    )
    monkeypatch.chdir(tmp_path)
    code_main.main()
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"github_auth": "ok", "github_user": "developer"}
    assert captured.err == ""
    assert paths == ["/user"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "invalid or expired"),
        (403, "denied access (403)"),
        (502, "HTTP 502"),
    ],
)
def test_auth_failure_reports_safe_actionable_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: int,
    expected: str,
) -> None:
    paths = _cli(monkeypatch, lambda _: httpx.Response(status, text="do-not-echo-body"))
    with pytest.raises(SystemExit) as failure:
        code_main.main()
    assert failure.value.code == 2
    output = capsys.readouterr()
    assert expected in output.err
    assert "secret-credential" not in str(output)
    assert "do-not-echo-body" not in str(output)
    assert paths == ["/user"]


def test_unreachable_api_has_no_network_fallback_or_secret_leak(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret-credential-that-must-not-appear", request=request)

    paths = _cli(monkeypatch, unavailable)
    with pytest.raises(SystemExit) as failure:
        code_main.main()
    assert failure.value.code == 2
    output = capsys.readouterr()
    assert "GitHub API is unreachable" in output.err
    assert "secret-credential" not in str(output)
    assert paths == ["/user"]


def test_missing_token_does_not_contact_github(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _cli(monkeypatch, lambda _: pytest.fail("network must not be called"), token=None)
    with pytest.raises(SystemExit) as failure:
        code_main.main()
    assert failure.value.code == 2
    assert "No GitHub token saved" in capsys.readouterr().err
    assert paths == []


def test_auth_check_rejects_side_effectful_or_broad_flags(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for incompatible in ("--check", "--set-token", "--forget-token", "--login", "--repo"):
        argv = ["ppma-code", "--check-auth", incompatible]
        if incompatible == "--login":
            argv.append("on")
        elif incompatible == "--repo":
            argv.append("/tmp/repo")
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as failure:
            code_main.main()
        assert failure.value.code == 2
        assert "--check-auth" in capsys.readouterr().err
