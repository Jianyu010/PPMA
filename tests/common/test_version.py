"""Build versions X.Y.(Z+1).devN from history (ppma.common.version, ADR-0021 Amendment 14, #1303).

On temporary git repositories and faked compare-API responses: no network (invariant 12).
"""

from __future__ import annotations

import itertools
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ppma.common import version as v

ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**ENV, "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
    )
    return done.stdout.strip()


def commit(root: Path, name: str) -> None:
    (root / name).write_text(name, encoding="utf-8")
    git(root, "add", name)
    git(root, "commit", "-q", "-m", name)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "ppma"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    git(root, "add", "pyproject.toml")
    git(root, "commit", "-q", "-m", "root")
    return root


def test_the_format_is_a_dev_build_of_the_next_nightly() -> None:
    """The owner's rule (#1303): the patch number belongs to the nightly."""
    assert v.compose((0, 1, 0), 123) == "0.1.1.dev123"
    assert v.compose((0, 1, 0), 0) == "0.1.0"
    assert v.compose((0, 1, 1), 0) == "0.1.1"  # a nightly tag is its own version
    assert v.compose((0, 1, 1), 1) == "0.1.2.dev1"
    assert v.compose(None, 0) == "0.0.1.dev0"
    assert v.compose((1, 4, 2), 2, dirty=True) == "1.4.3.dev2+dirty"
    assert v.next_nightly((0, 1, 0)) == "0.1.1"
    assert v.next_nightly((0, 1, 7)) == "0.1.8"
    assert v.next_nightly(None) == "0.0.1"


def test_the_worked_example_sorts_in_pep_440_order() -> None:
    """``0.1.0 < 0.1.1.dev1 < 0.1.1.dev123 < 0.1.1 < 0.1.2.dev1 < 0.1.2 < 0.2.0`` (#1303)."""
    from ppma.storage.adapters.backup import newer_version

    builds = [
        v.compose((0, 1, 0), 0),
        v.compose((0, 1, 0), 1),
        v.compose((0, 1, 0), 123),
        v.compose((0, 1, 1), 0),
        v.compose((0, 1, 1), 1),
        v.compose((0, 1, 2), 0),
        v.compose((0, 2, 0), 0),
    ]
    assert builds == [
        "0.1.0",
        "0.1.1.dev1",
        "0.1.1.dev123",
        "0.1.1",
        "0.1.2.dev1",
        "0.1.2",
        "0.2.0",
    ]
    for older, newer in itertools.pairwise(builds):
        assert newer_version(newer, older)
        assert not newer_version(older, newer)


def test_before_any_tag_the_version_counts_every_commit(repo: Path) -> None:
    commit(repo, "a")
    commit(repo, "b")
    assert v.from_git(repo) == "0.0.1.dev3"


def test_nightly_and_stable_tags_are_both_bases(repo: Path) -> None:
    commit(repo, "a")
    git(repo, "tag", "ppma-v0.1.0")
    assert v.from_git(repo) == "0.1.0"  # the tagged commit is the release itself
    commit(repo, "b")
    commit(repo, "c")
    assert v.from_git(repo) == "0.1.1.dev2"
    git(repo, "tag", "ppma-v0.1.1")  # a green nightly
    assert v.from_git(repo) == "0.1.1"
    commit(repo, "d")
    assert v.from_git(repo) == "0.1.2.dev1"
    commit(repo, "e")  # a red nightly tags nothing: devN keeps growing
    assert v.from_git(repo) == "0.1.2.dev2"
    git(repo, "tag", "ppma-v0.2.0")  # the biweekly stable release
    commit(repo, "f")
    assert v.from_git(repo) == "0.2.1.dev1"


def test_a_merge_counts_once_however_many_commits_it_brings(repo: Path) -> None:
    git(repo, "tag", "ppma-v0.1.0")
    git(repo, "checkout", "-q", "-b", "feat")
    commit(repo, "x")
    commit(repo, "y")
    git(repo, "checkout", "-q", "main")
    commit(repo, "z")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge pull request #1 from feat", "feat")
    # z and the merge commit, not x and y: the PR's own commits are no step of main (#1337).
    assert v.from_git(repo) == "0.1.1.dev2"
    assert git(repo, "rev-list", "--count", "ppma-v0.1.0..HEAD") == "4"


