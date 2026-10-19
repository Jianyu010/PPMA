"""Starting at login: a plain LaunchAgent on the saved repositories, refused with none saved."""

import plistlib
from collections.abc import Sequence
from pathlib import Path

import pytest
from ppma_bridge.sdk.login import LoginAgent, LoginError

from ppma_code import config, login


class Recorder:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> int:
        self.commands.append(list(argv))
        return 113 if argv[1:2] == ["print"] else 0  # launchd: the label is gone


def _agent(tmp_path: Path, *, no_dialogs: bool = False) -> LoginAgent:
    return login.agent(
        Path("/tool/bin/python"),
        port=8791,
        data_dir=tmp_path / "code",
        poll=60.0,
        no_dialogs=no_dialogs,
        log=tmp_path / "ppma-code.log",
        env={"HTTPS_PROXY": "http://proxy:3128", "GITHUB_TOKEN": "never handed on"},
    )


def test_the_agent_serves_the_saved_repos_without_naming_them(tmp_path: Path) -> None:
    info = plistlib.loads(_agent(tmp_path).plist())
    assert info["ProgramArguments"] == [
        "/tool/bin/python",
        "-m",
        "ppma_code.main",
        "--port",
        "8791",
        "--data-dir",
        str(tmp_path / "code"),
        "--poll",
        "60.0",
    ]
    assert info["EnvironmentVariables"] == {"HTTPS_PROXY": "http://proxy:3128"}
    assert info["Label"] == login.LABEL
    assert "--no-dialogs" in _agent(tmp_path, no_dialogs=True).arguments


def test_turn_on_refuses_without_saved_repos(tmp_path: Path) -> None:
    run = Recorder()
    with pytest.raises(LoginError, match="no repositories saved"):
        login.turn_on(_agent(tmp_path), tmp_path / "code", run=run, home=tmp_path, uid=501)
    assert run.commands == []


def test_turn_on_and_off_load_and_unload_the_agent(tmp_path: Path) -> None:
    data = tmp_path / "code"
    config.save_repos(data, [tmp_path / "repo"])
    run = Recorder()
    path = login.turn_on(_agent(tmp_path), data, run=run, home=tmp_path, uid=501, platform="darwin")
    assert run.commands[-1] == ["/bin/launchctl", "bootstrap", "gui/501", str(path)]
    assert login.turn_off(run=run, home=tmp_path, uid=501, platform="darwin")
    assert run.commands[-1] == ["/bin/launchctl", "bootout", f"gui/501/{login.LABEL}"]
    assert not path.exists()
