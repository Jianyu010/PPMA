"""Stage-C evidence ingestion and comment mutation fail closed (#988)."""

from __future__ import annotations

import hashlib
import http.client
import json
import lzma
import urllib.error
import zipfile
import zlib
from collections.abc import Callable
from email.message import Message
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest

from scripts import ci_e2e_closure as closure
from scripts import ci_e2e_reconcile as reconcile
from scripts.ci_api import Api

REPO = "Jianyu010/PPMA"
TESTED_SHA = "a" * 40
MERGE_SHA = "b" * 40
FINGERPRINT = "f" * 64
RUN_ID = 321


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _receipt(
    *, result: str = "PASS", assertions: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    checks = assertions if assertions is not None else [{"id": "make-check", "passed": True}]
    files: dict[str, str] = {}
    return {
        "schema": reconcile.EVIDENCE_SCHEMA,
        "issue": 7,
        "route": "offline-check",
        "result": result,
        "reason": "all routed assertions passed",
        "tested_sha": TESTED_SHA,
        "acceptance_fingerprint": FINGERPRINT,
        "source_digest": "d" * 64,
        "runner": {
            "name": "runner",
            "os": "Linux",
            "arch": "X64",
            "environment": "self-hosted",
            "expected_labels": ["self-hosted", "ppma-gate"],
        },
        "workflow_url": f"https://github.com/{REPO}/actions/runs/{RUN_ID}",
        "budget": {"max_calls": 0, "timeout_seconds": 9000, "retries": 0},
        "assertions": checks,
        "check_digest": hashlib.sha256(_canonical(checks)).hexdigest(),
        "artifact_files": files,
        "artifact_digest": hashlib.sha256(_canonical(files)).hexdigest(),
        "issue_acceptance_verified": False,
    }


def _zip(receipt: dict[str, Any], extra: dict[str, bytes] | None = None) -> bytes:
    extras = extra or {}
    receipt = dict(receipt)
    receipt["artifact_files"] = {
        name: hashlib.sha256(value).hexdigest() for name, value in extras.items()
    }
    receipt["artifact_digest"] = hashlib.sha256(_canonical(receipt["artifact_files"])).hexdigest()
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("receipt.json", json.dumps(receipt))
        for name, value in extras.items():
            archive.writestr(name, value)
    return buffer.getvalue()


def _run(**updates: Any) -> dict[str, Any]:
    value = {
        "id": RUN_ID,
        "run_attempt": 1,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": TESTED_SHA,
        "status": "completed",
        "conclusion": "success",
        "display_title": "E2E #7 offline-check",
        "html_url": f"https://github.com/{REPO}/actions/runs/{RUN_ID}",
    }
    value.update(updates)
    return value


def _artifact() -> dict[str, Any]:
    return {"name": f"e2e-evidence-7-offline-check-{RUN_ID}-1"}


def _snapshot() -> dict[str, Any]:
    return {
        "repository": REPO,
        "issues": [
            {
                "number": 7,
                "state": "open",
                "title": "Feature",
                "body": "## Acceptance criteria\nEverything is done.",
                "labels": [],
            }
        ],
        "pulls": [
            {
                "number": 20,
                "state": "closed",
                "body": "Closes #7",
                "merged_at": "2026-10-20T00:00:00Z",
                "merge_commit_sha": MERGE_SHA,
                "head": {"sha": "c" * 40},
            }
        ],
        "workflows": [],
        "checks": {},
    }


def test_valid_artifact_is_bound_to_run_runner_budget_assertions_and_digests() -> None:
    item = reconcile.validate_artifact(
        _zip(_receipt(), {"redacted.log": b"safe\n"}),
        run=_run(),
        artifact=_artifact(),
        repo=REPO,
    )
    assert item.issue == 7
    assert item.route == "offline"
    assert item.assertions == ("make-check",)


def test_run_title_cannot_disagree_with_the_artifact_target() -> None:
    with pytest.raises(ValueError, match="different target"):
        reconcile.validate_artifact(
            _zip(_receipt()),
            run=_run(display_title="E2E #8 offline-check"),
            artifact=_artifact(),
            repo=REPO,
        )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda item: item.update(issue_acceptance_verified=True),
        lambda item: item.update(check_digest="0" * 64),
        lambda item: item.update(budget={"max_calls": 61, "timeout_seconds": 9000, "retries": 0}),
        lambda item: item.update(assertions=[]),
    ],
)
def test_forged_or_incomplete_pass_receipt_is_rejected(
    mutate: Callable[[dict[str, Any]], None],
) -> None:
    receipt = _receipt()
    mutate(receipt)
    with pytest.raises(ValueError, match=r"receipt|PASS|executor"):
        reconcile.validate_artifact(_zip(receipt), run=_run(), artifact=_artifact(), repo=REPO)


