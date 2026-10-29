"""Stable release backports (scripts/ci_backport.py, ADR-0021 Amendment 4 point 5, #527)."""

from __future__ import annotations

import base64
import io
import re
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from scripts.ci_backport import (
    _CONFLICT,
    Backport,
    backport_branch,
    line_of,
    merge_file,
    merge_regions,
    newest_on_line,
    next_patch,
    prepare,
    publish,
    publish_all,
    release_branch,
)
from scripts.ci_gate import GitHub
from scripts.ci_upgrade import Result

PYPROJECT = '[project]\nname = "ppma"\nversion = "1.2.0"\n'
CHANGELOG = "## 1.2.0 — 2026-10-09\n- the first stable release\n"
ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
WORKFLOW = ROOT / ".github" / "workflows" / "release-backport.yml"


# ---------------------------------------------------------------- pure decisions


def test_the_smallest_label_decides_the_line() -> None:
    # Numeric, not lexicographic: 1.2 sorts below 1.10, so a second label never wins by list order.
    assert line_of({"backport-1.10", "backport-1.2"}) == "1.2"
    assert line_of({"bug", "backport-1.3"}) == "1.3"
    assert line_of({"backport-x", "backport-"}) is None
    assert line_of(set()) is None


def test_the_newest_tag_on_the_line_wins_and_other_lines_are_ignored() -> None:
    tags = {
        "ppma-v1.2.0": "a",
        "ppma-v1.2.10": "b",
        "ppma-v1.2.9": "c",
        "ppma-v1.3.0": "d",
        "ppma-v0.9.9": "e",
        "ppma-v1.2": "f",
    }
    assert newest_on_line(tags, "1.2") == ("ppma-v1.2.10", "b")  # numeric, not lexicographic
    assert newest_on_line(tags, "1.3") == ("ppma-v1.3.0", "d")
    assert newest_on_line(tags, "2.0") is None


def test_the_next_patch_follows_the_tag() -> None:
    assert next_patch("ppma-v1.2.0") == "1.2.1"
    assert next_patch("ppma-v1.2.19") == "1.2.20"
    with pytest.raises(ValueError, match=r"not a ppma-vX\.Y\.Z tag"):
        next_patch("1.2.0")


def test_the_branches_are_named_from_the_line() -> None:
    assert release_branch("1.2") == "release/1.2"
    assert backport_branch("1.2", 42) == "backport/1.2/pr-42"


# ---------------------------------------------------------------- the merge


def test_a_change_on_one_side_only_is_taken() -> None:
    base = ["one\n", "two\n", "three\n"]
    assert merge_regions(base, base, ["one\n", "2\n", "three\n"]) == ["one\n", "2\n", "three\n"]
    assert merge_regions(base, ["one\n", "2\n", "three\n"], base) == ["one\n", "2\n", "three\n"]


def test_changes_that_do_not_overlap_are_both_kept() -> None:
    base = ["a\n", "b\n", "c\n", "d\n", "e\n"]
    ours = ["a\n", "B\n", "c\n", "d\n", "e\n"]
    theirs = ["a\n", "b\n", "c\n", "d\n", "E\n"]
    assert merge_regions(base, ours, theirs) == ["a\n", "B\n", "c\n", "d\n", "E\n"]


def test_the_same_change_on_both_sides_lands_once() -> None:
    base = ["a\n", "b\n"]
    fixed = ["a\n", "b fixed\n"]
    assert merge_regions(base, fixed, fixed) == ["a\n", "b fixed\n"]


def test_the_same_lines_changed_differently_conflict() -> None:
    base = ["a\n", "b\n", "c\n"]
    assert merge_regions(base, ["a\n", "ours\n", "c\n"], ["a\n", "theirs\n", "c\n"]) is None


def test_an_insertion_on_each_side_is_kept() -> None:
    base = ["a\n", "b\n"]
    ours = ["a\n", "mine\n", "b\n"]
    theirs = ["a\n", "yours\n", "b\n"]
    assert merge_regions(base, ours, theirs) == ["a\n", "mine\n", "yours\n", "b\n"]


def test_a_deletion_and_a_change_elsewhere_merge() -> None:
    base = ["a\n", "b\n", "c\n"]
    ours = ["a\n", "c\n"]  # b deleted
    theirs = ["a\n", "b\n", "C\n"]
    assert merge_regions(base, ours, theirs) == ["a\n", "C\n"]


