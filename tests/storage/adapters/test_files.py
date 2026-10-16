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


def test_any_space_name_is_kept_under_a_safe_directory(tmp_path: Path) -> None:
    store = DiskFileStore(tmp_path / "files")
    for space in ("research notes", "ñandú/../x", "b64-looks-encoded"):
        ref = asyncio.run(store.put(space, b"same bytes", mime_type="text/plain"))
        assert asyncio.run(store.read(space, ref.file_id)) == b"same bytes"
    spaces = sorted(p.name for p in (tmp_path / "files" / "spaces").iterdir())
    assert all(name.startswith("b64-") for name in spaces)
    assert len(spaces) == 3


def test_a_blob_left_without_metadata_is_repaired_on_the_next_put(tmp_path: Path) -> None:
    store = DiskFileStore(tmp_path / "files")
    ref = asyncio.run(store.put("me", b"photo", mime_type="image/png"))
    (tmp_path / "files" / "sha256" / f"{ref.file_id}.json").unlink()  # a crash mid-put
    assert store.resolve(uri_of(ref.file_id)) is None
    asyncio.run(store.put("other", b"photo", mime_type="image/png"))
    assert store.resolve(uri_of(ref.file_id)) == ("image/png", b"photo")
