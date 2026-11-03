"""Offline, read-only tests for durable checkpoint manifests (#2100).

Every case runs without a network, without a GitHub token and without a written ref: the tree is
either an in-memory double or a throwaway local repository.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import urllib.error
import urllib.parse
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_checkpoint import (
    MANIFEST_DIR,
    TreeUnreadable,
    api_tree,
    build,
    digest_of,
    git_tree,
    main,
    tier_of,
    tree_digest,
    verify,
    window,
)

A = "a" * 40
B = "b" * 40
WEEKLY = "weekly-2026-10-31"
FIXTURE_GLOB = "tests/scenarios/**/fixtures"
CANDIDATE = "biweekly-candidate-2026-11-03"
CREATED = "2026-10-31T09:00:00+00:00"
NOW = datetime(2026, 11, 1, tzinfo=UTC)


class FakeTree:
    """The three answers verification reads, with no repository behind them."""

    def __init__(
        self,
        *,
        commit: str | None = A,
        digests: Mapping[str, str] | None = None,
        annotation: str | None = None,
        releases: Sequence[tuple[str, datetime]] = (),
    ) -> None:
        self._commit = commit
        self._digests = dict(digests or {})
        self._annotation = annotation
        self._releases = tuple(releases)

    def sha(self, tag: str) -> str | None:
        return self._commit

    def digest(self, ref: str, paths: Sequence[str]) -> str:
        return self._digests.get(paths[0], "d" * 64)

    def annotation(self, tag: str) -> str | None:
        return self._annotation

    def stable_releases(self) -> tuple[tuple[str, datetime], ...]:
        return self._releases


def receipt(created: str = CREATED, **changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "version": "0.0.42",
        "created_at": created,
        "verdict": "PASS",
        "pins": {
            "runner_environment": "f" * 64,
            "backend": "csi",
            "model": "csi/DeepSeek-V4.1-Flash-1017",
            "judge": "csi/DeepSeek-V4.1-Flash-1017",
        },
        "artifacts": {"weekly-execution": "1" * 64, "weekly-soak": "2" * 64},
        "provenance": {"authenticated": True, "run_id": 4099, "run_attempt": 1},
    }
    document.update(changes)
    return document


def manifest_of(tag: str = WEEKLY, tree: FakeTree | None = None, **changes: Any) -> dict[str, Any]:
    return build(tag, tree=tree or FakeTree(), receipt=receipt(**changes), sha=A)


def reseal(manifest: dict[str, Any]) -> dict[str, Any]:
    """A tampered manifest re-stamped with its own digest, as a forger could do."""
    manifest["manifest_sha256"] = digest_of(manifest)
    return manifest


def test_the_tiers_are_named_by_the_tag() -> None:
    assert tier_of(WEEKLY) == "weekly"
    assert tier_of(CANDIDATE) == "biweekly"
    assert tier_of("ppma-v0.0.42") is None
    assert tier_of("weekly-tomorrow") is None


def test_a_good_manifest_verifies() -> None:
    verdict = verify(WEEKLY, tree=FakeTree(), manifest=manifest_of(), today=NOW)
    assert verdict.state == "VERIFIED", verdict.reason
    assert verdict.sha == A
    assert verdict.tier == "weekly"
    assert verdict.expires_at == datetime(2027, 10, 31, 9, 0, tzinfo=UTC)


def test_a_changed_case_tree_is_stale() -> None:
    manifest = manifest_of()
    verdict = verify(
        WEEKLY,
        tree=FakeTree(digests={"tests/scenarios": "e" * 64}),
        manifest=manifest,
        today=NOW,
    )
    assert verdict.state == "STALE"
    assert "case tree changed" in verdict.reason


def test_a_body_that_does_not_match_its_digest_is_stale() -> None:
    manifest = manifest_of()
    manifest["version"] = "9.9.9"
    verdict = verify(WEEKLY, tree=FakeTree(), manifest=manifest, today=NOW)
    assert verdict.state == "STALE"
    assert "digest" in verdict.reason


def test_a_tag_that_names_another_sha_is_stale() -> None:
    manifest = manifest_of()
    reseal(manifest)
    manifest["sha"] = B
    reseal(manifest)
    verdict = verify(WEEKLY, tree=FakeTree(commit=A), manifest=manifest, today=NOW)
    assert verdict.state == "STALE"
    assert "another SHA" in verdict.reason


def test_a_tag_annotation_pins_the_manifest_digest() -> None:
    manifest = manifest_of()
    pinned = f"checkpoint\n\nmanifest-sha256: {manifest['manifest_sha256']}\n"
    assert (
        verify(WEEKLY, tree=FakeTree(annotation=pinned), manifest=manifest, today=NOW).state
        == "VERIFIED"
    )
    other = "checkpoint\n\nmanifest-sha256: " + "0" * 64 + "\n"
    verdict = verify(WEEKLY, tree=FakeTree(annotation=other), manifest=manifest, today=NOW)
    assert verdict.state == "STALE"
    assert "annotation" in verdict.reason


def test_a_missing_tag_is_a_distinct_blocked() -> None:
    verdict = verify(WEEKLY, tree=FakeTree(commit=None), manifest=None, today=NOW)
    assert verdict.state == "BLOCKED"
    assert verdict.reason == "missing tag"


def test_a_missing_manifest_is_a_distinct_blocked() -> None:
    verdict = verify(WEEKLY, tree=FakeTree(), manifest=None, today=NOW)
    assert verdict.state == "BLOCKED"
    assert verdict.reason == "missing manifest"


def test_an_unauthenticated_artifact_is_blocked_never_verified() -> None:
    # build() refuses such a receipt outright (#2100 review F1), so these three start from a sound
    # manifest and change the field the verifier must catch.
    manifest = manifest_of()
    manifest["provenance"] = {"authenticated": False, "run_id": 4099, "run_attempt": 1}
    reseal(manifest)
    verdict = verify(WEEKLY, tree=FakeTree(), manifest=manifest, today=NOW)
    assert verdict.state == "BLOCKED"
    assert "not authenticated" in verdict.reason


def test_a_run_without_identity_is_blocked() -> None:
    manifest = manifest_of()
    manifest["provenance"] = {"authenticated": True}
    reseal(manifest)
    verdict = verify(WEEKLY, tree=FakeTree(), manifest=manifest, today=NOW)
    assert verdict.state == "BLOCKED"
    assert "run identity" in verdict.reason


def test_a_checkpoint_that_did_not_pass_is_blocked() -> None:
    manifest = manifest_of()
    manifest["verdict"] = "BLOCKED"
    reseal(manifest)
    verdict = verify(WEEKLY, tree=FakeTree(), manifest=manifest, today=NOW)
    assert verdict.state == "BLOCKED"
    assert "not PASS" in verdict.reason


def test_a_weekly_checkpoint_expires_after_one_year() -> None:
    manifest = manifest_of(created="2025-10-01T09:00:00+00:00")
    verdict = verify(WEEKLY, tree=FakeTree(), manifest=manifest, today=NOW)
    assert verdict.state == "BLOCKED"
    assert "expired" in verdict.reason
    assert "weekly" in verdict.reason
    assert verdict.expires_at == datetime(2026, 10, 1, 9, 0, tzinfo=UTC)


def test_a_biweekly_candidate_waits_for_two_stable_releases_and_a_year() -> None:
    created = datetime(2026, 1, 13, tzinfo=UTC)
    one = [("ppma-v0.1.0", created + timedelta(days=30))]
    two = [*one, ("ppma-v0.2.0", created + timedelta(days=400))]
    assert window("biweekly", created, []) is None
    assert window("biweekly", created, one) is None
    assert window("biweekly", created, two) == created + timedelta(days=400)
    assert window("weekly", created, two) == datetime(2027, 1, 13, tzinfo=UTC)


def test_a_biweekly_kept_by_its_releases_is_not_expired_by_the_calendar() -> None:
    manifest = manifest_of(CANDIDATE, created="2026-01-13T00:00:00+00:00")
    releases = [("ppma-v0.1.0", datetime(2026, 2, 1, tzinfo=UTC))]
    verdict = verify(
        CANDIDATE,
        tree=FakeTree(releases=releases),
        manifest=manifest,
        today=datetime(2030, 1, 1, tzinfo=UTC),
    )
    assert verdict.state == "VERIFIED", verdict.reason
    assert verdict.expires_at is None


def test_a_nightly_tag_is_not_a_checkpoint() -> None:
    verdict = verify("ppma-v0.0.42", tree=FakeTree(), manifest=None, today=NOW)
    assert verdict.state == "BLOCKED"
    assert verdict.reason == "not a checkpoint tag"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def _repository(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "ci@example.invalid")
    _git(root, "config", "user.name", "CI")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "tests/scenarios/demo").mkdir(parents=True)
    (root / "tests/scenarios/demo/case.yaml").write_text("id: demo\n", encoding="utf-8")
    (root / "tests/scenarios/demo/fixtures").mkdir()
    (root / "tests/scenarios/demo/fixtures/input.txt").write_text("hello\n", encoding="utf-8")
    # Fixtures at another depth, and right under the case tree: the pin must cover every one.
    (root / "tests/scenarios/other/deep/fixtures").mkdir(parents=True)
    (root / "tests/scenarios/other/deep/fixtures/input.txt").write_text("deep\n", encoding="utf-8")
    (root / "tests/scenarios/fixtures").mkdir()
    (root / "tests/scenarios/fixtures/top.txt").write_text("top\n", encoding="utf-8")
    (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "case tree")
    _git(root, "tag", WEEKLY)


def test_the_cli_builds_then_verifies_against_a_real_tag(tmp_path: Path) -> None:
    _repository(tmp_path)
    sha = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    said = tmp_path / "receipt.json"
    said.write_text(json.dumps(receipt()), encoding="utf-8")
    out = tmp_path / MANIFEST_DIR / f"{WEEKLY}.json"
    argv = ["--root", str(tmp_path)]
    assert (
        main(["build", WEEKLY, "--sha", sha, "--receipt", str(said), "--out", str(out), *argv]) == 0
    )
    assert out.exists()
    today = NOW.isoformat()
    assert main(["verify", WEEKLY, *argv, "--today", today]) == 0
    # A case tree that changed after the tag is STALE, and the verifier leaves it alone.
    (tmp_path / "tests/scenarios/demo/case.yaml").write_text("id: reworked\n", encoding="utf-8")
    _git(tmp_path, "commit", "-q", "-am", "rework")
    assert main(["verify", WEEKLY, *argv, "--today", today]) == 0
    # ...only the tag's own tree counts, so tag the new commit to see it change.
    _git(tmp_path, "tag", "-f", WEEKLY)
    assert main(["verify", WEEKLY, *argv, "--today", today]) == 2


def test_a_receipt_without_a_pin_cannot_build_a_manifest() -> None:
    """'None' is a non-empty string: a missing pin must stop the build (#2100 review F1)."""
    for key in ("backend", "model", "judge", "runner_environment"):
        broken = receipt()
        del broken["pins"][key]
        with pytest.raises(ValueError, match=key.replace("_", " ")):
            build(WEEKLY, tree=FakeTree(), receipt=broken, sha=A)
    blank = receipt()
    blank["pins"]["judge"] = "   "
    with pytest.raises(ValueError, match="judge pin"):
        build(WEEKLY, tree=FakeTree(), receipt=blank, sha=A)
    for key in ("version", "verdict"):
        broken = receipt()
        del broken[key]
        with pytest.raises(ValueError, match=key):
            build(WEEKLY, tree=FakeTree(), receipt=broken, sha=A)


def test_a_build_that_cannot_record_its_environment_publishes_nothing(tmp_path: Path) -> None:
    said = tmp_path / "receipt.json"
    said.write_text(json.dumps(receipt(pins={"runner_environment": "f" * 64})), encoding="utf-8")
    out = tmp_path / "manifest.json"
    code = main(["build", WEEKLY, "--sha", A, "--receipt", str(said), "--out", str(out)])
    assert code == 3
    assert not out.exists()


def test_a_tree_git_cannot_read_is_blocked_not_stale(tmp_path: Path) -> None:
    """An empty listing hashes to a valid-looking digest; a failure is not a digest of nothing."""
    tree = git_tree(tmp_path)  # not a repository at all
    with pytest.raises(TreeUnreadable):
        tree.digest(A, ["tests/scenarios"])
    manifest = build(WEEKLY, tree=FakeTree(), receipt=receipt(), sha=A)
    verdict = verify(WEEKLY, tree=tree, manifest=manifest, today=NOW)
    assert verdict.state == "BLOCKED"
    assert verdict.reason.startswith("missing tag") or "cannot read the tree" in verdict.reason


def test_a_build_against_an_unreadable_tree_is_blocked(tmp_path: Path) -> None:
    said = tmp_path / "receipt.json"
    said.write_text(json.dumps(receipt()), encoding="utf-8")
    out = tmp_path / "manifest.json"
    code = main(
        [
            "build",
            WEEKLY,
            "--sha",
            A,
            "--receipt",
            str(said),
            "--out",
            str(out),
            "--root",
            str(tmp_path),
        ]
    )
    assert code == 3
    assert not out.exists()


def test_a_build_for_a_tag_that_names_another_commit_publishes_nothing() -> None:
    """The digests would describe a tree the tag does not name, so it could never verify."""
    with pytest.raises(ValueError, match="tag names another SHA"):
        build(WEEKLY, tree=FakeTree(commit=B), receipt=receipt(), sha=A)


def test_a_build_before_the_tag_exists_is_still_allowed() -> None:
    manifest = build(WEEKLY, tree=FakeTree(commit=None), receipt=receipt(), sha=A)
    assert manifest["sha"] == A


def test_a_manifest_that_is_not_utf8_is_blocked_not_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    path.write_bytes(b'{"schema": "\xff\xfe"}')
    code = main(["verify", WEEKLY, "--manifest", str(path), "--root", str(tmp_path)])
    assert code == 3


class RepoApi:
    """A REST API answered by a local repository: the reads ``ApiTree`` makes, from git objects.

    The point is that the API path and the clone path are compared against the *same* repository,
    so the test proves the REST reader answers what ``git ls-tree -r -z`` prints.
    """

    def __init__(self, root: Path, *, truncated: bool = False) -> None:
        self.root = root
        self.truncated = truncated
        self.calls: list[str] = []

    def _git(self, *args: str) -> str | None:
        done = subprocess.run(
            ["git", "-C", str(self.root), *args], check=False, capture_output=True, text=True
        )
        return done.stdout if done.returncode == 0 else None

    def call(self, method: str, path: str, body: Any = None) -> Any:
        assert method == "GET"
        self.calls.append(path)
        missing = urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
        if path.startswith("/git/ref/tags/"):
            tag = urllib.parse.unquote(path.removeprefix("/git/ref/tags/"))
            ident = self._git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}")
            kind = self._git("cat-file", "-t", f"refs/tags/{tag}")
            if ident is None or kind is None:
                raise missing
            return {"object": {"type": kind.strip(), "sha": ident.strip()}}
        if path.startswith("/git/tags/"):
            ident = path.removeprefix("/git/tags/")
            body_text = self._git("cat-file", "-p", ident)
            if body_text is None:
                raise missing
            header, _, message = body_text.partition("\n\n")
            fields = dict(line.split(" ", 1) for line in header.splitlines() if " " in line)
            return {
                "object": {"type": fields.get("type", ""), "sha": fields.get("object", "")},
                "message": message,
            }
        if path.startswith("/git/commits/"):
            ident = path.removeprefix("/git/commits/")
            if self._git("cat-file", "-t", ident) != "commit\n":
                raise missing
            tree = (self._git("rev-parse", f"{ident}^{{tree}}") or "").strip()
            shown = (self._git("log", "-1", "--format=%cI", ident) or "").strip()
            # The API answers UTC; git prints the committer's own offset.
            if shown:
                shown = datetime.fromisoformat(shown).astimezone(UTC).isoformat()
            return {"sha": ident, "tree": {"sha": tree}, "committer": {"date": shown}}
        if path.startswith("/git/trees/"):
            ident = path.removeprefix("/git/trees/").split("?", 1)[0]
            listed = self._git("ls-tree", "-r", "-z", ident)
            if listed is None:
                raise missing
            entries = []
            for record in listed.split("\0"):
                if not record:
                    continue
                head, _, name = record.partition("\t")
                mode, kind, ident_sha = head.split(" ")
                entries.append({"path": name, "mode": mode, "type": kind, "sha": ident_sha})
            return {"tree": entries, "truncated": self.truncated}
        if path == "/git/matching-refs/tags/ppma-v":
            listed = self._git("for-each-ref", "--format=%(refname)", "refs/tags/ppma-v*")
            return [{"ref": name} for name in (listed or "").split()]
        raise AssertionError(f"unexpected {method} {path}")


