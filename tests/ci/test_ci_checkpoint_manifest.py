"""Offline tests for publishing a checkpoint manifest as a release asset (#2100).

No test reaches the network: the tree is an in-memory double, the GitHub client is a fake that
records calls, and the one upload function is patched.
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
from collections.abc import Mapping, Sequence
from datetime import datetime
from email.message import Message
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from scripts import ci_checkpoint, ci_checkpoint_manifest
from scripts.ci_checkpoint_manifest import publish, receipt
from scripts.ci_gate import GitHub

TAG = "weekly-2026-10-27"
SHA = "b" * 40
REPO = "Jianyu010/PPMA"
WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "weekly-checkpoint.yml"
EVIDENCE = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "cadence-evidence.yml"


class FakeTree:
    """The four tree answers, with digests a test can change between calls."""

    def __init__(self, *, commit: str | None = SHA, digests: Sequence[str] = ()) -> None:
        self.commit = commit
        self.digests = list(digests)
        self.calls = 0

    def sha(self, tag: str) -> str | None:
        return self.commit

    def digest(self, ref: str, paths: Sequence[str]) -> str:
        self.calls += 1
        if self.digests:
            return self.digests.pop(0)
        return "d" * 64

    def annotation(self, tag: str) -> str | None:
        return None

    def stable_releases(self) -> tuple[tuple[str, datetime], ...]:
        return ()


class FakeGH:
    """The release, asset and comment calls this publisher needs, recorded."""

    def __init__(self) -> None:
        self.repo = REPO
        self.token = "test-token"
        self.releases: dict[str, dict[str, Any]] = {}
        self.assets: dict[int, list[dict[str, Any]]] = {}
        self.deleted: list[int] = []
        self.uploads: list[tuple[int, str, bytes]] = []
        self.release_posts: list[dict[str, Any]] = []
        self.thread: list[dict[str, Any]] = []  # the #1370 conversation, ids and bodies
        self.patches: list[int] = []

    @property
    def comments(self) -> list[str]:
        return [str(item["body"]) for item in self.thread]

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method == "GET" and path.startswith("/releases/tags/"):
            tag = path.removeprefix("/releases/tags/")
            if tag not in self.releases:
                raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
            return self.releases[tag]
        if method == "POST" and path == "/releases":
            self.release_posts.append(dict(body))
            release = {
                "id": 900 + len(self.releases),
                "tag_name": body["tag_name"],
                "html_url": f"https://example.invalid/{body['tag_name']}",
            }
            self.releases[body["tag_name"]] = release
            self.assets[release["id"]] = []
            return release
        if method == "DELETE" and path.startswith("/releases/assets/"):
            asset_id = int(path.removeprefix("/releases/assets/"))
            self.deleted.append(asset_id)
            for items in self.assets.values():
                items[:] = [item for item in items if item["id"] != asset_id]
            return None
        if method == "POST" and path == "/issues/1370/comments":
            ident = len(self.thread) + 1
            self.thread.append({"id": ident, "body": body["body"]})
            return {"id": ident}
        if method == "PATCH" and path.startswith("/issues/comments/"):
            ident = int(path.removeprefix("/issues/comments/"))
            self.patches.append(ident)
            for item in self.thread:
                if item["id"] == ident:
                    item["body"] = body["body"]
                    return item
            raise AssertionError(f"no comment {ident}")
        raise AssertionError(f"unexpected {method} {path}")

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        if path.startswith("/releases/") and path.endswith("/assets"):
            release_id = int(path.removeprefix("/releases/").removesuffix("/assets"))
            return [dict(item) for item in self.assets.get(release_id, [])]
        if path == "/issues/1370/comments":
            return [dict(item) for item in self.thread]
        raise AssertionError(f"unexpected pages {path}")


def decision(**changes: Any) -> dict[str, Any]:
    """The checkpoint receipt `ci_cadence_checkpoint.advance` writes for a PASS."""
    value: dict[str, Any] = {
        "schema_version": 1,
        "source_run_id": 72,
        "source_attempt": 2,
        "source_sha": "a" * 40,
        "proven_nightly_sha": SHA,
        "proven_nightly_attempt": 3,
        "checkpoint": {"state": "PASS", "reason": "create-if-absent", "ref": TAG},
        "proof_manifest_sha256": "e" * 64,
        "environment_digest": "f" * 64,
        "version": "0.0.42",
        "backend": "openai-compat",
        "model": "openai/gpt-5.1",
        "judge": "none",
        "artifact_sha256": {"audit": "1" * 64, "weekly": "2" * 64, "weekly_fake": "3" * 64},
        "source_completed_at": "2026-10-27T19:30:00Z",
        "created": True,
        "biweekly_candidate": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
    }
    value.update(changes)
    return value


def publish_with(gh: FakeGH, tree: FakeTree, out: Path, **changes: Any) -> dict[str, Any]:
    def upload(client: Any, *, release_id: int, name: str, data: bytes) -> Mapping[str, Any]:
        gh.uploads.append((release_id, name, data))
        asset = {
            "id": 5000 + len(gh.uploads),
            "name": name,
            "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
        }
        gh.assets[release_id].append(asset)
        return asset

    with patch.object(ci_checkpoint_manifest, "_upload", side_effect=upload):
        return publish(cast(GitHub, gh), decision=decision(**changes), tree=tree, out=out)


def test_the_receipt_maps_a_pass_decision_to_the_build_receipt() -> None:
    said = receipt(decision())
    assert said["version"] == "0.0.42"
    assert said["created_at"] == "2026-10-27T19:30:00Z"
    assert said["pins"] == {
        "runner_environment": "f" * 64,
        "backend": "openai-compat",
        "model": "openai/gpt-5.1",
        "judge": "none",
    }
    assert said["artifacts"] == {
        "audit": "1" * 64,
        "weekly": "2" * 64,
        "weekly_fake": "3" * 64,
    }
    assert said["verdict"] == "PASS"
    assert said["provenance"] == {"authenticated": True, "run_id": 72, "run_attempt": 2}


def test_only_a_pass_with_a_weekly_tag_can_publish() -> None:
    cases: tuple[tuple[dict[str, Any], str], ...] = (
        ({"checkpoint": {"state": "BLOCKED", "reason": "x", "ref": None}}, "only a PASS"),
        ({"checkpoint": {"state": "SKIPPED", "reason": "x", "ref": None}}, "only a PASS"),
        ({"checkpoint": {}}, "only a PASS"),
        (
            {
                "checkpoint": {
                    "state": "PASS",
                    "reason": "x",
                    "ref": "biweekly-candidate-2026-11-03",
                }
            },
            "weekly checkpoint tag",
        ),
        ({"checkpoint": None}, "only a PASS"),
        ({"proven_nightly_sha": None}, "proven Nightly SHA"),
        ({"proven_nightly_sha": "b" * 39}, "proven Nightly SHA"),
        ({"environment_digest": "unverified"}, "runner environment digest"),
        ({"source_completed_at": "2026-10-27T19:30:00+08:00"}, "UTC completion time"),
        ({"source_completed_at": None}, "UTC completion time"),
        ({"artifact_sha256": {}}, "artifact digests are incomplete"),
        ({"artifact_sha256": {"weekly": "0" * 63}}, "artifact digests are incomplete"),
        ({"version": ""}, "version is not a printable label"),
        ({"version": "0.0.42\x00"}, "version is not a printable label"),
        ({"version": "9" * 41}, "version is not a printable label"),
        ({"backend": None}, "no backend pin"),
        ({"model": "ghp_" + "a" * 30}, "model pin is not a printable label"),
        ({"judge": "  "}, "judge pin is not a printable label"),
    )
    for broken, message in cases:
        with pytest.raises(ValueError, match=message):
            receipt(decision(**broken))


def test_publish_attaches_one_manifest_and_comments_once(tmp_path: Path) -> None:
    gh, tree = FakeGH(), FakeTree()
    out = tmp_path / "result" / f"{TAG}.json"
    first = publish_with(gh, tree, out)
    assert first["verdict"] == "VERIFIED"
    assert first["asset_state"] == "attached"
    assert first["index_comment"] == "posted"
    assert out.exists()
    manifest = json.loads(out.read_text(encoding="utf-8"))
    assert first["manifest_sha256"] == manifest["manifest_sha256"]
    assert manifest["tag"] == TAG
    assert manifest["sha"] == SHA
    assert manifest["pins"]["backend"] == "openai-compat"
    assert set(manifest["artifacts"]) == {"audit", "weekly", "weekly_fake"}
    assert manifest["provenance"] == {"authenticated": True, "run_id": 72, "run_attempt": 2}
    assert len(gh.release_posts) == 1
    assert gh.release_posts[0]["tag_name"] == TAG
    assert gh.release_posts[0]["make_latest"] == "false"
    assert gh.release_posts[0]["draft"] is False
    assert len(gh.uploads) == 1
    # The published asset is the tag's own name, whatever the local copy is called.
    assert first["asset"] == f"{TAG}.json"
    assert gh.uploads[0][1] == f"{TAG}.json"
    assert len(gh.comments) == 1
    marker = f"{ci_checkpoint_manifest.COMMENT_MARKER}{TAG} {first['manifest_sha256']} -->"
    assert gh.comments[0].startswith(marker)
    assert first["manifest_sha256"] in gh.comments[0]

    # The same decision again is idempotent: no second release, asset or comment.
    again = publish_with(gh, FakeTree(), out)
    assert again["asset_state"] == "unchanged"
    assert again["index_comment"] == "present"
    assert len(gh.release_posts) == 1
    assert len(gh.uploads) == 1
    assert len(gh.comments) == 1
    assert gh.deleted == []


def test_a_replaced_manifest_also_repins_the_index_digest(tmp_path: Path) -> None:
    """#2286 F2: the comment must name the asset that is published, not the one it replaced."""
    gh = FakeGH()
    out = tmp_path / f"{TAG}.json"
    first = publish_with(gh, FakeTree(), out)
    second = publish_with(gh, FakeTree(), out, model="openai/gpt-5.2")
    assert second["manifest_sha256"] != first["manifest_sha256"]
    assert second["asset_state"] == "attached"
    assert second["index_comment"] == "updated"
    assert gh.patches == [1]
    assert len(gh.comments) == 1
    repinned = f"{ci_checkpoint_manifest.COMMENT_MARKER}{TAG} {second['manifest_sha256']} -->"
    assert gh.comments[0].startswith(repinned)
    assert first["manifest_sha256"] not in gh.comments[0]


