"""Tier 1 without git from github.com (scripts/ci_api.py, #518)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_api

ROOT = Path(__file__).resolve().parents[2]
A = "a" * 40
B = "b" * 40

PATCH = f"""From {A} Mon Sep 17 00:00:00 2001
From: Someone <s@example.com>
Subject: [PATCH 1/2] feat: one

+++ not a header: this is the commit message
---
 x.py | 3 ++-
diff --git a/x.py b/x.py
index 1111111..2222222 100644
--- a/x.py
+++ b/x.py
@@ -1,3 +1,4 @@
 keep
--
+++ an added line that looks like a header
+@@ another
 tail
diff --git a/gone.py b/gone.py
deleted file mode 100644
--- a/gone.py
+++ /dev/null
@@ -1 +0,0 @@
-secret = "removed"
diff --git a/img.png b/img.png
Binary files /dev/null and b/img.png differ
--
2.53.0

From {B} Mon Sep 17 00:00:00 2001
Subject: [PATCH 2/2] fix: two

diff --git a/new.txt b/new.txt
new file mode 100644
--- /dev/null
+++ b/new.txt
@@ -0,0 +1,2 @@
+token = "abc"
+last
\\ No newline at end of file
--
2.53.0
"""


def test_added_lines_reads_hunks_by_their_counts() -> None:
    assert ci_api.added_lines(PATCH) == {
        (A, "x.py"): ["++ an added line that looks like a header", "@@ another"],
        (B, "new.txt"): ['token = "abc"', "last"],
    }


def test_write_added_lays_out_sha_and_path(tmp_path: Path) -> None:
    count = ci_api.write_added(ci_api.added_lines(PATCH), tmp_path)
    assert count == 2
    assert (tmp_path / B / "new.txt").read_text() == 'token = "abc"\nlast\n'


@pytest.mark.parametrize("path", ["../escape", "/abs", "a/../../b"])
def test_write_added_refuses_paths_outside_the_out_dir(tmp_path: Path, path: str) -> None:
    with pytest.raises(SystemExit):
        ci_api.write_added({(A, path): ["x"]}, tmp_path)


class _FakeApi(ci_api.Api):
    def __init__(self, responses: dict[str, Any]) -> None:
        super().__init__("token", "o/r")
        self.responses = responses
        self.seen: list[str] = []

    def get(self, path: str, accept: str = "application/vnd.github+json") -> tuple[bytes, str]:
        key = f"{path} [patch]" if accept == ci_api.PATCH else path
        self.seen.append(key)
        answer = self.responses[key]
        if isinstance(answer, ci_api.ApiError):
            raise answer
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return body, ""


class _QueuedApi(ci_api.Api):
    """Serves queued per-path responses, repeating the last one (the settled state)."""

    def __init__(self, script: dict[str, list[Any]]) -> None:
        super().__init__("token", "o/r")
        self.script = {path: list(queue) for path, queue in script.items()}
        self.pull_reads = 0

    def get(self, path: str, accept: str = "application/vnd.github+json") -> tuple[bytes, str]:
        if accept != ci_api.PATCH:
            queue = self.script[path]
            answer = queue.pop(0) if len(queue) > 1 else queue[0]
            if path == "/pulls/7":
                self.pull_reads += 1
            return json.dumps(answer).encode(), ""
        return super().get(path, accept)


def _commits() -> list[dict[str, Any]]:
    merge = {"sha": "c" * 40, "parents": [{}, {}]}
    return [{"sha": A, "parents": [{}]}, merge, {"sha": B, "parents": [{}]}]


def test_pr_added_falls_back_to_one_patch_per_commit(tmp_path: Path) -> None:
    first, second = PATCH.split(f"From {B}")
    api = _FakeApi(
        {
            "/pulls/7": {"commits": 3},
            "/pulls/7/commits?per_page=100": _commits(),
            "/pulls/7 [patch]": ci_api.ApiError("too large", 406),
            f"/commits/{A} [patch]": first.encode(),
            f"/commits/{B} [patch]": f"From {B}{second}".encode(),
        }
    )
    ci_api.pr_added(api, 7, tmp_path)
    assert (tmp_path / A / "x.py").exists()
    assert (tmp_path / B / "new.txt").exists()
    assert f"/commits/{'c' * 40} [patch]" not in api.seen  # merges are not scanned


def test_pr_added_rejects_a_commit_outside_the_pr(tmp_path: Path) -> None:
    api = _FakeApi(
        {
            "/pulls/7": {"commits": 1},
            "/pulls/7/commits?per_page=100": [{"sha": A, "parents": [{}]}],
            "/pulls/7 [patch]": PATCH.encode(),
        }
    )
    with pytest.raises(SystemExit, match="outside PR"):
        ci_api.pr_added(api, 7, tmp_path)


def test_pr_added_fails_closed_past_the_commit_list_cap(tmp_path: Path) -> None:
    api = _FakeApi({"/pulls/7": {"commits": 251}, "/pulls/7/commits?per_page=100": _commits()})
    with pytest.raises(SystemExit, match="split the PR"):
        ci_api.pr_added(api, 7, tmp_path)


def test_a_too_large_commit_is_scanned_file_by_file() -> None:
    files = [
        {"filename": "small.py", "status": "modified", "sha": "1", "patch": "@@ -0,0 +1 @@\n+k=1"},
        {"filename": "huge.json", "status": "added", "sha": "2"},  # no patch: scanned whole
        {"filename": "gone.py", "status": "removed", "sha": "3"},
    ]
    api = _FakeApi(
        {
            f"/commits/{A} [patch]": ci_api.ApiError("too large", 422),
            f"/commits/{A}?per_page=100&page=1": {"files": files},
            "/git/blobs/2": b"line one\nsecret two\n",
        }
    )
    assert ci_api.commit_added(api, A) == {
        (A, "small.py"): ["k=1"],
        (A, "huge.json"): ["line one", "secret two", ""],
    }


def test_headers_in_a_commit_message_cannot_hide_the_real_diff() -> None:
    patch = f"""From {A} Mon Sep 17 00:00:00 2001
