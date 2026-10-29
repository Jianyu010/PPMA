"""Strict offline negatives for the manual-only Weekly rollback route (#1893)."""

from __future__ import annotations

import io
import os
import subprocess
import urllib.error
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]  # PyYAML has no stubs in the locked CI env.

from scripts import ci_weekly_manual as manual

SHA = "a" * 40
MAIN = "b" * 40
NOW = datetime(2026, 10, 28, 10, 0, tzinfo=UTC)
URL = "https://github.com/Jianyu010/PPMA/issues/1893#issuecomment-12345"
BODY = f"MANUAL_WEEKLY_RUN\nCandidate SHA: {SHA}\nOutcome: PASS\nRun checks: make check\n"


class FakeGitHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.main_status = "ahead"
        self.comment_author = manual.OWNER
        self.body = BODY
        self.tag_refs: dict[str, str] = {}
        self.tags: dict[str, dict[str, Any]] = {}
        self.fail_post_ref = False
        self.record_before_fail = True

    def call(self, method: str, path: str, payload: Any = None) -> Any:
        self.calls.append((method, path))
        if method == "GET" and path.startswith("/compare/"):
            return {"status": self.main_status}
        if method == "GET" and path == "/issues/comments/12345":
            return {
                "id": 12345,
                "user": {"login": self.comment_author},
                "body": self.body,
                "html_url": URL,
                "issue_url": f"https://api.github.com/repos/{manual.REPO}/issues/{manual.ISSUE}",
            }
        if method == "GET" and path.startswith("/git/ref/tags/"):
            name = path.split("/")[-1]
            if name not in self.tag_refs:
                raise urllib.error.HTTPError(path, 404, "missing", Message(), io.BytesIO())
            return {
                "ref": f"refs/tags/{name}",
                "object": {"type": "tag", "sha": self.tag_refs[name]},
            }
        if method == "GET" and path.startswith("/git/tags/"):
            return self.tags[path.split("/")[-1]]
        if method == "POST" and path == "/git/tags":
            assert payload["type"] == "commit"
            assert payload["object"] == SHA
            tag_sha = "c" * 40
            self.tags[tag_sha] = {
                "tag": payload["tag"],
                "object": {"type": "commit", "sha": SHA},
                "message": payload["message"],
            }
            return {"sha": tag_sha}
        if method == "POST" and path == "/git/refs":
            name = payload["ref"].removeprefix("refs/tags/")
            if not self.fail_post_ref or self.record_before_fail:
                self.tag_refs[name] = payload["sha"]
            if self.fail_post_ref:
                raise OSError("response lost")
            return {}
        raise AssertionError(f"unexpected {method} {path}")


def run(gh: FakeGitHub, **changes: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "actor": manual.OWNER,
        "repo": manual.REPO,
        "branch": "refs/heads/main",
        "run_sha": MAIN,
        "candidate_sha": SHA,
        "evidence_url": URL,
        "reason": "Manual operator verified a fixed SHA",
        "outcome": "PASS",
        "acknowledgement": manual.ACKNOWLEDGMENT,
        "run_id": 12,
        "attempt": 1,
        "now": NOW,
    }
    params.update(changes)
    return manual.attest(gh, **params)


def test_manual_attestation_creates_annotated_tag_not_automated_pass() -> None:
    gh = FakeGitHub()
    report = run(gh)
    assert report["state"] == "MANUAL_ATTESTED"
    assert report["created"] is True
    assert report["tag"] == "weekly-manual-2026-10-28-aaaaaaaaaaaa"
    assert report["biweekly_candidate"] == report["stable_release"] == "NOT_AUTHORIZED"
    # The artifact identifies the human channel: operator, outcome and evidence.
    assert report["mode"] == "MANUAL_ATTESTATION_ONLY"
    assert report["operator"] == manual.OWNER
    assert report["manual_outcome"] == "PASS"
    assert report["evidence_comment"] == URL
    annotation = gh.tags["c" * 40]["message"]
    assert "NOT AUTOMATED PASS" in annotation
    assert f"candidate_sha: {SHA}" in annotation
    assert URL in annotation
    assert [call for call in gh.calls if call[0] == "POST"] == [
        ("POST", "/git/tags"),
        ("POST", "/git/refs"),
    ]


