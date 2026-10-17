"""Tier 1 without git from github.com (scripts/ci_api.py, #518)."""

from __future__ import annotations

import json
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
        self.seen.append(path)
        answer = self.responses[path]
        if isinstance(answer, ci_api.ApiError):
            raise answer
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return body, ""


def _commits() -> list[dict[str, Any]]:
    merge = {"sha": "c" * 40, "parents": [{}, {}]}
    return [{"sha": A, "parents": [{}]}, merge, {"sha": B, "parents": [{}]}]


def test_pr_added_falls_back_to_one_patch_per_commit(tmp_path: Path) -> None:
    first, second = PATCH.split(f"From {B}")
    api = _FakeApi(
        {
            "/pulls/7/commits?per_page=100": _commits(),
            "/pulls/7": ci_api.ApiError("too large", 406),
            f"/commits/{A}": first.encode(),
            f"/commits/{B}": f"From {B}{second}".encode(),
        }
    )
    ci_api.pr_added(api, 7, tmp_path)
    assert (tmp_path / A / "x.py").exists()
    assert (tmp_path / B / "new.txt").exists()
    assert f"/commits/{'c' * 40}" not in api.seen  # merges are not scanned (--no-merges)


def test_pr_added_rejects_a_commit_outside_the_pr(tmp_path: Path) -> None:
    api = _FakeApi(
        {
            "/pulls/7/commits?per_page=100": [{"sha": A, "parents": [{}]}],
            "/pulls/7": PATCH.encode(),
        }
    )
    with pytest.raises(SystemExit, match="outside PR"):
        ci_api.pr_added(api, 7, tmp_path)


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
    pr = {"title": "feat(ci): x", "body": "Part of #1", "base": {"ref": "main"}}
    event.write_text(json.dumps({"pull_request": pr}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    files = [{"filename": "contracts/generated/openapi.json"}]
    api = _FakeApi({"/pulls/7/files?per_page=100": files})
    assert ci_api.hygiene(api, 7) == 1
    assert "contracts/generated/" in capsys.readouterr().out


@pytest.mark.parametrize("workflow", ["ci.yml", "hygiene.yml"])
def test_tier_one_fetches_no_git(workflow: str) -> None:
    source = (ROOT / ".github" / "workflows" / workflow).read_text()
    assert "uses: actions/checkout" not in source
    assert "run: gitleaks git" not in source
    assert "/tarball/$GITHUB_SHA" in source
    assert "--connect-timeout 10 --max-time 120" in source
