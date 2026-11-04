"""Offline GUI driver tests: accessible actions, strict evidence, and no arbitrary selectors."""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.scenarios.gui_browser import (
    GuiCaseError,
    GuiLedgerError,
    _check_ledger,
    _guard,
    _local_json,
    _origin,
    _perform,
    validate_gui_step,
)
from tests.scenarios.gui_seed import SEED_SCRIPT


def test_strict_gui_actions_and_loopback_origin() -> None:
    for invalid in (
        {"action": "click", "selector": "#save", "name": "Save"},
        {"action": "click", "role": "button", "name": ""},
        {"action": "fill", "role": "button", "name": "Save", "value": "x"},
        {"action": "fill", "role": "slider", "name": "How proactive PPMA is", "value": "3"},
        {"action": "expect", "role": "heading", "name": "X", "value": "x"},
        {"action": "select", "role": "button", "name": "Save", "value": "x"},
        {"action": "select", "role": "combobox", "name": "Backend"},
        {"action": "select", "role": "combobox", "name": "Backend", "value": "  "},
        {"action": "select", "role": "combobox", "name": "Backend", "value": {"en": "API"}},
        {"action": "check", "role": "textbox", "name": "Ask PPMA"},
        {"action": "check", "role": "checkbox", "name": "System-1", "value": "on"},
        {"action": "click", "role": "radio", "name": "English", "value": "on"},
        {"action": "click", "role": ["button"], "name": "Ask"},
        {"action": "click", "role": "button", "name": {"en": "Ask"}},
        {"action": "click", "role": "button", "name": {"en": "", "zh": "提交"}},
    ):
        with pytest.raises(GuiCaseError):
            validate_gui_step(invalid)
    for url in (
        "https://127.0.0.1:8765",
        "http://localhost:8765",
        "http://127.0.0.1:8765@evil.test",
        "http://127.0.0.1:8765/app/",
    ):
        with pytest.raises(GuiCaseError):
            _origin(url)


def test_accessible_control_interactions_do_not_require_chromium() -> None:
    """The PR gate can test selectors offline; a separate runner owns browser E2E."""

    class Locator:
        def __init__(self, name: str) -> None:
            self.name = name

        def click(self, *, timeout: int) -> None:
            assert (self.name, timeout) == ("Settings", 10_000)

        def fill(self, value: str, *, timeout: int) -> None:
            assert (self.name, value, timeout) == ("Ask PPMA", "Atlas", 10_000)

        def select_option(self, *, label: str, timeout: int) -> None:
            assert (self.name, label, timeout) == ("Backend", "Claude Code", 10_000)

        def check(self, *, timeout: int) -> None:
            assert (self.name, timeout) == ("English", 10_000)

        def wait_for(self, *, state: str, timeout: int) -> None:
            assert (self.name, state, timeout) == ("Settings", "visible", 10_000)

    class Page:
        def get_by_role(self, role: str, *, name: str, exact: bool) -> Locator:
            assert exact is True
            assert (role, name) in {
                ("button", "Settings"),
                ("textbox", "Ask PPMA"),
                ("combobox", "Backend"),
                ("radio", "English"),
            }
            return Locator(name)

    page = Page()
    _perform(page, {"action": "click", "role": "button", "name": "Settings"})
    _perform(page, {"action": "fill", "role": "textbox", "name": "Ask PPMA", "value": "Atlas"})
    _perform(
        page, {"action": "select", "role": "combobox", "name": "Backend", "value": "Claude Code"}
    )
    _perform(page, {"action": "check", "role": "radio", "name": "English"})
    _perform(page, {"action": "expect", "role": "button", "name": "Settings"})


def test_a_spinbutton_takes_fill_text() -> None:
    """The Proactivity page's daily limit is a bounded number input, filled like a textbox."""

    class Locator:
        def fill(self, value: str, *, timeout: int) -> None:
            assert (value, timeout) == ("7", 10_000)

    class Page:
        def get_by_role(self, role: str, *, name: str, exact: bool) -> Locator:
            assert (role, name, exact) == ("spinbutton", "Daily interruption limit", True)
            return Locator()

    _perform(
        Page(),
        {
            "action": "fill",
            "role": "spinbutton",
            "name": "Daily interruption limit",
            "value": "7",
        },
    )


def test_localized_accessible_names_are_exact() -> None:
    class Page:
        def get_by_role(self, role: str, *, name: str, exact: bool) -> Any:
            assert (role, name, exact) == ("button", "提交", True)

            class Locator:
                def click(self, *, timeout: int) -> None:
                    assert timeout == 10_000

            return Locator()

    _perform(
        Page(),
        {"action": "click", "role": "button", "name": {"en": "Ask", "zh": "提交"}},
        language="zh",
    )


def test_localized_option_labels_select_the_matching_text() -> None:
    """A translated option label picks the visible text, never a positional index."""

    class Page:
        def get_by_role(self, role: str, *, name: str, exact: bool) -> Any:
            assert (role, name, exact) == ("combobox", "导入类别", True)

            class Locator:
                def select_option(self, *, label: str, timeout: int) -> None:
                    assert (label, timeout) == ("健康", 10_000)

            return Locator()

    _perform(
        Page(),
        {
            "action": "select",
            "role": "combobox",
            "name": {"en": "Import category", "zh": "导入类别"},
            "value": {"en": "Health", "zh": "健康"},
        },
        language="zh",
    )


def test_broken_backend_route_has_no_ledger_proof(monkeypatch: Any) -> None:
    from tests.scenarios import gui_browser

    predicate = {"kind": "event", "type": "user.request", "count": ">=1"}
    monkeypatch.setattr(
        gui_browser,
        "_read_json",
        lambda origin, path: {
            "head": 1,
            "first": 1,
            "entries": [{"cursor": 1, "kind": "event", "type": "user.request"}],
        },
    )
    _check_ledger("http://127.0.0.1:8765", predicate)
    monkeypatch.setattr(
        gui_browser,
        "_read_json",
        lambda origin, path: {"head": 0, "first": 1, "entries": []},
    )
    with pytest.raises(gui_browser.GuiLedgerError, match="expected >=1, found 0") as raised:
        _check_ledger("http://127.0.0.1:8765", predicate)
    # The failure names the exact predicate and count shortfall, never a free-text guess
    # (#1461 F5): the report and validator consume these structured fields.
    assert raised.value.predicate == predicate
    assert raised.value.found == 0


class _Route:
    def __init__(self, url: str) -> None:
        self.request = type("Request", (), {"url": url})()
        self.action = ""

    def continue_(self) -> None:
        self.action = "continue"

    def abort(self, code: str) -> None:
        self.action = code


def test_external_network_and_origin_prefix_are_denied() -> None:
    for url, expected in (
        ("http://127.0.0.1:8765/app/", "continue"),
        ("http://127.0.0.1:8765.evil.test/app/", "blockedbyclient"),
        ("https://example.test/app/", "blockedbyclient"),
    ):
        route = _Route(url)
        _guard(route, "http://127.0.0.1:8765")
        assert route.action == expected


def test_ledger_predicate_never_accepts_preexisting_evidence(monkeypatch: Any) -> None:
    """A previous user.request cannot make a broken GUI button appear to work."""
    from tests.scenarios import gui_browser

    def fake_read(origin: str, path: str) -> dict[str, Any]:
        assert "after=7" in path
        return {"head": 7, "first": 1, "entries": []}

    monkeypatch.setattr(gui_browser, "_read_json", fake_read)
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    with pytest.raises(GuiCaseError, match="expected >=1, found 0"):
        _check_ledger(
            "http://127.0.0.1:8765",
            {"kind": "event", "type": "user.request", "count": ">=1"},
            after=7,
        )


