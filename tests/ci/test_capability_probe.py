"""The executor capability probe proves only what it can confirm, and refuses the rest (#1288)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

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
DESKTOP = Machine("linux", True, "x11 session with an attached display")


@contextmanager
def environment(**values: str) -> Iterator[None]:
    """The probe reads exactly these variables on Linux, and nothing else."""
    stripped = {
        key: value
        for key, value in os.environ.items()
        if key not in {"XDG_SESSION_TYPE", "DISPLAY", "WAYLAND_DISPLAY"}
    }
    with patch.dict(os.environ, {**stripped, **values}, clear=True):
        yield


class LinuxProbeTests(unittest.TestCase):
    """A display is claimed only when a session type and a display are both there."""

    def test_no_session_type_is_headless(self) -> None:
        with environment(DISPLAY=":0"):
            assert _linux() == Machine(
                "linux", False, "no x11 or wayland session in the environment"
            )

    def test_a_session_type_without_a_display_is_headless(self) -> None:
        with environment(XDG_SESSION_TYPE="x11"):
            facts = _linux()
        assert facts.desktop is False
        assert facts.method == "x11 session with no attached display"

    def test_an_unknown_session_type_is_headless(self) -> None:
        with environment(XDG_SESSION_TYPE="tty", DISPLAY=":0"):
            assert _linux().desktop is False

    def test_x11_and_wayland_with_a_display_are_desktops(self) -> None:
        with environment(XDG_SESSION_TYPE="x11", DISPLAY=":0"):
            facts = _linux()
        assert facts.desktop is True
        assert facts.method == "x11 session with an attached display"
        with environment(XDG_SESSION_TYPE="wayland", WAYLAND_DISPLAY="wayland-0"):
            wayland = _linux()
        assert wayland.desktop is True
        assert wayland.method == "wayland session with an attached display"


class RecordTests(unittest.TestCase):
    """The record is the six keys the matrix reads, and it never overstates the machine."""

    def test_a_headless_machine_records_a_headless_session(self) -> None:
        record = capability(HEADLESS, now=datetime(2026, 11, 2, 9, 0, tzinfo=UTC))
        assert set(record) == KEYS
        assert record == {
            "schema": SCHEMA,
            "platform": "linux",
            "session": "headless",
            "display": False,
            "method": "no x11 or wayland session in the environment",
            "probed_at": "2026-11-02T09:00:00+00:00",
        }

    def test_a_proven_desktop_records_its_display(self) -> None:
        record = capability(DESKTOP)
        assert record["session"] == "interactive-desktop"
        assert record["display"] is True

    def test_an_unknown_platform_names_no_platform(self) -> None:
        record = capability(Machine(None, False, "unknown platform 'aix'"))
        assert record["platform"] is None
        assert record["session"] == "headless"

    def test_the_cli_writes_the_record_and_prints_what_it_proved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "capabilities.json"
            assert main(["--out", str(out)]) == 0
            record = json.loads(out.read_text(encoding="utf-8"))
        assert set(record) == KEYS
        assert record["schema"] == SCHEMA
        assert record["probed_at"].endswith("+00:00")


class SessionProblemTests(unittest.TestCase):
    """Every way a probe can fail to stand behind a row is named, never inferred."""

    def test_a_matching_probe_proves_the_session(self) -> None:
        assert session_problem("headless", capability(HEADLESS), "linux") is None
        assert session_problem("interactive-desktop", capability(DESKTOP), "linux") is None

    def test_a_missing_probe_is_named(self) -> None:
        assert session_problem("headless", None, "linux") == (
            "evidence carries no executor capability probe"
        )
        assert session_problem("headless", [], "linux") == (
            "evidence carries no executor capability probe"
        )

    def test_an_unknown_key_is_refused(self) -> None:
        record = {**capability(HEADLESS), "trusted": True}
        assert session_problem("headless", record, "linux") == (
            "the capability probe names unknown keys"
        )

    def test_another_schema_or_platform_never_proves_this_row(self) -> None:
        assert session_problem("headless", capability(HEADLESS), "windows") == (
            "the capability probe ran on 'linux', not windows"
        )
        record = {**capability(HEADLESS), "schema": "ppma-executor-capability-v2"}
        assert session_problem("headless", record, "linux") == (
            "the capability probe is not ppma-executor-capability-v1"
        )

    def test_a_headless_probe_never_proves_a_desktop_row(self) -> None:
        assert session_problem("interactive-desktop", capability(HEADLESS), "linux") == (
            "the capability probe proves a headless session, not interactive-desktop"
        )

    def test_a_desktop_session_without_a_display_proves_nothing(self) -> None:
        record = {**capability(DESKTOP), "display": False}
        assert session_problem("interactive-desktop", record, "linux") == (
            "the capability probe proves no attached display"
        )

    def test_a_probe_without_a_method_or_a_stamp_is_refused(self) -> None:
        assert session_problem("headless", {**capability(HEADLESS), "method": " "}, "linux") == (
            "the capability probe does not say how it proved the session"
        )
        no_stamp = {**capability(HEADLESS), "probed_at": None}
        assert session_problem("headless", no_stamp, "linux") == (
            "the capability probe has no usable timestamp"
        )
        # A naive stamp has no zone, so it cannot say when the probe really ran.
        naive = {**capability(HEADLESS), "probed_at": "2026-11-02T09:00:00"}
        assert session_problem("headless", naive, "linux") == (
            "the capability probe has no usable timestamp"
        )

    def test_an_unknown_session_is_refused(self) -> None:
        record = {**capability(HEADLESS), "session": "desktop-ish"}
        assert session_problem("headless", record, "linux") == (
            "the capability probe names no known session"
        )