def test_a_fix_that_deletes_what_the_branch_changed_conflicts() -> None:
    base = ["a\n", "b\n"]
    assert merge_regions(base, ["a\n", "B\n"], ["a\n"]) is None


def test_merge_file_deletes_adds_and_falls_back_to_the_lines() -> None:
    assert merge_file(b"x", b"x", None) is None  # the PR deletes it and nothing moved it
    assert merge_file(b"y", b"x", None) is _CONFLICT  # the branch changed what the PR deletes
    assert merge_file(None, None, b"new") == b"new"  # the PR adds it
    assert merge_file(b"other", None, b"new") is _CONFLICT
    assert merge_file(b"x", b"x", b"y") == b"y"  # fast path: untouched on the branch
    assert merge_file(b"y", b"x", b"y") == b"y"  # the same fix is already there
    assert merge_file(b"one\ntwo\n", b"one\nTWO\n", b"one\n2\n") is _CONFLICT  # both rewrote it
    assert merge_file(b"\xff\xfe", b"a\n", b"b\n") is _CONFLICT  # binary: no line merge


# ---------------------------------------------------------------- the API


class FakeGitHub(GitHub):
    """Canned repository state; records every write."""

    def __init__(
        self,
        *,
        trees: dict[str, dict[str, str]],
        blobs: dict[str, str],
        tags: dict[str, str] | None = None,
        branches: dict[str, str] | None = None,
        parents: dict[str, list[str]] | None = None,
        pull_data: dict[str, Any] | None = None,
        pr_files: list[str] | None = None,
        open_prs: list[dict[str, Any]] | None = None,
        closed_prs: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.trees = trees
        self.blobs = blobs
        self.tag_refs = tags or {}
        self.branches = branches or {}
        self.parents = parents or {}
        self.pull_data = pull_data or {}
        self.pr_files = pr_files or []
        self.open_prs = open_prs or []
        self.closed_prs = closed_prs or []
        self.writes: list[tuple[str, str, Any]] = []
        self.commit_shas: list[str] = []
        self.made = 0

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body))
            if path == "/git/blobs":
                self.made += 1
                sha = f"blob-{self.made}"
                self.blobs[sha] = str(body["content"])
                return {"sha": sha}
            if path == "/git/trees":
                self.made += 1
                sha = f"tree-{self.made}"
                made = dict(self.trees.get(str(body["base_tree"]), {}))
                for entry in body["tree"]:
                    if entry["sha"] is None:
                        made.pop(entry["path"], None)
                    else:
                        made[entry["path"]] = str(entry["sha"])
                self.trees[sha] = made
                return {"sha": sha}
            if path == "/git/commits":
                self.made += 1
                sha = f"commit-{self.made}"
                self.trees[sha] = dict(self.trees[str(body["tree"])])
                self.parents[sha] = [str(p) for p in body["parents"]]
                self.commit_shas.append(sha)
                return {"sha": sha}
            if path == "/git/refs":
                self.branches[str(body["ref"]).removeprefix("refs/heads/")] = str(body["sha"])
            if path.startswith("/git/refs/heads/"):
                self.branches[path.removeprefix("/git/refs/heads/")] = str((body or {})["sha"])
            if path == "/pulls":
                return {"number": 900}
            return {}

        if path.startswith("/pulls?"):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(f"http://x{path}").query)
            found = self.closed_prs if query.get("state") == ["closed"] else self.open_prs
            if "head" in query:
                wanted = str(query["head"][0]).split(":", 1)[-1]
                found = [p for p in found if p["head"]["ref"] == wanted]
            if "base" in query:
                found = [p for p in found if p["base"]["ref"] == query["base"][0]]
            return found
        if path.startswith("/pulls/"):
            _number, _, rest = path.removeprefix("/pulls/").partition("/")
            if rest.startswith("files"):
                return [{"filename": name} for name in self.pr_files]
            return self.pull_data
        if path.startswith("/contents/"):
            name, _, ref = path.removeprefix("/contents/").partition("?ref=")
            blob = self.trees.get(ref, {}).get(name)
            if blob is None:  # what the contents API answers for a path the ref does not have
                raise urllib.error.HTTPError(path, 404, "missing", Message(), io.BytesIO(b""))
            return {"content": base64.b64encode(self.blobs[blob].encode()).decode()}
        if path.startswith("/git/matching-refs/tags/"):
            return [
                {"ref": f"refs/tags/{t}", "object": {"sha": s}} for t, s in self.tag_refs.items()
            ]
        if path.startswith("/git/matching-refs/heads/"):
            name = path.removeprefix("/git/matching-refs/heads/")
            if name in self.branches:
                return [{"ref": f"refs/heads/{name}", "object": {"sha": self.branches[name]}}]
            return [
                {"ref": f"refs/heads/{other}", "object": {"sha": sha}}
                for other, sha in self.branches.items()
                if other.startswith(name)
            ]
        if path.startswith("/git/trees/"):
            ref = path.removeprefix("/git/trees/").split("?", 1)[0]
            return {
                "tree": [
                    {"path": name, "type": "blob", "mode": "100644", "sha": sha}
                    for name, sha in self.trees[ref].items()
                ]
            }
        if path.startswith("/git/blobs/"):
            sha = path.removeprefix("/git/blobs/")
            return {
                "encoding": "base64",
                "content": base64.b64encode(self.blobs[sha].encode()).decode(),
            }
        if path.startswith("/git/commits/"):
            sha = path.removeprefix("/git/commits/")
            return {
                "tree": {"sha": sha},
                "parents": [{"sha": p} for p in self.parents.get(sha, [])],
            }
        if path.startswith("/issues/"):
            return []
        raise AssertionError(f"unexpected {method} {path}")

    def comment(self, number: int, text: str) -> None:
        self.writes.append(("COMMENT", str(number), text))

    def opened(self) -> list[dict[str, Any]]:
        return [body for method, path, body in self.writes if path == "/pulls"]