def test_an_outcome_predicate_matches_the_answered_commands_type(monkeypatch: Any) -> None:
    """An outcome row names its command's type in ``command_type`` — it has no ``type`` (#1293).

    That is how a case proves the answer it clicked was recorded; a row of another command
    type cannot satisfy it.
    """
    from tests.scenarios import gui_browser

    def fake_read(origin: str, path: str) -> dict[str, Any]:
        assert "after=7" in path
        return {
            "head": 9,
            "first": 1,
            "entries": [
                {"cursor": 8, "kind": "outcome", "command_type": "ui.ask", "status": "executed"},
                {
                    "cursor": 9,
                    "kind": "outcome",
                    "command_type": "ui.notify",
                    "status": "executed",
                },
            ],
        }

    monkeypatch.setattr(gui_browser, "_read_json", fake_read)
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    _check_ledger(
        "http://127.0.0.1:8765",
        {"kind": "outcome", "type": "ui.ask", "count": ">=1"},
        after=7,
    )
    with pytest.raises(GuiLedgerError, match="expected >=2, found 1"):
        _check_ledger(
            "http://127.0.0.1:8765",
            {"kind": "outcome", "type": "ui.notify", "count": ">=2"},
            after=7,
        )


def test_a_denied_request_names_the_predicate_a_later_step_left_unmet(monkeypatch: Any) -> None:
    """The broken-route negative fails a *step*, but its proof is the unmet ledger predicate.

    With the request route denied the seeded question is never asked, so answering it fails
    before any predicate check runs; the artifact must still carry the structured ledger
    failure the report's validator requires (#1293).
    """
    from tests.scenarios import gui_browser

    missing = {"kind": "event", "type": "user.request", "count": ">=1"}
    asked = {"kind": "outcome", "type": "ui.ask", "count": ">=1"}
    monkeypatch.setattr(
        gui_browser,
        "_read_json",
        lambda origin, path: {"head": 0, "first": 1, "entries": []},
    )
    unmet = gui_browser._first_unmet(
        "http://127.0.0.1:8765", [{"ledger": missing}, {"ledger": asked}], 0
    )
    assert unmet is not None
    assert unmet.predicate == missing
    # The rendered form is what the validator looks for in the failure's error text.
    assert str(unmet) == "ledger event/user.request: expected >=1, found 0"


def test_an_unmet_predicate_needs_a_usable_baseline(monkeypatch: Any) -> None:
    """Diagnosing a step failure never invents evidence or masks the original error."""
    from tests.scenarios import gui_browser

    monkeypatch.setattr(
        gui_browser,
        "_read_json",
        lambda origin, path: pytest.fail("no ledger read without a usable baseline"),
    )
    predicate = {"kind": "event", "type": "user.request", "count": ">=1"}
    assert gui_browser._first_unmet("http://127.0.0.1:8765", [{"ledger": predicate}], None) is None
    assert gui_browser._first_unmet("http://127.0.0.1:8765", [{"ledger": predicate}], True) is None


def test_a_met_predicate_answers_none(monkeypatch: Any) -> None:
    from tests.scenarios import gui_browser

    monkeypatch.setattr(
        gui_browser,
        "_read_json",
        lambda origin, path: {
            "head": 1,
            "first": 1,
            "entries": [{"cursor": 1, "kind": "outcome", "command_type": "ui.ask"}],
        },
    )
    asked = {"kind": "outcome", "type": "ui.ask", "count": ">=1"}
    assert gui_browser._first_unmet("http://127.0.0.1:8765", [{"ledger": asked}], 0) is None