def test_archive_rejects_paths_unknown_files_and_zip_bombs() -> None:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../receipt.json", "{}")
    with pytest.raises(ValueError, match="unsafe path"):
        reconcile._unpack(buffer.getvalue())
    with pytest.raises(ValueError, match="compressed size"):
        reconcile._unpack(b"x" * (reconcile.MAX_ARTIFACT_BYTES + 1))


class _UnderstatedEntry:
    """A forged central directory: the entry claims one byte and yields far more."""

    filename = "receipt.json"
    external_attr = 0
    file_size = 1

    def is_dir(self) -> bool:
        return False


class _UnboundedHandle:
    def __enter__(self) -> _UnboundedHandle:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def read(self, limit: int) -> bytes:
        return b"x" * limit


class _UnderstatedArchive:
    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def infolist(self) -> list[Any]:
        return [_UnderstatedEntry()]

    def open(self, _info: Any) -> _UnboundedHandle:
        return _UnboundedHandle()


def test_an_understated_entry_size_is_bounded_by_the_real_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reconcile, "MAX_UNPACKED_BYTES", 64)
    monkeypatch.setattr(zipfile, "ZipFile", _UnderstatedArchive)
    with pytest.raises(ValueError, match="unpacked size bound"):
        reconcile._unpack(b"zip")


def test_artifact_redirect_does_not_forward_the_github_token() -> None:
    headers = Message()
    headers["Location"] = "https://objects.example.test/signed.zip?signature=one-time"
    redirect = urllib.error.HTTPError("api", 302, "Found", headers, None)
    opener = Mock()
    opener.open.side_effect = redirect
    response = Mock()
    response.read.return_value = _zip(_receipt())
    remote = MagicMock()
    remote.__enter__.return_value = response
    with (
        patch("urllib.request.build_opener", return_value=opener),
        patch("urllib.request.urlopen", return_value=remote) as urlopen,
    ):
        raw = reconcile._download_artifact(Api("secret", REPO), 99)
    assert raw == response.read.return_value
    authenticated = opener.open.call_args.args[0]
    assert authenticated.get_header("Authorization") == "Bearer secret"
    redirected = urlopen.call_args.args[0]
    assert redirected.full_url.startswith("https://objects.example.test/")
    assert redirected.get_header("Authorization") is None


def test_artifact_is_bounded_while_streaming() -> None:
    response = Mock()
    response.read.return_value = b"x" * (reconcile.MAX_ARTIFACT_BYTES + 1)
    with pytest.raises(ValueError, match="compressed size"):
        reconcile._bounded_read(response)
    response.read.assert_called_once_with(reconcile.MAX_ARTIFACT_BYTES + 1)


def test_old_trusted_main_evidence_is_explicitly_stale() -> None:
    snapshot = _snapshot()
    inventory = closure.analyze(snapshot)
    current = inventory[0]
    evidence = reconcile.Evidence(
        7,
        "offline",
        "PASS",
        TESTED_SHA,
        current.fingerprint,
        f"https://github.com/{REPO}/actions/runs/{RUN_ID}",
        "runner/Linux/X64/self-hosted",
        ("make-check",),
        RUN_ID,
    )
    receipts = reconcile.verified_receipts(
        snapshot, inventory, {(7, "offline"): evidence}, "e" * 40
    )
    stale = closure.analyze(snapshot, verified_evidence=receipts)[0]
    assert stale.state == closure.State.STALE
    rendered = reconcile.render_summary(
        stale,
        issue=snapshot["issues"][0],
        evidence={(7, "offline"): evidence},
        trusted_sha="e" * 40,
    )
    assert "STALE (recorded PASS)" in rendered


