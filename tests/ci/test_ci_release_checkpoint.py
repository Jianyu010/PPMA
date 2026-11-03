"""The durable checkpoint manifest of a frozen biweekly candidate (#2100)."""

from __future__ import annotations

import hashlib
import io
import json
import urllib.error
import zipfile
from collections.abc import Mapping
from datetime import UTC, date, datetime
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from scripts import (
    ci_checkpoint,
    ci_checkpoint_manifest,
    ci_release_checkpoint,
    ci_release_evidence,
)
from scripts.ci_cadence import CANDIDATE_PINS
from scripts.ci_gate import GitHub
from scripts.ci_release import Frozen

TAG = "biweekly-candidate-2026-10-27"
SHA = "c" * 40
TREE = "1" * 40
TAG_OBJECT = "2" * 40
ENVIRONMENT = "e" * 64
EVIDENCE = "d" * 64
CUTOFF = "2026-10-27T14:00:00+00:00"
ENTRIES = [
    {"path": "pyproject.toml", "mode": "100644", "type": "blob", "sha": "3" * 40},
    {"path": "src/app.py", "mode": "100644", "type": "blob", "sha": "4" * 40},
    {
        "path": "tests/scenarios/demo/fixtures/input.json",
        "mode": "100644",
        "type": "blob",
        "sha": "5" * 40,
    },
    {"path": "uv.lock", "mode": "100644", "type": "blob", "sha": "6" * 40},
]


def _annotation() -> str:
    return json.dumps(
        {"sha": SHA, "cutoff": CUTOFF, "pins": {name: "b" * 64 for name in CANDIDATE_PINS}},
        sort_keys=True,
    )


def _frozen() -> Frozen:
    return Frozen(TAG, SHA, "a" * 64, date(2026, 10, 27))


def _signoff() -> dict[str, Any]:
    return {"backend": "live", "model": "claude-sonnet-5-5", "verdict": "PASS"}


def _rows() -> list[dict[str, Any]]:
    return [
        {
            "id": "linux-desktop",
            "sha": SHA,
            "manifest_sha256": "a" * 64,
            "verified": True,
            "artifact_sha256": EVIDENCE,
            "result": "PASS",
        }
    ]


def _provenance() -> list[dict[str, Any]]:
    return [
        {
            "name": f"e2e-evidence-{SHA}-linux",
            "run_id": 500,
            "run_attempt": 1,
            "digest": "sha256:" + "f" * 64,
            "receipt": True,
        },
        {
            "name": "manual-signoff",
            "run_id": 900,
            "run_attempt": 1,
            "digest": "sha256:" + "f" * 64,
            "receipt": False,
        },
    ]


def _zip(document: Mapping[str, Any], name: str = "env.json") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, json.dumps(document))
    return buffer.getvalue()


class Fake(GitHub):
    """The handful of REST reads and writes a candidate's manifest makes."""

    def __init__(self, *, artifacts: list[dict[str, Any]] | None = None) -> None:
        super().__init__("Jianyu010/PPMA", "token")
        self.writes: list[tuple[str, str, Any]] = []
        self.artifacts = artifacts if artifacts is not None else []
        self.releases: list[dict[str, Any]] = []
        self.comments: list[str] = []
        self.assets: list[dict[str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body))
            if path == "/releases":
                made = {
                    "id": 77,
                    "html_url": "https://example/77",
                    "tag_name": body["tag_name"],
                }
                self.releases.append(made)
                return made
            if path == "/issues/1370/comments":
                self.comments.append(body["body"])
                return {"id": 1}
            return {}
        bare = path.split("?", 1)[0]
        if bare == f"/git/ref/tags/{TAG}":
            return {"ref": f"refs/tags/{TAG}", "object": {"type": "tag", "sha": TAG_OBJECT}}
        if bare == f"/git/tags/{TAG_OBJECT}":
            return {
                "tag": TAG,
                "message": _annotation(),
                "object": {"type": "commit", "sha": SHA},
            }
        if bare == f"/git/commits/{SHA}":
            return {
                "sha": SHA,
                "tree": {"sha": TREE},
                "committer": {"date": CUTOFF},
                "parents": [{"sha": "9" * 40}],
            }
        if bare == f"/git/trees/{TREE}":
            return {"sha": TREE, "truncated": False, "tree": ENTRIES}
        if bare == "/git/matching-refs/tags/ppma-v":
            return []
        if bare.startswith("/releases/tags/"):
            if self.releases:
                return self.releases[0]
            raise urllib.error.HTTPError(bare, 404, "Not Found", Message(), io.BytesIO(b""))
        if bare == "/releases/77/assets":
            return self.assets
        if bare == "/issues/1370/comments":
            return [{"id": index, "body": body} for index, body in enumerate(self.comments)]
        if bare == "/actions/runs/500/artifacts":
            return {"total_count": len(self.artifacts), "artifacts": self.artifacts}
        raise AssertionError(f"unexpected read {path}")