def test_only_a_denied_route_control_timeout_names_an_unmet_predicate(monkeypatch: Any) -> None:
    """F1: a crash, a settle error or a step that is not a control is never the negative proof."""
    from tests.scenarios import gui_browser

    class ControlTimeout(Exception):
        pass

    monkeypatch.setattr(
        gui_browser,
        "import_module",
        lambda _name: SimpleNamespace(TimeoutError=ControlTimeout),
    )
    monkeypatch.setattr(
        gui_browser, "_read_json", lambda origin, path: {"head": 0, "first": 1, "entries": []}
    )
    predicate = {"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}}
    control = {"gui": {"action": "expect", "role": "button", "name": "File it"}}
    unmet = gui_browser._denied_route_unmet(
        "http://127.0.0.1:8765",
        deny_request_route=True,
        denied_hits=1,
        step=control,
        error=ControlTimeout("waiting for get_by_role"),
        predicates=[predicate],
        cursor=0,
    )
    assert unmet is not None
    assert unmet.predicate == predicate["ledger"]
    for denied, step, error in (
        (0, control, ControlTimeout("route never intercepted")),  # nothing was denied
        (1, {"wait": "settled"}, ControlTimeout("settle timed out")),  # not a control step
        (1, control, RuntimeError("target closed")),  # a crash is not a missing control
    ):
        assert (
            gui_browser._denied_route_unmet(
                "http://127.0.0.1:8765",
                deny_request_route=True,
                denied_hits=denied,
                step=step,
                error=error,
                predicates=[predicate],
                cursor=0,
            )
            is None
        )
    assert (
        gui_browser._denied_route_unmet(
            "http://127.0.0.1:8765",
            deny_request_route=False,
            denied_hits=1,
            step=control,
            error=ControlTimeout("control missing"),
            predicates=[predicate],
            cursor=0,
        )
        is None
    )


def _denied_run(monkeypatch: Any, tmp_path: Path, *, timeout: bool) -> dict[str, Any]:
    """Run one control step against a fake browser whose request route was denied once."""
    from tests.scenarios import gui_browser

    class ControlTimeout(Exception):
        pass

    class Browser:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def on(self, *_args: Any) -> None:
            return None

        @property
        def chromium(self) -> Any:
            return self

        def launch(self, **_kwargs: Any) -> Any:
            return self

        def new_context(self, **_kwargs: Any) -> Any:
            return self

        def add_init_script(self, *_args: Any) -> None:
            return None

        def route(self, _pattern: Any, handler: Any) -> None:
            self.handler = handler

        def route_web_socket(self, *_args: Any) -> None:
            return None

        def new_page(self) -> Any:
            return self

        def goto(self, *_args: Any, **_kwargs: Any) -> Any:
            request = SimpleNamespace(url="http://127.0.0.1:8765/_local/requests")
            # The page's request POST is intercepted and denied, as the negative declares.
            self.handler(SimpleNamespace(request=request, abort=lambda _why: None))
            return SimpleNamespace(ok=True)

        def get_by_role(self, *_args: Any, **_kwargs: Any) -> Any:
            return self

        def wait_for(self, **_kwargs: Any) -> None:
            if timeout:
                raise ControlTimeout("control never appeared")
            raise RuntimeError("browser gone")

        def screenshot(self, *, path: str, full_page: bool) -> None:
            Path(path).write_bytes(b"png")

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        gui_browser,
        "import_module",
        lambda _name: SimpleNamespace(
            sync_playwright=lambda: Browser(), TimeoutError=ControlTimeout
        ),
    )
    monkeypatch.setattr(
        gui_browser, "_read_json", lambda origin, path: {"head": 0, "first": 1, "entries": []}
    )
    monkeypatch.setattr(gui_browser, "_read_document", lambda origin, path: [])
    case = {
        "steps": [{"gui": {"action": "expect", "role": "button", "name": "File it"}}],
        "predicates": [{"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}}],
    }
    return gui_browser.run("http://127.0.0.1:8765", case, tmp_path, deny_request_route=True)


def test_a_denied_route_control_timeout_is_the_negative_proof(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """The starved control's timeout names the predicate; the artifact stays a ledger failure."""
    result = _denied_run(monkeypatch, tmp_path, timeout=True)
    assert result["status"] == "FAIL"
    assert result["denied_request_count"] == 1
    assert result["failure"] == {
        "kind": "ledger",
        "predicate": {"kind": "event", "type": "user.request", "count": ">=1"},
        "found": 0,
    }
    assert "first unmet ledger event/user.request" in result["error"]


def test_a_crash_after_interception_is_not_a_negative_proof(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """F1: a browser crash must not be rewritten as verified ledger evidence."""
    result = _denied_run(monkeypatch, tmp_path, timeout=False)
    assert result["status"] == "FAIL"
    assert result["denied_request_count"] == 1
    assert "failure" not in result
    assert "first unmet" not in result["error"]


def test_missing_browser_fails_closed_with_result_artifact(tmp_path: Path) -> None:
    """Missing Chromium is FAIL, not skipped/implicitly PASS."""
    from tests.scenarios.gui_browser import run

    result = run(
        "http://127.0.0.1:8765",
        {
            "steps": [{"gui": {"action": "click", "role": "button", "name": "Ask"}}],
            "predicates": [{"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}}],
        },
        tmp_path,
        executable_path="/definitely/not/chromium",
    )
    assert result["status"] == "FAIL"
    assert "error" in result
    assert (tmp_path / "result.json").exists()


def test_stale_and_unordered_ledger_rows_fail_even_if_api_ignores_after(
    monkeypatch: Any,
) -> None:
    """A lying, stale, or restarted ledger cannot count as new GUI evidence."""
    from tests.scenarios import gui_browser

    predicate = {"kind": "event", "type": "user.request", "count": ">=1"}
    stale = {"cursor": 7, "kind": "event", "type": "user.request"}
    new = {"cursor": 9, "kind": "event", "type": "user.request"}
    older = {"cursor": 8, "kind": "event", "type": "user.request"}
    for invalid in (
        {"head": 8, "first": 1, "entries": [stale]},
        {"head": 6, "first": 1, "entries": []},
        {"head": 10, "first": 1, "entries": [new, older]},
        {"head": 8, "first": 1, "entries": [new]},
    ):

        def fake_read(
            origin: str, path: str, *, response: dict[str, Any] = invalid
        ) -> dict[str, Any]:
            assert "after=7" in path
            return response

        monkeypatch.setattr(gui_browser, "_read_json", fake_read)
        monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
        with pytest.raises(GuiCaseError):
            _check_ledger("http://127.0.0.1:8765", predicate, after=7)


@pytest.mark.skipif(sys.platform != "linux", reason="listener identity requires Linux /proc")
def test_isolated_fake_server_uses_sanitized_env_and_always_stops(monkeypatch: Any) -> None:
    """No inherited API keys; success and browser failure both terminate the child."""
    from tests.scenarios import gui_browser

    processes: list[Any] = []

    class Process:
        def __init__(self) -> None:
            self.stopped = False
            self.waited = False

        def poll(self) -> int | None:
            return 0 if self.stopped else None

        def terminate(self) -> None:
            self.stopped = True

        def wait(self, *, timeout: int) -> int:
            self.waited = True
            return 0

    expected_script: list[Any] = [None]

    def launch(command: list[str], **kwargs: Any) -> Process:
        assert command[1:4] == ["-m", "ppma.cli", "serve"]
        assert "--profile" in command
        assert "fake" in command
        assert "--auth" in command
        assert "dev" in command
        if expected_script[0] is None:
            assert "--fake-script" not in command
        else:
            # The seed is written inside the private directory, never beside the case file.
            at = command.index("--fake-script")
            seeded = Path(command[at + 1])
            assert seeded.parent == Path(kwargs["env"]["HOME"])
            assert json.loads(seeded.read_text(encoding="utf-8")) == expected_script[0]
        assert Path(kwargs["env"]["HOME"]).is_dir()
        assert "OPENAI_API_KEY" not in kwargs["env"]
        assert "PPMA_OWNER_TOKEN" not in kwargs["env"]
        process = Process()
        processes.append(process)
        return process

    class Response:
        status = 200

        def read(self, *args: Any) -> bytes:
            return b'{"head": 0, "entries": []}'

    class Connection:
        def __init__(self, host: str, port: int, *, timeout: float) -> None:
            assert host == "127.0.0.1"
            assert port > 0
            assert timeout == 0.4

        def request(self, method: str, path: str, *, headers: dict[str, str]) -> None:
            assert method == "GET"
            assert path.startswith("/_local/ledger?")
            assert headers == {"Authorization": "Bearer dev"}

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            return None

    monkeypatch.setenv("OPENAI_API_KEY", "should-never-inherit")
    monkeypatch.setenv("PPMA_OWNER_TOKEN", "should-never-inherit")
    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(gui_browser, "_listener_owned_by_child", lambda _pid, _port: True)
    with gui_browser.isolated_fake_server() as origin:
        assert origin.startswith("http://127.0.0.1:")
    assert processes[-1].stopped
    assert processes[-1].waited
    expected_script[0] = SEED_SCRIPT
    with (
        pytest.raises(ValueError, match="browser failed"),
        gui_browser.isolated_fake_server(fake_script=SEED_SCRIPT),
    ):
        raise ValueError("browser failed")
    assert processes[-1].stopped
    assert processes[-1].waited
    assert len(processes) == 2


@pytest.mark.skipif(sys.platform != "linux", reason="listener identity requires Linux /proc")
def test_isolated_fake_server_exiting_early_is_not_pass(monkeypatch: Any) -> None:
    """Never accept an unrelated local service after our fake backend exits."""
    from tests.scenarios import gui_browser

    class Exited:
        def poll(self) -> int:
            return 3

        def wait(self, *, timeout: int) -> int:
            return 3

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: Exited())
    with (
        pytest.raises(GuiCaseError, match="exited before becoming ready"),
        gui_browser.isolated_fake_server(startup_seconds=0.5),
    ):
        pytest.fail("a failed backend cannot yield an origin")


@pytest.mark.skipif(sys.platform != "linux", reason="listener identity requires Linux /proc")
def test_fake_readiness_refuses_http_redirect_even_with_ledger_shaped_body(
    monkeypatch: Any,
) -> None:
    """A port collision cannot redirect the launcher's readiness request off-host."""
    from tests.scenarios import gui_browser

    class Process:
        def __init__(self) -> None:
            self.stopped = False

        def poll(self) -> int | None:
            return 0 if self.stopped else None

        def terminate(self) -> None:
            self.stopped = True

        def wait(self, *, timeout: int) -> int:
            return 0

    class Response:
        status = 302

        def read(self, *args: Any) -> bytes:
            return b'{"head": 0, "entries": []}'

    class Connection:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            return None

        def request(self, *args: Any, **kwargs: Any) -> None:
            return None

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: Process())
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    with (
        pytest.raises(GuiCaseError, match="did not become ready"),
        gui_browser.isolated_fake_server(startup_seconds=0.01),
    ):
        pytest.fail("a redirect cannot satisfy readiness")


def _proc_address_for_host() -> str:
    return f"{int.from_bytes(socket.inet_aton('127.0.0.1'), sys.byteorder):08X}"


def test_proc_ipv4_address_is_endianness_aware() -> None:
    from tests.scenarios.gui_browser import _proc_loopback_hex

    assert _proc_loopback_hex("little") == "0100007F"
    assert _proc_loopback_hex("big") == "7F000001"
    assert _proc_loopback_hex(sys.byteorder) == _proc_address_for_host()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc socket identity")
def test_fake_listener_identity_requires_own_socket_inode(tmp_path: Path) -> None:
    """F1: a foreign or absent listener cannot be mistaken for the child."""
    from tests.scenarios.gui_browser import _listener_owned_by_child

    (tmp_path / "net").mkdir()
    fd = tmp_path / "43210" / "fd"
    fd.mkdir(parents=True)
    (fd / "3").symlink_to("socket:[54321]")
    wrong_fd = tmp_path / "43211" / "fd"
    wrong_fd.mkdir(parents=True)
    (wrong_fd / "4").symlink_to("socket:[99999]")
    (tmp_path / "net" / "tcp").write_text(
        "sl local_address rem_address st tx_queue tr_queue retrnsmt uid timeout inode\n"
        "\n"
        "not a valid tcp row\n"
        "0: BOGUS\n"
        f"1: {_proc_address_for_host()}:2233 00000000:0000 0A 00000000:00000000 "
        "00:00000000 00000000 1000 0 54321\n",
        encoding="ascii",
    )
    assert _listener_owned_by_child(43210, 0x2233, proc_root=tmp_path)
    assert not _listener_owned_by_child(43210, 0x2234, proc_root=tmp_path)
    assert _listener_owned_by_child(43211, 0x2233, proc_root=tmp_path) is False
    assert _listener_owned_by_child(0, 0x2233, proc_root=tmp_path) is False
    (fd / "3").unlink()
    (fd / "3").symlink_to("socket:[99999]")
    assert _listener_owned_by_child(43210, 0x2233, proc_root=tmp_path) is False
    assert _listener_owned_by_child(43210, 0x2233, proc_root=tmp_path / "missing") is None


@pytest.mark.skipif(sys.platform != "linux", reason="listener identity requires Linux /proc")
@pytest.mark.parametrize(
    ("owner_result", "error"),
    [(False, "not owned by spawned fake PPMA"), (None, "Linux /proc unavailable")],
)
def test_ledger_shaped_foreign_listener_is_rejected(
    monkeypatch: Any, owner_result: bool | None, error: str
) -> None:
    """F1: valid-looking readiness data does not prove the launched process owns it."""
    from tests.scenarios import gui_browser

    class Process:
        stopped = False

        def poll(self) -> int | None:
            return 0 if self.stopped else None

        def terminate(self) -> None:
            self.stopped = True

        def wait(self, *, timeout: int) -> int:
            return 0

    class Response:
        status = 200

        def read(self, *_args: Any) -> bytes:
            return b'{"head": 0, "entries": []}'

    class Connection:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def request(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: Process())
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(gui_browser, "_listener_owned_by_child", lambda _pid, _port: owner_result)
    with (
        pytest.raises(GuiCaseError, match=error),
        gui_browser.isolated_fake_server(startup_seconds=2),
    ):
        pytest.fail("a foreign listener must never be accepted as fake PPMA")


def test_owner_api_uses_direct_loopback_socket_and_never_redirects(
    monkeypatch: Any,
) -> None:
    """Owner assertions bypass browser request routing and all inherited proxies."""

    observed: list[tuple[str, str, bytes | None]] = []

    class Response:
        def __init__(self, status: int, data: bytes) -> None:
            self.status = status
            self.data = data

        def read(self, limit: int) -> bytes:
            return self.data[:limit]

    class Connection:
        def __init__(self, host: str, port: int, *, timeout: float) -> None:
            assert host == "127.0.0.1"
            assert port == 8765
            assert timeout in (10.0, 35.0)
            self.closed = False

        def request(
            self, method: str, path: str, *, body: bytes | None, headers: dict[str, str]
        ) -> None:
            assert headers["Authorization"] == "Bearer dev"
            assert path.startswith("/_local/")
            observed.append((method, path, body))

        def getresponse(self) -> Response:
            if len(observed) == 2:
                return Response(302, b'{"head": 1}')
            return Response(200, b'{"head": 1}')

        def close(self) -> None:
            self.closed = True

    monkeypatch.setenv("HTTPS_PROXY", "http://example.test:9999")
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    assert _local_json("http://127.0.0.1:8765", "GET", "/_local/ledger") == {"head": 1}
    with pytest.raises(GuiCaseError, match="HTTP 302"):
        _local_json(
            "http://127.0.0.1:8765",
            "POST",
            "/_local/settle",
            payload={"timeout": 30},
            timeout=35.0,
        )
    assert observed == [
        ("GET", "/_local/ledger", None),
        ("POST", "/_local/settle", b'{"timeout": 30}'),
    ]


def test_owner_api_rejects_non_json_and_oversized_evidence(monkeypatch: Any) -> None:

    responses = iter((b"not-json", b"{" + b"a" * (16 * 1024 * 1024 + 1)))

    class Response:
        status = 200

        def read(self, limit: int) -> bytes:
            return next(responses)[:limit]

    class Connection:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            return None

        def request(self, *args: Any, **kwargs: Any) -> None:
            return None

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            return None

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    with pytest.raises(GuiCaseError, match="invalid JSON"):
        _local_json("http://127.0.0.1:8765", "GET", "/_local/ledger")
    with pytest.raises(GuiCaseError, match="size limit"):
        _local_json("http://127.0.0.1:8765", "GET", "/_local/ledger")


def test_browser_cleanup_failure_never_preserves_pass_or_masks_original(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """F4: teardown failure is FAIL, and a broken step remains the primary error."""
    from tests.scenarios import gui_browser

    class Browser:
        fail_step = False

        def __enter__(self) -> Browser:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def on(self, *_args: Any) -> None:
            return None

        @property
        def chromium(self) -> Browser:
            return self

        def launch(self, **_kwargs: Any) -> Browser:
            return self

        def new_context(self, **_kwargs: Any) -> Browser:
            return self

        def add_init_script(self, *_args: Any) -> None:
            return None

        def route(self, *_args: Any) -> None:
            return None

        def route_web_socket(self, *_args: Any) -> None:
            return None

        def new_page(self) -> Browser:
            return self

        def goto(self, *_args: Any, **_kwargs: Any) -> Any:
            return type("Response", (), {"ok": True})()

        def get_by_role(self, *_args: Any, **_kwargs: Any) -> Browser:
            return self

        def click(self, **_kwargs: Any) -> None:
            if self.fail_step:
                raise ValueError("original step failed")

        def screenshot(self, *, path: str, full_page: bool) -> None:
            assert full_page
            Path(path).write_bytes(b"png")

        def close(self) -> None:
            raise RuntimeError("cleanup failed")

    browser = Browser()
    monkeypatch.setattr(
        gui_browser, "import_module", lambda _: SimpleNamespace(sync_playwright=lambda: browser)
    )
    monkeypatch.setattr(gui_browser, "_read_json", lambda *_args: {"head": 0})
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    monkeypatch.setattr(gui_browser, "_check_ledger", lambda *_args, **_kwargs: None)
    case = {
        "steps": [{"gui": {"action": "click", "role": "button", "name": "Ask"}}],
        "predicates": [{"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}}],
    }
    for bad_step, expected in ((False, "cleanup failed"), (True, "original step failed")):
        browser.fail_step = bad_step
        result = gui_browser.run("http://127.0.0.1:8765", case, tmp_path)
        assert result["status"] == "FAIL"
        assert expected in result["error"]
        assert (tmp_path / "failure.png").exists()


def test_successful_rerun_removes_stale_failure_screenshot(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """F7: a reused result directory does not retain yesterday's failure.png."""
    from tests.scenarios import gui_browser

    old = tmp_path / "failure.png"
    old.write_bytes(b"previous run")
    monkeypatch.setattr(gui_browser, "import_module", lambda _: None)
    result = gui_browser.run("http://127.0.0.1:8765", {}, tmp_path)
    assert result["status"] == "FAIL"
    assert not old.exists()


@pytest.mark.parametrize("text", ["[[", "- not-a-mapping", "none"])
def test_invalid_case_yaml_writes_fail_artifact(tmp_path: Path, text: str) -> None:
    """F6: invalid manifests emit a machine-readable failure, not a missing result."""
    from tests.scenarios.gui_browser import main

    case = tmp_path / "case.yaml"
    case.write_text(text, encoding="utf-8")
    out = tmp_path / "results"
    assert main(["--spawn-fake", "--case", str(case), "--out", str(out)]) == 1
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "FAIL"
    assert "error" in result


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
def test_process_group_cleanup_escalates_and_reaps_descendants(monkeypatch: Any) -> None:
    """F5: TERM then KILL the whole group, even when the leader has exited."""
    from tests.scenarios import gui_browser

    sent: list[tuple[int, int]] = []

    class Process:
        pid = 43210

        def __init__(self, *, timeout_once: bool) -> None:
            self.timeout_once = timeout_once
            self.wait_calls = 0

        def wait(self, *, timeout: int) -> int:
            assert timeout == 5
            self.wait_calls += 1
            if self.timeout_once and self.wait_calls == 1:
                raise subprocess.TimeoutExpired("fake-ppma", timeout)
            return 0

        def poll(self) -> int:
            return 0

    monkeypatch.setattr(os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    for timeout_once in (False, True):
        process = Process(timeout_once=timeout_once)
        gui_browser._stop_server_process(cast(subprocess.Popen[bytes], process))
        assert process.wait_calls == 1
        assert sent[-2:] == [(43210, signal.SIGTERM), (43210, signal.SIGKILL)]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
def test_process_group_cleanup_handles_gone_group(monkeypatch: Any) -> None:
    """F5: already-exited group does not make cleanup fail."""
    from tests.scenarios import gui_browser

    class Process:
        pid = 43211

        def kill(self) -> None:
            return None

        def wait(self, *, timeout: int) -> int:
            assert timeout == 5
            return 0

    def missing_group(_pid: int, _signal: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", missing_group)
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
def test_reaped_leader_never_signals_recycled_process_group(monkeypatch: Any) -> None:
    """F4: an already reaped session leader cannot prove PGID ownership."""
    from tests.scenarios import gui_browser

    class Process:
        pid = 43213
        returncode = 1

    monkeypatch.setattr(os, "killpg", lambda *_args: pytest.fail("reaped PGID may be recycled"))
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
def test_group_sweep_precedes_reap_and_ignores_signal_errors(monkeypatch: Any) -> None:
    """F4: the leader reserves the PGID until after the final signal."""
    from tests.scenarios import gui_browser

    events: list[str] = []

    class Process:
        pid = 43214
        returncode = None

        def wait(self, *, timeout: int) -> int:
            assert timeout == 5
            events.append("wait")
            return 0

    def signal_group(_pid: int, sig: int) -> None:
        events.append("term" if sig == signal.SIGTERM else "kill")
        if sig == signal.SIGKILL:
            raise PermissionError("mocked process-group error")

    monkeypatch.setattr(os, "killpg", signal_group)
    monkeypatch.setattr(time, "sleep", lambda _delay: None)
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))
    assert events == ["term", "kill", "wait"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
def test_group_term_error_is_not_replaced_by_teardown(monkeypatch: Any) -> None:
    """F4: failed group signalling must not mask the initial case error."""
    from tests.scenarios import gui_browser

    class Process:
        pid = 43215
        returncode = None

        def kill(self) -> None:
            return None

        def wait(self, *, timeout: int) -> int:
            return 0

    def denied_group(_pid: int, _sig: int) -> None:
        raise PermissionError("simulated signal denial")

    monkeypatch.setattr(os, "killpg", denied_group)
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))


def test_process_cleanup_without_group_uses_child_fallback() -> None:
    """F5: legacy process doubles and non-POSIX launchers remain supported."""
    from tests.scenarios import gui_browser

    class Process:
        stopped = False

        def poll(self) -> int | None:
            return 0 if self.stopped else None

        def terminate(self) -> None:
            self.stopped = True

        def wait(self, *, timeout: int) -> int:
            assert timeout == 5
            return 0

    process = Process()
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], process))
    assert process.stopped


def test_duplicate_yaml_keys_fail_before_browser_start(monkeypatch: Any, tmp_path: Path) -> None:
    """F10: direct CLI cannot silently discard earlier steps or predicates."""
    from tests.scenarios import gui_browser

    case = tmp_path / "case.yaml"
    case.write_text(
        "steps: [{gui: {action: click, role: button, name: Ask}}]\n"
        "steps: [{gui: {action: click, role: button, name: Delete}}]\n"
        "predicates: [{ledger: {kind: event, type: user.request, count: '>=1'}}]\n",
        encoding="utf-8",
    )

    def should_not_start() -> Any:
        pytest.fail("duplicate YAML must be rejected before spawning fake PPMA")

    monkeypatch.setattr(gui_browser, "isolated_fake_server", should_not_start)
    out = tmp_path / "result"
    assert gui_browser.main(["--spawn-fake", "--case", str(case), "--out", str(out)]) == 1
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "FAIL"
    assert "duplicate YAML key" in result["error"]


def test_schema_invalid_gui_case_fails_before_start(monkeypatch: Any, tmp_path: Path) -> None:
    """F10: even unique-key YAML must pass the canonical case schema."""
    from tests.scenarios import gui_browser

    case = tmp_path / "case.yaml"
    case.write_text("steps: [{gui: {action: click, selector: '#ask'}}]\n", encoding="utf-8")
    monkeypatch.setattr(
        gui_browser,
        "isolated_fake_server",
        lambda: pytest.fail("invalid schema must be rejected before fake PPMA starts"),
    )
    out = tmp_path / "result"
    assert gui_browser.main(["--spawn-fake", "--case", str(case), "--out", str(out)]) == 1
    result = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert result["status"] == "FAIL"
    assert "error" in result


def test_startup_failure_removes_stale_screenshot(tmp_path: Path) -> None:
    """F9: a failed case load must not retain an unrelated failure screenshot."""
    from tests.scenarios.gui_browser import main

    out = tmp_path / "results"
    out.mkdir()
    (out / "failure.png").write_bytes(b"yesterday's screenshot")
    case = tmp_path / "invalid.yaml"
    case.write_text("[not a case mapping]", encoding="utf-8")
    assert main(["--spawn-fake", "--case", str(case), "--out", str(out)]) == 1
    assert not (out / "failure.png").exists()
    assert json.loads((out / "result.json").read_text(encoding="utf-8"))["status"] == "FAIL"


@pytest.mark.skipif(sys.platform != "linux", reason="listener identity requires Linux /proc")
def test_oversized_readiness_fails_immediately(monkeypatch: Any) -> None:
    """F8: oversize is a semantic safety error, not a transient retry."""
    from tests.scenarios import gui_browser

    requests = 0

    class Process:
        def __init__(self) -> None:
            self.stopped = False

        def poll(self) -> int | None:
            return 0 if self.stopped else None

        def terminate(self) -> None:
            self.stopped = True

        def wait(self, *, timeout: int) -> int:
            return 0

    class Response:
        status = 200

        def read(self, *_args: Any) -> bytes:
            return b"x" * 17

    class Connection:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def request(self, *_args: Any, **_kwargs: Any) -> None:
            nonlocal requests
            requests += 1

        def getresponse(self) -> Response:
            return Response()

        def close(self) -> None:
            return None

    monkeypatch.setattr(gui_browser, "_MAX_OWNER_RESPONSE", 16)
    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: Process())
    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    with (
        pytest.raises(GuiCaseError, match="readiness response exceeded size limit"),
        gui_browser.isolated_fake_server(startup_seconds=2),
    ):
        pytest.fail("oversized response must not become ready")
    assert requests == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
def test_process_group_teardown_timeout_does_not_mask_original_error(monkeypatch: Any) -> None:
    """F1: even the post-KILL reap timeout must not mask the original error."""
    from tests.scenarios import gui_browser

    class Process:
        pid = 43212

        def wait(self, *, timeout: int) -> int:
            raise subprocess.TimeoutExpired("fake-ppma", timeout)

    monkeypatch.setattr(os, "killpg", lambda _pid, _sig: None)
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))


def test_fallback_teardown_timeout_does_not_mask_original_error() -> None:
    """F1: a stubborn non-group child must not raise from final cleanup."""
    from tests.scenarios import gui_browser

    class Process:
        pid = None

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

        def wait(self, *, timeout: int) -> int:
            raise subprocess.TimeoutExpired("fake-ppma", timeout)

    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))