BASE_TREE = {"app.py": "app-base", "pyproject.toml": "pyproject", "CHANGELOG.md": "changelog"}


def repository(**changes: Any) -> FakeGitHub:
    """One release line: `ppma-v1.2.0` at its tag and `merge1` fixing `app.py` on top."""
    state: dict[str, Any] = {
        "trees": {
            "tag120": dict(BASE_TREE),
            "base0": dict(BASE_TREE),
            "merge1": {**BASE_TREE, "app.py": "app-fixed"},
        },
        "blobs": {
            "app-base": "one\ntwo\nthree\n",
            "app-fixed": "one\ntwo\nthree, fixed\n",
            "pyproject": PYPROJECT,
            "changelog": CHANGELOG,
        },
        "tags": {"ppma-v1.2.0": "tag120"},
        "parents": {"merge1": ["base0", "pr-feature"]},
        "pull_data": {
            "number": 42,
            "title": "fix: the crash",
            "merged_at": "2026-10-28T10:00:00Z",
            "merge_commit_sha": "merge1",
            "labels": [{"name": "backport-1.2"}],
        },
        "pr_files": ["app.py"],
    }
    state.update(changes)
    return FakeGitHub(**state)


def merged(sha: str, *, branch: str = "release/1.2") -> dict[str, Any]:
    """The backport PR a person merged into `branch`, which moved it to `sha`."""
    return {
        "number": 900,
        "merged_at": "2026-10-30T09:00:00Z",
        "merge_commit_sha": sha,
        "head": {"ref": "backport/1.2/pr-42"},
        "base": {"ref": branch},
    }


def passed(previous: str | None, sha: str, version: str) -> Result:
    return Result(True, True, f"`{previous}` → `{sha}` as {version}. ok.", ["both started"])