def _api_repository(root: Path) -> dict[str, str]:
    """A repository shaped like the checkpoint's inputs, with a lightweight and an annotated tag."""
    _repository(root)
    _git(root, "tag", "-a", "ppma-v0.1.0", "-m", "stable one")
    head = (
        subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    ).strip()
    return {"head": head, "tag": WEEKLY, "annotated": "ppma-v0.1.0"}


def test_the_api_tree_hashes_what_a_clone_hashes(tmp_path: Path) -> None:
    """#518: the lanes cannot run git, so the REST reader must answer git's own digests."""
    named = _api_repository(tmp_path)
    api = api_tree(RepoApi(tmp_path))
    for paths in (["tests/scenarios"], ["uv.lock"], ["tests/scenarios/**/fixtures"]):
        assert api.digest(named["head"], paths) == tree_digest(tmp_path, named["head"], paths)
    # ...and the tag resolves to the commit and the annotation it names, as git does.
    assert api.sha(named["tag"]) == named["head"]
    assert api.sha("weekly-2026-01-01") is None
    assert api.annotation(named["tag"]) is None
    assert api.annotation(named["annotated"]) is not None
    assert "stable one" in str(api.annotation(named["annotated"]))
    assert [name for name, _ in api.stable_releases()] == ["ppma-v0.1.0"]