class FakeApi:
    def __init__(self, comments: list[dict[str, Any]]) -> None:
        self.comments = comments

    def json(self, path: str) -> Any:
        assert path == "/issues/7/comments?per_page=100&page=1"
        return self.comments


class LongCommentApi:
    """An Issue with many full comment pages, and optionally bot summaries on some of them."""

    def __init__(self, full_pages: int, *, marker_pages: tuple[int, ...] = ()) -> None:
        self.full_pages = full_pages
        self.marker_pages = marker_pages
        self.calls = 0

    def json(self, path: str) -> Any:
        self.calls += 1
        page = int(path.rsplit("page=", 1)[1])
        if page <= self.full_pages:
            rows = [
                {"id": page * 100 + index, "body": "other", "user": {"login": "someone"}}
                for index in range(100)
            ]
            if page in self.marker_pages:
                rows[0] = {
                    "id": page * 100,
                    "body": reconcile.MARKER + "\nsummary",
                    "user": {"login": reconcile.BOT_LOGIN},
                }
            return rows
        return []


class MissingArtifactApi:
    def json(self, path: str) -> Any:
        if path.startswith("/actions/workflows/e2e-evidence.yml/runs?"):
            run = _run(created_at="2026-10-22T00:00:00Z")
            return {"total_count": 101, "workflow_runs": [run]}
        if path == f"/actions/runs/{RUN_ID}/artifacts?per_page=100&page=1":
            return {"total_count": 0, "artifacts": []}
        raise AssertionError(path)


class FakeWriter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def write(self, method: str, path: str, body: dict[str, Any]) -> None:
        self.calls.append((method, path, body))


def test_duplicate_events_create_once_then_become_a_noop() -> None:
    writer = FakeWriter()
    body = reconcile.MARKER + "\nsummary\n"
    assert reconcile.upsert_comment(FakeApi([]), writer, 7, body) == "created"  # type: ignore[arg-type]
    assert writer.calls == [("POST", "/issues/7/comments", {"body": body})]
    existing = [{"id": 9, "body": body, "user": {"login": reconcile.BOT_LOGIN}}]
    assert reconcile.upsert_comment(FakeApi(existing), writer, 7, body) == "unchanged"  # type: ignore[arg-type]
    assert len(writer.calls) == 1


def test_existing_summary_is_updated_and_duplicate_markers_fail_closed() -> None:
    writer = FakeWriter()
    old = {"id": 9, "body": reconcile.MARKER + "\nold", "user": {"login": reconcile.BOT_LOGIN}}
    assert (
        reconcile.upsert_comment(FakeApi([old]), writer, 7, reconcile.MARKER + "\nnew")  # type: ignore[arg-type]
        == "updated"
    )
    assert writer.calls[0][0:2] == ("PATCH", "/issues/comments/9")
    with pytest.raises(ValueError, match="duplicate"):
        reconcile.upsert_comment(FakeApi([old, old]), writer, 7, "x")  # type: ignore[arg-type]


def test_a_long_comment_list_is_scanned_within_the_bound() -> None:
    assert len(reconcile._comment_page(LongCommentApi(3), 7)) == 300  # type: ignore[arg-type]
    # The summary is on page 2 of a 3000-comment Issue: the full window is still scanned (so a
    # second summary is caught) and accepted instead of failing on the total (#1081 F12).
    api = LongCommentApi(30, marker_pages=(2,))
    assert len(reconcile._comment_page(api, 7)) == 1000  # type: ignore[arg-type]
    assert api.calls == 10
    with pytest.raises(ValueError, match="1000-comment scan bound"):
        reconcile._comment_page(LongCommentApi(30), 7)  # type: ignore[arg-type]