class Uploads:
    """What reached the uploads host, in place of the network."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.data: dict[str, bytes] = {}
        monkeypatch.setattr(ci_checkpoint_manifest, "_upload", self.upload)

    def upload(self, gh: Any, *, release_id: int, name: str, data: bytes) -> dict[str, Any]:
        self.data[name] = data
        return {"name": name}


def _environment_artifact(*, digest_of: bytes | None = None) -> tuple[dict[str, Any], bytes]:
    blob = digest_of if digest_of is not None else _zip({"environment_digest": ENVIRONMENT})
    digest = "sha256:" + hashlib.sha256(blob).hexdigest()
    return {"id": 9, "name": "preflight-500-1", "expired": False, "digest": digest}, blob


def _publish(
    api: Fake,
    monkeypatch: pytest.MonkeyPatch,
    *,
    download: Any = None,
    out: Path | None = None,
) -> tuple[dict[str, Any], Uploads]:
    uploads = Uploads(monkeypatch)
    result = ci_release_checkpoint.publish(
        api,
        frozen=_frozen(),
        version="0.2.0",
        signoff=_signoff(),
        rows=_rows(),
        provenance=_provenance(),
        out=out if out is not None else Path("manifest.json"),
        download=download or (lambda artifact_id: b""),
        today=datetime(2026, 11, 3, tzinfo=UTC),
    )
    return result, uploads


def test_a_frozen_candidate_publishes_a_manifest_that_verifies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    artifact, blob = _environment_artifact()
    api = Fake(artifacts=[artifact])
    result, uploads = _publish(
        api, monkeypatch, download=lambda artifact_id: blob, out=tmp_path / "manifest.json"
    )
    assert result["verdict"] == "VERIFIED"
    assert result["asset"] == f"{TAG}.json"
    published = json.loads(uploads.data[f"{TAG}.json"])
    assert published["pins"]["runner_environment"] == ENVIRONMENT
    assert published["pins"]["backend"] == "live"
    assert published["pins"]["judge"] == ci_checkpoint_manifest.NO_JUDGE
    assert published["artifacts"] == {"release-evidence": EVIDENCE}
    assert published["created_at"] == CUTOFF
    assert published["provenance"]["run_id"] == 500
    assert published["provenance"]["authenticated"] is True
    created = next(body for method, path, body in api.writes if path == "/releases")
    assert created["make_latest"] == "false"
    assert created["tag_name"] == TAG
    assert api.comments
    assert f"{TAG} {result['manifest_sha256']}" in api.comments[0]


def test_the_published_asset_verifies_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    artifact, blob = _environment_artifact()
    api = Fake(artifacts=[artifact])
    result, uploads = _publish(
        api, monkeypatch, download=lambda artifact_id: blob, out=tmp_path / "manifest.json"
    )
    api.assets.append({"id": 5, "name": f"{TAG}.json"})
    monkeypatch.setattr(
        ci_release_checkpoint, "_read_asset", lambda api, asset_id: uploads.data[f"{TAG}.json"]
    )
    attached = ci_release_checkpoint.attached(api, TAG)
    assert attached == json.loads(uploads.data[f"{TAG}.json"])
    verdict = ci_release_checkpoint.verify(api, tag=TAG, today=datetime(2026, 11, 3, tzinfo=UTC))
    assert verdict.state == "VERIFIED", verdict.reason
    assert verdict.digest == result["manifest_sha256"]


def test_a_candidate_without_an_authenticated_environment_publishes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    api = Fake(artifacts=[])
    with pytest.raises(ValueError, match="recorded no authenticated environment"):
        _publish(api, monkeypatch, out=tmp_path / "manifest.json")
    assert [path for _, path, _ in api.writes if path == "/releases"] == []


def test_an_attempt_without_a_preflight_artifact_falls_back_to_the_runs_only_one() -> None:
    """A partial "Re-run failed jobs" leaves the receipt on attempt 1 and no preflight on 2."""
    artifact, blob = _environment_artifact()
    api = Fake(artifacts=[artifact])
    assert (
        ci_release_checkpoint.environment(api, run_id=500, attempt=2, download=lambda _: blob)
        == ENVIRONMENT
    )


def test_two_preflight_artifacts_are_ambiguous_not_a_pick() -> None:
    first, blob = _environment_artifact()
    second = {**first, "id": 10}
    api = Fake(artifacts=[first, second])
    assert (
        ci_release_checkpoint.environment(api, run_id=500, attempt=2, download=lambda _: blob)
        is None
    )


def test_the_manifest_pins_what_the_owner_signed() -> None:
    """The real seam: the binding ``collect`` returns is the sign-off the publisher reads."""
    binding = ci_release_evidence._signoff_binding(
        [{"verdict": "PASS", "backend": "live", "model": "claude-sonnet-5-5"}], SHA, "a" * 64
    )
    assert binding is not None
    said = ci_release_checkpoint.receipt(
        version="0.2.0",
        created_at=datetime(2026, 10, 27, 14, 0, tzinfo=UTC),
        signoff=binding,
        rows=_rows(),
        run=(500, 1),
        environment_digest=ENVIRONMENT,
    )
    assert said["pins"]["backend"] == "live"
    assert said["pins"]["model"] == "claude-sonnet-5-5"


def test_a_binding_without_signed_pins_publishes_nothing() -> None:
    """Sign-offs that disagree name no single pin, and a pin is never invented."""
    binding = ci_release_evidence._signoff_binding(
        [
            {"verdict": "PASS", "backend": "live", "model": "a"},
            {"verdict": "PASS", "backend": "live", "model": "b"},
        ],
        SHA,
        "a" * 64,
    )
    assert binding is not None
    with pytest.raises(ValueError, match="model pin"):
        ci_release_checkpoint.receipt(
            version="0.2.0",
            created_at=datetime(2026, 10, 27, 14, 0, tzinfo=UTC),
            signoff=binding,
            rows=_rows(),
            run=(500, 1),
            environment_digest=ENVIRONMENT,
        )


def test_an_environment_artifact_that_does_not_match_its_digest_is_not_an_environment() -> None:
    artifact, blob = _environment_artifact()
    artifact["digest"] = "sha256:" + "0" * 64
    api = Fake(artifacts=[artifact])
    assert (
        ci_release_checkpoint.environment(api, run_id=500, attempt=1, download=lambda _: blob)
        is None
    )


def test_an_environment_without_a_digest_is_not_an_environment() -> None:
    artifact, blob = _environment_artifact(digest_of=_zip({"environment_digest": "unverified"}))
    api = Fake(artifacts=[artifact])
    assert (
        ci_release_checkpoint.environment(api, run_id=500, attempt=1, download=lambda _: blob)
        is None
    )


def test_the_receipt_refuses_evidence_that_names_no_single_digest() -> None:
    with pytest.raises(ValueError, match="single authenticated digest"):
        ci_release_checkpoint.receipt(
            version="0.2.0",
            created_at=datetime(2026, 10, 27, 14, 0, tzinfo=UTC),
            signoff=_signoff(),
            rows=[_rows()[0], {**_rows()[0], "artifact_sha256": "0" * 64}],
            run=(500, 1),
            environment_digest=ENVIRONMENT,
        )


def test_the_receipt_refuses_an_unsigned_environment() -> None:
    with pytest.raises(ValueError, match="environment digest"):
        ci_release_checkpoint.receipt(
            version="0.2.0",
            created_at=datetime(2026, 10, 27, 14, 0, tzinfo=UTC),
            signoff=_signoff(),
            rows=_rows(),
            run=(500, 1),
            environment_digest="unverified",
        )


def test_the_freeze_annotation_must_name_the_frozen_sha() -> None:
    tree = ci_checkpoint.api_tree(Fake())
    assert ci_release_checkpoint._frozen_annotation(tree, TAG, SHA)[0] == datetime(
        2026, 10, 27, 14, 0, tzinfo=UTC
    )
    with pytest.raises(ValueError, match="another SHA"):
        ci_release_checkpoint._frozen_annotation(tree, TAG, "0" * 40)


def test_a_receipt_run_is_the_newest_authenticated_receipt() -> None:
    """The sign-off run (900 here) is newer, but it never recorded an environment."""
    assert ci_release_checkpoint._receipt_run(_provenance()) == (500, 1)
    assert ci_release_checkpoint._receipt_run(
        [*_provenance(), {"name": "x", "run_id": 700, "run_attempt": 2, "receipt": True}]
    ) == (700, 2)
    assert (
        ci_release_checkpoint._receipt_run([{"name": "x", "run_id": 500, "receipt": False}]) is None
    )
    assert (
        ci_release_checkpoint._receipt_run([{"name": "x", "run_id": "500", "receipt": True}])
        is None
    )