def test_prepare_cherry_picks_bumps_and_opens_the_pr() -> None:
    gh = repository()
    said = prepare(Backport(gh), 42, dry_run=False, upgrade=passed)

    assert said == "prepare: #900 backports #42 as ppma-v1.2.1"
    # The release branch starts from the tag it patches, so the PR has commits over its base.
    assert ("POST", "/git/refs", {"ref": "refs/heads/release/1.2", "sha": "tag120"}) in gh.writes
    assert (
        "POST",
        "/git/refs",
        {"ref": "refs/heads/backport/1.2/pr-42", "sha": gh.commit_shas[1]},
    ) in gh.writes
    cherry, bump = [w[2] for w in gh.writes if w[1] == "/git/commits"]
    assert "fix: the crash (#42)" in cherry["message"]
    assert "Backport of #42 onto release/1.2" in cherry["message"]
    assert "ppma-v1.2.1" in bump["message"]
    # The merged fix, then the patch bump on top of it.
    assert cherry["parents"] == ["tag120"]
    assert bump["parents"] == [gh.commit_shas[0]]

    written = [w[2]["content"] for w in gh.writes if w[1] == "/git/blobs"]
    assert any('version = "1.2.1"' in text for text in written)
    assert any("three, fixed" in text for text in written)
    assert any("## 1.2.1 — " in text for text in written)

    (body,) = gh.opened()
    assert body["head"] == "backport/1.2/pr-42"
    assert body["base"] == "release/1.2"
    assert body["title"] == "chore(backport): ppma-v1.2.1"
    assert "Part of #527" in body["body"]
    assert "Upgrade test: **passed**" in body["body"]
    # The ADR asks for the live tests on the backport head; this job cannot run them (#527).
    assert "live tests are **not** part of this evidence" in body["body"]


def test_prepare_uses_an_existing_release_branch_and_its_commit() -> None:
    gh = repository(branches={"release/1.2": "release-tip"})
    gh.trees["release-tip"] = dict(BASE_TREE)

    prepare(Backport(gh), 42, dry_run=False, upgrade=passed)

    cherry = next(w[2] for w in gh.writes if w[1] == "/git/commits")
    assert cherry["parents"] == ["release-tip"]
    assert not any(w[2] and w[2].get("ref") == "refs/heads/release/1.2" for w in gh.writes)


def test_prepare_opens_no_pr_on_a_conflict_and_comments_once() -> None:
    gh = repository()
    gh.blobs["app-fixed"] = "one\nTWO\nthree\n"  # the fix rewrites the line the branch patched
    gh.trees["tag120"]["app.py"] = "app-branch"
    gh.blobs["app-branch"] = "one\n2\nthree\n"

    said = prepare(Backport(gh), 42, dry_run=False, upgrade=passed)

    assert said == "prepare: #42 conflicts on 1 path(s); no PR"
    assert gh.opened() == []
    assert not any(w[1] == "/git/commits" for w in gh.writes)
    comments = [w for w in gh.writes if w[0] == "COMMENT"]
    assert len(comments) == 1
    assert "`app.py`" in comments[0][2]
    assert "does not apply cleanly" in comments[0][2]


def test_prepare_refuses_a_change_it_cannot_reconstruct() -> None:
    gh = repository(pr_files=["app.py", "docs/note.md"])  # a rebase merge: one commit per change

    said = prepare(Backport(gh), 42, dry_run=False, upgrade=passed)

    assert "no single change to cherry-pick" in said
    assert gh.opened() == []
    assert "`docs/note.md`" in next(w[2] for w in gh.writes if w[0] == "COMMENT")


def test_prepare_opens_no_pr_when_the_upgrade_test_fails() -> None:
    gh = repository()

    def failed(previous: str | None, sha: str, version: str) -> Result:
        return Result(True, False, "the new version cannot read the old data dir.", ["schema"])

    said = prepare(Backport(gh), 42, dry_run=False, upgrade=failed)

    assert "fails the upgrade test from ppma-v1.2.0" in said
    assert gh.opened() == []
    assert "the new version cannot read the old data dir." in next(
        w[2] for w in gh.writes if w[0] == "COMMENT"
    )


def test_prepare_does_nothing_without_the_label() -> None:
    gh = repository()
    gh.pull_data = {**gh.pull_data, "labels": [{"name": "bug"}]}

    assert "no `backport-X.Y` label" in prepare(Backport(gh), 42, dry_run=False, upgrade=passed)
    assert gh.writes == []


def test_prepare_does_not_backport_an_unmerged_pr() -> None:
    gh = repository()
    gh.pull_data = {**gh.pull_data, "merged_at": None}

    assert "is not merged" in prepare(Backport(gh), 42, dry_run=False, upgrade=passed)
    assert gh.writes == []