def test_direct_file_cli_uses_strict_schema_from_other_working_dir(tmp_path: Path) -> None:
    """F2: python path/to/gui_browser.py must reject duplicate YAML keys."""
    case = tmp_path / "duplicate.yaml"
    case.write_text("steps: []\nsteps: []\n", encoding="utf-8")
    out = tmp_path / "out"
    script = Path(__file__).with_name("gui_browser.py").resolve()
    result = subprocess.run(
        [sys.executable, str(script), "--spawn-fake", "--case", str(case), "--out", str(out)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 1
    payload = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert payload["status"] == "FAIL"
    assert "duplicate YAML key" in payload["error"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
@pytest.mark.parametrize("error", [ProcessLookupError, PermissionError])
def test_failed_group_term_kills_only_owned_child(monkeypatch: Any, error: type[OSError]) -> None:
    """F5: a failed group SIGTERM must not leak the Popen child."""
    from tests.scenarios import gui_browser

    events: list[str] = []

    class Process:
        pid = 43216
        returncode = None

        def kill(self) -> None:
            events.append("child-kill")

        def wait(self, *, timeout: int) -> int:
            assert timeout == 5
            events.append("wait")
            return 0

    def fail_group(_pid: int, sig: int) -> None:
        assert sig == signal.SIGTERM  # Never risk SIGKILL on an unowned PGID.
        events.append("term-error")
        raise error("simulated group signalling failure")

    monkeypatch.setattr(os, "killpg", fail_group)
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))
    assert events == ["term-error", "child-kill", "wait"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
def test_failed_group_and_child_kill_do_not_mask_original_error(monkeypatch: Any) -> None:
    """F5: cleanup failure is bounded even when the child cannot be killed."""
    from tests.scenarios import gui_browser

    class Process:
        pid = 43217
        returncode = None

        def kill(self) -> None:
            raise PermissionError("simulated child kill failure")

        def wait(self, *, timeout: int) -> int:
            raise subprocess.TimeoutExpired("fake-ppma", timeout)

    def fail_group(_pid: int, _sig: int) -> None:
        raise PermissionError("simulated group signal failure")

    monkeypatch.setattr(os, "killpg", fail_group)
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))


