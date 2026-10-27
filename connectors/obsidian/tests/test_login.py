"""The macOS login item holds exactly the owner's command and reloads it on refresh (#1686).

Since #1702 the command names no vault: the saved list in the data directory is what the connector
runs on, so what PPMA adds or removes holds at the next login.
"""

from __future__ import annotations

import plistlib
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from ppma_bridge.sdk.login import LoginAgent, LoginError

from ppma_obsidian import config, login
from ppma_obsidian.main import main


class Recorder:
    """A ``Runner`` that records launchctl commands and answers as told."""

    def __init__(self, statuses: dict[str, int] | None = None) -> None:
        self.commands: list[list[str]] = []
        self.statuses = statuses or {}

    def __call__(self, argv: Sequence[str]) -> int:
        self.commands.append(list(argv))
        # launchd answers ``print`` for a label that is not loaded (any more) with 113.
        return self.statuses.get(argv[1], 113 if argv[1] == "print" else 0)


def _agent(tmp_path: Path, **choices: object) -> LoginAgent:
    options: dict[str, object] = {
        "port": 8793,
        "data_dir": tmp_path / "data",
        "poll": 2.0,
        "max_files": 5000,
        "max_note_bytes": 1_000_000,
        "log": tmp_path / "Logs" / "ppma-obsidian.log",
        "env": {"HTTPS_PROXY": "http://proxy:3128", "SECRET": "no"},
    }
    options.update(choices)
    return login.agent(Path("/opt/py/python"), **options)  # type: ignore[arg-type]


def test_the_agent_runs_exactly_the_owners_command(tmp_path: Path) -> None:
    agent = _agent(
        tmp_path,
        excludes=["Drafts"],
        include_excerpts=True,
        allow_writes=True,
        no_dialogs=True,
    )
    assert agent.label == "com.ppma.connector.obsidian.login"
    assert agent.arguments == (
        "/opt/py/python",
        "-m",
        "ppma_obsidian.main",
        "--port",
        "8793",
        "--data-dir",
        str(tmp_path / "data"),
        "--poll",
        "2.0",
        "--max-files",
        "5000",
        "--max-note-bytes",
        "1000000",
        "--exclude",
        "Drafts",
        "--include-excerpts",
        "--allow-writes",
        "--no-dialogs",
    )
    assert agent.environment == {"HTTPS_PROXY": "http://proxy:3128"}  # proxies only


def test_a_read_only_agent_names_no_write_flag(tmp_path: Path) -> None:
    arguments = _agent(tmp_path).arguments
    assert "--allow-writes" not in arguments
    assert "--no-dialogs" not in arguments
    assert "--include-excerpts" not in arguments


def test_turn_on_saves_the_command_and_refresh_reads_it_back(tmp_path: Path) -> None:
    agent = _agent(tmp_path, allow_writes=True)
    run = Recorder({"bootout": 3})
    path = login.turn_on(agent, run=run, home=tmp_path, uid=501, platform="darwin")
    assert path == tmp_path / "Library" / "LaunchAgents" / f"{login.LABEL}.plist"
    assert plistlib.loads(path.read_bytes())["ProgramArguments"] == list(agent.arguments)
    assert login.is_installed(home=tmp_path)
    assert login.saved(home=tmp_path) == agent
    assert run.commands[-1] == ["/bin/launchctl", "bootstrap", "gui/501", str(path)]


def test_turn_off_removes_the_command(tmp_path: Path) -> None:
    login.turn_on(
        _agent(tmp_path),
        run=Recorder(),
        home=tmp_path,
        uid=501,
        platform="darwin",
        sleep=lambda _: None,
    )
    run = Recorder()
    assert login.turn_off(run=run, home=tmp_path, uid=501, platform="darwin")
    assert run.commands == [["/bin/launchctl", "bootout", f"gui/501/{login.LABEL}"]]
    assert not login.is_installed(home=tmp_path)
    assert login.saved(home=tmp_path) is None
    assert not login.turn_off(run=run, home=tmp_path, uid=501, platform="darwin")


def test_off_macos_nothing_is_written(tmp_path: Path) -> None:
    run = Recorder()
    with pytest.raises(LoginError, match="macOS only"):
        login.turn_on(_agent(tmp_path), run=run, home=tmp_path, uid=1000, platform="linux")
    assert run.commands == []
    assert not login.is_installed(home=tmp_path)


# ----------------------------------------------------------------------------------- the CLI


