"""The executor capability probe proves only what it can confirm, and refuses the rest (#1288)."""

from __future__ import annotations

import json
import os
import socket
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import ci_capability_probe as probe
from scripts.ci_capability_probe import (
    KEYS,
    SCHEMA,
    Machine,
    _linux,
    capability,
    main,
    session_problem,
)

HEADLESS = Machine("linux", False, "no x11 or wayland session in the environment")
DESKTOP = Machine("linux", True, "x11 session with a live display socket")


@contextmanager
def environment(**values: str) -> Iterator[None]:
    """The probe reads exactly these variables on Linux, and nothing else."""
    stripped = {
        key: value
        for key, value in os.environ.items()
        if key not in {"XDG_SESSION_TYPE", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"}
    }
    with patch.dict(os.environ, {**stripped, **values}, clear=True):
        yield


def listening_socket(path: Path) -> Path:
    """A real AF_UNIX socket file, which is what a live display server leaves behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.close()
    return path


def test_no_session_type_is_headless() -> None:
    with environment(DISPLAY=":0"):
        assert _linux() == Machine("linux", False, "no x11 or wayland session in the environment")


@pytest.mark.parametrize("kind", ["tty", "", "wayland-ish"])
def test_an_unknown_session_type_is_headless(kind: str) -> None:
    with environment(XDG_SESSION_TYPE=kind, DISPLAY=":0"):
        assert _linux().desktop is False


def test_an_exported_display_without_a_socket_is_headless() -> None:
    """#1288 F1: a variable is a claim; the socket is the proof."""
    with (
        tempfile.TemporaryDirectory() as tmp,
        environment(XDG_SESSION_TYPE="x11", DISPLAY=":0"),
        patch.object(probe, "X11_SOCKET_DIR", tmp),
    ):
        facts = _linux()
    assert facts == Machine("linux", False, "x11 session with no local display socket")


@pytest.mark.parametrize("display", ["build-host:0", "unix:0", ":0", "nonsense"])
def test_only_a_local_display_with_a_socket_is_a_desktop(display: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        if display.startswith("unix:"):
            listening_socket(Path(tmp) / "X0")
        with (
            environment(XDG_SESSION_TYPE="x11", DISPLAY=display),
            patch.object(probe, "X11_SOCKET_DIR", tmp),
        ):
            facts = _linux()
    expected = (
        DESKTOP
        if display == "unix:0"
        else Machine("linux", False, "x11 session with no local display socket")
    )
    assert facts == expected


def test_an_x11_session_with_its_socket_is_a_desktop() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        listening_socket(Path(tmp) / "X0")
        with (
            environment(XDG_SESSION_TYPE="x11", DISPLAY=":0.0"),
            patch.object(probe, "X11_SOCKET_DIR", tmp),
        ):
            facts = _linux()
    assert facts == DESKTOP


def test_a_wayland_session_with_its_socket_is_a_desktop() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        listening_socket(Path(tmp) / "wayland-0")
        with environment(
            XDG_SESSION_TYPE="wayland", XDG_RUNTIME_DIR=tmp, WAYLAND_DISPLAY="wayland-0"
        ):
            facts = _linux()
    assert facts == Machine("linux", True, "wayland session with a live display socket")


def test_a_wayland_session_without_a_runtime_dir_or_socket_is_headless() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with environment(XDG_SESSION_TYPE="wayland", XDG_RUNTIME_DIR=tmp, WAYLAND_DISPLAY="w"):
            assert _linux().desktop is False
        with environment(XDG_SESSION_TYPE="wayland", WAYLAND_DISPLAY="wayland-0"):
            assert _linux().desktop is False


def test_a_wayland_display_name_cannot_escape_the_runtime_directory() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        listening_socket(Path(tmp) / "wayland-0")
        with environment(
            XDG_SESSION_TYPE="wayland", XDG_RUNTIME_DIR=tmp, WAYLAND_DISPLAY="../wayland-0"
        ):
            assert _linux().desktop is False


def test_a_headless_machine_records_a_headless_session() -> None:
    record = capability(HEADLESS, now=datetime(2026, 11, 2, 9, 0, tzinfo=UTC))
    assert record == {
        "schema": SCHEMA,
        "platform": "linux",
        "session": "headless",
        "display": False,
        "method": "no x11 or wayland session in the environment",
        "probed_at": "2026-11-02T09:00:00+00:00",
    }
    assert set(record) == KEYS


def test_a_proven_desktop_records_its_display() -> None:
    record = capability(DESKTOP)
    assert record["session"] == "interactive-desktop"
    assert record["display"] is True


def test_an_unknown_platform_names_no_platform() -> None:
    record = capability(Machine(None, False, "unknown platform 'aix'"))
    assert record["platform"] is None
    assert record["session"] == "headless"


def test_the_cli_writes_the_record_and_prints_what_it_proved() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "nested" / "capabilities.json"
        assert main(["--out", str(out)]) == 0
        record = json.loads(out.read_text(encoding="utf-8"))
    assert set(record) == KEYS
    assert record["schema"] == SCHEMA
    assert record["probed_at"].endswith("+00:00")


def test_a_matching_probe_proves_the_session() -> None:
    assert session_problem("headless", capability(HEADLESS), "linux") is None
    assert session_problem("interactive-desktop", capability(DESKTOP), "linux") is None


def test_a_desktop_capable_executor_also_proves_a_headless_row() -> None:
    """#1288 F2: the row's session is a minimum, so a stronger machine is not refused."""
    assert session_problem("headless", capability(DESKTOP), "linux") is None


@pytest.mark.parametrize("record", [None, [], "headless"])
def test_a_missing_probe_is_named(record: object) -> None:
    assert session_problem("headless", record, "linux") == (
        "evidence carries no executor capability probe"
    )


def test_an_unknown_or_missing_key_is_refused() -> None:
    assert session_problem("headless", {**capability(HEADLESS), "trusted": True}, "linux") == (
        "the capability probe names unknown keys"
    )
    partial = {key: value for key, value in capability(HEADLESS).items() if key != "probed_at"}
    assert session_problem("headless", partial, "linux") == "the capability probe omits probed_at"


def test_another_schema_or_platform_never_proves_this_row() -> None:
    assert session_problem("headless", capability(HEADLESS), "windows") == (
        "the capability probe ran on 'linux', not windows"
    )
    record = {**capability(HEADLESS), "schema": "ppma-executor-capability-v2"}
    assert session_problem("headless", record, "linux") == (
        "the capability probe is not ppma-executor-capability-v1"
    )


def test_a_headless_probe_never_proves_a_desktop_row() -> None:
    assert session_problem("interactive-desktop", capability(HEADLESS), "linux") == (
        "the capability probe proves a headless session, not interactive-desktop"
    )


@pytest.mark.parametrize(
    "record",
    [
        {**capability(DESKTOP), "display": False},
        {**capability(HEADLESS), "display": True},
        {**capability(HEADLESS), "display": "false"},
    ],
)
def test_a_probe_that_contradicts_itself_is_refused(record: dict[str, object]) -> None:
    """#1288 F5: the six keys must agree with each other, on either kind of row."""
    assert session_problem("headless", record, "linux") == (
        "the capability probe contradicts its own session and display"
    )


def test_a_probe_without_a_method_or_a_stamp_is_refused() -> None:
    assert session_problem("headless", {**capability(HEADLESS), "method": " "}, "linux") == (
        "the capability probe does not say how it proved the session"
    )


@pytest.mark.parametrize("stamp", [None, "2026-11-02T09:00:00", "yesterday", 12345])
def test_a_probe_without_a_usable_stamp_is_refused(stamp: object) -> None:
    record = {**capability(HEADLESS), "probed_at": stamp}
    assert session_problem("headless", record, "linux") == (
        "the capability probe has no usable timestamp"
    )


def test_an_unknown_session_is_refused() -> None:
    record = {**capability(HEADLESS), "session": "desktop-ish"}
    assert session_problem("headless", record, "linux") == (
        "the capability probe names no known session"
    )