def test_a_differently_named_local_copy_still_publishes_the_tag_name(tmp_path: Path) -> None:
    gh = FakeGH()
    out = tmp_path / "manifest.json"
    result = publish_with(gh, FakeTree(), out)
    assert out.exists()
    assert result["asset"] == f"{TAG}.json"
    assert [item["name"] for items in gh.assets.values() for item in items] == [f"{TAG}.json"]
    assert gh.comments[0].count(f"`{TAG}.json`") == 1


def test_a_release_that_already_exists_is_reused(tmp_path: Path) -> None:
    gh = FakeGH()
    gh.releases[TAG] = {"id": 77, "tag_name": TAG, "html_url": "https://example.invalid/x"}
    gh.assets[77] = []
    result = publish_with(gh, FakeTree(), tmp_path / f"{TAG}.json")
    assert result["release"] == "https://example.invalid/x"
    assert gh.release_posts == []
    assert gh.uploads[0][0] == 77


def test_a_different_asset_for_the_same_tag_is_replaced(tmp_path: Path) -> None:
    gh = FakeGH()
    gh.releases[TAG] = {"id": 77, "tag_name": TAG, "html_url": "https://example.invalid/x"}
    gh.assets[77] = [{"id": 501, "name": f"{TAG}.json", "digest": "sha256:" + "0" * 64}]
    result = publish_with(gh, FakeTree(), tmp_path / f"{TAG}.json")
    assert result["asset_state"] == "attached"
    assert gh.deleted == [501]
    assert [item["name"] for item in gh.assets[77]] == [f"{TAG}.json"]