def test_a_duplicate_summary_beyond_the_first_page_still_fails_closed() -> None:
    api = LongCommentApi(30, marker_pages=(2, 9))
    with pytest.raises(ValueError, match="duplicate"):
        reconcile.upsert_comment(api, FakeWriter(), 7, "body")  # type: ignore[arg-type]


def test_latest_targeted_run_without_an_artifact_blocks_old_evidence() -> None:
    evidence, problems = reconcile.collect_evidence(MissingArtifactApi(), REPO)  # type: ignore[arg-type]
    assert evidence == {}
    assert problems == {(7, "offline"): "offline: newest evidence run produced no artifact"}


class RerunApi:
    """One re-run whose artifacts are listed oldest attempt first."""

    def json(self, path: str) -> Any:
        if path.startswith("/actions/workflows/e2e-evidence.yml/runs?"):
            return {
                "total_count": 1,
                "workflow_runs": [
                    _run(run_attempt=2, created_at="2026-10-22T00:00:00Z"),
                ],
            }
        if path == f"/actions/runs/{RUN_ID}/artifacts?per_page=100&page=1":
            return {
                "total_count": 2,
                "artifacts": [
                    {"id": 1, "name": f"e2e-evidence-7-offline-check-{RUN_ID}-1"},
                    {"id": 2, "name": f"e2e-evidence-7-offline-check-{RUN_ID}-2"},
                ],
            }
        raise AssertionError(path)


def test_a_rerun_uses_its_newest_attempt_whatever_order_the_api_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reconcile, "_download_artifact", lambda *_: _zip(_receipt()))
    evidence, problems = reconcile.collect_evidence(RerunApi(), REPO)  # type: ignore[arg-type]
    assert problems == {}
    assert evidence[(7, "offline")].run_id == RUN_ID


