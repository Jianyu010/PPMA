"""The nightly tag (scripts/ci_nightly_tag.py, ADR-0021 Amendments 14 and 18, #1303, #1896).

Red, partial, duplicate, out-of-order and already-tagged runs, and the prerelease Release the
tag's night publishes, all offline (invariant 12).
"""

from __future__ import annotations

import ast
import io
import json
import re
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from scripts import ci_nightly_tag
from scripts.ci_gate import GitHub
from scripts.ci_nightly_tag import Decision, decide, next_tag, run

SHA = "c" * 40
MAIN = "refs/heads/main"
GREEN = {
    "check": {"result": "success"},
    "soak": {"result": "success"},
    "live": {"result": "success"},
}
FULL: list[dict[str, Any]] = [
    {"name": "check / check", "conclusion": "success", "steps": []},
    {"name": "soak", "steps": [{"name": "Soak night (make soak)", "conclusion": "success"}]},
    {"name": "live", "steps": [{"name": "Live tests (make live)", "conclusion": "success"}]},
]
OFF: list[dict[str, Any]] = [
    {"name": "soak", "steps": [{"name": "The soak is off", "conclusion": "success"}]},
    {"name": "live", "steps": [{"name": "The live tests are off", "conclusion": "success"}]},
]


def _decide(
    *,
    ref: str = MAIN,
    needs: dict[str, Any] | None = None,
    jobs: list[dict[str, Any]] | None = None,
    tags: dict[str, str] | None = None,
    status: str = "ahead",
) -> Decision:
    asked: list[str] = []

    def compare(tag: str) -> str:
        asked.append(tag)
        return status

    found = decide(
        ref=ref,
        sha=SHA,
        needs=GREEN if needs is None else needs,
        jobs=FULL if jobs is None else jobs,
        tags={"ppma-v0.1.0": "s" * 40} if tags is None else tags,
        compare=compare,
    )
    assert len(asked) <= 1  # only the newest tag is ever compared
    return found


def test_a_green_full_night_tags_the_next_patch() -> None:
    assert _decide().tag == "ppma-v0.1.1"
    after_nightlies = {"ppma-v0.1.0": "s" * 40, "ppma-v0.1.1": "a" * 40, "ppma-v0.1.2": "b" * 40}
    assert _decide(tags=after_nightlies).tag == "ppma-v0.1.3"
    after_stable = {**after_nightlies, "ppma-v0.2.0": "r" * 40, "contracts-v0.9.0": "x" * 40}
    assert _decide(tags=after_stable).tag == "ppma-v0.2.1"
    assert _decide(tags={}).tag == "ppma-v0.0.1"
    assert next_tag((0, 1, 9)) == "ppma-v0.1.10"


def test_a_red_night_tags_nothing() -> None:
    red = {**GREEN, "live": {"result": "failure"}}
    assert _decide(needs=red) == Decision(None, "the night is red: live did not succeed")
    cancelled = {**GREEN, "check": {"result": "cancelled"}, "soak": {"result": "skipped"}}
    assert _decide(needs=cancelled).reason == ("the night is red: check, soak did not succeed")


def test_a_partial_night_tags_nothing() -> None:
    """The soak and the live tests off: every job succeeds, but nothing was proved."""
    found = _decide(jobs=OFF)
    assert found.tag is None
    assert "partial" in found.reason


def test_a_commit_already_tagged_is_left_alone() -> None:
    nightly = {"ppma-v0.1.0": "s" * 40, "ppma-v0.1.1": SHA}  # a re-run of a tagged night
    assert _decide(tags=nightly) == Decision(None, f"{SHA[:7]} is already tagged ppma-v0.1.1")
    stable = {"ppma-v0.2.0": SHA}  # the release tag on the same commit
    assert _decide(tags=stable).tag is None


@pytest.mark.parametrize("status", ["behind", "diverged"])
def test_a_stale_run_tags_nothing(status: str) -> None:
    """An older commit's night finishing after a newer one's (or a re-run days later)."""
    tags = {"ppma-v0.1.0": "s" * 40, "ppma-v0.1.4": "n" * 40}
    found = _decide(tags=tags, status=status)
    assert found == Decision(None, f"the run is stale: {SHA[:7]} is {status} of ppma-v0.1.4")


def test_only_main_is_tagged() -> None:
    assert _decide(ref="refs/heads/feat/x").tag is None


