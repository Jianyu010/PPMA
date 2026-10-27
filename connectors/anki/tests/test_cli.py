"""The CLI fails closed and --check names what is missing before anything is sensed (#1002)."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest
from ppma_bridge.sdk.confirmations import Confirmer
from ppma_bridge.sdk.dialogs import NullAsker

from ppma_anki.main import build, main

from .fake_anki import FakeAnki, serving


def _closed_port() -> int:
    """Reserve a loopback port and release it, so nothing listens there."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _argv(monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["ppma-anki", *args])


def test_check_reports_the_add_on_the_version_and_the_missing_decks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fake = FakeAnki(decks=("Default", "Spanish"))
    with serving(fake) as url:
        _argv(
            monkeypatch,
            "--deck",
            "Default",
            "--deck",
            "Gone",
            "--anki-url",
            url,
            "--data-dir",
            str(tmp_path / "data"),
            "--check",
        )
        main()
    report = json.loads(capsys.readouterr().out)
    assert report["connected"] is True
    assert report["api_version"] == 6
    assert report["selected_decks"] == ["Default", "Gone"]
    assert report["missing_decks"] == ["Gone"]
    assert report["status_port_free"] is True
    assert "exact spelling" in report["guidance"]


def test_check_names_what_to_do_when_the_add_on_is_not_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _argv(
        monkeypatch,
        "--deck",
        "Default",
        "--anki-url",
        f"http://127.0.0.1:{_closed_port()}",
        "--data-dir",
        str(tmp_path / "data"),
        "--check",
    )
    main()
    report = json.loads(capsys.readouterr().out)
    assert report["connected"] is False
    assert "not reachable" in report["error"]
    assert "never changes the AnkiConnect port" in report["guidance"]


def test_check_reports_an_occupied_status_port(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fake = FakeAnki(decks=("Default",))
    with serving(fake) as url, socket.socket(socket.AF_INET, socket.SOCK_STREAM) as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        _argv(
            monkeypatch,
            "--deck",
            "Default",
            "--anki-url",
            url,
            "--data-dir",
            str(tmp_path / "data"),
            "--port",
            str(port),
            "--check",
        )
        main()
        report = json.loads(capsys.readouterr().out)
    assert report["status_port"] == port
    assert report["status_port_free"] is False


def test_a_missing_deck_selection_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _argv(monkeypatch, "--data-dir", str(tmp_path / "data"), "--check")
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "select at least one deck" in stderr
    assert "Traceback" not in stderr


def test_a_repeated_deck_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _argv(monkeypatch, "--deck", "Default", "--deck", "Default", "--check")
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "more than once" in capsys.readouterr().err


def test_a_weakness_threshold_of_one_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _argv(
        monkeypatch,
        "--deck",
        "Default",
        "--lapse-threshold",
        "1",
        "--data-dir",
        str(tmp_path / "data"),
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "--lapse-threshold must be at least 2" in stderr
    assert "Traceback" not in stderr


@pytest.mark.parametrize("port", ["70000", "0", "-1", "eighty"])
def test_a_port_outside_the_loopback_range_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, port: str
) -> None:
    _argv(
        monkeypatch,
        "--deck",
        "Default",
        "--data-dir",
        str(tmp_path / "data"),
        "--port",
        port,
        "--check",
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "--port" in stderr
    assert "Traceback" not in stderr


def test_a_non_loopback_add_on_url_is_a_usage_error_with_guidance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _argv(
        monkeypatch,
        "--deck",
        "Default",
        "--anki-url",
        "http://192.168.1.5:8765",
        "--data-dir",
        str(tmp_path / "data"),
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    stderr = capsys.readouterr().err
    assert "local App address" in stderr
    assert "never changes the AnkiConnect port" in stderr


def test_card_writes_need_an_asker_and_get_the_confirmation_loop(tmp_path: Path) -> None:
    """#1607: every card write is asked, so a write-enabled connector must be able to ask."""
    args = (["Spanish"], "http://127.0.0.1:8765", tmp_path / "data", "http://127.0.0.1:8796")
    with pytest.raises(ValueError, match="asker"):
        build(*args, allow_writes=True)
    read_only = build(*args)
    writes = build(*args, allow_writes=True, asker=NullAsker())
    try:
        assert read_only.state.confirmer is None
        assert isinstance(writes.state.confirmer, Confirmer)
    finally:
        read_only.state.connector.runtime.close()
        writes.state.connector.runtime.close()