def test_a_manifest_that_does_not_verify_is_never_published(tmp_path: Path) -> None:
    # build() reads three digests, verify() three more: a tree that changes between them makes
    # the manifest STALE, exactly as a moved tree would months later.
    gh = FakeGH()
    out = tmp_path / f"{TAG}.json"
    tree = FakeTree(digests=["d" * 64] * 3 + ["e" * 64] * 3)
    with pytest.raises(RuntimeError, match="does not verify"):
        publish_with(gh, tree, out)
    assert not out.exists()
    assert gh.release_posts == []
    assert gh.uploads == []
    assert gh.comments == []


def test_the_receipt_pins_the_model_that_really_ran() -> None:
    # #2286 F1: the scenarios step resolves an unset `vars.SOAK_MODEL` to the default model, so
    # a receipt that read only SOAK_MODEL would record no model on the default configuration.
    text = EVIDENCE.read_text(encoding="utf-8")
    assert "RESOLVED_MODEL: ${{ steps.scenarios.outputs.resolved_model }}" in text
    assert 'os.environ.get("RESOLVED_MODEL") or os.environ.get("SOAK_MODEL", "")' in text


def test_the_workflow_publishes_from_the_tag_without_running_checkpoint_code() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "actions/checkout" not in text
    assert "ci_checkpoint_manifest.py" in text
    assert "ci_checkpoint.py" in text
    assert "steps.checkpoint.outcome == 'success'" in text
    assert '--out "$RUNNER_TEMP/weekly-checkpoint-result/$tag.json"' in text
    # #518: these runners cannot reach github.com for git, so the tree is read through the API
    # (the script builds it itself) and the step never clones, fetches or checks anything out.
    assert "git init" not in text
    assert "git -C" not in text
    assert "fetch -q" not in text
    assert "--root" not in text
    assert "issues: write" in text
    assert text.index("issues: write") > text.index("jobs:")
    # The published manifest and its receipt travel with the checkpoint artifact.
    assert "path: ${{ runner.temp }}/weekly-checkpoint-result/" in text


