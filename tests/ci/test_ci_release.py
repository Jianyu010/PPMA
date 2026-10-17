"""Stable releases (scripts/ci_release.py, ADR-0021 Amendment 4, #527)."""

from __future__ import annotations

import base64
import io
import urllib.error
from datetime import date
from email.message import Message
from typing import Any

import pytest

from scripts.ci_gate import LABEL, GitHub
from scripts.ci_release import (
    Release,
    add_section,
    last_release_date,
    lock_version,
    next_version,
    set_lock_version,
    notes,
    owed,
    prepare,
    project_version,
    proved,
    publish,
    pull_titles,
    release_day,
    set_version,
)
from scripts.ci_upgrade import Result

PYPROJECT = '[project]\nname = "ppma"\nversion = "0.0.0"\n\n[tool.x]\nversion = "9.9.9"\n'
LOCK = (
    'version = 1\n\n[[package]]\nname = "other"\nversion = "3.0.0"\n\n'
    '[[package]]\nname = "ppma"\nversion = "0.0.0"\nsource = { editable = "." }\n'
)
PROOF: list[dict[str, Any]] = [
    {"name": "check / check", "conclusion": "success", "steps": []},
    {
        "name": "soak",
        "conclusion": "success",
        "steps": [{"name": "Soak night (make soak)", "conclusion": "success"}],
    },
    {
        "name": "live",
        "conclusion": "success",
        "steps": [{"name": "Live tests (make live)", "conclusion": "success"}],
    },
]


def test_release_fridays_are_every_14_days_from_2026_10_23() -> None:
    assert release_day(date(2026, 10, 22)) is None
    assert release_day(date(2026, 10, 23)) == date(2026, 10, 23)
    assert release_day(date(2026, 11, 5)) == date(2026, 10, 23)
    assert release_day(date(2026, 11, 6)) == date(2026, 11, 6)


def test_a_release_is_owed_until_the_changelog_has_one_on_or_after_its_day() -> None:
    assert owed(date(2026, 10, 22), "") is None
    assert owed(date(2026, 10, 23), "") == date(2026, 10, 23)
    late = "## 0.1.0 — 2026-10-26\n"
    assert owed(date(2026, 10, 26), late) is None
    assert owed(date(2026, 11, 6), late) == date(2026, 11, 6)  # a late release keeps the cadence
    assert owed(date(2026, 10, 19), "", force=True) == date(2026, 10, 19)


def test_versions_bump_the_minor_of_the_newest_tag() -> None:
    assert next_version([], "0.0.0") == "0.1.0"
    assert next_version(["ppma-v0.1.0", "ppma-v0.3.1", "ppma-vjunk"], "0.0.0") == "0.4.0"


def test_only_the_project_version_is_set() -> None:
    bumped = set_version(PYPROJECT, "0.1.0")
    assert project_version(bumped) == "0.1.0"
    assert 'version = "9.9.9"' in bumped


def test_sections_go_above_the_newest_and_notes_read_them_back() -> None:
    first = add_section(None, "0.1.0", date(2026, 10, 23), "- a (#1)\n")
    second = add_section(first, "0.2.0", date(2026, 11, 6), "- b (#2)\n")
    assert second.index("## 0.2.0") < second.index("## 0.1.0")
    assert second.startswith("# Changelog — PPMA")
    assert last_release_date(second) == date(2026, 11, 6)
    assert notes(second, "0.1.0") == "- a (#1)\n"
    with pytest.raises(ValueError, match="no dated section"):
        notes(second, "0.3.0")


def test_pull_titles_read_merge_commits_and_squash_merges() -> None:
    commits: list[dict[str, Any]] = [
        {"commit": {"message": "Merge pull request #12 from o/b\n\nfix(core): a thing"}},
        {"commit": {"message": "ci(nightly): soak (#493)"}, "parents": [{}]},
        {"commit": {"message": "wip on a branch"}, "parents": [{}]},
    ]
    assert pull_titles(commits) == [(12, "fix(core): a thing"), (493, "ci(nightly): soak")]


def test_a_nightly_proves_only_when_the_soak_and_the_live_tests_ran() -> None:
    assert proved(PROOF)
    off: list[dict[str, Any]] = [
        {"name": "soak", "steps": [{"name": "The soak is off", "conclusion": "success"}]}
    ]
    assert not proved(off)
    skipped = [
        *PROOF[:2],
        {"steps": [{"name": "Live tests (make live)", "conclusion": "skipped"}]},
    ]
    assert not proved(skipped)


