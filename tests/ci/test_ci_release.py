"""Stable releases (scripts/ci_release.py, ADR-0021 Amendment 4, #527)."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import urllib.error
from datetime import date
from email.message import Message
from typing import Any

import pytest

from scripts import ci_cadence, ci_checkpoint
from scripts.ci_cadence import CANDIDATE_PINS
from scripts.ci_gate import LABEL, GitHub
from scripts.ci_release import (
    Release,
    add_section,
    build_range,
    first_parent_count,
    last_release_date,
    next_version,
    nightlies_in,
    notes,
    owed,
    prepare,
    project_version,
    proved,
    publish,
    pull_titles,
    release_day,
    release_head,
    section_body,
    set_lock_version,
    set_version,
    stable,
)
from scripts.ci_upgrade import Result

PYPROJECT = '[project]\nname = "ppma"\nversion = "0.0.0"\n\n[tool.x]\nversion = "9.9.9"\n'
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
    # A forced run on a day that already has its release owes nothing (#532 review F1).
    assert owed(date(2026, 10, 26), late, force=True) is None


def test_versions_bump_the_minor_of_the_newest_stable_tag() -> None:
    assert next_version([], "0.0.0") == "0.1.0"
    assert next_version(["ppma-v0.1.0", "ppma-v0.3.0", "ppma-vjunk"], "0.0.0") == "0.4.0"
    # A nightly tag X.Y.Z (Z > 0) is no stable version (ADR-0021 Amendment 14).
    assert next_version(["ppma-v0.1.0", "ppma-v0.1.7"], "0.0.0") == "0.2.0"
    assert stable(["ppma-v0.1.0", "ppma-v0.1.7", "ppma-v0.2.0", "contracts-v0.4.0"]) == [
        (0, 1, 0),
        (0, 2, 0),
    ]


def test_only_the_project_version_is_set() -> None:
    bumped = set_version(PYPROJECT, "0.1.0")
    assert project_version(bumped) == "0.1.0"
    assert 'version = "9.9.9"' in bumped


def test_the_version_is_read_only_inside_the_project_table() -> None:
    # #532 review F2: a later table's version is never taken for the project's.
    dynamic = '[project]\nname = "ppma"\ndynamic = ["version"]\n\n[tool.x]\nversion = "9.9.9"\n'
    with pytest.raises(ValueError, match="has no version"):
        project_version(dynamic)
    with pytest.raises(ValueError, match="has no version"):
        set_version(dynamic, "0.1.0")


LOCK = (
    'version = 1\n\n[[package]]\nname = "pkg"\nversion = "1.0.0"\n\n'
    '[[package]]\nname = "ppma"\nversion = "0.0.0"\nsource = { editable = "." }\n'
    'dependencies = [\n    { name = "pkg" },\n]\n\n[[package]]\nname = "ppma-contracts"\n'
    'version = "0.6.0"\n'
)


def test_the_lock_records_the_release_version() -> None:
    # #528 review: uv records the root's version, so `uv lock --check` refuses a bump without it.
    bumped = set_lock_version(LOCK, "0.1.0")
    assert '[[package]]\nname = "ppma"\nversion = "0.1.0"\n' in bumped
    assert 'name = "pkg"\nversion = "1.0.0"' in bumped
    assert 'name = "ppma-contracts"\nversion = "0.6.0"' in bumped
    with pytest.raises(ValueError, match="has no version"):
        set_lock_version('[[package]]\nname = "pkg"\nversion = "1.0.0"\n', "0.1.0")


def test_the_notes_name_the_build_range_they_cover() -> None:
    """ADR-0021 Amendment 14: the nightlies since the previous X.Y.0 tag, else its dev builds."""
    assert build_range((0, 1, 0), 9, [(0, 1, 1), (0, 1, 5), (0, 1, 3)]) == (
        "Covers the nightly builds `0.1.1` → `0.1.5`."
    )
    assert build_range((0, 1, 0), 9, [(0, 1, 1)]) == "Covers the nightly build `0.1.1`."
    assert build_range((0, 1, 0), 9, [(0, 1, 1), (0, 1, 2)], tagged=False) == (
        "Covers the nightly builds `0.1.1` → `0.1.2`, then dev builds of `0.1.3`."
    )
    assert build_range((0, 1, 0), 137) == (
        "Covers the builds `0.1.1.dev1` → `0.1.1.dev137` (no nightly was tagged since `0.1.0`)."
    )
    assert build_range(None, 0) == "Covers the builds `0.0.1.dev*` up to this commit."
    body = section_body(
        [(5, "feat: x")], first=False, builds=build_range((0, 2, 0), 3, [(0, 2, 1)])
    )
    assert body == "- feat: x (#5)\n\nCovers the nightly build `0.2.1`.\n"
    assert section_body([], first=False) == "No PRs merged since the last release.\n"


def test_the_notes_count_only_nightlies_since_the_stable_tag_in_the_candidate() -> None:
    tags = {
        "ppma-v0.1.0": "s0",
        "ppma-v0.1.1": "n1",
        "ppma-v0.1.2": "n2",
        "ppma-v0.1.3": "off",  # not in the candidate's history
        "ppma-v0.0.4": "n1",  # below the stable tag
    }
    assert nightlies_in(tags, (0, 1, 0), {"n1", "n2", "c"}) == [(0, 1, 1), (0, 1, 2)]
    assert nightlies_in(tags, None, {"n1"}) == []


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


def test_pull_titles_leave_out_the_previous_release_pr() -> None:
    # #532 review F3: the tag is on the release PR's head, so its merge is still compared.
    commits: list[dict[str, Any]] = [
        {
            "commit": {
                "message": "Merge pull request #40 from o/release-pr/ppma-v0.1.0\n\n"
                "chore(release): ppma-v0.1.0"
            }
        },
        {"commit": {"message": "chore(release): ppma-v0.1.0 (#41)"}, "parents": [{}]},
        {"commit": {"message": "Merge pull request #42 from o/b\n\nfeat: y"}},
    ]
    assert pull_titles(commits) == [(42, "feat: y")]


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


def test_a_proof_reads_every_attempt_of_the_run() -> None:
    """#1316: "Re-run failed jobs" re-runs only what failed, so with ``?filter=all`` the proof
    steps sit in an older attempt and each job counts from the newest attempt that ran it."""
    first = [{**job, "run_attempt": 1} for job in PROOF]
    tag_alone = [{"name": "tag", "run_attempt": 2, "conclusion": "success", "steps": []}]
    assert proved(first + tag_alone)
    rerun = [
        {
            "name": "soak",
            "run_attempt": 2,
            "steps": [{"name": "Soak night (make soak)", "conclusion": "failure"}],
        }
    ]
    assert not proved(first + rerun)  # a later failure is not masked by the earlier success


def _tag_sha(name: str) -> str:
    """A stable 40-hex object SHA for a fake annotated tag."""
    return hashlib.sha1(name.encode()).hexdigest()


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
        frozen: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.runs = runs or []
        self.tag_refs = tags or {}
        self.contents = files or {}
        self.open = pulls or []
        self.closed = closed or []
        self.parents = parents or {}
        self.frozen = frozen or {}
        self.compare_status = "ahead"
        self.compared: list[dict[str, Any]] = [
            {"sha": "c" * 40, "commit": {"message": "feat: x (#7)"}, "parents": [{}]}
        ]
        self.writes: list[tuple[str, str, Any]] = []
        self.truncate: int | None = None

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        items = super().pages(path, key=key, limit=limit)
        if self.truncate is not None and path.startswith("/compare/"):
            return items[: self.truncate]
        return items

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
            prefix = path.removeprefix("/git/matching-refs/tags/")
            refs = [
                {"ref": f"refs/tags/{t}", "object": {"sha": s}}
                for t, s in self.tag_refs.items()
                if t.startswith(prefix)
            ]
            refs += [
                {"ref": f"refs/tags/{name}", "object": {"sha": _tag_sha(name)}}
                for name in self.frozen
                if name.startswith(prefix)
            ]
            return refs
        if path.startswith("/git/ref/tags/"):
            name = path.removeprefix("/git/ref/tags/")
            if name not in self.frozen:
                raise urllib.error.HTTPError(path, 404, "missing", Message(), io.BytesIO(b""))
            return {"ref": f"refs/tags/{name}", "object": {"type": "tag", "sha": _tag_sha(name)}}
        if path.startswith("/git/tags/"):
            object_sha = path.removeprefix("/git/tags/")
            name = next(n for n in self.frozen if _tag_sha(n) == object_sha)
            sha, message = self.frozen[name]
            return {"tag": name, "object": {"type": "commit", "sha": sha}, "message": message}
        if path.startswith("/actions/workflows/nightly.yml/runs"):
            asked = re.search(r"[?&]head_sha=([0-9a-f]+)", path)
            found = [
                (i, run)
                for i, run in enumerate(self.runs)
                if asked is None or run[0] == asked.group(1)
            ]
            return {
                "workflow_runs": [
                    {"id": i, "head_sha": sha, "html_url": f"run/{i}", "created_at": "t"}
                    for i, (sha, _) in found
                ]
            }
        if path.startswith("/actions/runs/"):
            return {"jobs": self.runs[int(path.split("/")[3])][1]}
        if path.startswith("/compare/"):
            if "page=" not in path:
                return {
                    "status": self.compare_status,
                    "ahead_by": len(self.compared),
                    "commits": self.compared[:1],
                }
            page = int(path.rsplit("page=", 1)[1])
            return {
                "status": self.compare_status,
                "ahead_by": len(self.compared),
                "commits": self.compared[(page - 1) * 100 : page * 100],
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
TUESDAY = "2026-10-20"  # the freeze the first release names
NEXT_TUESDAY = "2026-10-27"  # the freeze the 2026-11-06 release names
OURS = {"full_name": "o/r"}
ASKED: list[tuple[str | None, str, str]] = []
PINS = {pin: hashlib.sha256(pin.encode()).hexdigest() for pin in CANDIDATE_PINS}


def _frozen(sha: str = "c" * 40, day: str = TUESDAY) -> dict[str, tuple[str, str]]:
    """A frozen candidate tag: the annotated message is the canonical manifest (#1284)."""
    message = ci_cadence.candidate_manifest(sha=sha, cutoff_at=f"{day}T00:00:00+00:00", pins=PINS)
    return {f"biweekly-candidate-{day}": (sha, (message or "") + "\n")}


def _row(frozen: Any, **over: Any) -> dict[str, Any]:
    return {
        "id": "matrix-1",
        "sha": frozen.sha,
        "manifest_sha256": frozen.digest,
        "verified": True,
        "artifact_sha256": "a" * 64,
        "result": "PASS",
        "native_gui_required": False,
        **over,
    }


def _signoff(frozen: Any, **over: Any) -> dict[str, Any]:
    return {
        "verified": True,
        "sha": frozen.sha,
        "manifest_sha256": frozen.digest,
        "result": "PASS",
        **over,
    }


def FULL(
    frozen: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """The matrix and manual sign-off that authenticate ``frozen`` (#1288's reader, faked)."""
    return [_row(frozen)], _signoff(frozen), [], []


def MANIFEST(gh: Any, **asked: Any) -> dict[str, Any]:
    """A checkpoint manifest publication that succeeded (#2100's publisher, faked)."""
    ref = asked["frozen"].ref
    return {"asset": f"{ref}.json", "manifest_sha256": "a" * 64, "verdict": "VERIFIED"}


def VERIFIED(gh: Any, *, tag: str) -> Any:
    """The checkpoint verifier's answer for a published, in-window manifest."""
    return ci_checkpoint.Verdict("VERIFIED", "manifest, tree digests and window hold", tag)


def NOTHING(frozen: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """What #1288's reader returns today: no matrix row and no sign-off."""
    return [], None


def PASS(previous: str | None, sha: str, version: str) -> Result:
    ASKED.append((previous, sha, version))
    if previous is None:
        return Result(False, True, "No earlier tag.")
    return Result(True, True, "Every space recovered.", ["0.1.0 seeded me"])


def _prepare(
    gh: FakeGitHub,
    today: date,
    *,
    dry_run: bool = False,
    upgrade: Any = PASS,
    evidence: Any = FULL,
    checkpoint: Any = MANIFEST,
) -> str:
    return prepare(
        Release(gh),
        today,
        force=False,
        dry_run=dry_run,
        upgrade=upgrade,
        evidence=evidence,
        checkpoint=checkpoint,
    )


def FAIL(previous: str | None, sha: str, version: str) -> Result:
    return Result(True, False, "0.2.0 lost in me: 3 of 9 events", detail="server log")


def _files() -> dict[tuple[str, str], str]:
    return {("pyproject.toml", "c" * 40): PYPROJECT}


def _first(
    *,
    files: dict[tuple[str, str], str] | None = None,
    runs: list[tuple[str, list[dict[str, Any]]]] | None = None,
    **over: Any,
) -> FakeGitHub:
    """A release owed on 2026-10-23, before the first tag, on the Tuesday's frozen candidate."""
    return FakeGitHub(
        runs=[("c" * 40, PROOF)] if runs is None else runs,
        files=_files() if files is None else files,
        frozen=_frozen(),
        **over,
    )


def test_prepare_opens_the_first_release_pr_on_the_frozen_candidate() -> None:
    """#1284: the freeze decides, not the newest green Nightly (``d`` is proved and newer)."""
    gh = _first(runs=[("d" * 40, PROOF), ("c" * 40, PROOF)])
    assert "#900 releases ppma-v0.1.0" in _prepare(gh, FRIDAY)
    paths = [(m, p) for m, p, _ in gh.writes]
    assert ("POST", "/git/refs") in paths
    blobs = [body["content"] for m, p, body in gh.writes if p == "/git/blobs"]
    assert 'version = "0.1.0"' in blobs[0]
    assert "## 0.1.0 — 2026-10-23\nThe first stable release" in blobs[1]
    assert "Covers the builds `0.0.1.dev*` up to this commit." in blobs[1]
    commit = next(body for _, p, body in gh.writes if p == "/git/commits")
    assert commit["parents"] == ["c" * 40]
    ref = next(body for _, p, body in gh.writes if p == "/git/refs")
    assert ref == {"ref": "refs/heads/release-pr/ppma-v0.1.0", "sha": "new-commits"}
    pull = next(body for _, p, body in gh.writes if p == "/pulls")
    assert pull["title"] == "chore(release): ppma-v0.1.0"
    assert "Part of #527" in pull["body"]
    assert "Tuesday's freeze `biweekly-candidate-2026-10-20`" in pull["body"]
    assert "run/1" in pull["body"]
    assert "Upgrade test: skipped. No earlier tag." in pull["body"]


def test_prepare_does_nothing_when_nothing_is_owed_or_a_person_said_ready() -> None:
    done = {**_files(), ("CHANGELOG.md", "main"): "## 0.1.0 — 2026-10-23\n"}
    gh = FakeGitHub(runs=[("c" * 40, PROOF)], files=done)
    assert "nothing owed" in _prepare(gh, date(2026, 10, 30))
    head = {"ref": "release-pr/x", "repo": OURS}
    ready = {"number": 5, "labels": [{"name": LABEL}], "head": head}
    gh = FakeGitHub(runs=[("c" * 40, PROOF)], files=_files(), pulls=[ready])
    assert "left as it is" in _prepare(gh, FRIDAY)
    assert gh.writes == []


def test_prepare_leaves_a_release_pr_already_on_the_candidate() -> None:
    open_pull = {
        "number": 5,
        "labels": [],
        "head": {"ref": "release-pr/ppma-v0.1.0", "sha": "h" * 40, "repo": OURS},
    }
    gh = _first(pulls=[open_pull], parents={"h" * 40: ["c" * 40]})
    assert "already on" in _prepare(gh, FRIDAY)
    assert gh.writes == []


def test_a_forks_release_named_branch_is_not_the_release_pr() -> None:
    # #532 review: only this repository's release-pr/ branch is the bot's PR.
    fork = {
        "number": 6,
        "labels": [],
        "head": {"ref": "release-pr/ppma-v0.1.0", "sha": "h" * 40, "repo": {"full_name": "x/r"}},
    }
    gh = _first(pulls=[fork], parents={"h" * 40: ["c" * 40]})
    assert Release(gh).open_release_pull() is None
    assert "#900 releases ppma-v0.1.0" in _prepare(gh, FRIDAY)
    assert ("PATCH", "/pulls/6") not in [(m, p) for m, p, _ in gh.writes]


def test_the_release_commit_bumps_the_lock_too() -> None:
    gh = _first(files={**_files(), ("uv.lock", "c" * 40): LOCK})
    _prepare(gh, FRIDAY)
    tree = next(body for _, p, body in gh.writes if p == "/git/trees")
    paths = [entry["path"] for entry in tree["tree"]]
    assert paths == ["pyproject.toml", "CHANGELOG.md", "uv.lock"]
    blobs = [body["content"] for _, p, body in gh.writes if p == "/git/blobs"]
    assert 'name = "ppma"\nversion = "0.1.0"' in blobs[2]


def test_release_notes_page_past_250_commits() -> None:
    # #532 review: an unpaged comparison stops at 250 commits.
    gh = _second()
    gh.compared = [
        {"commit": {"message": f"feat: n{i} (#{i})"}, "parents": [{}]} for i in range(1, 301)
    ]
    gh.compared[-1]["sha"] = "c" * 40
    assert len(Release(gh).commits_since("t" * 40, "c" * 40) or []) == 300


def test_a_truncated_comparison_opens_the_owed_issue_instead_of_a_short_range() -> None:
    """#1269 F2: a capped commit list must not become a short ``devN`` in the notes."""
    gh = _second()
    gh.compared = [
        {"sha": "a" * 40, "commit": {"message": "feat: a"}, "parents": [{"sha": "t" * 40}]},
        {"sha": "c" * 40, "commit": {"message": "feat: c"}, "parents": [{"sha": "a" * 40}]},
    ]
    gh.truncate = 1
    done = _prepare(gh, date(2026, 11, 6))
    assert "comparison from ppma-v0.1.0 incomplete" in done
    issue = next(body for method, path, body in gh.writes if (method, path) == ("POST", "/issues"))
    assert issue["title"] == "Stable release owed: the compare was truncated"
    assert "was incomplete" in issue["body"]
    assert "cannot be trusted" in issue["body"]
    assert not any(path == "/pulls" for _, path, _ in gh.writes)


def test_a_comparison_without_its_head_opens_the_owed_issue_instead_of_a_range() -> None:
    """#1339: a full-length list that leaves out the candidate would count ``dev0``."""
    gh = _second()
    gh.compared = [
        {"sha": "a" * 40, "commit": {"message": "feat: a"}, "parents": [{"sha": "t" * 40}]},
        {"sha": "b" * 40, "commit": {"message": "feat: b"}, "parents": [{"sha": "a" * 40}]},
    ]
    done = _prepare(gh, date(2026, 11, 6))
    assert "comparison from ppma-v0.1.0 incomplete" in done
    issue = next(body for method, path, body in gh.writes if (method, path) == ("POST", "/issues"))
    assert "does not list its head" in issue["body"]
    assert not any(path == "/pulls" for _, path, _ in gh.writes)


def test_a_candidate_behind_the_tag_opens_the_owed_issue() -> None:
    # #532 review: every nightly since the release failed; the release is still owed.
    gh = _second()
    gh.compare_status = "behind"
    assert "adds nothing to ppma-v0.1.0; opened the issue" in _prepare(gh, date(2026, 11, 6))
    assert [(m, p) for m, p, _ in gh.writes] == [("POST", "/issues")]
    assert "adds nothing to `ppma-v0.1.0`" in gh.writes[0][2]["body"]


def test_prepare_opens_no_pr_when_the_manifest_cannot_be_published() -> None:
    """#2100: a candidate whose evidence cannot outlive its artifacts is not released."""
    gh = _second()

    def broken(api: Any, **asked: Any) -> dict[str, Any]:
        raise ValueError("the Nightly run 500 recorded no authenticated environment")

    done = _prepare(gh, date(2026, 11, 6), checkpoint=broken)
    assert "checkpoint manifest failed" in done
    issue = next(body for method, path, body in gh.writes if (method, path) == ("POST", "/issues"))
    assert issue["title"] == "Stable release owed: the candidate has no durable checkpoint manifest"
    assert "recorded no authenticated environment" in issue["body"]
    assert not any(path == "/pulls" for _, path, _ in gh.writes)


def test_the_release_pr_names_the_candidates_durable_manifest() -> None:
    """#2100: the PR says where the candidate's evidence can be re-verified months later."""
    gh = _second()
    _prepare(gh, date(2026, 11, 6))
    body = next(body for _, path, body in gh.writes if path == "/pulls")
    assert "biweekly-candidate-2026-10-27.json" in body["body"]
    assert "a" * 64 in body["body"]
    assert "python -m scripts.ci_checkpoint verify" in body["body"]


def test_publish_refuses_a_tag_whose_checkpoint_does_not_verify() -> None:
    """#2100: an expired, missing or unauthenticated checkpoint blocks the stable tag."""
    files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.0"),
        ("CHANGELOG.md", "main"): add_section(None, "0.1.0", FRIDAY, "- a (#1)\n"),
    }
    gh = FakeGitHub(
        files=files,
        closed=[{"merged_at": "t", "head": {"sha": "h" * 40}}],
        parents={"h" * 40: ["c" * 40]},
        frozen=_frozen(),
    )

    def expired(api: Any, *, tag: str) -> Any:
        return ci_checkpoint.Verdict("BLOCKED", "checkpoint evidence expired", tag, "biweekly")

    with pytest.raises(ValueError, match="checkpoint BLOCKED: checkpoint evidence expired"):
        publish(Release(gh), dry_run=False, evidence=FULL, checkpoint=expired)
    assert not any(path == "/releases" for _, path, _ in gh.writes)


def test_prepare_opens_an_issue_with_no_frozen_candidate() -> None:
    """#1284: no Tuesday freeze, no release -- the newest green Nightly is not a candidate."""
    gh = FakeGitHub(runs=[("c" * 40, PROOF)], files=_files())
    assert "no frozen candidate for this cycle; opened" in _prepare(gh, FRIDAY)
    assert [(m, p) for m, p, _ in gh.writes] == [("POST", "/issues")]
    issue = gh.writes[0][2]
    assert issue["title"] == "Stable release owed: no frozen candidate"
    assert "`biweekly-candidate-YYYY-MM-DD` tag froze a candidate" in issue["body"]


def test_prepare_opens_an_issue_when_the_frozen_candidate_has_no_proved_nightly() -> None:
    gh = _first(runs=[])
    assert "has no proved Nightly; opened" in _prepare(gh, FRIDAY)
    assert [(m, p) for m, p, _ in gh.writes] == [("POST", "/issues")]
    assert gh.writes[0][2]["title"] == (
        "Stable release owed: the frozen candidate has no proved Nightly"
    )


def test_prepare_reports_blocked_when_the_matrix_is_missing() -> None:
    """#1284/#1288: no matrix and no sign-off means no release PR and no tag."""
    gh = _first()
    assert "BLOCKED: mandatory matrix missing or invalid" in _prepare(gh, FRIDAY, evidence=NOTHING)
    assert [(m, p) for m, p, _ in gh.writes] == [("POST", "/issues")]
    issue = gh.writes[0][2]
    assert issue["title"] == "Stable release owed: release evidence BLOCKED"
    assert "`biweekly-candidate-2026-10-20` froze" in issue["body"]
    assert "No release PR is opened and nothing is tagged" in issue["body"]


def test_prepare_reports_stale_when_the_matrix_belongs_to_another_candidate() -> None:
    other = type("F", (), {"sha": "e" * 40, "digest": "f" * 64})()

    def stale(frozen: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        return [_row(frozen, sha=other.sha)], _signoff(frozen)

    gh = _first()
    assert "STALE: matrix evidence belongs to another candidate" in _prepare(
        gh, FRIDAY, evidence=stale
    )
    assert gh.writes[0][2]["title"] == "Stable release owed: release evidence STALE"
    assert not any(path in ("/pulls", "/git/refs") for _, path, _ in gh.writes)


def test_prepare_reports_failed_when_a_matrix_row_failed() -> None:
    def failed(frozen: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        return [_row(frozen, result="FAIL")], _signoff(frozen)

    gh = _first()
    assert "FAIL: mandatory matrix row failed" in _prepare(gh, FRIDAY, evidence=failed)
    assert gh.writes[0][2]["title"] == "Stable release owed: release evidence FAIL"


def test_prepare_reports_an_unauthenticated_signoff() -> None:
    def unsigned(frozen: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        return [_row(frozen)], {**_signoff(frozen), "verified": False}

    gh = _first()
    assert "BLOCKED: authenticated manual sign-off missing" in _prepare(
        gh, FRIDAY, evidence=unsigned
    )
    assert gh.writes[0][2]["title"] == "Stable release owed: release evidence BLOCKED"


def test_prepare_reports_a_signoff_that_is_not_the_candidates() -> None:
    def elsewhere(frozen: Any) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        return [_row(frozen)], {**_signoff(frozen), "sha": "e" * 40}

    gh = _first()
    assert "STALE: manual sign-off is for another candidate" in _prepare(
        gh, FRIDAY, evidence=elsewhere
    )


def test_prepare_refuses_a_freeze_from_an_earlier_cycle() -> None:
    """A freeze older than the last release cannot be released again."""
    done = {**_files(), ("CHANGELOG.md", "main"): "## 0.1.0 — 2026-10-23\n"}
    gh = FakeGitHub(
        runs=[("c" * 40, PROOF)], files=done, frozen=_frozen(), tags={"ppma-v0.1.0": "t" * 40}
    )
    assert "no frozen candidate for this cycle" in _prepare(gh, date(2026, 11, 6))
    issue = gh.writes[0][2]
    assert "was frozen on or before `2026-10-23`" in issue["body"]
    assert not any(path == "/pulls" for _, path, _ in gh.writes)


def test_prepare_refuses_a_future_cycle_freeze_for_an_overdue_release() -> None:
    """#1284 F3: a skipped Friday cannot borrow the next cycle's Tuesday freeze."""
    gh = _second()
    gh.frozen = _frozen(day="2026-11-17")
    result = _prepare(gh, date(2026, 11, 19))
    assert "no frozen candidate for this cycle" in result
    assert [(method, path) for method, path, _ in gh.writes] == [("POST", "/issues")]
    assert "after the owed release day" in gh.writes[0][2]["body"]


def test_prepare_refuses_a_candidate_tag_whose_manifest_is_not_canonical() -> None:
    """Only the exact canonical bytes are a freeze; a hand-written tag is unknown provenance."""
    gh = FakeGitHub(
        runs=[("c" * 40, PROOF)],
        files=_files(),
        frozen={"biweekly-candidate-2026-10-20": ("c" * 40, '{"sha": "c"}\n')},
    )
    assert "the frozen candidate is unreadable; opened" in _prepare(gh, FRIDAY)
    issue = gh.writes[0][2]
    assert issue["title"] == "Stable release owed: the frozen candidate is unreadable"
    assert "canonical frozen candidate" in issue["body"]
    assert not any(path == "/pulls" for _, path, _ in gh.writes)


def test_a_dry_run_reads_the_freeze_and_writes_nothing() -> None:
    ASKED.clear()
    gh = _first()
    assert "would test the upgrade" in _prepare(gh, FRIDAY, dry_run=True)
    assert gh.writes == []


def test_publish_tags_the_merged_release_prs_head() -> None:
    main_files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.0"),
        ("CHANGELOG.md", "main"): add_section(None, "0.1.0", FRIDAY, "- a (#1)\n"),
    }
    merged = {"merged_at": "t", "head": {"sha": "h" * 40}}
    gh = FakeGitHub(
        files=main_files, closed=[merged], parents={"h" * 40: ["c" * 40]}, frozen=_frozen()
    )
    said = publish(Release(gh), dry_run=False, evidence=FULL, checkpoint=VERIFIED)
    assert "released ppma-v0.1.0" in said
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


def test_publish_refuses_a_release_pr_that_is_not_a_frozen_candidate_plus_one_commit() -> None:
    """#1284: the tag names the proved candidate; a hand-made release branch is not one."""
    files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.0"),
        ("CHANGELOG.md", "main"): add_section(None, "0.1.0", FRIDAY, "- a (#1)\n"),
    }
    merged = {"merged_at": "t", "head": {"sha": "h" * 40}}

    unfrozen = FakeGitHub(
        files=files, closed=[merged], parents={"h" * 40: ["z" * 40]}, frozen=_frozen()
    )
    with pytest.raises(ValueError, match="not a frozen candidate plus one commit"):
        publish(Release(unfrozen), dry_run=False)
    assert unfrozen.writes == []

    unfrozen_tags = FakeGitHub(files=files, closed=[merged], parents={"h" * 40: ["z" * 40]})
    with pytest.raises(ValueError, match="not a frozen candidate plus one commit"):
        publish(Release(unfrozen_tags), dry_run=False)
    assert unfrozen_tags.writes == []


def test_publish_refuses_a_merge_commit_with_a_frozen_first_parent() -> None:
    """#1284 F2: extra merge parents cannot be tagged as a frozen release."""
    files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.0"),
        ("CHANGELOG.md", "main"): add_section(None, "0.1.0", FRIDAY, "- a (#1)\n"),
    }
    gh = FakeGitHub(
        files=files,
        closed=[{"merged_at": "t", "head": {"sha": "h" * 40}}],
        parents={"h" * 40: ["c" * 40, "z" * 40]},
        frozen=_frozen(),
    )
    with pytest.raises(ValueError, match="not a frozen candidate plus one commit"):
        publish(Release(gh), dry_run=False, evidence=FULL, checkpoint=VERIFIED)
    assert gh.writes == []


def test_publish_refuses_a_frozen_candidate_without_its_release_evidence() -> None:
    """#1284 F1: the tag runs the gate the PR was opened on, not just the shape of the head."""
    files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.0"),
        ("CHANGELOG.md", "main"): add_section(None, "0.1.0", FRIDAY, "- a (#1)\n"),
    }
    gh = FakeGitHub(
        files=files,
        closed=[{"merged_at": "t", "head": {"sha": "h" * 40}}],
        parents={"h" * 40: ["c" * 40]},
        frozen=_frozen(),
    )

    with pytest.raises(ValueError, match="is blocked: release evidence BLOCKED"):
        publish(Release(gh), dry_run=False, evidence=NOTHING)
    assert gh.writes == []


def test_publish_refuses_a_version_with_no_merged_release_pr() -> None:
    """Only a merged release PR authorizes a stable tag; never tag main's head instead."""
    files = {
        ("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.0"),
        ("CHANGELOG.md", "main"): add_section(None, "0.1.0", FRIDAY, "- a (#1)\n"),
    }
    gh = FakeGitHub(files=files)
    with pytest.raises(ValueError, match="no merged release PR"):
        publish(Release(gh), dry_run=False)
    assert gh.writes == []


def test_a_merged_release_pr_without_a_head_sha_is_refused() -> None:
    gh = FakeGitHub(closed=[{"merged_at": "t"}])
    with pytest.raises(ValueError, match="no head SHA"):
        release_head(Release(gh), "ppma-v0.1.0")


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
    """A release owed on 2026-11-06, with ppma-v0.1.0 tagged and a frozen proved candidate."""
    files = {
        ("pyproject.toml", "c" * 40): set_version(PYPROJECT, "0.1.0"),
        ("CHANGELOG.md", "main"): "## 0.1.0 — 2026-10-23\n",
    }
    return FakeGitHub(
        runs=[("c" * 40, PROOF)],
        files=files,
        tags={"ppma-v0.1.0": "t" * 40},
        frozen=_frozen(day=NEXT_TUESDAY),
    )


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
        "head": {"ref": "release-pr/ppma-v0.2.0", "sha": "h" * 40, "repo": OURS},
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


def test_a_release_after_nightlies_upgrades_from_the_stable_tag_and_names_them() -> None:
    """ADR-0021 Amendment 14: nightly tags are no stable version and no upgrade base."""
    gh = _second()
    gh.tag_refs.update({"ppma-v0.1.1": "n" * 40, "ppma-v0.1.2": "c" * 40})
    gh.compared = [
        {"sha": "n" * 40, "commit": {"message": "feat: x (#7)"}, "parents": [{}]},
        {"sha": "c" * 40, "commit": {"message": "fix: y (#8)"}, "parents": [{}]},
    ]
    ASKED.clear()
    assert "#900 releases ppma-v0.2.0" in _prepare(gh, date(2026, 11, 6))
    assert ASKED == [("ppma-v0.1.0", "c" * 40, "0.2.0")]
    pull = next(body for _, p, body in gh.writes if p == "/pulls")
    assert "Covers the nightly builds `0.1.1` → `0.1.2`." in pull["body"]


def test_the_dev_build_range_counts_merges_into_main_not_pr_commits() -> None:
    """#1337: the notes' devN is the build rule's, one per merge into ``main``."""
    gh = _second()
    gh.compared = [
        {"sha": "p" * 40, "commit": {"message": "wip"}, "parents": [{"sha": "t" * 40}]},
        {"sha": "q" * 40, "commit": {"message": "wip 2"}, "parents": [{"sha": "p" * 40}]},
        {
            "sha": "c" * 40,
            "commit": {"message": "Merge pull request #7"},
            "parents": [{"sha": "t" * 40}, {"sha": "q" * 40}],
        },
    ]
    _prepare(gh, date(2026, 11, 6))
    pull = next(body for _, p, body in gh.writes if p == "/pulls")
    assert "`0.1.1.dev1` → `0.1.1.dev1` (no nightly" in pull["body"]


def test_the_release_count_is_the_build_rules_count() -> None:
    from ppma.common import version

    merge = {"sha": "m", "parents": [{"sha": "b"}, {"sha": "x"}]}
    commits = [{"sha": "x", "parents": [{"sha": "t"}]}, {"sha": "b", "parents": [{}]}, merge]
    for head in ("m", "b", "x", "nowhere"):
        assert first_parent_count(commits, head) == version.first_parent_count(commits, head)
    assert first_parent_count(commits, "m") == 2


def test_publish_refuses_a_nightly_version_as_stable() -> None:
    gh = FakeGitHub(
        files={("pyproject.toml", "main"): set_version(PYPROJECT, "0.1.3")},
        tags={"ppma-v0.1.0": "h" * 40},
    )
    with pytest.raises(ValueError, match=r"stable means X\.Y\.0"):
        publish(Release(gh), dry_run=False)
    assert gh.writes == []
