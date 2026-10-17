"""Signed connector assets on a stable release (scripts/ci_connectors.py, #543)."""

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
from ppma_bridge.connector_download import Unavailable, verify_index

from scripts.ci_connectors import (
    INDEX,
    SIGNATURE,
    attach,
    connector_dirs,
    describe,
    index_bytes,
    main,
)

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
    def __init__(self, tag: str | None, present: list[str] | None = None) -> None:
        self.tag = tag
        self.present = [{"name": name, "id": n} for n, name in enumerate(present or [])]
        self.uploaded: dict[str, bytes] = {}
        self.order: list[str] = []
        self.deleted: list[str] = []

    def newest_tag(self) -> str | None:
        return self.tag

    def release(self, tag: str) -> dict[str, Any] | None:
        return {"assets": self.present, "upload_url": "https://uploads.example/{?name}"}

    def delete(self, asset: dict[str, Any]) -> None:
        self.deleted.append(asset["name"])

    def upload(self, release: dict[str, Any], name: str, data: bytes) -> None:
        self.order.append(name)
        self.uploaded[name] = data


def test_the_shipped_connectors_are_the_ones_with_an_entry_point() -> None:
    found = {path.name for path in connector_dirs(ROOT)}
    assert {"gcal", "gmail"} <= found
    assert "eventkit" not in found  # a native app, not a hosted connector


def test_a_signed_index_verifies_in_the_bridge_and_names_each_wheel(tmp_path: Path) -> None:
    built = [wheel(tmp_path, "gmail"), wheel(tmp_path, "gcal")]
    assets = FakeAssets("ppma-v1.2.0")
    done = attach(
        assets,  # type: ignore[arg-type]
        KEY,
        tree_of=lambda tag, dest: dest,
        build=lambda tree, out: built,
    )
    assert done == "connectors: attached gcal, gmail to ppma-v1.2.0"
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


def test_a_complete_release_is_left_alone_and_a_partial_one_is_redone(tmp_path: Path) -> None:
    def build(tree: Path, out: Path) -> list[Path]:
        raise AssertionError("nothing to build")

    done = FakeAssets("ppma-v1.2.0", [INDEX])
    assert "already has" in attach(done, KEY, tree_of=lambda t, d: d, build=build)  # type: ignore[arg-type]
    assert done.order == []
    assert "no release yet" in attach(FakeAssets(None), KEY, tree_of=lambda t, d: d, build=build)  # type: ignore[arg-type]

    built = [wheel(tmp_path, "gcal")]
    partial = FakeAssets("ppma-v1.2.0", [built[0].name, SIGNATURE])
    attach(partial, KEY, tree_of=lambda t, d: d, build=lambda tree, out: built)  # type: ignore[arg-type]
    assert sorted(partial.deleted) == sorted([built[0].name, SIGNATURE])
    assert set(partial.uploaded) == {built[0].name, SIGNATURE, INDEX}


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
