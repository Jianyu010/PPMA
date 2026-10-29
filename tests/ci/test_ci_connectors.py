"""Signed connector assets on the newest releases (scripts/ci_connectors.py, #543)."""

from __future__ import annotations

import base64
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from ppma_bridge import connector_download
from ppma_bridge.connector_download import Unavailable, verify_index

from scripts.ci_connectors import (
    INDEX,
    KEY_ENV,
    PUBLIC_KEY,
    SIGNATURE,
    Assets,
    attach_all,
    build_wheels,
    connector_dirs,
    describe,
    index_bytes,
    main,
    sign,
)
from scripts.ci_gate import GitHub

ROOT = Path(__file__).resolve().parents[2]
SIGNER = Ed25519PrivateKey.generate()
KEY = base64.b64encode(
    SIGNER.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
).decode()
PUBLIC = base64.b64encode(SIGNER.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def wheel(out: Path, app: str, version: str = "0.1.0") -> Path:
    dist = f"ppma_{app}-{version}.dist-info"
    path = out / f"ppma_{app}-{version}-py3-none-any.whl"
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"ppma_{app}/__init__.py", "")
        archive.writestr(
            f"{dist}/METADATA",
            f"Metadata-Version: 2.1\nName: ppma-{app}\nVersion: {version}\n"
            f"Summary: The {app} connector\nRequires-Dist: httpx>=0.27\n",
        )
        archive.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\n")
        archive.writestr(f"{dist}/entry_points.txt", f"[ppma.connectors]\n{app} = ppma_{app}:d\n")
    return path


class FakeAssets:
    def __init__(self, *tags: str, present: dict[str, list[str]] | None = None) -> None:
        self.tags = list(tags)
        self.present = {
            tag: [{"name": name, "id": n} for n, name in enumerate((present or {}).get(tag, []))]
            for tag in tags
        }
        self.uploaded: dict[str, bytes] = {}
        self.order: list[str] = []
        self.deleted: list[str] = []

    def newest_tags(self) -> list[str]:
        return self.tags

    def release(self, tag: str) -> dict[str, Any] | None:
        return {
            "assets": self.present[tag],
            "upload_url": f"https://uploads.example/{tag}/{{?name}}",
        }

    def delete(self, asset: dict[str, Any]) -> None:
        self.deleted.append(asset["name"])

    def upload(self, release: dict[str, Any], name: str, data: bytes) -> None:
        tag = str(release["upload_url"]).split("/")[3]
        self.order.append(name)
        self.uploaded[name] = data
        self.uploaded[f"{tag}/{name}"] = data


def test_the_shipped_connectors_are_the_ones_with_an_entry_point() -> None:
    found = {path.name for path in connector_dirs(ROOT)}
    assert {"gcal", "gmail"} <= found
    assert "eventkit" not in found  # a native app, not a hosted connector


def run(assets: FakeAssets, build: Any) -> list[str]:
    return attach_all(
        assets,  # type: ignore[arg-type]
        KEY,
        tree_of=lambda tag, dest: dest,
        build=build,
        public=PUBLIC,
    )


def test_a_signed_index_verifies_in_the_bridge_and_names_each_wheel(tmp_path: Path) -> None:
    built = [wheel(tmp_path, "gmail"), wheel(tmp_path, "gcal")]
    assets = FakeAssets("ppma-v1.2.0")
    assert run(assets, lambda tree, out: built) == [
        "connectors: attached gcal, gmail to ppma-v1.2.0"
    ]
    # The index goes up last, so a release that has one is complete.
    assert assets.order[-2:] == [SIGNATURE, INDEX]

    index = verify_index(
        assets.uploaded[INDEX],
        assets.uploaded[SIGNATURE],
        tag="ppma-v1.2.0",
        installed="1.2.0",
        key=PUBLIC,
    )
    assert [row.app for row in index.connectors] == ["gcal", "gmail"]
    for row in index.connectors:
        assert row.ppma == "1.2.0"
        assert row.sha256 == hashlib.sha256(assets.uploaded[row.wheel]).hexdigest()
        assert row.requires == ["httpx>=0.27"]
    with pytest.raises(Unavailable):
        verify_index(
            assets.uploaded[INDEX],
            assets.uploaded[SIGNATURE],
            tag="ppma-v1.3.0",
            installed="1.3.0",
            key=PUBLIC,
        )