def test_valid_gui_click_cli_preserves_step_shape(monkeypatch: Any, tmp_path: Path) -> None:
    """F6: a valid click survives canonical Case validation without a value key."""
    from tests.scenarios import gui_browser

    case = {
        "id": "gui-click",
        "title": "Click a named button",
        "tier": "nightly",
        "status": "active",
        "implementation": "documented",
        "differs_by": "route",
        "platforms": ["linux"],
        "backends": ["any"],
        "budget": {"calls": 1, "minutes": 1},
        "setup": {},
        "steps": [{"gui": {"action": "click", "role": "button", "name": "Ask"}}],
        "predicates": [{"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}}],
    }
    source = tmp_path / "case.yaml"
    source.write_text(json.dumps(case), encoding="utf-8")
    received: list[dict[str, Any]] = []

    def fake_run(
        _origin: str, validated: dict[str, Any], _out: Path, **_kwargs: Any
    ) -> dict[str, Any]:
        received.append(validated)
        return {"status": "PASS"}

    monkeypatch.setattr(gui_browser, "run", fake_run)
    assert (
        gui_browser.main(
            [
                "--base-url",
                "http://127.0.0.1:8765",
                "--case",
                str(source),
                "--out",
                str(tmp_path / "out"),
            ]
        )
        == 0
    )
    assert received[0]["steps"] == case["steps"]
    assert "value" not in received[0]["steps"][0]["gui"]


def test_standalone_launcher_seeds_the_fake_agent(monkeypatch: Any, tmp_path: Path) -> None:
    """F2: the documented --spawn-fake invocation boots the case's feed-question seed."""
    from contextlib import contextmanager

    from tests.scenarios import gui_browser, gui_seed

    seen: list[Any] = []

    @contextmanager
    def server(*, fake_script: Any = None) -> Any:
        seen.append(fake_script)
        yield "http://127.0.0.1:8765"

    monkeypatch.setattr(gui_browser, "isolated_fake_server", server)
    monkeypatch.setattr(
        gui_browser, "run", lambda *_args, **_kwargs: {"status": "PASS", "language": "en"}
    )
    case = Path(__file__).parent / "gui-controls/cases/web-request-box/case.yaml"
    assert (
        gui_browser.main(["--spawn-fake", "--case", str(case), "--out", str(tmp_path / "out")]) == 0
    )
    assert seen == [gui_seed.SEED_SCRIPT]


def test_non_posix_teardown_terminate_race_preserves_failure() -> None:
    """F7: a process exiting between poll and terminate must not mask a GUI error."""
    from tests.scenarios import gui_browser

    class Process:
        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            raise ProcessLookupError("already exited")

        def wait(self, *, timeout: int) -> int:
            assert timeout == 5
            return 0

    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], Process()))