def test_prepare_does_not_open_a_second_pr_for_the_same_backport() -> None:
    gh = repository(
        open_prs=[
            {
                "number": 501,
                "head": {"ref": "backport/1.2/pr-42"},
                "base": {"ref": "release/1.2"},
            }
        ]
    )

    said = prepare(Backport(gh), 42, dry_run=False, upgrade=passed)

    assert said == "prepare: #42 already has backport PR #501 open"
    assert gh.opened() == []


def test_prepare_waits_for_the_open_backport_that_takes_the_next_patch() -> None:
    gh = repository(
        open_prs=[
            {
                "number": 502,
                "head": {"ref": "backport/1.2/pr-7"},
                "base": {"ref": "release/1.2"},
            }
        ]
    )

    said = prepare(Backport(gh), 42, dry_run=False, upgrade=passed)

    assert said == "prepare: backport PR #502 is still open on release/1.2"
    assert gh.opened() == []
    assert "#502" in next(w[2] for w in gh.writes if w[0] == "COMMENT")


def test_prepare_dry_run_writes_nothing() -> None:
    gh = repository()

    said = prepare(Backport(gh), 42, dry_run=True, upgrade=passed)

    assert said == "prepare: would backport #42 onto release/1.2 as 1.2.1 (1 path(s))"
    assert gh.writes == []


def test_publish_tags_the_merged_patch_at_the_branch_head() -> None:
    gh = repository(
        branches={"release/1.2": "head1"},
        trees={"head1": {**BASE_TREE, "pyproject.toml": "pyproject-next"}},
        closed_prs=[merged("head1")],
    )
    gh.blobs["pyproject-next"] = PYPROJECT.replace("1.2.0", "1.2.1")
    gh.blobs["changelog"] = "## 1.2.1 — 2026-10-30\n- the backported fix\n\n" + CHANGELOG

    said = publish(Backport(gh), "release/1.2", dry_run=False)

    assert said == "publish: released ppma-v1.2.1 at head1"
    (write,) = [w for w in gh.writes if w[1] == "/releases"]
    assert write[2]["tag_name"] == "ppma-v1.2.1"
    assert write[2]["target_commitish"] == "head1"
    assert "the backported fix" in write[2]["body"]


def test_publish_refuses_a_head_that_no_merged_pr_produced() -> None:
    # A person's own commit on the release branch is not a release: nothing here tags it.
    gh = repository(
        branches={"release/1.2": "head1"},
        trees={"head1": {**BASE_TREE, "pyproject.toml": "pyproject-next"}},
        closed_prs=[merged("head0")],
    )
    gh.blobs["pyproject-next"] = PYPROJECT.replace("1.2.0", "1.2.1")

    said = publish(Backport(gh), "release/1.2", dry_run=False)

    assert said == "publish: release/1.2 at head1 is not the merge of a backport PR"
    assert gh.writes == []


def test_publish_refuses_a_closed_pr_that_was_never_merged() -> None:
    gh = repository(
        branches={"release/1.2": "head1"},
        trees={"head1": {**BASE_TREE, "pyproject.toml": "pyproject-next"}},
        closed_prs=[{**merged("head1"), "merged_at": None}],
    )
    gh.blobs["pyproject-next"] = PYPROJECT.replace("1.2.0", "1.2.1")

    said = publish(Backport(gh), "release/1.2", dry_run=False)

    assert said == "publish: release/1.2 at head1 is not the merge of a backport PR"
    assert gh.writes == []


def test_publish_refuses_a_version_off_the_release_line() -> None:
    gh = repository(
        branches={"release/1.2": "head1"},
        trees={"head1": {**BASE_TREE, "pyproject.toml": "pyproject-next"}},
        closed_prs=[merged("head1")],
    )
    gh.blobs["pyproject-next"] = PYPROJECT.replace("1.2.0", "1.3.0")

    with pytest.raises(ValueError, match=r"not a 1\.2 patch"):
        publish(Backport(gh), "release/1.2", dry_run=False)
    assert not any(w[1] == "/releases" for w in gh.writes)