class FakeGitHub(GitHub):
    """Canned repository state; records every write."""

    def __init__(
        self,
        *,
        runs: list[tuple[str, list[dict[str, Any]]]] | None = None,
        tags: dict[str, str] | None = None,
        files: dict[tuple[str, str], str] | None = None,
        pulls: list[dict[str, Any]] | None = None,
        closed: list[dict[str, Any]] | None = None,
        parents: dict[str, list[str]] | None = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.runs = runs or []
        self.tag_refs = tags or {}
        self.contents = files or {}
        self.open = pulls or []
        self.closed = closed or []
        self.parents = parents or {}
        self.writes: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body))
            if method == "PATCH" and path.startswith("/git/refs/heads/"):
                raise urllib.error.HTTPError(path, 422, "no ref", Message(), io.BytesIO(b""))
            if path in ("/git/blobs", "/git/trees", "/git/commits"):
                return {"sha": f"new-{path.rsplit('/', 1)[1]}"}
            if path == "/pulls":
                return {"number": 900}
            return {}
        if path.startswith("/contents/"):
            name, ref = path.removeprefix("/contents/").split("?ref=")
            if (name, ref) not in self.contents:
                raise urllib.error.HTTPError(path, 404, "missing", Message(), io.BytesIO(b""))
            return {"content": base64.b64encode(self.contents[(name, ref)].encode()).decode()}
        if path.startswith("/git/matching-refs/tags/"):
            return [
                {"ref": f"refs/tags/{t}", "object": {"sha": s}} for t, s in self.tag_refs.items()
            ]
        if path.startswith("/actions/workflows/nightly.yml/runs"):
            return {
                "workflow_runs": [
                    {"id": i, "head_sha": sha, "html_url": f"run/{i}", "created_at": "t"}
                    for i, (sha, _) in enumerate(self.runs)
                ]
            }
        if path.startswith("/actions/runs/"):
            return {"jobs": self.runs[int(path.split("/")[3])][1]}
        if path.startswith("/compare/"):
            return {
                "status": "ahead",
                "behind_by": 0,
                "commits": [{"commit": {"message": "feat: x (#7)"}, "parents": [{}]}],
            }
        if path.startswith("/git/commits/"):
            sha = path.rsplit("/", 1)[1]
            return {
                "tree": {"sha": "tree"},
                "parents": [{"sha": p} for p in self.parents.get(sha, [])],
            }
        if path.startswith("/pulls?state=open"):
            return self.open if "page=1" in path else []
        if path.startswith("/pulls?state=closed"):
            return self.closed if "page=1" in path else []
        if path.startswith("/issues?state=open"):
            return []
        if path == "/commits/main":
            return {"sha": "m" * 40}
        raise AssertionError(f"unexpected GET {path}")


FRIDAY = date(2026, 10, 23)
ASKED: list[tuple[str | None, str, str]] = []


def PASS(previous: str | None, sha: str, version: str) -> Result:
    ASKED.append((previous, sha, version))
    if previous is None:
        return Result(False, True, "No earlier tag.")
    return Result(True, True, "Every space recovered.", ["0.1.0 seeded me"])


def _prepare(gh: FakeGitHub, today: date, *, dry_run: bool = False, upgrade: Any = PASS) -> str:
    return prepare(Release(gh), today, force=False, dry_run=dry_run, upgrade=upgrade)


def FAIL(previous: str | None, sha: str, version: str) -> Result:
    return Result(True, False, "0.2.0 lost in me: 3 of 9 events", detail="server log")


def _files() -> dict[tuple[str, str], str]:
    return {
        ("pyproject.toml", "c" * 40): PYPROJECT,
        ("uv.lock", "c" * 40): LOCK,
    }


def test_prepare_opens_the_first_release_pr_on_the_newest_proved_commit() -> None:
    off: list[dict[str, Any]] = [
        {"name": "soak", "steps": [{"name": "The soak is off", "conclusion": "success"}]}
    ]
    gh = FakeGitHub(runs=[("d" * 40, off), ("c" * 40, PROOF)], files=_files())
    assert "#900 releases ppma-v0.1.0" in _prepare(gh, FRIDAY)
    paths = [(m, p) for m, p, _ in gh.writes]
    assert ("POST", "/git/refs") in paths
    blobs = [body["content"] for m, p, body in gh.writes if p == "/git/blobs"]
    assert 'version = "0.1.0"' in blobs[0]
    assert lock_version(blobs[1]) == "0.1.0"
    assert "## 0.1.0 — 2026-10-23\nThe first stable release" in blobs[2]
    commit = next(body for _, p, body in gh.writes if p == "/git/commits")
    assert commit["parents"] == ["c" * 40]
    ref = next(body for _, p, body in gh.writes if p == "/git/refs")
    assert ref == {"ref": "refs/heads/release-pr/ppma-v0.1.0", "sha": "new-commits"}
    pull = next(body for _, p, body in gh.writes if p == "/pulls")
    assert pull["title"] == "chore(release): ppma-v0.1.0"
    assert "Part of #527" in pull["body"]
    assert "run/1" in pull["body"]
    assert "Upgrade test: skipped. No earlier tag." in pull["body"]