def test_a_stable_tag_on_its_release_branch_counts_merges_since_the_candidate(
    repo: Path,
) -> None:
    candidate = git(repo, "rev-parse", "HEAD")
    for name in ("a", "b"):  # merges after the proved candidate, before the release merges
        git(repo, "checkout", "-q", "-b", f"pr-{name}")
        commit(repo, f"{name}1")
        commit(repo, f"{name}2")
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "-m", f"Merge pull request {name}", f"pr-{name}")
    git(repo, "checkout", "-q", "-b", "release-pr/ppma-v0.1.0", candidate)
    commit(repo, "release")
    git(repo, "tag", "ppma-v0.1.0")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge the release", "release-pr/ppma-v0.1.0")
    # Two PR merges and the release merge; their four PR commits are not counted.
    assert v.from_git(repo) == "0.1.1.dev3"


def test_tags_off_the_history_and_other_names_are_not_bases(repo: Path) -> None:
    git(repo, "tag", "ppma-v0.1.0")
    commit(repo, "a")
    git(repo, "tag", "ppma-v0.1.1-rc1")  # not X.Y.Z
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "s")
    git(repo, "tag", "ppma-v0.1.5")  # not an ancestor of main
    git(repo, "checkout", "-q", "main")
    commit(repo, "b")
    assert v.from_git(repo) == "0.1.1.dev2"


def test_local_edits_mark_the_version_dirty_untracked_files_do_not(repo: Path) -> None:
    (repo / "new.txt").write_text("untracked", encoding="utf-8")
    assert v.from_git(repo) == "0.0.1.dev1"
    (repo / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n', encoding="utf-8")
    assert v.from_git(repo) == "0.0.1.dev1+dirty"


def test_no_checkout_of_its_own_or_a_shallow_one_has_no_git_version(
    repo: Path, tmp_path: Path
) -> None:
    sub = repo / "sub"
    sub.mkdir()
    assert v.from_git(sub) is None  # inside another checkout
    assert v.from_git(tmp_path / "missing") is None
    commit(repo, "a")
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)],
        check=True,
        capture_output=True,
    )
    assert v.from_git(shallow) is None


def fake(responses: dict[str, tuple[Any, dict[str, str]]], asked: list[str]) -> v.Get:
    def get(path: str) -> tuple[Any, dict[str, str]]:
        asked.append(path)
        if path not in responses:
            raise OSError(f"404 {path}")
        return responses[path]

    return get


def chain(*shas: str, side: dict[str, list[str]] | None = None) -> list[dict[str, Any]]:
    """REST commit objects, oldest first: each the first parent of the next; ``side`` adds
    second parents (a merge's PR head) and lists those commits too."""
    side = side or {}
    commits: list[dict[str, Any]] = [{"sha": s, "parents": []} for s in side.get("", [])]
    previous = "base"
    for sha in shas:
        parents = [{"sha": previous}] + [{"sha": p} for p in side.get(sha, [])]
        commits.append({"sha": sha, "parents": parents})
        previous = sha
    return commits