def test_non_posix_teardown_kill_denied_preserves_failure() -> None:
    """F7: a denied kill and reap timeout must not mask the original error."""
    from tests.scenarios import gui_browser

    class Process:
        waits = 0

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            raise PermissionError("terminate denied")

        def kill(self) -> None:
            raise PermissionError("kill denied")

        def wait(self, *, timeout: int) -> int:
            assert timeout == 5
            self.waits += 1
            raise subprocess.TimeoutExpired("fake-ppma", timeout)

    process = Process()
    gui_browser._stop_server_process(cast(subprocess.Popen[bytes], process))
    assert process.waits == 2


def test_non_linux_fake_launcher_explicitly_blocks_before_spawn(monkeypatch: Any) -> None:
    """F1: unsupported platforms do not start a server they cannot verify."""
    from tests.scenarios import gui_browser

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail("unsupported platform must not spawn"),
    )
    assert gui_browser._listener_owned_by_child(1234, 8765) is None
    with (
        pytest.raises(GuiCaseError, match="requires Linux /proc"),
        gui_browser.isolated_fake_server(),
    ):
        pytest.fail("non-Linux listener must never be treated as ready")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc socket identity")
@pytest.mark.parametrize("failure", ["all-denied", "partial-denied", "child-exited"])
def test_listener_fd_unverifiable_is_not_classified_as_foreign(
    tmp_path: Path, monkeypatch: Any, failure: str
) -> None:
    """F4: unreadable or vanished child fds cannot prove a foreign listener."""
    from tests.scenarios.gui_browser import _listener_owned_by_child

    (tmp_path / "net").mkdir()
    fd = tmp_path / "43210" / "fd"
    fd.mkdir(parents=True)
    (fd / "3").symlink_to("socket:[99999]")
    (fd / "4").symlink_to("socket:[54321]")
    (tmp_path / "net" / "tcp").write_text(
        "sl local_address rem_address st tx_queue tr_queue retrnsmt uid timeout inode\n"
        f"1: {_proc_address_for_host()}:2233 00000000:0000 0A 00000000:00000000 "
        "00:00000000 00000000 1000 0 54321\n",
        encoding="ascii",
    )

    if failure == "child-exited":
        fd.rename(tmp_path / "former-child-fds")
        assert _listener_owned_by_child(43210, 0x2233, proc_root=tmp_path) is None
        return

    original_readlink = os.readlink

    def readlink(path: Path) -> str:
        if failure == "all-denied" or path.name == "4":
            raise PermissionError("restricted procfs")
        return original_readlink(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "readlink", readlink)
        assert _listener_owned_by_child(43210, 0x2233, proc_root=tmp_path) is None


def _zone(source: str = "pinned", zone: str = "Asia/Shanghai") -> dict[str, Any]:
    return {
        "zone": zone,
        "source": source,
        "detected": "UTC",
        "detected_at": None,
        "pinned": zone if source == "pinned" else None,
        "pinned_at": None,
    }


def test_a_saved_state_predicate_reads_the_owner_route_back(monkeypatch: Any) -> None:
    """#1293: the panel's "saved" message is not proof; the route's value is."""
    from tests.scenarios import gui_browser

    seen: list[str] = []

    def fake_read(origin: str, path: str) -> dict[str, Any]:
        assert origin == "http://127.0.0.1:8765"
        seen.append(path)
        return _zone()

    monkeypatch.setattr(gui_browser, "_read_json", fake_read)
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    gui_browser._check_local(
        "http://127.0.0.1:8765", {"route": "timezone", "path": "source", "value": "pinned"}
    )
    assert seen == ["/_local/timezone"]


def test_the_interruption_pins_are_read_from_their_own_route(monkeypatch: Any) -> None:
    """#1293: the Proactivity form's saves are read back from /_local/interruptions."""
    from tests.scenarios import gui_browser

    seen: list[str] = []

    def fake_read(origin: str, path: str) -> dict[str, Any]:
        assert origin == "http://127.0.0.1:8765"
        seen.append(path)
        return {
            "quiet_hours": {"start": "21:30", "end": "06:30"},
            "cap": 7,
            "quiet_source": "pinned",
        }

    monkeypatch.setattr(gui_browser, "_read_json", fake_read)
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    for spec in (
        {"route": "interruptions", "path": "quiet_hours.start", "value": "21:30"},
        {"route": "interruptions", "path": "cap", "value": 7},
        {"route": "interruptions", "path": "quiet_source", "value": "pinned"},
    ):
        gui_browser._check_local("http://127.0.0.1:8765", spec)
    assert seen == ["/_local/interruptions"] * 3