def test_the_command_reads_the_tag_through_the_api(tmp_path: Path, monkeypatch: Any) -> None:
    """#518: the lane's runners cannot run git, so the default tree is the REST one."""
    gh = FakeGH()
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    said = tmp_path / "checkpoint.json"
    said.write_text(json.dumps(decision()), encoding="utf-8")
    out = tmp_path / "result" / f"{TAG}.json"
    asked: list[Any] = []

    def api_tree(api: Any) -> FakeTree:
        asked.append(api)
        return FakeTree()

    def upload(client: Any, *, release_id: int, name: str, data: bytes) -> Mapping[str, Any]:
        gh.uploads.append((release_id, name, data))
        asset = {"id": 5000 + len(gh.uploads), "name": name, "digest": None}
        gh.assets[release_id].append(asset)
        return asset

    monkeypatch.setattr(sys, "argv", ["publish", "--decision", str(said), "--out", str(out)])
    with (
        patch.object(ci_checkpoint_manifest, "GitHub", return_value=cast(GitHub, gh)),
        patch.object(ci_checkpoint, "api_tree", side_effect=api_tree),
        patch.object(
            ci_checkpoint,
            "git_tree",
            side_effect=AssertionError("the lane must not run git"),
        ),
        patch.object(ci_checkpoint_manifest, "_upload", side_effect=upload),
    ):
        assert ci_checkpoint_manifest.main() == 0
    assert asked == [gh]
    assert out.exists()