def test_the_compare_api_counts_merges_from_the_newest_ancestor_tag() -> None:
    repo, sha = "o/r", "f" * 40
    asked: list[str] = []
    commits = chain("m1", "m2", sha, side={"": ["p1", "p2"], "m2": ["p2"]})
    get = fake(
        {
            f"/repos/{repo}/git/matching-refs/tags/ppma-v": (
                [
                    {"ref": "refs/tags/ppma-v0.1.0"},
                    {"ref": "refs/tags/ppma-v0.1.1"},
                    {"ref": "refs/tags/ppma-v0.1.2"},
                    {"ref": "refs/tags/ppma-v0.1.3-rc1"},
                ],
                {},
            ),
            f"/repos/{repo}/compare/ppma-v0.1.2...{sha}?per_page=1": (
                {"status": "diverged", "ahead_by": 3},
                {},
            ),
            f"/repos/{repo}/compare/ppma-v0.1.1...{sha}?per_page=1": (
                {"status": "ahead", "ahead_by": 5, "total_commits": 5},
                {},
            ),
            f"/repos/{repo}/compare/ppma-v0.1.1...{sha}?per_page=100&page=1": (
                {"commits": commits},
                {},
            ),
        },
        asked,
    )
    # m1, m2 and sha are main's; p1 and p2 came in with m2 and do not count (#1337).
    assert v.from_github(repo, sha, get) == "0.1.2.dev3"
    assert not any("0.1.0" in path or "rc1" in path for path in asked)  # stops at the first


def test_the_compare_api_pages_through_every_commit() -> None:
    shas = [f"c{i:03}" for i in range(150)]
    commits = chain(*shas)
    path = "/repos/o/r/compare/ppma-v0.1.0...c149"
    get = fake(
        {
            f"{path}?per_page=1": ({"status": "ahead", "total_commits": 150}, {}),
            f"{path}?per_page=100&page=1": ({"commits": commits[:100]}, {}),
            f"{path}?per_page=100&page=2": ({"commits": commits[100:]}, {}),
        },
        [],
    )
    assert v.from_github("o/r", "c149", get, tags=["ppma-v0.1.0"]) == "0.1.1.dev150"


def test_an_incomplete_compare_list_gives_no_version_not_a_short_count() -> None:
    """The compare API may list fewer commits than the range holds: fail closed (#1338 F1)."""
    path = "/repos/o/r/compare/ppma-v0.1.0...c9"
    pages: dict[str, tuple[Any, dict[str, str]]] = {
        f"{path}?per_page=100&page=1": ({"commits": chain("c0", "c1")}, {})
    }
    short = fake(
        {f"{path}?per_page=1": ({"status": "ahead", "total_commits": 10}, {}), **pages}, []
    )
    assert v.from_github("o/r", "c9", short, tags=["ppma-v0.1.0"]) is None
    headless = fake(
        {f"{path}?per_page=1": ({"status": "ahead", "total_commits": 2}, {}), **pages}, []
    )
    assert v.from_github("o/r", "c9", headless, tags=["ppma-v0.1.0"]) is None


def test_a_list_of_exactly_max_pages_is_complete_one_page_more_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(v, "MAX_PAGES", 2)
    full = [{"sha": f"s{i}"} for i in range(100)]
    exact = fake(
        {f"/l?per_page=100&page={n}": (full, {}) for n in (1, 2)}
        | {"/l?per_page=100&page=3": ([], {})},
        [],
    )
    assert v._paged(exact, "/l", None) == full + full
    longer = fake({f"/l?per_page=100&page={n}": (full, {}) for n in (1, 2, 3)}, [])
    assert v._paged(longer, "/l", None) is None


def test_the_tagged_commit_itself_is_the_release() -> None:
    compare = "/repos/o/r/compare/ppma-v0.3.0...abc?per_page=1"
    get = fake({compare: ({"status": "identical", "ahead_by": 0}, {})}, [])
    assert v.from_github("o/r", "abc", get, tags=["ppma-v0.3.0"]) == "0.3.0"


def test_before_any_tag_the_api_walks_every_commit_the_commit_reaches() -> None:
    listed = list(reversed(chain("a", "b", "abc", side={"": ["p"], "b": ["p"]})))
    get = fake({"/repos/o/r/commits?sha=abc&per_page=100&page=1": (listed, {})}, [])
    assert v.from_github("o/r", "abc", get, tags=[]) == "0.0.1.dev3"
    assert v.from_github("o/r", "abc", get, tags=["junk"]) == "0.0.1.dev3"
    # The walk starts at the commit asked for, not the list's first (a skewed date, #1338 F2).
    skewed = [listed[1], listed[0], *listed[2:]]
    one = fake({"/repos/o/r/commits?sha=abc&per_page=100&page=1": (skewed, {})}, [])
    assert v.from_github("o/r", "abc", one, tags=[]) == "0.0.1.dev3"
    broken = fake({"/repos/o/r/commits?sha=abc&per_page=100&page=1": ([{"sha": 1}], {})}, [])
    assert v.from_github("o/r", "abc", broken, tags=[]) is None