def test_a_manifest_built_through_the_api_verifies_against_the_clone(tmp_path: Path) -> None:
    """The publisher writes digests with the API; the verifier later recomputes them with git."""
    named = _api_repository(tmp_path)
    manifest = build(
        named["tag"], tree=api_tree(RepoApi(tmp_path)), receipt=receipt(), sha=named["head"]
    )
    verdict = verify(named["tag"], tree=git_tree(tmp_path), manifest=manifest, today=NOW)
    assert verdict.state == "VERIFIED", verdict.reason


def test_an_api_listing_that_was_truncated_is_unreadable(tmp_path: Path) -> None:
    """A partial listing would hash to a confident digest of less than the tree."""
    named = _api_repository(tmp_path)
    with pytest.raises(TreeUnreadable, match="incomplete"):
        api_tree(RepoApi(tmp_path, truncated=True)).digest(named["head"], ["tests/scenarios"])


def test_an_api_object_that_is_not_there_is_unreadable_not_stale(tmp_path: Path) -> None:
    _api_repository(tmp_path)
    tree = api_tree(RepoApi(tmp_path))
    assert tree.sha("weekly-2026-01-01") is None
    with pytest.raises(TreeUnreadable, match="cannot read the tree"):
        tree.digest("0" * 40, ["tests/scenarios"])