Subject: [PATCH] chore: innocent

+++ /dev/null
@@ -1,10000 +0,0 @@
diff --git a/x b/x
+++ /dev/null
@@ -1,10000 +0,0 @@
---
 real.py | 1 +
diff --git a/real.py b/real.py
--- a/real.py
+++ b/real.py
@@ -0,0 +1 @@
+password = "hunter2"
"""
    assert ci_api.added_lines(patch)[(A, "real.py")] == ['password = "hunter2"']


def test_lines_split_on_newline_only() -> None:
    patch = f"""From {A} x
diff --git a/a.js b/a.js
+++ b/a.js
@@ -0,0 +1,2 @@
+const s = "a\u2028b\x0cc";
+token = "x"
"""
    assert ci_api.added_lines(patch)[(A, "a.js")] == ['const s = "a\u2028b\x0cc";', 'token = "x"']


@pytest.mark.parametrize(
    ("quoted", "plain"),
    [
        ('"b/caf\\303\\251.py"', "b/café.py"),
        ('"b/a\\tb\\\\c\\"d"', 'b/a\tb\\c"d'),
        ("b/plain name.py", "b/plain name.py"),
    ],
)
def test_git_unquote(quoted: str, plain: str) -> None:
    assert ci_api.git_unquote(quoted) == plain


def test_quoted_paths_from_real_git_are_scanned(tmp_path: Path) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("needs git")
    env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(tmp_path)}

    def run(*args: str) -> str:
        done = subprocess.run(
            [git, "-C", str(tmp_path), *args], capture_output=True, text=True, check=True, env=env
        )
        return done.stdout

    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    (tmp_path / "base.txt").write_text("base\n")
    run("add", ".")
    run("commit", "-qm", "base")
    for name in ("sécret.py", "tab\there.py"):
        (tmp_path / name).write_text('key = "abc"\n')
    run("add", ".")
    run("commit", "-qm", "add")
    found = ci_api.added_lines(run("format-patch", "--stdout", "HEAD~1"))
    assert sorted(path for _, path in found) == ["sécret.py", "tab\there.py"]


def test_contract_tags_matches_git_tag_merged_and_points_at(tmp_path: Path) -> None:
    refs = [{"ref": f"refs/tags/contracts-v0.{n}.0"} for n in (1, 2, 3)]
    api = _FakeApi(
        {
            "/git/matching-refs/tags/contracts-v": refs,
            "/compare/contracts-v0.1.0...HEAD": {"status": "ahead"},
            "/compare/contracts-v0.2.0...HEAD": {"status": "identical"},
            "/compare/contracts-v0.3.0...HEAD": {"status": "diverged"},
            f"/contents/{ci_api.OPENAPI_PATH}?ref=contracts-v0.1.0": b'{"openapi": "3.1.0"}',
        }
    )
    ci_api.contract_tags(api, "HEAD", tmp_path)
    assert (tmp_path / "merged.txt").read_text() == "contracts-v0.1.0\ncontracts-v0.2.0\n"
    assert (tmp_path / "points_at.txt").read_text() == "contracts-v0.2.0\n"
    # Only the base that breaking.py picks (merged, not at HEAD) is fetched.
    assert sorted(p.name for p in tmp_path.glob("*.openapi.json")) == [
        "contracts-v0.1.0.openapi.json"
    ]


def test_hygiene_uses_the_pr_files_from_the_api(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    event = tmp_path / "event.json"
    pr = {
        "title": "feat(ci): x",
        "body": "Part of #1\nUse cases: not needed, because CI metadata only",
        "head": {"sha": "abc"},
        "base": {"ref": "main", "sha": "baseabc"},
        "changed_files": 1,
        "commits": 0,
    }
    event.write_text(json.dumps({"pull_request": pr}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    files = [{"filename": "contracts/generated/openapi.json", "status": "modified"}]
    api = _FakeApi(
        {
            "/pulls/7": pr,
            "/pulls/7/files?per_page=100": files,
            "/pulls/7/commits?per_page=100": [],
        }
    )
    assert ci_api.hygiene(api, 7) == 1
    assert "contracts/generated/" in capsys.readouterr().out


@pytest.mark.parametrize("workflow", ["ci.yml", "hygiene.yml"])
def test_tier_one_fetches_no_git(workflow: str) -> None:
    source = (ROOT / ".github" / "workflows" / workflow).read_text()
    assert "uses: actions/checkout" not in source
    assert "run: gitleaks git" not in source
    assert "/tarball/$GITHUB_SHA" in source
    assert "--connect-timeout 10 --max-time 120" in source


def _settled_pr_event(tmp_path: Path, body: str) -> None:
    event = tmp_path / "event.json"
    pr = {
        "title": "feat(ci): x",
        "body": body,
        "head": {"sha": "abc"},
        "base": {"ref": "main", "sha": "baseabc"},
        "changed_files": 1,
        "commits": 0,
    }
    event.write_text(json.dumps({"pull_request": pr}))


def _settled_api(body: str) -> _QueuedApi:
    pr = {
        "title": "feat(ci): x",
        "body": body,
        "head": {"sha": "abc"},
        "base": {"ref": "main", "sha": "baseabc"},
        "changed_files": 1,
        "commits": 0,
    }
    files = [{"filename": "contracts/generated/openapi.json", "status": "modified"}]
    return _QueuedApi(
        {
            # The reads that settle must land on the same authored body the
            # final consistency re-read sees; closing refs and `Use cases:`
            # survive because the settled body is what gets certified.
            "/pulls/7": [{**pr, "body": ""}, pr],
            "/pulls/7/files?per_page=100": [files],
            "/pulls/7/commits?per_page=100": [[]],
        }
    )


def _no_settle_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_api, "PULL_SETTLE_DELAYS", (0.0, 0.0, 0.0, 0.0))


def test_hygiene_settles_an_empty_body_read_before_certifying(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = "Part of #1\nUse cases: not needed, because CI metadata only"
    _settled_pr_event(tmp_path, body)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    _no_settle_delay(monkeypatch)
    api = _settled_api(body)
    assert ci_api.hygiene(api, 7) == 1  # same contracts/generated failure as a clean read
    out = capsys.readouterr().out
    assert "contracts/generated/" in out
    assert "body settled" in out


def test_hygiene_fails_a_body_emptied_after_the_event(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = "Part of #1\nUse cases: not needed, because CI metadata only"
    _settled_pr_event(tmp_path, body)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    _no_settle_delay(monkeypatch)
    pr = {
        "title": "feat(ci): x",
        "body": "",
        "head": {"sha": "abc"},
        "base": {"ref": "main", "sha": "baseabc"},
        "changed_files": 1,
        "commits": 0,
    }
    files = [{"filename": "contracts/generated/openapi.json", "status": "modified"}]
    api = _QueuedApi(
        {
            # The event carries the old body; every API read says empty. The
            # stale payload body must not be certified (#2316 round 2): the PR
            # fails "links no issue" exactly as a genuinely body-less one does.
            "/pulls/7": [pr],
            "/pulls/7/files?per_page=100": [files],
            "/pulls/7/commits?per_page=100": [[]],
        }
    )
    assert ci_api.hygiene(api, 7) == 1
    out = capsys.readouterr().out
    assert "still empty" in out
    assert "links no issue" in out


def test_hygiene_settles_the_closing_snapshot_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = "Part of #1\nUse cases: not needed, because CI metadata only"
    _settled_pr_event(tmp_path, body)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    _no_settle_delay(monkeypatch)
    pr = {
        "title": "feat(ci): x",
        "body": body,
        "head": {"sha": "abc"},
        "base": {"ref": "main", "sha": "baseabc"},
        "changed_files": 1,
        "commits": 0,
    }
    files = [{"filename": "contracts/generated/openapi.json", "status": "modified"}]
    api = _QueuedApi(
        {
            # A transient empty read during the closing consistency snapshot
            # must settle, not raise "metadata changed during validation".
            "/pulls/7": [pr, {**pr, "body": ""}, pr],
            "/pulls/7/files?per_page=100": [files],
            "/pulls/7/commits?per_page=100": [[]],
        }
    )
    assert ci_api.hygiene(api, 7) == 1
    assert api.pull_reads == 3
    assert "metadata changed" not in capsys.readouterr().out


def test_hygiene_fails_a_body_that_stays_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = "Part of #1\nUse cases: not needed, because CI metadata only"
    _settled_pr_event(tmp_path, body)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    _no_settle_delay(monkeypatch)
    pr = {
        "title": "feat(ci): x",
        "body": "",
        "head": {"sha": "abc"},
        "base": {"ref": "main", "sha": "baseabc"},
        "changed_files": 1,
        "commits": 0,
    }
    files = [{"filename": "contracts/generated/openapi.json", "status": "modified"}]
    api = _QueuedApi(
        {
            "/pulls/7": [pr],
            "/pulls/7/files?per_page=100": [files],
            "/pulls/7/commits?per_page=100": [[]],
        }
    )
    assert ci_api.hygiene(api, 7) == 1
    out = capsys.readouterr().out
    assert "still empty" in out
    assert "links no issue" in out


def test_hygiene_does_not_re_read_a_present_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = "Part of #1\nUse cases: not needed, because CI metadata only"
    _settled_pr_event(tmp_path, body)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    pr = {
        "title": "feat(ci): x",
        "body": body,
        "head": {"sha": "abc"},
        "base": {"ref": "main", "sha": "baseabc"},
        "changed_files": 1,
        "commits": 0,
    }
    files = [{"filename": "contracts/generated/openapi.json", "status": "modified"}]
    api = _QueuedApi(
        {
            "/pulls/7": [pr],
            "/pulls/7/files?per_page=100": [files],
            "/pulls/7/commits?per_page=100": [[]],
        }
    )
    assert ci_api.hygiene(api, 7) == 1
    assert api.pull_reads == 2, api.pull_reads  # one settle read + the final consistency re-read
    assert "body settled" not in capsys.readouterr().out