def test_retry_new_run_id_does_not_mutate_ref() -> None:
    gh = FakeGitHub()
    assert run(gh)["state"] == "MANUAL_ATTESTED"
    gh.calls.clear()
    result = run(gh, run_id=999, attempt=2, run_sha="d" * 40)
    assert result["state"] == "MANUAL_ATTESTED"
    assert result["created"] is False
    assert all(method == "GET" for method, _ in gh.calls)


@pytest.mark.parametrize(
    "change",
    [
        {"actor": "not-the-owner"},
        {"repo": "other/repo"},
        {"branch": "refs/heads/other"},
        {"run_sha": "not-a-sha"},
        {"candidate_sha": "a" * 39},
        {"reason": "short"},
        {"reason": "valid reason\nleaked second line"},
        {"acknowledgement": "I approve the release"},
        {"outcome": "automated-PASS"},
        {"run_id": True},
        {"evidence_url": "https://evil.example/issues/1893#issuecomment-12345"},
    ],
)
def test_invalid_or_unauthorized_input_never_reaches_api(change: dict[str, Any]) -> None:
    gh = FakeGitHub()
    assert run(gh, **change)["state"] == "BLOCKED"
    assert gh.calls == []


def test_comment_must_be_owner_authored_and_sha_outcome_bound() -> None:
    for author, body in [
        ("stranger", BODY),
        (manual.OWNER, BODY.replace(SHA, "b" * 40)),
        (manual.OWNER, BODY.replace("Outcome: PASS", "Outcome: OVERRULE")),
        (manual.OWNER, "no signed source"),
    ]:
        gh = FakeGitHub()
        gh.comment_author = author
        gh.body = body
        assert run(gh)["state"] == "BLOCKED"
        assert not any(method == "POST" for method, _ in gh.calls)


def test_non_ancestor_or_tag_collision_refuses_a_write() -> None:
    gh = FakeGitHub()
    gh.main_status = "diverged"
    assert run(gh)["state"] == "BLOCKED"
    assert not any(method == "POST" for method, _ in gh.calls)
    gh = FakeGitHub()
    assert run(gh)["state"] == "MANUAL_ATTESTED"
    gh.calls.clear()
    report = run(gh, reason="Manual operator gave a different reason")
    assert report["state"] == "BLOCKED"
    assert not any(method == "POST" for method, _ in gh.calls)


def test_ambiguous_create_only_rereads_without_second_post() -> None:
    gh = FakeGitHub()
    gh.fail_post_ref = True
    assert run(gh)["state"] == "MANUAL_ATTESTED"
    assert sum(method == "POST" and path == "/git/refs" for method, path in gh.calls) == 1
    gh = FakeGitHub()
    gh.fail_post_ref = True
    gh.record_before_fail = False
    assert run(gh)["state"] == "BLOCKED"
    assert sum(method == "POST" and path == "/git/refs" for method, path in gh.calls) == 1


def test_owner_explicit_overrule_is_not_machine_pass() -> None:
    gh = FakeGitHub()
    gh.body = BODY.replace("Outcome: PASS", "Outcome: OVERRULE")
    result = run(gh, outcome="OVERRULE")
    assert result["state"] == "MANUAL_ATTESTED"
    assert "manual_outcome: OVERRULE" in gh.tags["c" * 40]["message"]
    assert result["stable_release"] == "NOT_AUTHORIZED"


def test_manual_workflow_can_read_issue_attestation_without_broadening_write_scope() -> None:
    """Job permissions replace workflow defaults; the comment lookup needs issues: read."""
    workflow = yaml.safe_load(
        (
            Path(__file__).resolve().parents[2] / ".github/workflows/weekly-manual-rollback.yml"
        ).read_text(encoding="utf-8")
    )
    permissions = workflow["jobs"]["manual"]["permissions"]
    assert permissions == {"contents": "write", "issues": "read"}