def test_prepare_does_nothing_when_nothing_is_owed_or_a_person_said_ready() -> None:
    done = {**_files(), ("CHANGELOG.md", "main"): "## 0.1.0 — 2026-10-23\n"}
    gh = FakeGitHub(runs=[("c" * 40, PROOF)], files=done)
    assert "nothing owed" in _prepare(gh, date(2026, 10, 30))
    ready = {"number": 5, "labels": [{"name": LABEL}], "head": {"ref": "release-pr/x"}}
    gh = FakeGitHub(runs=[("c" * 40, PROOF)], files=_files(), pulls=[ready])
    assert "left as it is" in _prepare(gh, FRIDAY)
    assert gh.writes == []


def test_prepare_leaves_a_release_pr_already_on_the_candidate() -> None:
    open_pull = {
        "number": 5,
        "labels": [],
        "head": {"ref": "release-pr/ppma-v0.1.0", "sha": "h" * 40},
    }
    gh = FakeGitHub(
        runs=[("c" * 40, PROOF)], files=_files(), pulls=[open_pull], parents={"h" * 40: ["c" * 40]}
    )
    assert "already on" in _prepare(gh, FRIDAY)
    assert gh.writes == []


def test_prepare_opens_an_issue_with_no_proved_candidate() -> None:
    gh = FakeGitHub(runs=[], files=_files())
    assert "no proved candidate; opened" in _prepare(gh, FRIDAY)
    assert [(m, p) for m, p, _ in gh.writes] == [("POST", "/issues")]


def test_publish_tags_the_merged_release_prs_head() -> None:
    main_files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.0"),
        ("uv.lock", "main"): set_lock_version(LOCK, "0.1.0"),
        ("CHANGELOG.md", "main"): add_section(None, "0.1.0", FRIDAY, "- a (#1)\n"),
        ("pyproject.toml", "h" * 40): set_version(PYPROJECT, "0.1.0"),
        ("uv.lock", "h" * 40): set_lock_version(LOCK, "0.1.0"),
        ("CHANGELOG.md", "h" * 40): add_section(None, "0.1.0", FRIDAY, "- a (#1)\n"),
    }
    merged = {"merged_at": "t", "head": {"sha": "h" * 40}}
    gh = FakeGitHub(files=main_files, closed=[merged])
    assert "released ppma-v0.1.0" in publish(Release(gh), dry_run=False)
    assert gh.writes == [
        (
            "POST",
            "/releases",
            {
                "tag_name": "ppma-v0.1.0",
                "target_commitish": "h" * 40,
                "name": "ppma-v0.1.0",
                "body": "- a (#1)\n",
            },
        )
    ]


def test_publish_does_nothing_for_a_released_or_unversioned_main() -> None:
    gh = FakeGitHub(files={("pyproject.toml", "main"): PYPROJECT})
    assert "nothing to release" in publish(Release(gh), dry_run=False)
    released = FakeGitHub(
        files={("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.0")},
        tags={"ppma-v0.1.0": "h" * 40},
    )
    assert "nothing to release" in publish(Release(released), dry_run=False)
    assert gh.writes == released.writes == []


def _second() -> FakeGitHub:
    """A release owed on 2026-11-06, with ppma-v0.1.0 tagged and a proved candidate."""
    files = {
        ("pyproject.toml", "c" * 40): set_version(PYPROJECT, "0.1.0"),
        ("uv.lock", "c" * 40): set_lock_version(LOCK, "0.1.0"),
        ("CHANGELOG.md", "main"): "## 0.1.0 — 2026-10-23\n",
    }
    return FakeGitHub(runs=[("c" * 40, PROOF)], files=files, tags={"ppma-v0.1.0": "t" * 40})