def test_first_parent_count_ends_outside_the_range() -> None:
    assert v.first_parent_count(chain("a", "b", "c"), "c") == 3
    assert v.first_parent_count(chain("a", "b", "c"), "b") == 2
    assert v.first_parent_count([], "c") == 0
    loop = [{"sha": "a", "parents": [{"sha": "b"}]}, {"sha": "b", "parents": [{"sha": "a"}]}]
    assert v.first_parent_count(loop, "a") == 2  # a malformed cycle still ends


def test_an_unreachable_api_gives_no_version() -> None:
    assert v.from_github("o/r", "abc", fake({}, [])) is None


def test_the_floor_is_only_the_project_version(tmp_path: Path) -> None:
    """#1269 F4: another table's version is never the pyproject floor."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "ppma"\nversion = "0.1.0"\n\n[tool.x]\nversion = "9.9.9"\n',
        encoding="utf-8",
    )
    assert v.floor_of(pyproject) == "0.1.0"
    pyproject.write_text(
        '[project]\nname = "ppma"\ndynamic = ["version"]\n\n[tool.x]\nversion = "9.9.9"\n',
        encoding="utf-8",
    )
    assert v.floor_of(pyproject) is None
    pyproject.write_text("[project\n", encoding="utf-8")
    assert v.floor_of(pyproject) is None


def test_resolve_prefers_a_release_tag_then_git_then_the_api_then_the_floor(
    repo: Path, tmp_path: Path
) -> None:
    def never(path: str) -> tuple[Any, dict[str, str]]:
        raise AssertionError(path)

    assert v.resolve(None, ref="ppma-v0.4.0", get=never) == "0.4.0"
    assert v.resolve(repo, repo="o/r", commit="abc", ref="main", get=never) == "0.0.1.dev1"
    tree = tmp_path / "tarball"
    tree.mkdir()
    (tree / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    compare = "/repos/o/r/compare/ppma-v0.1.0...abc?per_page=1"
    tags = "/repos/o/r/git/matching-refs/tags/ppma-v"
    get = fake(
        {
            tags: ([{"ref": "refs/tags/ppma-v0.1.0"}], {}),
            compare: ({"status": "ahead", "ahead_by": 9, "total_commits": 9}, {}),
            "/repos/o/r/compare/ppma-v0.1.0...abc?per_page=100&page=1": (
                {"commits": chain(*[f"c{i}" for i in range(8)], "abc")},
                {},
            ),
        },
        [],
    )
    assert v.resolve(tree, repo="o/r", commit="abc", get=get) == "0.1.1.dev9"
    assert v.resolve(tree, repo="o/r", commit="abc", get=fake({}, [])) == "0.1.0+unknown"
    assert v.resolve(tree) == "0.1.0+unknown"
    assert v.resolve(None) == "0.0.0+unknown"


def test_the_running_ppma_reads_the_install_record_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "install.json"
    record.write_text(json.dumps({"ref": "main", "version": "0.1.1.dev42"}), encoding="utf-8")
    monkeypatch.setattr(v, "RECORD", record)
    v.build_version.cache_clear()
    try:
        assert v.build_version() == "0.1.1.dev42"
        record.write_text("{}", encoding="utf-8")
        v.build_version.cache_clear()
        # No record: this checkout's git, or the floor +unknown; always a PEP 440 version.
        assert re.fullmatch(r"\d+\.\d+\.\d+(\.dev\d+)?(\+(dirty|unknown))?", v.build_version())
    finally:
        v.build_version.cache_clear()


def test_the_cli_prints_the_version_of_a_source(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert v.main(["--source", str(repo)]) == 0
    assert capsys.readouterr().out.strip() == "0.0.1.dev1"