class FakeGitHub(GitHub):
    """Canned tags, releases and run; records every read and write.

    ``taken`` makes the tag create a 422; ``release_error`` makes the release create fail with
    that HTTP code, or with a ``URLError`` when it is the string ``"offline"``.
    """

    def __init__(
        self,
        tags: dict[str, str],
        *,
        status: str = "ahead",
        taken: str | None = None,
        jobs: list[dict[str, Any]] | None = None,
        releases: dict[str, Any] | None = None,
        release_error: int | str | None = None,
    ):
        super().__init__("o/r", "t")
        self.tag_refs = tags
        self.compare_status = status
        self.taken = taken
        self.jobs = FULL if jobs is None else jobs
        self.releases = {} if releases is None else releases
        self.release_error = release_error
        self.reads: list[str] = []
        self.writes: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method == "POST":
            self.writes.append((method, path, body))
            if path == "/releases":
                if self.release_error == "offline":
                    raise urllib.error.URLError("offline")
                if isinstance(self.release_error, int):
                    raise urllib.error.HTTPError(
                        path, self.release_error, "refused", Message(), io.BytesIO(b"")
                    )
                if body["tag_name"] in self.releases:  # 422: one release per tag
                    raise urllib.error.HTTPError(path, 422, "exists", Message(), io.BytesIO(b""))
                self.releases[body["tag_name"]] = body
                return body
            if self.taken is not None:
                self.tag_refs[body["ref"].removeprefix("refs/tags/")] = self.taken
                raise urllib.error.HTTPError(path, 422, "exists", Message(), io.BytesIO(b""))
            return {}
        self.reads.append(path)
        if path.startswith("/git/matching-refs/tags/ppma-v"):
            return [
                {"ref": f"refs/tags/{t}", "object": {"sha": s, "type": "commit"}}
                for t, s in self.tag_refs.items()
            ]
        if path.startswith("/compare/"):
            return {"status": self.compare_status}
        if path.startswith("/actions/runs/7/jobs"):
            return {"jobs": self.jobs}
        if path.startswith("/releases/tags/"):
            tag = path.removeprefix("/releases/tags/")
            if tag in self.releases:
                return self.releases[tag]
            raise urllib.error.HTTPError(path, 404, "Not Found", Message(), io.BytesIO(b""))
        raise AssertionError(f"unexpected {method} {path}")


def _run(gh: FakeGitHub, *, dry: bool = False, needs: dict[str, Any] | None = None) -> str:
    return run(gh, ref=MAIN, sha=SHA, run_id="7", needs=GREEN if needs is None else needs, dry=dry)


def test_the_job_creates_the_tag_once_through_the_rest_api() -> None:
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40})
    assert _run(gh).startswith("nightly tag: tagged ppma-v0.1.1 on ccccccc")
    assert gh.writes[0] == ("POST", "/git/refs", {"ref": "refs/tags/ppma-v0.1.1", "sha": SHA})
    assert [w[1] for w in gh.writes] == ["/git/refs", "/releases"]
    # The proof is read from every attempt, not the latest one (#1316).
    assert [p for p in gh.reads if "/jobs" in p] == [
        "/actions/runs/7/jobs?filter=all&per_page=100&page=1"
    ]
    # The same run again (a re-run): the commit is tagged now, so nothing is written.
    gh.tag_refs["ppma-v0.1.1"] = SHA
    assert "already tagged" in _run(gh)
    assert len(gh.writes) == 2


def test_a_re_run_of_only_the_tag_job_still_tags() -> None:
    """#1316: the tag job is ``continue-on-error``, so a transient failure there leaves it the
    only failed job; "Re-run failed jobs" then runs it alone, and this job's proof steps live in
    the first attempt, which the default ``latest`` listing would hide."""
    first = [{**job, "run_attempt": 1} for job in FULL]
    alone = [{"name": "tag", "run_attempt": 2, "conclusion": "success", "steps": []}]
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40}, jobs=first + alone)
    assert _run(gh).startswith("nightly tag: tagged ppma-v0.1.1 on ccccccc")
    assert gh.writes[0] == ("POST", "/git/refs", {"ref": "refs/tags/ppma-v0.1.1", "sha": SHA})
    assert gh.releases["ppma-v0.1.1"]["tag_name"] == "ppma-v0.1.1"
    # A re-run that failed the soak is not masked by the earlier green one.
    failed = [
        {
            "name": "soak",
            "run_attempt": 2,
            "steps": [{"name": "Soak night (make soak)", "conclusion": "failure"}],
        }
    ]
    assert "partial" in _run(FakeGitHub({"ppma-v0.1.0": "s" * 40}, jobs=first + failed))


def test_a_tag_that_appeared_meanwhile_is_never_moved(capsys: pytest.CaptureFixture[str]) -> None:
    same = FakeGitHub({"ppma-v0.1.0": "s" * 40}, taken=SHA)
    assert "ppma-v0.1.1 was already on ccccccc" in _run(same)
    other = FakeGitHub({"ppma-v0.1.0": "s" * 40}, taken="d" * 40)
    assert "ppma-v0.1.1 exists on ddddddd; left as it is" in _run(other)
    assert "::warning::ppma-v0.1.1 already exists" in capsys.readouterr().out
    assert [w[0] for w in other.writes] == ["POST"]  # one create; never a PATCH
    assert other.writes[0][1] == "/git/refs"  # and no release on another commit's tag


