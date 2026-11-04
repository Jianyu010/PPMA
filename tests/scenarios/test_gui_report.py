"""Offline proof checks for the report-only English/Chinese GUI runner."""

from __future__ import annotations

import json
import os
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
    gui_browser._guard(route, "http://127.0.0.1:8765", deny_request_route=block, denied_hits=denied)
    assert route.action == action
    assert denied == [hits]


_PREDICATE = {"kind": "event", "type": "user.request", "count": ">=1"}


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
            "case_ledger": [_PREDICATE],
            "failure": {"kind": "ledger", "predicate": _PREDICATE, "found": 0},
            "error": "GuiLedgerError: ledger event/user.request: expected >=1, found 0",
        }
        exit_code = 1
    else:
        evidence = {"status": "PASS", "language": language, "ledger_after": 7}
        exit_code = 0
    (result_dir / "result.json").write_text(json.dumps(evidence), encoding="utf-8")
    return exit_code


def test_bilingual_report_requires_both_languages_and_broken_route(tmp_path: Path) -> None:
    case = gui_report._CASE  # Use the real strict reservoir manifest even with a fake driver.
    calls: list[list[str]] = []

    def driver(argv: list[str]) -> int:
        assert "--spawn-fake" in argv
        assert "--chromium" in argv
        calls.append(argv)
        return _fake_driver(argv)

    report = gui_report.run_report(case, tmp_path / "out", chromium="/mock/chromium", driver=driver)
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
    assert json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8")) == report


@pytest.mark.parametrize("fault", ["no-intercept", "wrong-error", "false-pass", "missing-zh"])
def test_bilingual_report_fails_closed_on_unproven_evidence(tmp_path: Path, fault: str) -> None:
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
    report = gui_report.run_report(gui_report._CASE, output, driver=driver)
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


@pytest.mark.parametrize("route_was_exercised", [False, True])
def test_fault_postprocessing_saves_screenshot_before_browser_close(
    tmp_path: Path, monkeypatch: Any, route_was_exercised: bool
) -> None:
    """F3: both no-hit and false-PASS route failures save an actual screenshot."""

    class Browser:
        def __init__(self) -> None:
            self.route_handler: Any = None
            self.closed = False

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

        def route(self, _pattern: str, handler: Any) -> None:
            self.route_handler = handler

        def route_web_socket(self, *_args: Any) -> None:
            return None

        def new_page(self) -> Browser:
            return self

        def goto(self, *_args: Any, **_kwargs: Any) -> Any:
            if route_was_exercised:
                assert self.route_handler is not None
                route = _Route("http://127.0.0.1:8765/_local/requests")
                self.route_handler(route)
                assert route.action == "blockedbyclient"
            return type("Response", (), {"ok": True})()

        def get_by_role(self, *_args: Any, **_kwargs: Any) -> Browser:
            return self

        def click(self, **_kwargs: Any) -> None:
            return None

        def screenshot(self, *, path: str, full_page: bool) -> None:
            assert full_page
            assert not self.closed, "failure screenshot must precede Chromium teardown"
            Path(path).write_bytes(b"failure screenshot")

        def close(self) -> None:
            self.closed = True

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
    result = gui_browser.run("http://127.0.0.1:8765", case, tmp_path, deny_request_route=True)
    assert result["status"] == "FAIL"
    assert result["denied_request_count"] == (1 if route_was_exercised else 0)
    expected = "unexpectedly passed ledger assertions" if route_was_exercised else "never exercised"
    assert expected in result["error"]
    assert (tmp_path / "failure.png").read_bytes() == b"failure screenshot"
    assert browser.closed


def test_report_cli_outputs_one_json_document(
    monkeypatch: Any, tmp_path: Path, capsys: Any
) -> None:
    """F1: four inner results must not pollute the report's JSON stdout."""

    def noisy_driver(argv: list[str]) -> int:
        print('{"inner-driver": true}')
        return _fake_driver(argv)

    monkeypatch.setattr(gui_browser, "main", noisy_driver)
    rc = gui_report.main(["--case", str(gui_report._CASE), "--out", str(tmp_path)])
    report = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert report["status"] == "PASS"
    assert len(report["checks"]) == 4


