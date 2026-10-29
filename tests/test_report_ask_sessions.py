"""Offline report regression: which asks restarted a session, without leaking anything (#1279)."""

import json
import sys
from pathlib import Path

import pytest

from scripts.report_ask_sessions import compare, main, report

ASK = "2026-10-29 INFO ppma.core.asking: core ask completed "


def _ask(task: str, tokens: int, read: str, token: str) -> str:
    return (
        f"{ASK}task={task} wall_s=1.000 calls=1 input_tokens={tokens} output_tokens=10 "
        f"cache_read_tokens={read} cache_write_tokens=unknown token={token}\n"
    )


NEW_SESSION = _ask("ingest.jurisdiction", 2000, "20", "aaaa1111")
RESUMED = _ask("ingest.jurisdiction", 2500, "2400", "aaaa1111")
NEITHER = _ask("ingest.jurisdiction", 3000, "0", "bbbb2222")


def test_a_new_token_is_a_start_and_the_share_is_over_known_asks() -> None:
    result = report(NEW_SESSION + NEITHER)
    row = result["tasks"]["ingest.jurisdiction"]
    assert row["asks"] == 2
    assert row["known_asks"] == 2
    assert row["sessions_started"] == 2
    assert row["resumed"] == 0
    assert row["restarted_share"] == 1.0
    assert result["totals"]["restarted_share"] == 1.0


def test_a_repeated_token_is_a_resumption_and_carries_the_cache_reading() -> None:
    result = report(NEW_SESSION + RESUMED + NEITHER)
    row = result["tasks"]["ingest.jurisdiction"]
    assert (row["sessions_started"], row["resumed"]) == (2, 1)
    assert row["restarted_share"] == 0.6667
    assert row["started_cache_hit_ratio"] == 0.004, "a fresh session pays for the prompt again"
    assert row["resumed_cache_hit_ratio"] == 0.96, "a resumed one reads it from the cache"


def test_an_ask_without_a_token_is_unknown_not_a_start() -> None:
    result = report(
        NEW_SESSION
        + _ask("command.decide", 900, "800", "none")
        + _ask("command.decide", 900, "unknown", "none")
        + "core ask completed task=command.decide wall_s=1.000 calls=1 "
        "input_tokens=900 output_tokens=4\n"
    )
    row = result["tasks"]["command.decide"]
    assert (row["asks"], row["unknown_token"], row["known_asks"]) == (3, 3, 0)
    assert row["restarted_share"] is None, "no ask named a session, so the share is unknown"
    assert result["totals"]["restarted_share"] == 1.0, "ingest.jurisdiction's one known start"


def test_an_older_line_without_cache_fields_keeps_the_ratio_unknown_not_zero() -> None:
    result = report(
        "core ask completed task=ingest.jurisdiction wall_s=4.229 calls=1 "
        "input_tokens=1447 output_tokens=507 token=cccc3333"
    )
    row = result["tasks"]["ingest.jurisdiction"]
    assert row["sessions_started"] == 1
    assert row["started_cache_hit_ratio"] is None


def test_a_changed_core_prefix_is_counted_not_dropped_silently() -> None:
    reordered = report(
        "core ask completed task=ingest.jurisdiction calls=1 wall_s=1.0 "
        "input_tokens=100 output_tokens=1 cache_read_tokens=75 token=dddd4444"
    )
    assert reordered["tasks"] == {}
    assert reordered["totals"]["unparsed_core_completed_lines"] == 1

    # #1999 review F1: the message itself changed, and the line still says "ask completed".
    renamed = report(
        "core ask completed: task=ingest.jurisdiction wall_s=1.0 calls=1 "
        "input_tokens=100 output_tokens=1 cache_read_tokens=75 token=eeee5555"
    )
    assert renamed["totals"]["asks"] == 0
    assert renamed["totals"]["unparsed_core_completed_lines"] == 1


def test_an_empty_parse_fails_loudly_instead_of_reading_as_no_asks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "core.log"
    log.write_text("core ask completed: task=ingest.jurisdiction wall_s=1.0 calls=1\n")
    monkeypatch.setattr(sys, "argv", ["report_ask_sessions", "--log", str(log)])
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 2
    assert "may have changed" in capsys.readouterr().err


def test_a_partial_parse_warns_and_still_reports_the_lines_it_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # #1999 review F2: the mix is the common shape of drift, and it must not pass silently.
    log = tmp_path / "core.log"
    log.write_text(NEW_SESSION + "core ask completed: task=command.decide wall_s=1.0 calls=1\n")
    out = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["report_ask_sessions", "--log", str(log), "--out", str(out)])
    main()
    assert "report is partial" in capsys.readouterr().err
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["totals"]["asks"] == 1
    assert written["totals"]["unparsed_core_completed_lines"] == 1


def test_an_empty_parse_leaves_a_previous_report_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "core.log"
    log.write_text("core ask completed: task=ingest.jurisdiction wall_s=1.0 calls=1\n")
    out = tmp_path / "report.json"
    out.write_text('{"kept": true}\n', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["report_ask_sessions", "--log", str(log), "--out", str(out)])
    with pytest.raises(SystemExit):
        main()
    assert "report is partial" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == '{"kept": true}\n'


def test_a_log_with_no_completion_line_at_all_still_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1999 review F3: an empty or truncated window leaves nothing unparsed either, and must not
    pass for a measurement that found no asks."""
    log = tmp_path / "core.log"
    log.write_text("2026-10-29 INFO ppma.core.server: listening on 127.0.0.1:8765\n")
    out = tmp_path / "report.json"
    out.write_text('{"kept": true}\n', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["report_ask_sessions", "--log", str(log), "--out", str(out)])
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 2
    assert "no ask line parsed" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == '{"kept": true}\n'


def test_compare_reports_the_restarted_share_before_and_after() -> None:
    before = report(NEW_SESSION + NEITHER)
    after = report(NEW_SESSION + RESUMED + NEITHER)
    rows = compare(before, after)
    assert rows["ingest.jurisdiction"]["delta"] == -0.3333

    missing = compare(report(""), after)
    assert missing["ingest.jurisdiction"]["before_restarted_share"] is None
    assert missing["ingest.jurisdiction"]["delta"] is None


def test_the_report_never_carries_a_token_or_a_log_line_it_did_not_parse() -> None:
    result = report(NEW_SESSION + RESUMED + "app says private content\n")
    text = str(result)
    assert "aaaa1111" not in text
    assert "private content" not in text
    assert result["privacy"] == "No prompts, event text, refs or trace tokens retained."