def test_a_dry_run_and_a_refused_run_write_nothing() -> None:
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40})
    assert "would tag ppma-v0.1.1" in _run(gh, dry=True)
    assert "the night is red" in _run(gh, needs={**GREEN, "soak": {"result": "failure"}})
    stale = FakeGitHub({"ppma-v0.1.0": "s" * 40}, status="behind")
    assert "stale" in _run(stale)
    assert gh.writes == stale.writes == []


def test_the_tag_is_also_published_as_a_prerelease() -> None:
    """#1896: the tag's release, a prerelease so *Latest* stays the newest stable ``X.Y.0``."""
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40})
    line = _run(gh)
    assert line == (
        "nightly tag: tagged ppma-v0.1.1 on ccccccc; "
        "published ppma-v0.1.1 as a prerelease "
        "(the night is green and full; ccccccc follows ppma-v0.1.0)"
    )
    posted = gh.writes[-1][2]
    assert gh.writes[-1][1] == "/releases"
    assert posted["tag_name"] == posted["name"] == "ppma-v0.1.1"
    assert posted["target_commitish"] == SHA
    assert posted["prerelease"] is True
    assert posted["make_latest"] == "false"  # *Latest* stays ppma-v0.1.0
    body = posted["body"]
    assert "https://github.com/o/r/actions/runs/7" in body  # the night it was proved by
    for job in ("check", "soak", "live"):  # the proof, job by job
        assert f"`{job}` success" in body
    assert "PPMA_CHANNEL=nightly" in body
    assert "ppma-v0.1.1" in body


def test_an_existing_release_is_left_alone() -> None:
    """A re-run after the release went out: the tag is on this commit, so its release is done."""
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40, "ppma-v0.1.1": SHA})
    assert "already tagged" in _run(gh)  # this commit's night is tagged: done
    assert gh.writes == []
    assert gh.releases == {}

    # The tag is created but its release already exists (a retried release call).
    retried = FakeGitHub({"ppma-v0.1.0": "s" * 40}, releases={"ppma-v0.1.1": {"tag_name": "x"}})
    line = _run(retried)
    assert "tagged ppma-v0.1.1 on ccccccc; ppma-v0.1.1 release already exists" in line
    assert [w[1] for w in retried.writes] == ["/git/refs", "/releases"]  # one attempt
    assert retried.releases["ppma-v0.1.1"] == {"tag_name": "x"}  # not overwritten