def test_prepare_tests_the_upgrade_from_the_newest_tag_and_cites_it() -> None:
    gh = _second()
    ASKED.clear()
    done = _prepare(gh, date(2026, 11, 6))
    assert "#900 releases ppma-v0.2.0" in done
    assert ASKED == [("ppma-v0.1.0", "c" * 40, "0.2.0")]
    pull = next(body for _, p, body in gh.writes if p == "/pulls")
    assert "Upgrade test: **passed**. Every space recovered.\n- 0.1.0 seeded me" in pull["body"]


def test_a_failed_upgrade_test_opens_the_issue_and_no_pr() -> None:
    open_pull = {
        "number": 5,
        "labels": [],
        "head": {"ref": "release-pr/ppma-v0.2.0", "sha": "h" * 40},
    }
    gh = _second()
    gh.open = [open_pull]
    gh.parents = {"h" * 40: ["o" * 40]}
    done = _prepare(gh, date(2026, 11, 6), upgrade=FAIL)
    assert "failed the upgrade test from ppma-v0.1.0" in done
    assert [(m, p) for m, p, _ in gh.writes] == [("POST", "/issues")]
    issue = gh.writes[0][2]
    assert issue["title"] == "Stable release owed: the candidate failed the upgrade test"
    assert "lost in me" in issue["body"]
    assert "server log" in issue["body"]


def test_a_dry_run_runs_no_upgrade_test() -> None:
    ASKED.clear()
    done = _prepare(_second(), date(2026, 11, 6), dry_run=True)
    assert "would test the upgrade from ppma-v0.1.0" in done
    assert ASKED == []


def test_lock_version_updates_only_ppma_and_rejects_ambiguous_lockfiles() -> None:
    bumped = set_lock_version(LOCK, "0.1.0")
    assert lock_version(bumped) == "0.1.0"
    assert 'name = "other"\nversion = "3.0.0"' in bumped
    with pytest.raises(ValueError, match="exactly one"):
        set_lock_version('[[package]]\nname = "other"\nversion = "3.0.0"\n', "0.1.0")
    with pytest.raises(ValueError, match="exactly one"):
        set_lock_version(LOCK + LOCK, "0.1.0")


def test_prepare_rejects_a_candidate_without_a_lockfile() -> None:
    gh = FakeGitHub(
        runs=[("c" * 40, PROOF)],
        files={("pyproject.toml", "c" * 40): PYPROJECT},
    )
    with pytest.raises(ValueError, match="no uv.lock"):
        _prepare(gh, FRIDAY)
    assert gh.writes == []


def test_publish_does_not_release_without_a_merged_release_pr() -> None:
    version = "0.1.0"
    files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, version),
        ("uv.lock", "main"): set_lock_version(LOCK, version),
        ("CHANGELOG.md", "main"): add_section(None, version, FRIDAY, "- a (#1)\n"),
    }
    gh = FakeGitHub(files=files)
    assert "no merged release PR; not tagging" in publish(Release(gh), dry_run=False)
    assert gh.writes == []


def test_publish_refuses_diverged_release_pr_head(monkeypatch: pytest.MonkeyPatch) -> None:
    version = "0.1.0"
    files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, version),
        ("uv.lock", "main"): set_lock_version(LOCK, version),
        ("CHANGELOG.md", "main"): add_section(None, version, FRIDAY, "- a (#1)\n"),
        ("pyproject.toml", "h" * 40): set_version(PYPROJECT, version),
        ("uv.lock", "h" * 40): set_lock_version(LOCK, version),
        ("CHANGELOG.md", "h" * 40): add_section(None, version, FRIDAY, "- a (#1)\n"),
    }
    gh = FakeGitHub(files=files, closed=[{"merged_at": "t", "head": {"sha": "h" * 40}}])
    old = gh.call

    def changed(method: str, path: str, body: Any = None) -> Any:
        if path.startswith("/compare/"):
            return {"status": "diverged", "behind_by": 1}
        return old(method, path, body)

    monkeypatch.setattr(gh, "call", changed)
    with pytest.raises(ValueError, match="not an ancestor"):
        publish(Release(gh), dry_run=False)
    assert gh.writes == []


def test_publish_refuses_an_inconsistent_lockfile() -> None:
    version = "0.1.0"
    files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, version),
        ("uv.lock", "main"): LOCK,
        ("CHANGELOG.md", "main"): add_section(None, version, FRIDAY, "- a (#1)\n"),
    }
    gh = FakeGitHub(files=files)
    with pytest.raises(ValueError, match="disagrees"):
        publish(Release(gh), dry_run=False)
    assert gh.writes == []