def test_cli_login_on_refuses_a_missing_vault_before_writing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    calls: list[LoginAgent] = []
    monkeypatch.setattr(login, "turn_on", lambda agent, **_: calls.append(agent))
    monkeypatch.setattr(
        sys, "argv", ["ppma-obsidian", "--vault", str(tmp_path / "missing"), "--login", "on"]
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "selected vault does not exist" in capsys.readouterr().err
    assert calls == []


def test_cli_login_on_saves_this_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    vault = tmp_path / "Notes"
    vault.mkdir()
    saved: list[LoginAgent] = []
    monkeypatch.setattr(login, "turn_on", lambda agent, **_: saved.append(agent))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ppma-obsidian",
            "--vault",
            str(vault),
            "--allow-writes",
            "--data-dir",
            str(tmp_path / "data"),
            "--login",
            "on",
        ],
    )
    main()
    (agent,) = saved
    assert agent.arguments[:3] == (sys.executable, "-m", "ppma_obsidian.main")
    assert "--vault" not in agent.arguments  # the vaults are the saved list (#1702)
    assert config.load_vaults(tmp_path / "data") == [vault.resolve()]
    assert "--allow-writes" in agent.arguments
    assert agent.log == login.LOG.expanduser()
    out = capsys.readouterr().out
    assert "(writes enabled)" in out
    assert "--login off" in out


def test_cli_login_on_needs_a_vault_saved_or_given(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    saved: list[LoginAgent] = []
    monkeypatch.setattr(login, "turn_on", lambda agent, **_: saved.append(agent))
    argv = ["ppma-obsidian", "--data-dir", str(tmp_path / "data"), "--login", "on"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "select at least one vault" in capsys.readouterr().err
    assert saved == []

    vault = tmp_path / "Notes"
    vault.mkdir()
    config.save_vaults(tmp_path / "data", [vault])
    main()  # once a vault is saved, --login on needs no --vault
    (agent,) = saved
    assert "--vault" not in agent.arguments
    assert "(read-only)" in capsys.readouterr().out


def test_cli_login_refresh_moves_a_1686_agents_vaults_into_the_saved_list(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """An agent written before #1702 names its vaults; refresh keeps them, in the list."""
    notes, gone = tmp_path / "Notes", tmp_path / "Gone"
    notes.mkdir()
    old = LoginAgent(
        label=login.LABEL,
        arguments=(
            "/opt/py/python",
            "-m",
            "ppma_obsidian.main",
            "--vault",
            str(notes),
            "--vault",
            str(gone),
            "--port",
            "8793",
            "--data-dir",
            str(tmp_path / "data"),
            "--poll",
            "2.0",
            "--max-files",
            "5000",
            "--max-note-bytes",
            "1000000",
            "--allow-writes",
        ),
        log=tmp_path / "log",
    )
    monkeypatch.setattr(login, "saved", lambda **_: old)
    restarted: list[LoginAgent] = []
    monkeypatch.setattr(login, "turn_on", lambda agent, **_: restarted.append(agent))
    monkeypatch.setattr(sys, "argv", ["ppma-obsidian", "--login", "refresh"])
    main()
    (agent,) = restarted
    assert "--vault" not in agent.arguments
    assert agent.arguments[3:] == (
        "--port",
        "8793",
        "--data-dir",
        str(tmp_path / "data"),
        "--poll",
        "2.0",
        "--max-files",
        "5000",
        "--max-note-bytes",
        "1000000",
        "--allow-writes",
    )
    assert config.load_vaults(tmp_path / "data") == [notes.resolve()]  # the missing one is not
    assert "writes enabled" in capsys.readouterr().out


def test_cli_login_refresh_restarts_the_saved_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    kept = _agent(tmp_path, allow_writes=True)
    monkeypatch.setattr(login, "saved", lambda **_: kept)
    restarted: list[LoginAgent] = []
    monkeypatch.setattr(login, "turn_on", lambda agent, **_: restarted.append(agent))
    monkeypatch.setattr(sys, "argv", ["ppma-obsidian", "--login", "refresh"])
    main()
    assert restarted == [kept]
    assert "writes enabled" in capsys.readouterr().out


def test_cli_login_refresh_with_nothing_saved_does_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(login, "saved", lambda **_: None)
    monkeypatch.setattr(login, "turn_on", lambda agent, **_: pytest.fail("nothing to start"))
    monkeypatch.setattr(sys, "argv", ["ppma-obsidian", "--login", "refresh"])
    main()
    assert "nothing to refresh" in capsys.readouterr().out


def test_cli_login_off_and_a_launchd_refusal_are_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(login, "turn_off", lambda **_: True)
    monkeypatch.setattr(sys, "argv", ["ppma-obsidian", "--login", "off"])
    main()
    assert "no longer starts at login" in capsys.readouterr().out

    vault = tmp_path / "Notes"
    vault.mkdir()

    def refused(agent: LoginAgent, **_: object) -> Path:
        raise LoginError("launchctl could not load it (exit 5)")

    monkeypatch.setattr(login, "turn_on", refused)
    argv = ["ppma-obsidian", "--data-dir", str(tmp_path / "data"), "--vault", str(vault)]
    monkeypatch.setattr(sys, "argv", [*argv, "--login", "on"])
    with pytest.raises(SystemExit) as error:
        main()
    assert "exit 5" in str(error.value.code)


def test_cli_login_and_check_do_not_go_together(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(
        sys, "argv", ["ppma-obsidian", "--vault", str(tmp_path), "--login", "on", "--check"]
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "do not go together" in capsys.readouterr().err
