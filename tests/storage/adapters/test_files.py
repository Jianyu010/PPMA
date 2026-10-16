"""The on-disk content-addressed file store (#354): the port kit plus its own guarantees."""

import asyncio
import hashlib
from pathlib import Path

import pytest

from ppma.storage.adapters.files import DiskFileStore, file_id_of, uri_of
from tests.storage import kit


def test_the_port_kit_holds(tmp_path: Path) -> None:
    counter = iter(range(1000))

    def make() -> DiskFileStore:
        return DiskFileStore(tmp_path / f"store-{next(counter)}")

    asyncio.run(kit.check_file_content_addressing(make))
    asyncio.run(kit.check_file_stat_unknown_and_read_keyerror(make))


def test_a_file_is_kept_once_privately_and_resolves_by_uri(tmp_path: Path) -> None:
    store = DiskFileStore(tmp_path / "files")
    ref = asyncio.run(store.put("me", b"photo bytes", mime_type="image/jpeg"))
    again = asyncio.run(store.put("me", b"photo bytes", mime_type="image/jpeg"))
    assert again == ref
    digest = hashlib.sha256(b"photo bytes").hexdigest()
    blob = tmp_path / "files" / "sha256" / digest
    assert blob.read_bytes() == b"photo bytes"
    assert blob.stat().st_mode & 0o777 == 0o600
    assert uri_of(ref.file_id) == f"files://sha256/{digest}"
    assert store.resolve(uri_of(ref.file_id)) == ("image/jpeg", b"photo bytes")
    # A reopened store (a restart) still has it.
    assert DiskFileStore(tmp_path / "files").resolve(uri_of(ref.file_id)) == (
        "image/jpeg",
        b"photo bytes",
    )


@pytest.mark.parametrize(
    "uri",
    ["files://sha256/../../etc/passwd", "files://sha256/ABC", "data:,x", "notes://page/1"],
)
def test_only_a_well_formed_files_uri_resolves(tmp_path: Path, uri: str) -> None:
    assert file_id_of(uri) is None
    assert DiskFileStore(tmp_path / "files").resolve(uri) is None