def test_publish_does_not_tag_twice() -> None:
    gh = repository(
        tags={"ppma-v1.2.0": "tag120", "ppma-v1.2.1": "older"},
        branches={"release/1.2": "head1"},
        trees={"head1": {**BASE_TREE, "pyproject.toml": "pyproject-next"}},
        closed_prs=[merged("head1")],
    )
    gh.blobs["pyproject-next"] = PYPROJECT.replace("1.2.0", "1.2.1")

    said = publish(Backport(gh), "release/1.2", dry_run=False)

    assert said == "publish: ppma-v1.2.1 already exists"
    assert gh.writes == []


def test_publish_ignores_a_branch_that_is_not_a_release_line() -> None:
    gh = repository()

    assert "is not a release branch" in publish(Backport(gh), "main", dry_run=False)


def test_publish_all_releases_every_line_and_skips_the_tagged_one() -> None:
    gh = repository(
        branches={"release/1.2": "head1", "release/1.3": "head3"},
        trees={
            "head1": {**BASE_TREE, "pyproject.toml": "pyproject-121"},
            "head3": {**BASE_TREE, "pyproject.toml": "pyproject-130"},
        },
        closed_prs=[merged("head1"), merged("head3", branch="release/1.3")],
    )
    gh.blobs["pyproject-121"] = PYPROJECT.replace("1.2.0", "1.2.1")
    gh.blobs["pyproject-130"] = PYPROJECT.replace("1.2.0", "1.3.0")
    gh.tag_refs["ppma-v1.3.0"] = "tag130"  # 1.3 is the night's own tag, not a backport patch

    said = publish_all(Backport(gh), dry_run=False)

    assert said == "publish: released ppma-v1.2.1 at head1\npublish: ppma-v1.3.0 already exists"
    (write,) = [w for w in gh.writes if w[1] == "/releases"]
    assert write[2]["tag_name"] == "ppma-v1.2.1"


def test_publish_all_reports_a_broken_line_and_carries_on() -> None:
    gh = repository(
        branches={"release/1.2": "head1", "release/1.3": "head3"},
        trees={
            "head1": {**BASE_TREE, "pyproject.toml": "pyproject-130"},
            "head3": {**BASE_TREE, "pyproject.toml": "pyproject-131"},
        },
        closed_prs=[merged("head1"), merged("head3", branch="release/1.3")],
    )
    gh.blobs["pyproject-130"] = PYPROJECT.replace("1.2.0", "1.3.0")  # release/1.2 names 1.3.0
    gh.blobs["pyproject-131"] = PYPROJECT.replace("1.2.0", "1.3.1")

    said = publish_all(Backport(gh), dry_run=False)

    assert said.splitlines()[0].startswith("publish: release/1.2: ")
    assert "not a 1.2 patch" in said
    assert said.splitlines()[1] == "publish: released ppma-v1.3.1 at head3"


def test_publish_all_says_so_when_there_is_no_release_branch() -> None:
    assert publish_all(Backport(repository()), dry_run=False) == "publish: no release/ branch yet"


def imports(name: str, seen: set[str]) -> set[str]:
    """``name`` and every ``scripts`` module it imports at load time, transitively."""
    if name in seen:
        return seen
    seen.add(name)
    text = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
    for match in re.finditer(r"^from scripts(?:\.(\w+))? import (\w+)", text, re.MULTILINE):
        imports(match.group(1) or match.group(2), seen)
    return seen


def test_the_workflow_publishes_from_main_and_fetches_what_the_jobs_import() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True))
    # A push to release/* runs the pushed commit's workflow file and the runner hook admits
    # main's ref only, so publishing cannot hang off that push (#2068 F2).
    assert "push" not in triggers
    assert triggers["schedule"] == [{"cron": "*/30 * * * *"}]
    jobs = workflow["jobs"]
    publish_job = jobs["publish"]
    assert "github.event_name == 'schedule'" in publish_job["if"]
    assert "inputs.branch != ''" in publish_job["if"]
    assert "schedule" not in jobs["prepare"]["if"]
    needed = {f"{name}.py" for name in imports("ci_backport", set())}
    for job in (jobs["prepare"], jobs["publish"]):
        fetch = job["steps"][0]["run"]
        listed = set(re.search(r"for f in ([^;]+);", fetch).group(1).split())  # type: ignore[union-attr]
        # Both jobs fetch the same six from main; ci_release imports ci_upgrade, and ci_cadence
        # arrives with the freeze gate, so a missing import breaks the job (#2068 F1).
        assert needed <= listed, job
