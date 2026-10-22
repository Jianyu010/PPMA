"""The nightly findings step (scripts/ci_nightly_findings.py, #594)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import DEFAULT_LLM_MODEL
from scripts.ci_nightly_findings import (
    DEFAULT_MODEL,
    MARKER,
    MAX_ISSUES,
    TITLE_PREFIX,
    Finding,
    GitHub,
    collect_evidence,
    extract_json,
    file_findings,
    main,
    parse_findings,
    summarize,
    warning,
)

ENV = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "GITHUB_SHA": "f00dbeef1234"}


def finding(**overrides: Any) -> Finding:
    fields: dict[str, Any] = {
        "severity": "medium",
        "kind": "test",
        "title": "The meal date is hard-coded",
        "symptom": "the live meal test uses a fixed date",
        "operation": "tests/live/test_live.py",
        "file": "tests/live/test_live.py",
        "evidence": "live.log: lunch date 2026-10-20 != today",
        "test": "assert the meal date is today",
    }
    fields.update(overrides)
    return Finding(**fields)


def raw(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "severity": "high",
        "type": "test",
        "title": "The meal date is hard-coded",
        "symptom": "the live meal test uses a fixed date",
        "operation": "tests/live/test_live.py",
        "file": "tests/live/test_live.py",
        "evidence": "live.log: lunch date 2026-10-20 is wrong (expected today)",
        "test": "assert the meal date is today",
    }
    fields.update(overrides)
    return fields


class FakeGitHub(GitHub):
    """Records calls; ``issues`` are the open ``source/nightly`` issues."""

    def __init__(self, issues: list[dict[str, Any]] | None = None) -> None:
        super().__init__("o/r", "t")
        self.issues = issues or []
        self.calls: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "GET" and path.startswith("/issues?"):
            return self.issues
        if method == "POST" and path == "/issues":
            return {"number": 42}
        return None

    def writes(self) -> list[tuple[str, str, Any]]:
        return [call for call in self.calls if call[0] != "GET"]


def open_issue(number: int, fingerprint: str) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"{TITLE_PREFIX}high): x",
        "body": f"{MARKER}{fingerprint} -->",
    }


def test_the_default_model_matches_ppma() -> None:
    """The report job fetches no tree, so the script repeats the constant; drift breaks here."""
    assert DEFAULT_MODEL == DEFAULT_LLM_MODEL


def test_critical_or_high_without_a_concrete_symptom_is_medium() -> None:
    parsed = parse_findings({"findings": [raw(severity="critical", evidence="")]})
    assert parsed[0].severity == "medium"
    # Length is not concreteness: vague prose that fills 20 characters is lowered ...
    vague = raw(severity="high", evidence="the night looks suspicious to me in several ways")
    assert parse_findings({"findings": [vague]})[0].severity == "medium"
    # ... while a short citation of a concrete symptom keeps its severity, inflected or not.
    for evidence in ("lost data", "the notice is leaking the model's reasoning"):
        terse = raw(severity="high", evidence=evidence)
        assert parse_findings({"findings": [terse]})[0].severity == "high"


def test_an_unknown_type_becomes_ci() -> None:
    assert parse_findings({"findings": [raw(type="nonsense")]})[0].kind == "ci"


def test_a_duplicate_keeps_the_highest_severity() -> None:
    answer = {
        "findings": [
            raw(severity="medium", symptom="the live meal test uses a fixed date"),
            raw(severity="critical", symptom="the live meal test uses a fixed date."),
        ]
    }
    parsed = parse_findings(answer)
    assert len(parsed) == 1
    assert parsed[0].severity == "critical"


def test_parse_dedupes_and_orders_most_severe_first() -> None:
    answer = {
        "findings": [
            raw(severity="low", title="low", symptom="low symptom"),
            raw(severity="critical"),
            raw(
                severity="medium",
                title="duplicate",
                symptom="the live meal test uses a fixed date.",
            ),
            raw(severity="high", title="high 1", symptom="high 1"),
            raw(severity="high", title="high 2", symptom="high 2"),
            raw(severity="high", title="high 3", symptom="high 3"),
            raw(severity="high", title="high 4", symptom="high 4"),
            raw(severity="high", title="high 5", symptom="high 5"),
        ]
    }
    parsed = parse_findings(answer)
    assert len(parsed) == MAX_ISSUES
    assert parsed[0].severity == "critical"
    assert all(found.severity != "low" for found in parsed)


def test_a_fingerprint_ignores_punctuation_and_spacing() -> None:
    first = finding(symptom="The live meal test uses a fixed date.")
    second = finding(symptom="the LIVE meal test   uses a fixed date")
    assert first.fingerprint() == second.fingerprint()
    assert len(first.fingerprint()) == 16


def test_a_fingerprint_tells_non_latin_symptoms_apart() -> None:
    first = finding(symptom="晚饭的日期被写死了")
    second = finding(symptom="通知正文泄露了模型推理")
    assert first.fingerprint() != second.fingerprint()
    assert len(first.fingerprint()) == 16


def test_a_seen_fingerprint_comments_on_its_open_issue() -> None:
    known = finding()
    gh = FakeGitHub([open_issue(7, known.fingerprint())])
    lines = file_findings(gh, [known], "https://gh/run", "f00dbeef1234")
    assert "seen again in #7" in lines[0]
    assert [(method, path) for method, path, _ in gh.writes()] == [("POST", "/issues/7/comments")]


def test_a_new_finding_carries_severity_evidence_and_marker() -> None:
    known = finding(severity="high", title="Request body is the model's reasoning")
    gh = FakeGitHub()
    lines = file_findings(gh, [known], "https://gh/run", "f00dbeef1234")
    ((method, path, body),) = gh.writes()
    assert (method, path) == ("POST", "/issues")
    assert body["title"] == f"{TITLE_PREFIX}high): Request body is the model's reasoning"
    assert body["labels"] == ["type/test", "source/nightly", "priority/high"]
    assert MARKER + known.fingerprint() in body["body"]
    assert "**Severity:** high" in body["body"]
    assert "assert the meal date is today" in body["body"]
    assert "filed #42 (high)" in lines[0]


def test_model_text_never_pings_a_person() -> None:
    gh = FakeGitHub()
    file_findings(gh, [finding(title="see @octocat for the fix")], "https://gh/run", "abc")
    ((_, _, body),) = gh.writes()
    assert "@octocat" not in body["title"]
    assert "@\u200boctocat" in body["title"]


def test_model_prose_cannot_render_a_link_or_html() -> None:
    hostile = "![x](https://attacker.test/pixel.png) <img src=x>"
    gh = FakeGitHub()
    file_findings(gh, [finding(symptom=hostile, test=hostile)], "https://gh/run", "abc")
    ((_, _, body),) = gh.writes()
    assert "![x](https://attacker.test" not in body["body"]
    assert "<img" not in body["body"]
    assert "&lt;img" in body["body"]


def test_a_summary_title_cannot_render_a_link_or_ping(tmp_path: Path, monkeypatch: Any) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    hostile = "![x](https://attacker.test/pixel.png) see @octocat"
    gh = FakeGitHub()
    summarize(file_findings(gh, [finding(title=hostile)], "https://gh/run", "abc"))
    text = summary.read_text(encoding="utf-8")
    assert "![x](https://attacker.test" not in text
    assert "@octocat" not in text
    assert "\\!\\[x\\]" in text


def test_a_warning_carrying_model_text_cannot_render_a_link_or_ping(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    warning("the findings step failed: ![x](https://attacker.test/p.png) see @octocat\nsecond line")
    text = summary.read_text(encoding="utf-8")
    assert "![x](https://attacker.test" not in text
    assert "@octocat" not in text
    assert "second line" in text
    # The annotation is one line too: a newline in the message cannot start a new command.
    out = capsys.readouterr().out
    assert out.count("::warning::") == 1
    assert "\\n" not in out


def test_an_answer_without_json_is_not_echoed_into_the_error() -> None:
    with pytest.raises(ValueError, match="no JSON object") as err:
        extract_json("sure! ![x](https://attacker.test/p.png) here you go")
    assert "attacker.test" not in str(err.value)


def test_one_failed_write_does_not_drop_the_rest() -> None:
    class Flaky(FakeGitHub):
        def create(self, finding: Finding, body: str) -> dict[str, Any]:
            if finding.title == "fails":
                raise RuntimeError("rate limited")
            return super().create(finding, body)

    findings = [
        finding(title="fails", symptom="one"),
        finding(title="second", symptom="two"),
    ]
    gh = Flaky()
    lines = file_findings(gh, findings, "https://gh/run", "abc")
    assert any("could not file" in line for line in lines)
    assert any(line.startswith("filed #42") for line in lines)
    assert len(gh.writes()) == 1


def test_a_failed_comment_does_not_drop_the_rest() -> None:
    known = finding()

    class Flaky(FakeGitHub):
        def comment(self, number: int, body: str) -> None:
            raise RuntimeError("gone")

    gh = Flaky([open_issue(7, known.fingerprint())])
    lines = file_findings(gh, [known], "https://gh/run", "abc")
    assert "could not comment on #7" in lines[0]


def test_an_unlistable_dedupe_files_nothing() -> None:
    class Unlistable(FakeGitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            if method == "GET":
                raise RuntimeError("rate limited")
            return super().call(method, path, body)

    gh = Unlistable()
    lines = file_findings(gh, [finding()], "https://gh/run", "abc")
    assert "filed nothing" in lines[0]
    assert gh.writes() == []


def test_at_most_five_new_issues_a_night() -> None:
    findings = [finding(title=f"finding {index}", symptom=f"symptom {index}") for index in range(7)]
    gh = FakeGitHub()
    lines = file_findings(gh, findings, "https://gh/run", "abc")
    assert len(gh.writes()) == MAX_ISSUES
    assert sum("over the cap" in line for line in lines) == 2


def test_a_dry_run_writes_nothing() -> None:
    gh = FakeGitHub()
    lines = file_findings(gh, [finding()], "https://gh/run", "abc", dry_run=True)
    assert gh.writes() == []
    assert lines[0].startswith("would file")


def test_evidence_reads_the_report_logs_and_explain_texts(tmp_path: Path) -> None:
    (tmp_path / "soak-1.json").write_text('{"passed": true, "symptom": "x"}')
    (tmp_path / "soak-1.cassette.json").write_text('{"synthetic": true}')
    (tmp_path / "soak.log").write_text("soak: PASS\n")
    (tmp_path / "live.log").write_text(
        "[live] commands on stream: 1\n[live] explain: it decided to issue a command.\n"
    )
    text = collect_evidence(tmp_path)
    assert "Soak report" in text
    assert '"passed": true' in text
    assert "soak: PASS" in text
    assert "[live] explain: it decided to issue a command." in text
    assert "synthetic" not in text  # the cassette is never read
    assert collect_evidence(tmp_path / "missing") == ""


def test_only_the_newest_artifact_attempt_is_read(tmp_path: Path) -> None:
    first = tmp_path / "soak-1-1"
    first.mkdir()
    (first / "soak-1.json").write_text('{"attempt": 1}')
    (first / "soak.log").write_text("soak attempt 1\n")
    assert "attempt 1" in collect_evidence(tmp_path)  # a re-run of only the report job keeps this

    second = tmp_path / "soak-1-2"
    second.mkdir()
    (second / "soak-1.json").write_text('{"attempt": 2}')
    (second / "soak.log").write_text("soak attempt 2\n")
    # Make attempt 1 look newer: the attempt number, not the modification time, decides.
    (first / "soak.log").touch()
    (first / "soak-1.json").touch()
    text = collect_evidence(tmp_path)
    assert "soak attempt 2" in text
    assert "soak attempt 1" not in text


def test_one_attempt_is_read_whole_never_two(tmp_path: Path) -> None:
    first = tmp_path / "soak-1-1"
    first.mkdir()
    (first / "soak-1.json").write_text('{"attempt": 1}')
    (first / "live.log").write_text("[live] attempt 1\n")
    # Attempt 2 published only live.log (the soak upload failed): it must not join attempt 1.
    late_live = tmp_path / "live-1-2"
    late_live.mkdir()
    (late_live / "live.log").write_text("[live] attempt 2\n")
    text = collect_evidence(tmp_path)
    assert '{"attempt": 1}' in text
    assert "[live] attempt 1" in text
    assert "[live] attempt 2" not in text

    # A report in attempt 2 anchors the night there; attempt 1's log is not mixed in.
    late_report = tmp_path / "soak-1-2"
    late_report.mkdir()
    (late_report / "soak-1.json").write_text('{"attempt": 2}')
    text = collect_evidence(tmp_path)
    assert '{"attempt": 2}' in text
    assert "[live] attempt 1" not in text
    assert "[live] attempt 2" in text


def test_a_failed_model_call_is_a_warning_never_an_exception(
    tmp_path: Path, monkeypatch: Any
) -> None:
    (tmp_path / "soak-1.json").write_text("{}")
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        "scripts.ci_nightly_findings.ask_model",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("gateway down")),
    )
    assert main(["--artifacts", str(tmp_path)]) == 0
    # A second call with no artifacts is also a warning, and never an exception.
    assert main(["--artifacts", str(tmp_path / "missing")]) == 0


def test_the_workflow_gates_findings_and_files_them_after_the_report() -> None:
    root = Path(__file__).resolve().parents[2]
    source = (root / ".github" / "workflows" / "nightly.yml").read_text()
    report = source.split("\n  report:\n", 1)[1]
    assert "FINDINGS_NIGHTLY == 'true'" in report
    assert "ci_nightly_findings.py" in report
    # The findings script is fetched in its own continue-on-error step: its failure cannot redden
    # the night or starve the report's fetch of time (#594 reviews F1, F11).
    findings_fetch = report.split("Fetch the findings script (never gates)", 1)[1].split(
        "- name:", 1
    )[0]
    assert "continue-on-error: true" in findings_fetch
    assert "ci_nightly_findings.py" in findings_fetch
    assert "the findings step will skip" in findings_fetch
    # A failed fetch leaves no file behind, and the step that runs regardless demands content:
    # a truncated body would otherwise reach python3 (#594 review F17). The cleanup is the two
    # `rm`s, not `--remove-on-error`, which an older curl rejects before fetching (#594 F18).
    curl_line = next(line for line in findings_fetch.splitlines() if "curl -fsSL" in line)
    assert "--remove-on-error" not in curl_line
    assert findings_fetch.count('rm -f "$script"') == 2
    # Every attempt is downloaded unmerged, and the script reads only the newest attempt, so a
    # partial re-run still finds the night and two attempts are never mixed (#594 reviews F2, F6).
    assert "${{ github.run_attempt }}" not in report
    assert "merge-multiple" not in report
    # Findings run only on a green night; a failed job files its own issue through the report.
    assert "needs.check.result == 'success'" in report
    assert "needs.soak.result == 'success'" in report
    assert "needs.live.result == 'success'" in report
    # A script that was not fetched is a warning and a skip, never python3 on a missing file;
    # an empty one is treated the same, so a partial body cannot run (#594 review F17).
    assert "the findings script was not fetched" in report
    assert '[ ! -s "$RUNNER_TEMP/nightly/scripts/ci_nightly_findings.py" ]' in report
    assert report.index("File what the night still found wrong") > report.index(
        "Open, update or close the nightly issue"
    )
    findings_step = report.split("File what the night still found wrong", 1)[1].split("- name:", 1)[
        0
    ]
    assert "continue-on-error: true" in findings_step
    # A findings failure must not make the report's own red warning fire either.
    assert "steps.report.outcome != 'success'" in report
    assert "uses: actions/checkout" not in source