class SweepApi:
    """Three completed runs whose artifacts are never listed for two of them."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    def json(self, path: str) -> Any:
        self.paths.append(path)
        if path.startswith("/actions/workflows/e2e-evidence.yml/runs?"):
            return {
                "total_count": 3,
                "workflow_runs": [
                    _run(id=1, created_at="2026-10-22T00:00:00Z"),
                    _run(
                        id=2,
                        created_at="2026-10-21T00:00:00Z",
                        display_title="E2E #8 live-suite",
                        html_url=f"https://github.com/{REPO}/actions/runs/2",
                    ),
                    _run(
                        id=3,
                        created_at="2026-10-20T00:00:00Z",
                        display_title="E2E #9 offline-check",
                        html_url=f"https://github.com/{REPO}/actions/runs/3",
                    ),
                ],
            }
        if path.endswith("/artifacts?per_page=100&page=1"):
            return {"total_count": 0, "artifacts": []}
        raise AssertionError(path)

    def artifact_calls(self) -> int:
        return sum("artifacts" in path for path in self.paths)


def test_only_wanted_routes_are_scanned_and_the_scan_stops_once_they_are_known() -> None:
    api: Any = SweepApi()
    evidence, problems = reconcile.collect_evidence(api, REPO, wanted={(7, "offline")})
    assert evidence == {}
    assert problems == {(7, "offline"): "offline: newest evidence run produced no artifact"}
    assert api.artifact_calls() == 1


@pytest.mark.parametrize(
    "error",
    [
        zlib.error("Error -3 while decompressing data"),
        lzma.LZMAError("Corrupt input data"),
        NotImplementedError("compression type 99"),
    ],
)
def test_an_artifact_that_cannot_be_decompressed_is_a_problem_not_a_crash(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> reconcile.Evidence:
        raise error

    monkeypatch.setattr(reconcile, "_download_artifact", lambda *_: b"zip")
    monkeypatch.setattr(reconcile, "validate_artifact", boom)
    evidence, problems = reconcile.collect_evidence(RerunApi(), REPO)  # type: ignore[arg-type]
    assert evidence == {}
    assert problems[(7, "offline")].startswith("offline: newest evidence artifact is invalid")


def test_a_truncated_download_is_a_problem_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def truncated(*_args: Any, **_kwargs: Any) -> bytes:
        raise http.client.IncompleteRead(b"partial", 10)

    monkeypatch.setattr(reconcile, "_download_artifact", truncated)
    evidence, problems = reconcile.collect_evidence(RerunApi(), REPO)  # type: ignore[arg-type]
    assert evidence == {}
    assert problems[(7, "offline")].startswith("offline: newest evidence artifact is invalid")


class UnlistableApi:
    """A run whose artifact listing cannot be read."""

    def json(self, path: str) -> Any:
        if path.startswith("/actions/workflows/e2e-evidence.yml/runs?"):
            return {
                "total_count": 1,
                "workflow_runs": [_run(created_at="2026-10-22T00:00:00Z")],
            }
        if path.endswith("/artifacts?per_page=100&page=1"):
            raise ValueError("artifacts is malformed")
        raise AssertionError(path)


def test_an_unreadable_run_listing_is_a_problem_not_a_crash() -> None:
    evidence, problems = reconcile.collect_evidence(UnlistableApi(), REPO)  # type: ignore[arg-type]
    assert evidence == {}
    assert problems[(7, "offline")] == (
        "offline: newest evidence run is unreadable (artifacts is malformed)"
    )


def test_a_targeted_event_scans_only_that_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = _snapshot()
    snapshot["issues"].append(
        {
            "number": 8,
            "state": "open",
            "title": "Other feature",
            "body": "## Acceptance criteria\nEverything is done.",
            "labels": [],
        }
    )
    monkeypatch.setattr(reconcile, "collect", lambda *_args, **_kwargs: snapshot)
    captured: dict[str, Any] = {}

    def fake_evidence(*_args: Any, **kwargs: Any) -> tuple[dict[Any, Any], dict[Any, str]]:
        captured.update(kwargs)
        return {}, {}

    monkeypatch.setattr(reconcile, "collect_evidence", fake_evidence)
    monkeypatch.setattr(reconcile, "upsert_comment", lambda *_args: "created")
    api: Any = FakeApi([])
    outcomes = reconcile.run(api, FakeWriter(), REPO, trusted_sha=TESTED_SHA, target_issue=8)
    assert outcomes == {8: "created"}
    assert captured["wanted"] == {(8, "offline")}


def test_a_malformed_receipt_type_is_rejected_as_a_validation_error() -> None:
    receipt = _receipt()
    receipt["route"] = []
    with pytest.raises(ValueError, match="route binding"):
        reconcile.validate_artifact(_zip(receipt), run=_run(), artifact=_artifact(), repo=REPO)
    receipt = _receipt()
    receipt["result"] = []
    with pytest.raises(ValueError, match="result is invalid"):
        reconcile.validate_artifact(_zip(receipt), run=_run(), artifact=_artifact(), repo=REPO)


def test_a_skipped_receipt_is_valid_stage_b_evidence() -> None:
    item = reconcile.validate_artifact(
        _zip(_receipt(result="SKIPPED", assertions=[])),
        run=_run(),
        artifact=_artifact(),
        repo=REPO,
    )
    assert item.result == "SKIPPED"


def test_a_run_without_a_parseable_title_is_not_evidence() -> None:
    with pytest.raises(ValueError, match="not bound to a target"):
        reconcile.validate_artifact(
            _zip(_receipt()),
            run=_run(display_title="E2E evidence"),
            artifact=_artifact(),
            repo=REPO,
        )


def test_assertion_ids_use_stage_a_s_bound() -> None:
    longest = "a" * 120
    item = reconcile.validate_artifact(
        _zip(_receipt(assertions=[{"id": longest, "passed": True}])),
        run=_run(),
        artifact=_artifact(),
        repo=REPO,
    )
    assert item.assertions == (longest,)
    with pytest.raises(ValueError, match="assertion ID"):
        reconcile.validate_artifact(
            _zip(_receipt(assertions=[{"id": "a" * 121, "passed": True}])),
            run=_run(),
            artifact=_artifact(),
            repo=REPO,
        )


def _verified(snapshot: dict[str, Any]) -> closure.Result:
    base = closure.analyze(snapshot)[0]
    return closure.Result(
        base.number,
        base.title,
        closure.State.VERIFIED_PASSED,
        base.routes,
        base.linked_pulls,
        ("all required routes have current evidence",),
        base.fingerprint,
    )


def test_a_non_required_route_problem_does_not_block_a_verified_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _snapshot()
    monkeypatch.setattr(reconcile, "collect", lambda *_args, **_kwargs: snapshot)
    monkeypatch.setattr(reconcile, "analyze", lambda *_args, **_kwargs: [_verified(snapshot)])
    monkeypatch.setattr(
        reconcile,
        "collect_evidence",
        lambda *_args, **_kwargs: (
            {},
            {(7, "soak"): "soak: newest evidence artifact is unavailable"},
        ),
    )
    writer = FakeWriter()
    outcomes = reconcile.run(FakeApi([]), writer, REPO, trusted_sha=TESTED_SHA)  # type: ignore[arg-type]
    assert outcomes == {7: "created"}
    body = writer.calls[0][2]["body"]
    assert "keep open" not in body
    assert "newest evidence artifact is unavailable" not in body


def test_a_required_route_problem_blocks_the_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _snapshot()
    monkeypatch.setattr(reconcile, "collect", lambda *_args, **_kwargs: snapshot)
    monkeypatch.setattr(reconcile, "analyze", lambda *_args, **_kwargs: [_verified(snapshot)])
    monkeypatch.setattr(
        reconcile,
        "collect_evidence",
        lambda *_args, **_kwargs: (
            {},
            {(7, "offline"): "offline: newest evidence artifact is invalid"},
        ),
    )
    writer = FakeWriter()
    reconcile.run(FakeApi([]), writer, REPO, trusted_sha=TESTED_SHA)  # type: ignore[arg-type]
    body = writer.calls[0][2]["body"]
    assert "`BLOCKED`" in body
    assert "offline: newest evidence artifact is invalid" in body
    assert "keep open" in body


def test_one_unreachable_issue_does_not_stop_a_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = _snapshot()
    snapshot["issues"].append(
        {
            "number": 8,
            "state": "open",
            "title": "Other feature",
            "body": "## Acceptance criteria\nEverything is done.",
            "labels": [],
        }
    )
    snapshot["pulls"].append(
        {
            "number": 21,
            "state": "closed",
            "body": "Closes #8",
            "merged_at": "2026-10-21T00:00:00Z",
            "merge_commit_sha": "d" * 40,
            "head": {"sha": "e" * 40},
        }
    )
    monkeypatch.setattr(reconcile, "collect", lambda *_args, **_kwargs: snapshot)
    monkeypatch.setattr(reconcile, "collect_evidence", lambda *_args, **_kwargs: ({}, {}))

    def fake_upsert(_api: Any, _writer: Any, number: int, _body: str) -> str:
        if number == 7:
            raise ValueError("Issue #7 has more than 300 comments")
        return "created"

    monkeypatch.setattr(reconcile, "upsert_comment", fake_upsert)
    outcomes = reconcile.run(FakeApi([]), FakeWriter(), REPO, trusted_sha=TESTED_SHA)  # type: ignore[arg-type]
    assert outcomes[7].startswith("failed: ")
    assert outcomes[8] == "created"


def test_the_default_page_bound_matches_stage_a(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(reconcile, "run", lambda *_args, **kwargs: captured.update(kwargs) or {})
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    assert reconcile.main(["--repo", REPO, "--trusted-sha", TESTED_SHA]) == 0
    assert captured["max_pages"] == closure.MAX_PAGES


def test_an_evidence_run_title_narrows_the_target_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setattr(reconcile, "run", lambda *_args, **kwargs: captured.update(kwargs) or {})
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    argv = ["--repo", REPO, "--trusted-sha", TESTED_SHA]
    assert reconcile.main([*argv, "--target-title", "E2E #8 offline-check"]) == 0
    assert captured["target_issue"] == 8
    assert captured["target_pr"] == 0
    # An unrelated run title (or none at all) leaves the sweep unrestricted.
    captured.clear()
    assert reconcile.main([*argv, "--target-title", "E2E evidence"]) == 0
    assert captured["target_issue"] == 0


def test_a_title_that_contradicts_the_explicit_target_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "token")
    assert (
        reconcile.main(
            [
                "--repo",
                REPO,
                "--trusted-sha",
                TESTED_SHA,
                "--target-issue",
                "9",
                "--target-title",
                "E2E #8 offline-check",
            ]
        )
        == 1
    )


def test_write_client_refuses_close_labels_and_issue_body_mutations() -> None:
    writer = reconcile.CommentWriter("token", REPO)
    for method, path in [
        ("PATCH", "/issues/7"),
        ("POST", "/issues/7/labels"),
        ("POST", "/pulls/20/merge"),
    ]:
        with pytest.raises(ValueError, match="only Issue comments"):
            writer.write(method, path, {})
    with pytest.raises(ValueError, match="body is invalid"):
        writer.write("POST", "/issues/7/comments", {"state": "closed"})
    with patch("urllib.request.urlopen") as send:
        send.return_value.__enter__.return_value.read.return_value = b"{}"
        writer.write("POST", "/issues/7/comments", {"body": "safe"})
    request = send.call_args.args[0]
    assert request.method == "POST"
    assert request.full_url.endswith("/issues/7/comments")


def test_human_only_requirement_prevents_a_close_recommendation() -> None:
    snapshot = _snapshot()
    result = closure.analyze(snapshot)[0]
    passed = closure.Result(
        result.number,
        result.title,
        closure.State.VERIFIED_PASSED,
        result.routes,
        result.linked_pulls,
        ("all required routes have current evidence",),
        result.fingerprint,
    )
    issue = snapshot["issues"][0]
    issue["labels"] = [{"name": "agent/human-only"}, {"name": "blocker"}]
    rendered = reconcile.render_summary(passed, issue=issue, evidence={}, trusted_sha=TESTED_SHA)
    assert "**Recommendation:** keep open" in rendered
    assert "left unchanged" in rendered
    assert "agent/human-only requires" in rendered


def test_nightly_evidence_uses_exact_real_night_and_artifact_target() -> None:
    run = _run(name="Nightly", display_title="Nightly", event="schedule")
    item = reconcile.validate_artifact(_zip(_receipt()), run=run, artifact=_artifact(), repo=REPO)
    assert (item.issue, item.route, item.result) == (7, "offline", "PASS")
    for updates in (
        {"display_title": "Nightly (by hand)"},
        {"event": "push"},
        {"head_branch": "test/branch"},
    ):
        with pytest.raises(ValueError, match=r"run title|workflow run"):
            reconcile.validate_artifact(
                _zip(_receipt()), run={**run, **updates}, artifact=_artifact(), repo=REPO
            )


class NightlyEvidenceApi:
    """Only a finished trusted real Nightly may supply Stage-B artifacts."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    def json(self, path: str) -> Any:
        self.paths.append(path)
        if path.startswith("/actions/workflows/nightly.yml/runs?status=completed"):
            return {
                "total_count": 1,
                "workflow_runs": [
                    _run(
                        name="Nightly",
                        display_title="Nightly",
                        event="workflow_dispatch",
                        created_at="2026-10-27T00:00:00Z",
                    )
                ],
            }
        if path == f"/actions/runs/{RUN_ID}/artifacts?per_page=100&page=1":
            return {"total_count": 1, "artifacts": [{**_artifact(), "id": 99}]}
        raise AssertionError(path)


def test_production_uses_nightly_artifacts_not_old_manual_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api: Any = NightlyEvidenceApi()
    monkeypatch.setattr(reconcile, "_download_artifact", lambda *_: _zip(_receipt()))
    evidence, problems = reconcile.collect_evidence(
        api, REPO, wanted={(7, "offline")}, include_nightly=True
    )
    assert problems == {}
    assert evidence[(7, "offline")].result == "PASS"
    assert any("nightly.yml/runs" in path for path in api.paths)
    assert all("e2e-evidence.yml/runs" not in path for path in api.paths)
