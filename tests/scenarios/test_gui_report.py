"""Offline proof checks for the report-only English/Chinese GUI runner."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.scenarios import gui_browser, gui_report


class _Route:
    def __init__(self, url: str) -> None:
        self.request = type("Request", (), {"url": url})()
        self.action = ""

    def continue_(self) -> None:
        self.action = "continue"

    def abort(self, reason: str) -> None:
        self.action = reason


@pytest.mark.parametrize(
    ("url", "block", "action", "hits"),
    [
        ("http://127.0.0.1:8765/_local/requests", True, "blockedbyclient", 1),
        ("http://127.0.0.1:8765/_local/ledger", True, "continue", 0),
        ("http://127.0.0.1:8765/_local/requests", False, "continue", 0),
        ("http://127.0.0.1:8765.evil.test/_local/requests", True, "blockedbyclient", 0),
    ],
)
def test_request_route_fault_only_blocks_local_submit(
    url: str, block: bool, action: str, hits: int
) -> None:
    """A foreign origin never increments evidence for the broken-route fault."""
    route = _Route(url)
    denied = [0]
    gui_browser._guard(
        route, "http://127.0.0.1:8765", deny_request_route=block, denied_hits=denied
    )
    assert route.action == action
    assert denied == [hits]


def _fake_driver(argv: list[str]) -> int:
    """The fake runner emits exactly the artifacts that a real browser must prove."""
    result_dir = Path(argv[argv.index("--out") + 1])
    result_dir.mkdir(parents=True, exist_ok=True)
    language = argv[argv.index("--language") + 1]
    if "--deny-request-route" in argv:
        evidence = {
            "status": "FAIL",
            "language": language,
            "denied_request_count": 1,
            "ledger_after": 7,
            "error": "GuiCaseError: ledger event/user.request: expected >=1, found 0",
        }
        exit_code = 1
    else:
        evidence = {"status": "PASS", "language": language, "ledger_after": 7}
        exit_code = 0
    (result_dir / "result.json").write_text(json.dumps(evidence), encoding="utf-8")
    return exit_code


def test_bilingual_report_requires_both_languages_and_broken_route(tmp_path: Path) -> None:
    case = tmp_path / "case.yaml"
    case.write_text("a valid fixture is simulated by fake driver", encoding="utf-8")
    calls: list[list[str]] = []

    def driver(argv: list[str]) -> int:
        assert "--spawn-fake" in argv
        assert "--chromium" in argv
        calls.append(argv)
        return _fake_driver(argv)

    report = gui_report.run_report(
        case, tmp_path / "out", chromium="/mock/chromium", driver=driver
    )
    assert report["status"] == "PASS"
    assert report["report_only"] is True
    assert report["release_evidence"] is False
    assert [(c["language"], c["mode"]) for c in report["checks"]] == [
        ("en", "normal"),
        ("en", "broken-route"),
        ("zh", "normal"),
        ("zh", "broken-route"),
    ]
    assert all(c["verified"] for c in report["checks"])
    assert len(calls) == 4
    assert json.loads((tmp_path / "out" / "report.json").read_text()) == report


@pytest.mark.parametrize("fault", ["no-intercept", "wrong-error", "false-pass", "missing-zh"])
def test_bilingual_report_fails_closed_on_unproven_evidence(
    tmp_path: Path, fault: str
) -> None:
    def driver(argv: list[str]) -> int:
        result_dir = Path(argv[argv.index("--out") + 1])
        language = argv[argv.index("--language") + 1]
        broken = "--deny-request-route" in argv
        if fault == "missing-zh" and language == "zh":
            return 1  # no result artifact: a stale or missing run is never PASS
        code = _fake_driver(argv)
        if broken:
            file = result_dir / "result.json"
            payload = json.loads(file.read_text())
            if fault == "no-intercept":
                payload["denied_request_count"] = 0
            if fault == "wrong-error":
                payload["error"] = "browser crashed before a ledger assertion"
            if fault == "false-pass":
                payload["status"] = "PASS"
                code = 0
            file.write_text(json.dumps(payload), encoding="utf-8")
        return code

    output = tmp_path / "out"
    if fault == "missing-zh":
        stale = output / "zh" / "normal" / "result.json"
        stale.parent.mkdir(parents=True)
        stale.write_text('{"status": "PASS", "language": "zh", "ledger_after": 7}')
    report = gui_report.run_report(tmp_path / "case.yaml", output, driver=driver)
    assert report["status"] == "FAIL"
    assert report["report_only"] is True
    assert any(not row["verified"] for row in report["checks"])


def test_fault_injection_requires_disposable_fake_backend(monkeypatch: Any, tmp_path: Path) -> None:
    """The negative test may not alter a user-provided existing backend."""
    monkeypatch.setattr(
        gui_browser,
        "run",
        lambda *_args, **_kwargs: pytest.fail("never touch existing backend"),
    )
    out = tmp_path / "out"
    rc = gui_browser.main(
        [
            "--base-url",
            "http://127.0.0.1:8765",
            "--case",
            str(tmp_path / "missing.yaml"),
            "--out",
            str(out),
            "--deny-request-route",
        ]
    )
    assert rc == 1
    result = json.loads((out / "result.json").read_text())
    assert result["status"] == "FAIL"
    assert "requires --spawn-fake" in result["error"]


def test_unexercised_route_fault_is_never_reported_as_pass(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A GUI change to a different endpoint cannot produce a false negative PASS."""
    class Browser:
        def __enter__(self) -> Browser:
            return self

        def __exit__(self, *_args: Any) -> None:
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

        def screenshot(self, **_kwargs: Any) -> None:
            return None

        def close(self) -> None:
            return None

    browser = Browser()
    monkeypatch.setattr(
        gui_browser, "import_module", lambda _: SimpleNamespace(sync_playwright=lambda: browser)
    )
    monkeypatch.setattr(gui_browser, "_read_json", lambda *_args: {"head": 0})
    monkeypatch.setattr(gui_browser, "_check_ledger", lambda *_args, **_kwargs: None)
    case = {
        "steps": [{"gui": {"action": "click", "role": "button", "name": "Ask"}}],
        "predicates": [{"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}}],
    }
    result = gui_browser.run(
        "http://127.0.0.1:8765", case, tmp_path, deny_request_route=True
    )
    assert result["status"] == "FAIL"
    assert result["denied_request_count"] == 0
    assert "never exercised" in result["error"]