def test_generic_case_ledger_type_drives_negative_proof(tmp_path: Path) -> None:
    """F2: any selected checked-in ledger predicate is accepted, not a hard-coded type."""
    case = tmp_path / "case.yaml"
    case.write_text(
        gui_report._CASE.read_text(encoding="utf-8").replace(
            "type: user.request", "type: test.synthetic-request"
        ),
        encoding="utf-8",
    )

    def driver(argv: list[str]) -> int:
        code = _fake_driver(argv)
        if "--deny-request-route" in argv:
            result_path = Path(argv[argv.index("--out") + 1]) / "result.json"
            result = json.loads(result_path.read_text(encoding="utf-8"))
            synthetic = {"kind": "event", "type": "test.synthetic-request", "count": ">=1"}
            result["case_ledger"] = [synthetic]
            result["failure"] = {"kind": "ledger", "predicate": synthetic, "found": 0}
            result["error"] = (
                "GuiLedgerError: ledger event/test.synthetic-request: expected >=1, found 0"
            )
            result_path.write_text(json.dumps(result), encoding="utf-8")
        return code

    report = gui_report.run_report(case, tmp_path / "positive", driver=driver)
    assert report["status"] == "PASS"
    assert all(row["verified"] for row in report["checks"])

    def wrong_ledger_driver(argv: list[str]) -> int:
        return _fake_driver(argv)

    mismatched = gui_report.run_report(case, tmp_path / "mismatched", driver=wrong_ledger_driver)
    assert mismatched["status"] == "FAIL"
    assert any(not row["verified"] for row in mismatched["checks"])


def test_invalid_report_case_never_launches_backend(tmp_path: Path) -> None:
    """A malformed manifest is FAIL, not a synthetic negative success."""
    case = tmp_path / "case.yaml"
    case.write_text("steps: []\nsteps: []\n", encoding="utf-8")

    def never_run(_argv: list[str]) -> int:
        pytest.fail("invalid cases must not launch fake PPMA or Chromium")

    out = tmp_path / "report"
    result = gui_report.run_report(case, out, driver=never_run)
    assert result["status"] == "FAIL"
    assert result["checks"] == []
    assert result["release_evidence"] is False
    assert "duplicate YAML key" in result["error"]
    assert json.loads((out / "report.json").read_text(encoding="utf-8")) == result


def test_interrupted_gui_report_discards_old_success(tmp_path: Path) -> None:
    """F4: a prior PASS may never survive a cancelled four-run attempt."""
    out = tmp_path / "report"
    out.mkdir()
    summary = out / "report.json"
    summary.write_text('{"status": "PASS", "release_evidence": false}', encoding="utf-8")

    def interrupted_driver(_argv: list[str]) -> int:
        assert not summary.exists(), "stale PASS must be cleared before first browser run"
        raise KeyboardInterrupt("simulated cancelled runner")

    with pytest.raises(KeyboardInterrupt, match="simulated cancelled runner"):
        gui_report.run_report(gui_report._CASE, out, driver=interrupted_driver)
    assert not summary.exists(), "incomplete run must not expose yesterday's PASS"


def test_gui_report_publishes_complete_json_atomically(tmp_path: Path, monkeypatch: Any) -> None:
    """F4: the report becomes visible only after a complete JSON temp is written."""
    out = tmp_path / "report"
    observed: list[str] = []
    original_replace = os.replace

    def verify_atomic(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        source_path, dest_path = Path(source), Path(destination)
        assert dest_path == out / "report.json"
        assert source_path != dest_path
        assert not dest_path.exists()
        payload = json.loads(source_path.read_text(encoding="utf-8"))
        assert payload["report_only"] is True
        assert payload["release_evidence"] is False
        observed.append(payload["status"])
        original_replace(source, destination)

    monkeypatch.setattr(os, "replace", verify_atomic)
    report = gui_report.run_report(gui_report._CASE, out, driver=_fake_driver)
    assert report["status"] == "PASS"
    assert observed == ["PASS"]
    assert json.loads((out / "report.json").read_text(encoding="utf-8")) == report
    assert not tuple(out.glob(".report-*.tmp"))