def test_a_saved_state_predicate_names_the_value_it_found(monkeypatch: Any) -> None:
    from tests.scenarios import gui_browser

    monkeypatch.setattr(gui_browser, "_read_json", lambda *_args: _zone(source="detected"))
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    spec = {"route": "timezone", "path": "source", "value": "pinned"}
    with pytest.raises(
        gui_browser.GuiLocalError, match="expected 'pinned', found 'detected'"
    ) as up:
        gui_browser._check_local("http://127.0.0.1:8765", spec)
    assert up.value.predicate == spec
    assert up.value.found == "detected"


def test_a_saved_state_predicate_waits_for_the_put_it_follows(monkeypatch: Any) -> None:
    """The click's PUT is still in flight when the step returns; the read polls for it."""
    from tests.scenarios import gui_browser

    documents = iter([_zone(source="detected"), _zone(source="detected"), _zone()])
    monkeypatch.setattr(gui_browser, "_read_json", lambda *_args: next(documents))
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    gui_browser._check_local(
        "http://127.0.0.1:8765",
        {"route": "timezone", "path": "source", "value": "pinned"},
        wait=1.0,
    )
    assert next(documents, None) is None  # the poll stopped at the first matching read


def test_a_boolean_saved_state_is_never_met_by_a_number() -> None:
    """`True == 1` in Python: `pinned: true` must not be satisfied by the count 1."""
    from tests.scenarios import gui_browser

    assert gui_browser._matches(True, True)
    assert not gui_browser._matches(True, 1)
    assert not gui_browser._matches(1, True)


def test_a_boolean_saved_state_is_accepted_by_the_driver(monkeypatch: Any) -> None:
    """The reservoir schema accepts a boolean value, so the driver must not reject it."""
    from tests.scenarios import gui_browser

    monkeypatch.setattr(gui_browser, "_read_json", lambda *_args: {"value": True})
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    gui_browser._check_local(
        "http://127.0.0.1:8765", {"route": "proactivity", "path": "value", "value": True}
    )


def test_a_missing_saved_state_path_names_the_missing_value(monkeypatch: Any) -> None:
    """The artifact's error must carry text, never an object address."""
    from tests.scenarios import gui_browser

    monkeypatch.setattr(gui_browser, "_read_json", lambda *_args: _zone())
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    with pytest.raises(gui_browser.GuiLocalError, match="found '<missing>'") as up:
        gui_browser._check_local(
            "http://127.0.0.1:8765", {"route": "timezone", "path": "absent", "value": "pinned"}
        )
    assert "0x" not in str(up.value)
    assert up.value.found == "<missing>"


@pytest.mark.parametrize(
    "spec",
    [
        {"route": "ledger", "path": "head", "value": 0},
        {"route": "timezone", "path": "../status", "value": "pinned"},
        {"route": "timezone", "path": "source", "value": ["pinned"]},
        {"route": "timezone", "path": "source"},
        {"route": "timezone", "path": "source", "value": "~("},
        {"route": "timezone", "path": "source", "value": "~"},
    ],
)
def test_a_saved_state_predicate_refuses_anything_but_the_allowlist(spec: dict[str, Any]) -> None:
    from tests.scenarios import gui_browser

    with pytest.raises(GuiCaseError):
        gui_browser._validate_local_spec(spec)


def _fake_browser(monkeypatch: Any) -> None:
    class Browser:
        def __enter__(self) -> Browser:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def on(self, *_args: Any) -> None:
            return None

        @property
        def chromium(self) -> Browser:
            return self

        def launch(self, **_kwargs: Any) -> Browser:
            return self

        def new_context(self, **_kwargs: Any) -> Browser:
            return self

        def add_init_script(self, *_args: Any) -> None:
            return None

        def route(self, *_args: Any) -> None:
            return None

        def route_web_socket(self, *_args: Any) -> None:
            return None

        def new_page(self) -> Browser:
            return self

        def goto(self, *_args: Any, **_kwargs: Any) -> Any:
            return type("Response", (), {"ok": True})()

        def get_by_role(self, *_args: Any, **_kwargs: Any) -> Browser:
            return self

        def click(self, **_kwargs: Any) -> None:
            return None

        def screenshot(self, *, path: str, full_page: bool) -> None:
            Path(path).write_bytes(b"png")

        def close(self) -> None:
            return None

    from tests.scenarios import gui_browser

    monkeypatch.setattr(
        gui_browser, "import_module", lambda _: SimpleNamespace(sync_playwright=Browser)
    )