@pytest.mark.parametrize("error", [403, "offline"])
def test_a_refused_release_warns_and_keeps_the_tag(
    error: int | str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The tag is made and is the source of truth: a failed release call must never fail it."""
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40}, release_error=error)
    line = _run(gh)
    assert line.startswith("nightly tag: tagged ppma-v0.1.1 on ccccccc; ")
    assert "the tag stands" in line
    assert "::warning::nightly release ppma-v0.1.1" in capsys.readouterr().out


def test_main_writes_the_line_to_the_run_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    gh = FakeGitHub({"ppma-v0.1.0": "s" * 40})
    monkeypatch.setattr(ci_nightly_tag, "GitHub", lambda repo, token: gh)
    for key, value in {
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_TOKEN": "t",
        "GITHUB_REF": MAIN,
        "GITHUB_SHA": SHA,
        "GITHUB_RUN_ID": "7",
        "GITHUB_STEP_SUMMARY": str(summary),
    }.items():
        monkeypatch.setenv(key, value)
    assert ci_nightly_tag.main(["--needs", json.dumps(GREEN), "--dry-run"]) == 0
    assert "would tag ppma-v0.1.1" in summary.read_text(encoding="utf-8")


WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "nightly.yml"
SCRIPTS = WORKFLOW.parents[2] / "scripts"


def _imports(name: str, seen: set[str]) -> set[str]:
    """Find transitive scripts imports executed while loading a module.

    Class bodies and control-flow suites run during import; function bodies do not.
    Skip TYPE_CHECKING and constant-false suites to avoid type-only dependencies.
    """
    if name in seen:
        return seen
    seen.add(name)
    tree = ast.parse((SCRIPTS / f"{name}.py").read_text(encoding="utf-8"))

    class LoadTimeImports(ast.NodeVisitor):
        def follow(self, modules: list[str]) -> None:
            for module in modules:
                if (SCRIPTS / f"{module}.py").is_file():
                    _imports(module, seen)

        def visit_Import(self, node: ast.Import) -> None:
            self.follow(
                [
                    alias.name.split(".")[1]
                    for alias in node.names
                    if alias.name.startswith("scripts.")
                ]
            )

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if node.level == 1 and node.module is None:
                self.follow([alias.name for alias in node.names])
            elif node.level == 1 and node.module:
                self.follow([node.module.split(".")[0]])
            elif node.level == 0 and node.module == "scripts":
                self.follow([alias.name for alias in node.names])
            elif node.level == 0 and node.module and node.module.startswith("scripts."):
                self.follow([node.module.split(".")[1]])

        def visit_If(self, node: ast.If) -> None:
            test = node.test
            is_type_checking = (
                isinstance(test, ast.Name) and test.id == "TYPE_CHECKING"
            ) or (
                isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
                and isinstance(test.value, ast.Name)
                and test.value.id == "typing"
            )
            is_constant = isinstance(test, ast.Constant)
            is_false = is_constant and not test.value
            is_true = is_constant and bool(test.value)
            is_not_type_checking = (
                isinstance(test, ast.UnaryOp)
                and isinstance(test.op, ast.Not)
                and isinstance(test.operand, ast.Name)
                and test.operand.id == "TYPE_CHECKING"
            )
            if is_type_checking or is_false:
                suites = [node.orelse]
            elif is_not_type_checking or is_true:
                suites = [node.body]
            else:
                suites = [node.body, node.orelse]
            for suite in suites:
                for statement in suite:
                    self.visit(statement)

        def visit_While(self, node: ast.While) -> None:
            if isinstance(node.test, ast.Constant) and not node.test.value:
                for statement in node.orelse:
                    self.visit(statement)
            else:
                self.generic_visit(node)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            pass

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            pass

        def visit_Lambda(self, node: ast.Lambda) -> None:
            pass

    LoadTimeImports().visit(tree)
    return seen


def test_the_tag_job_is_last_on_main_and_fetches_what_it_imports() -> None:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    tag = jobs["tag"]
    assert tag["needs"] == ["check", "soak", "live", "missions-fake", "preflight"]
    assert jobs["missions-fake"]["env"]["PPMA_MISSIONS"] == "on"
    assert "github.ref == 'refs/heads/main'" in tag["if"]
    assert tag["runs-on"] == ["self-hosted", "ppma-gate"]
    assert tag["permissions"] == {"actions": "read", "contents": "write"}
    assert tag["continue-on-error"] is True  # a failed tag never turns the night red
    assert "tag" not in jobs["report"]["needs"]
    fetch = tag["steps"][0]["run"]
    listed = set(re.search(r"for f in ([^;]+);", fetch).group(1).split())  # type: ignore[union-attr]
    assert {f"{name}.py" for name in _imports("ci_nightly_tag", set())} <= listed
    assert "scripts.ci_nightly_tag" in tag["steps"][1]["run"]


def test_release_job_fetches_its_transitive_imports() -> None:
    workflow = WORKFLOW.with_name("release-ppma.yml")
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    release = jobs["release"]
    assert release["runs-on"] == ["self-hosted", "ppma-gate"]
    fetch = release["steps"][0]["run"]
    match = re.search(r"for f in ([^;]+);", fetch)
    assert match is not None
    listed = set(match.group(1).split())
    required = {f"{name}.py" for name in _imports("ci_release", set())}
    required |= {f"{name}.py" for name in _imports("ci_connectors", set())}
    assert {"ci_release_evidence.py", "ci_release_matrix.py", "ci_capability_probe.py"} <= required
    assert required <= listed


def test_import_closure_visits_load_time_suites_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(_imports.__globals__, "SCRIPTS", tmp_path)
    (tmp_path / "root.py").write_text(
        "from typing import TYPE_CHECKING\n"
        "with open('unused', 'w'):\n    from scripts import with_dep\n"
        "for x in ():\n    import scripts.for_dep\n"
        "class C:\n    from . import class_dep\n"
        "match 1:\n    case 1:\n        from .relative_dep import thing\n"
        "if TYPE_CHECKING:\n    from scripts import type_dep\n"
        "else:\n    from scripts import else_dep\n"
        "if False:\n    from scripts import dead_dep\n"
        "while False:\n    from scripts import loop_dep\n"
        "def unused():\n    from scripts import function_dep\n",
        encoding="utf-8",
    )
    expected = {"root", "with_dep", "for_dep", "class_dep", "relative_dep", "else_dep"}
    for module in expected - {"root"}:
        (tmp_path / f"{module}.py").write_text("", encoding="utf-8")
    for module in {"type_dep", "dead_dep", "loop_dep", "function_dep"}:
        (tmp_path / f"{module}.py").write_text("", encoding="utf-8")
    assert _imports("root", set()) == expected