def test_a_pathspec_the_api_reader_does_not_understand_is_refused(tmp_path: Path) -> None:
    named = _api_repository(tmp_path)
    tree = api_tree(RepoApi(tmp_path))
    for spec in ("tests/*", "tests/scenarios/**/**/fixtures", "**/fixtures"):
        with pytest.raises(TreeUnreadable, match="unsupported pathspec"):
            tree.digest(named["head"], [spec])


def test_an_api_entry_the_reader_cannot_hash_makes_the_tree_unreadable(tmp_path: Path) -> None:
    named = _api_repository(tmp_path)

    class Broken(RepoApi):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            answer = super().call(method, path, body)
            if path.startswith("/git/trees/"):
                answer["tree"] = [{"path": "x", "mode": "100644", "type": "blob", "sha": "short"}]
            return answer

    with pytest.raises(TreeUnreadable, match="unreadable"):
        api_tree(Broken(tmp_path)).digest(named["head"], ["tests/scenarios"])


def _head(root: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_the_fixtures_pin_covers_the_fixtures_ls_tree_would_miss(tmp_path: Path) -> None:
    """``ls-tree`` expands no wildcard: handed the glob it prints nothing, and an empty pin
    would claim the fixtures were covered when they were not."""
    _repository(tmp_path)
    head = _head(tmp_path)
    shown = subprocess.run(
        ["git", "-C", str(tmp_path), "ls-tree", "-r", "-z", head, "--", FIXTURE_GLOB],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert shown == ""
    digest = tree_digest(tmp_path, head, [FIXTURE_GLOB])
    assert digest != hashlib.sha256(b"").hexdigest()
    # A fixture at another depth is in the pin...
    (tmp_path / "tests/scenarios/other/deep/fixtures/input.txt").write_text(
        "changed\n", encoding="utf-8"
    )
    _git(tmp_path, "commit", "-q", "-am", "deeper fixture")
    deeper = tree_digest(tmp_path, _head(tmp_path), [FIXTURE_GLOB])
    assert deeper != digest
    # ...and so is one sitting right under the case tree (`**` covers zero components).
    (tmp_path / "tests/scenarios/fixtures/top.txt").unlink()
    _git(tmp_path, "commit", "-q", "-am", "no top fixture")
    assert tree_digest(tmp_path, _head(tmp_path), [FIXTURE_GLOB]) != deeper


def test_a_release_committed_in_another_offset_still_counts(tmp_path: Path) -> None:
    """A commit records its author's offset; dropping it would shrink a retention window."""
    _repository(tmp_path)
    offset = {**os.environ, "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+08:00"}
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-q", "--allow-empty", "-m", "release"],
        check=True,
        capture_output=True,
        text=True,
        env=offset,
    )
    _git(tmp_path, "tag", "ppma-v0.2.0")
    releases = dict(git_tree(tmp_path).stable_releases())
    assert releases["ppma-v0.2.0"] == datetime(2025, 12, 31, 16, 0, tzinfo=UTC)