def test_a_case_records_and_meets_its_saved_state_predicates(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from tests.scenarios import gui_browser

    _fake_browser(monkeypatch)
    monkeypatch.setattr(gui_browser, "_read_json", lambda *_args: {"head": 0, **_zone()})
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    spec = {"route": "timezone", "path": "source", "value": "pinned"}
    case = {
        "steps": [{"gui": {"action": "click", "role": "button", "name": "Save timezone"}}],
        "predicates": [{"local": spec}],
    }
    result = gui_browser.run("http://127.0.0.1:8765", case, tmp_path)
    assert result["status"] == "PASS"
    assert result["case_ledger"] == []
    assert result["case_local"] == [spec]
    assert "failure" not in result


def test_an_unmet_saved_state_predicate_is_its_own_failure(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from tests.scenarios import gui_browser

    _fake_browser(monkeypatch)
    # A single read proves the failure; the real driver waits for a PUT that will never land.
    monkeypatch.setattr(gui_browser, "_LOCAL_WAIT", 0.0)
    monkeypatch.setattr(gui_browser, "_read_json", lambda *_args: {"head": 0, **_zone("detected")})
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    monkeypatch.setattr(gui_browser, "_read_document", lambda *_args: [])
    spec = {"route": "timezone", "path": "source", "value": "pinned"}
    case = {
        "steps": [{"gui": {"action": "click", "role": "button", "name": "Save timezone"}}],
        "predicates": [{"local": spec}],
    }
    result = gui_browser.run("http://127.0.0.1:8765", case, tmp_path)
    assert result["status"] == "FAIL"
    assert result["failure"] == {"kind": "local", "predicate": spec, "found": "detected"}
    assert "local timezone/source" in result["error"]


def test_expect_value_and_expect_focus_are_control_scoped() -> None:
    for invalid in (
        {"action": "expect_value", "role": "button", "name": "Save", "value": "x"},
        {"action": "expect_value", "role": "combobox", "name": "Backend"},
        {"action": "expect_value", "role": "textbox", "name": "Model", "value": {"en": "m"}},
        {"action": "expect_focus", "role": "button", "name": "Save", "value": "x"},
    ):
        with pytest.raises(GuiCaseError):
            validate_gui_step(invalid)

    class Locator:
        def __init__(self) -> None:
            self.value = "openai"
            self.focused = False

        def input_value(self, *, timeout: int) -> str:
            assert timeout == 10_000
            return self.value

        def evaluate(self, script: str) -> bool:
            assert script == "(el) => el === el.ownerDocument.activeElement"
            return self.focused

    class Page:
        def __init__(self) -> None:
            self.locator = Locator()

        def get_by_role(self, role: str, *, name: str, exact: bool) -> Locator:
            assert (role, name, exact) == ("combobox", "Backend", True)
            return self.locator

    page = Page()
    _perform(
        page, {"action": "expect_value", "role": "combobox", "name": "Backend", "value": "openai"}
    )
    with pytest.raises(GuiCaseError, match="expected value 'codex'"):
        _perform(
            page,
            {"action": "expect_value", "role": "combobox", "name": "Backend", "value": "codex"},
        )
    with pytest.raises(GuiCaseError, match="does not hold focus"):
        _perform(page, {"action": "expect_focus", "role": "combobox", "name": "Backend"})
    page.locator.focused = True
    _perform(page, {"action": "expect_focus", "role": "combobox", "name": "Backend"})


def test_the_gateway_token_resolves_only_when_a_gateway_is_served() -> None:
    class Locator:
        def fill(self, value: str, *, timeout: int) -> None:
            assert (value, timeout) == ("http://127.0.0.1:9/v1", 10_000)

    class Page:
        def get_by_role(self, role: str, *, name: str, exact: bool) -> Locator:
            assert (role, name, exact) == ("textbox", "Base URL", True)
            return Locator()

    step = {"action": "fill", "role": "textbox", "name": "Base URL", "value": "{gateway}"}
    with pytest.raises(GuiCaseError, match="serves none"):
        _perform(Page(), step)
    _perform(Page(), step, gateway="http://127.0.0.1:9/v1")


def test_ledger_counts_support_exact_and_outcome_status(monkeypatch: Any) -> None:
    from tests.scenarios import gui_browser

    rows = [
        {"cursor": 1, "kind": "event", "type": "user.request"},
        {"cursor": 2, "kind": "outcome", "command_type": "ui.ask", "status": "executed"},
        {"cursor": 3, "kind": "outcome", "command_type": "ui.ask", "status": "dismissed"},
    ]
    monkeypatch.setattr(
        gui_browser,
        "_read_json",
        lambda origin, path: {"head": 3, "first": 1, "entries": rows},
    )
    gui_browser._check_ledger(
        "http://127.0.0.1:8765", {"kind": "event", "type": "user.request", "count": "==1"}
    )
    gui_browser._check_ledger(
        "http://127.0.0.1:8765",
        {"kind": "outcome", "type": "ui.ask", "status": "executed", "count": ">=1"},
    )
    gui_browser._check_ledger(
        "http://127.0.0.1:8765",
        {"kind": "outcome", "type": "ui.ask", "status": "dismissed", "count": ">=1"},
    )
    with pytest.raises(gui_browser.GuiLedgerError, match="expected ==1, found 2"):
        gui_browser._check_ledger(
            "http://127.0.0.1:8765", {"kind": "outcome", "type": "ui.ask", "count": "==1"}
        )
    # F5: a status-filtered failure names the status in its structured predicate.
    status_spec = {"kind": "outcome", "type": "ui.ask", "status": "executed", "count": "==2"}
    with pytest.raises(gui_browser.GuiLedgerError) as raised:
        gui_browser._check_ledger("http://127.0.0.1:8765", status_spec)
    assert raised.value.predicate == status_spec
    with pytest.raises(GuiCaseError, match="only an outcome"):
        gui_browser._validate_ledger_spec(
            {"kind": "event", "type": "user.request", "count": "==1", "status": "executed"}
        )


def test_at_walks_lists_by_index_for_slot_views() -> None:
    from tests.scenarios.gui_browser import _MISSING, _at

    document = [{"kind": "openai", "base_url": "http://127.0.0.1:9/v1"}, {"kind": None}]
    assert _at(document, "0.kind") == "openai"
    assert _at(document, "1.kind") is None
    assert _at(document, "9.kind") is _MISSING


def test_feed_predicates_use_the_spec_matcher_fields(monkeypatch: Any) -> None:
    from tests.scenarios import gui_browser

    feed: list[dict[str, Any]] = [
        {"kind": "answer", "body": "PPMA's scripted journey reply: done.", "status": "delivered"},
        {"kind": "question", "status": "answered", "title": "File it?"},
    ]
    monkeypatch.setattr(gui_browser, "_read_document", lambda origin, path: feed)
    # §8.2: ``text`` matches an answer's body, a question's title.
    gui_browser._check_feed(
        "http://127.0.0.1:8765",
        {"kind": "answer", "text": "~^PPMA's scripted", "count": ">=1"},
    )
    gui_browser._check_feed(
        "http://127.0.0.1:8765", {"kind": "question", "status": "pending", "count": 0}
    )
    with pytest.raises(GuiCaseError, match="matched 1"):
        gui_browser._check_feed("http://127.0.0.1:8765", {"kind": "answer", "count": ">=2"})
    feed.append({"kind": "question", "status": "pending", "title": "Still waiting?"})
    with pytest.raises(GuiCaseError, match="matched 1"):
        gui_browser._check_feed(
            "http://127.0.0.1:8765", {"kind": "question", "status": "pending", "count": 0}
        )
    # F19: an item that predates the run (its id is in the baseline) cannot satisfy the case.
    feed[0]["id"] = "preexisting-answer"
    gui_browser._check_feed(
        "http://127.0.0.1:8765",
        {"kind": "answer", "count": 0},
        before={"preexisting-answer"},
    )
    with pytest.raises(GuiCaseError, match="must be among"):
        gui_browser._check_feed("http://127.0.0.1:8765", {"where": {"kind": "answer"}})


class _JourneyBrowser:
    """A fake browser that records reloads and can emit console/page errors on demand."""

    def __init__(self, *, console_error: bool = True, ok: bool = True) -> None:
        self.console_error = console_error
        self.ok = ok
        self.reload_ok: bool | None = None
        self.reloads = 0

    def __enter__(self) -> _JourneyBrowser:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def on(self, event: str, handler: Any) -> None:
        if event == "console" and self.console_error:
            handler(SimpleNamespace(type="error"))
        if event == "pageerror" and self.console_error:
            handler(ValueError("boom"))

    @property
    def chromium(self) -> _JourneyBrowser:
        return self

    def launch(self, **_kwargs: Any) -> _JourneyBrowser:
        return self

    def new_context(self, **_kwargs: Any) -> _JourneyBrowser:
        return self

    def add_init_script(self, *_args: Any) -> None:
        return None

    def route(self, *_args: Any) -> None:
        return None

    def route_web_socket(self, *_args: Any) -> None:
        return None

    def new_page(self) -> _JourneyBrowser:
        return self

    def goto(self, *_args: Any, **_kwargs: Any) -> Any:
        return type("Response", (), {"ok": self.ok})()

    def reload(self, **_kwargs: Any) -> Any:
        self.reloads += 1
        return type("Response", (), {"ok": self.ok if self.reload_ok is None else self.reload_ok})()

    def get_by_role(self, *_args: Any, **_kwargs: Any) -> _JourneyBrowser:
        return self

    def wait_for(self, **_kwargs: Any) -> None:
        return None

    def screenshot(self, *, path: str, full_page: bool) -> None:
        Path(path).write_bytes(b"png")

    def close(self) -> None:
        return None


def _patch_run_reads(monkeypatch: Any) -> None:
    from tests.scenarios import gui_browser

    monkeypatch.setattr(
        gui_browser, "_read_json", lambda origin, path: {"head": 0, "first": 1, "entries": []}
    )
    monkeypatch.setattr(gui_browser, "_read_document", lambda origin, path: [])


def test_console_errors_fail_only_the_strict_journey_run(monkeypatch: Any, tmp_path: Path) -> None:
    from tests.scenarios import gui_browser

    browser = _JourneyBrowser()
    monkeypatch.setattr(
        gui_browser, "import_module", lambda _: SimpleNamespace(sync_playwright=lambda: browser)
    )
    _patch_run_reads(monkeypatch)
    case: dict[str, Any] = {
        "steps": [{"reload": True}],
        "predicates": [{"feed": {"kind": "question", "status": "pending", "count": 0}}],
    }
    relaxed = gui_browser.run("http://127.0.0.1:8765", case, tmp_path)
    assert relaxed["status"] == "PASS"
    assert relaxed["case_feed"] == [case["predicates"][0]["feed"]]
    assert len(relaxed["console_errors"]) == 2
    strict = gui_browser.run("http://127.0.0.1:8765", case, tmp_path, strict_console=True)
    assert strict["status"] == "FAIL"
    assert "2 page console error(s)" in strict["error"]


def test_reload_reruns_the_boot_and_fails_closed_on_a_bad_status(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from tests.scenarios import gui_browser

    browser = _JourneyBrowser(console_error=False)
    monkeypatch.setattr(
        gui_browser, "import_module", lambda _: SimpleNamespace(sync_playwright=lambda: browser)
    )
    _patch_run_reads(monkeypatch)
    case: dict[str, Any] = {
        "steps": [
            {"gui": {"action": "expect", "role": "button", "name": "Settings"}},
            {"reload": True},
        ],
        "predicates": [{"feed": {"kind": "question", "status": "pending", "count": 0}}],
    }
    assert gui_browser.run("http://127.0.0.1:8765", case, tmp_path)["status"] == "PASS"
    assert browser.reloads == 1
    browser.reload_ok = False
    result = gui_browser.run("http://127.0.0.1:8765", case, tmp_path)
    assert result["status"] == "FAIL"
    assert "reload did not return HTTP 2xx" in result["error"]