def _run_manual_shell(
    tmp_path: Path, *, ancestor: bool, login: str, publish: bool
) -> tuple[int, str, str]:
    """Run the shell entrypoint with fake CLIs; never clone or spend tokens."""
    sha = "a" * 40
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        'echo "gh $*" >> "$FAKE_LOG"\n'
        'if [[ "$1 $2" == \'repo clone\' ]]; then mkdir -p "$4"; fi\n'
        'if [[ "$1 $2" == \'api user\' ]]; then echo "$FAKE_LOGIN"; fi\n',
        encoding="utf-8",
    )
    git = bin_dir / "git"
    git.write_text(
        "#!/usr/bin/env bash\n"
        'echo "git $*" >> "$FAKE_LOG"\n'
        'if [[ "$*" == *\'rev-parse HEAD\'* ]]; then echo "$FAKE_SHA"; fi\n'
        "if [[ \"$*\" == *'merge-base --is-ancestor'* ]]; then "
        '[[ "$FAKE_ANCESTOR" == 1 ]]; fi\n',
        encoding="utf-8",
    )
    for name in ("uv", "make"):
        tool = bin_dir / name
        tool.write_text(
            f"#!/usr/bin/env bash\necho '{name} '$* >> \"$FAKE_LOG\"\n",
            encoding="utf-8",
        )
        tool.chmod(0o755)
    gh.chmod(0o755)
    git.chmod(0o755)
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}:{env['PATH']}",
            "TMPDIR": str(tmp_path),
            "FAKE_LOG": str(log),
            "FAKE_SHA": sha,
            "FAKE_ANCESTOR": "1" if ancestor else "0",
            "FAKE_LOGIN": login,
        }
    )
    script = Path(__file__).resolve().parents[2] / "scripts/weekly-manual.sh"
    cmd = ["bash", str(script), sha]
    if publish:
        cmd.append("--publish")
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False, timeout=30)
    return proc.returncode, proc.stdout + proc.stderr, log.read_text(encoding="utf-8")


def test_manual_shell_refuses_non_main_commit_before_running_checks(tmp_path: Path) -> None:
    code, output, calls = _run_manual_shell(
        tmp_path, ancestor=False, login=manual.OWNER, publish=False
    )
    assert code == 2
    assert "not on main" in output
    assert "merge-base --is-ancestor" in calls
    assert "uv sync" not in calls
    assert "make check" not in calls


def test_manual_shell_receipt_names_operator_and_local_evidence(tmp_path: Path) -> None:
    """A tester's receipt is SHA-bound, names the operator and stays local (#1893)."""
    code, output, _calls = _run_manual_shell(tmp_path, ancestor=True, login="tester", publish=False)
    assert code == 0
    receipt = next(
        Path(line.removeprefix("Manual receipt (no model transcripts): ").strip())
        for line in output.splitlines()
        if line.startswith("Manual receipt (no model transcripts): ")
    )
    lines = receipt.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "MANUAL_WEEKLY_RUN"
    assert f"Candidate SHA: {'a' * 40}" in lines
    assert "Outcome: PASS" in lines
    assert "Run checks: make check" in lines
    assert "Exit code: 0" in lines
    assert any(line.startswith("UTC: ") for line in lines)
    # An attestation without an operator cannot be corroborated (#1893).
    assert "Operator: tester" in lines
    assert any(line.startswith("Evidence: local workspace ") for line in lines)
    assert "Provenance: HUMAN-ATTESTED ONLY; NOT AUTOMATED WEEKLY PASS" in lines


def test_manual_shell_does_not_publish_as_non_owner(tmp_path: Path) -> None:
    code, output, calls = _run_manual_shell(tmp_path, ancestor=True, login="tester", publish=True)
    assert code == 0
    assert "only" in output.lower()
    assert "owner" in output.lower()
    assert "make check" in calls
    assert "gh issue comment" not in calls