def test_complete_releases_are_left_alone_and_older_partial_ones_are_redone(
    tmp_path: Path,
) -> None:
    def nothing(tree: Path, out: Path) -> list[Path]:
        raise AssertionError("nothing to build")

    done = FakeAssets("ppma-v1.2.0", present={"ppma-v1.2.0": [INDEX]})
    assert "already has" in run(done, nothing)[0]
    assert done.order == []
    assert run(FakeAssets(), nothing) == ["connectors: no release yet"]

    # The newest release is complete; an older one whose run failed half-way is repaired.
    built = [wheel(tmp_path, "gcal")]
    partial = FakeAssets(
        "ppma-v1.3.0",
        "ppma-v1.2.0",
        present={"ppma-v1.3.0": [INDEX], "ppma-v1.2.0": [built[0].name, SIGNATURE]},
    )
    said = run(partial, lambda tree, out: built)
    assert "already has" in said[0]
    assert said[1] == "connectors: attached gcal to ppma-v1.2.0"
    assert sorted(partial.deleted) == sorted([built[0].name, SIGNATURE])
    assert {f"ppma-v1.2.0/{n}" for n in (built[0].name, SIGNATURE, INDEX)} <= set(partial.uploaded)


def test_a_key_that_is_not_the_bridges_signs_nothing(tmp_path: Path) -> None:
    assets = FakeAssets("ppma-v1.2.0")
    with pytest.raises(ValueError, match="does not match"):
        attach_all(
            assets,  # type: ignore[arg-type]
            KEY,
            tree_of=lambda tag, dest: dest,
            build=lambda tree, out: [wheel(tmp_path, "gcal")],
        )
    assert assets.order == []
    assert sign(KEY, b"x", PUBLIC)


def test_the_script_and_the_bridge_name_the_same_public_key() -> None:
    assert PUBLIC_KEY == connector_download.PUBLIC_KEY


def test_a_connector_whose_name_is_not_an_app_id_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not an app id"):
        describe(wheel(tmp_path, "google-calendar"), "1.2.0")


def test_builds_never_see_the_signing_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, str]] = []

    def fake_run(command: list[str], **kw: Any) -> Any:
        seen.append(kw["env"])
        return type("Done", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setenv(KEY_ENV, KEY)
    monkeypatch.setattr("scripts.ci_connectors.subprocess.run", fake_run)
    build_wheels(ROOT, tmp_path)
    assert seen
    assert all(KEY_ENV not in env for env in seen)


def test_the_index_refuses_a_connector_built_twice(tmp_path: Path) -> None:
    rows = [describe(wheel(tmp_path / "a", "gcal"), "1.2.0")] * 2
    with pytest.raises(ValueError, match="built twice"):
        index_bytes("ppma-v1.2.0", "1.2.0", rows)
    assert json.loads(index_bytes("ppma-v1.2.0", "1.2.0", rows[:1]))["ppma"] == "1.2.0"


def test_without_the_key_nothing_is_attached(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PPMA_CONNECTOR_SIGNING_KEY", raising=False)
    assert main([]) == 0
    assert "not set" in capsys.readouterr().out


def test_every_recent_release_gets_connectors_stable_or_nightly() -> None:
    """A nightly tag ``ppma-vX.Y.Z`` (Z > 0) is a release of its own (ADR-0021 Amendments 14 and
    19): each index names its tag's version, so a nightly install downloads from it."""

    def assets(names: list[str]) -> Assets:
        class Tags(GitHub):
            def call(self, method: str, path: str, body: Any = None) -> Any:
                assert (method, path) == ("GET", "/git/matching-refs/tags/ppma-v")
                return [{"ref": f"refs/tags/{n}", "object": {"sha": n}} for n in names]

        return Assets(Tags("o/r", "t"))

    assert assets(
        ["ppma-v0.1.0", "ppma-v0.1.1", "ppma-v0.1.9", "ppma-v0.2.0", "ppma-v0.2.3"]
    ).newest_tags() == [
        "ppma-v0.2.3",
        "ppma-v0.2.0",
        "ppma-v0.1.9",
        "ppma-v0.1.1",
        "ppma-v0.1.0",
    ]
    # The oldest releases are not redone: a release whose connectors are attached stays as it is.
    assert assets(
        ["ppma-v0.1.0", "ppma-v0.1.1", "ppma-v0.1.9", "ppma-v0.2.0", "ppma-v0.2.3", "ppma-v0.3.0"]
    ).newest_tags() == [
        "ppma-v0.3.0",
        "ppma-v0.2.3",
        "ppma-v0.2.0",
        "ppma-v0.1.9",
        "ppma-v0.1.1",
    ]
