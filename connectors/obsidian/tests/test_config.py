"""The saved vault list (#1702): ``--vault`` adds to it, validated as PPMA's *Vaults* adds one."""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

import pytest

from ppma_obsidian import config
from ppma_obsidian.main import main
from ppma_obsidian.scanner import Scanner, vault_id_for


def _make(root: Path) -> Scanner:
    return Scanner(root, max_files=2)


def _vault(root: Path, *names: str) -> Path:
    root.mkdir(parents=True)
    for name in names:
        (root / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    return root


def test_add_and_remove_edit_the_saved_list_once_per_canonical_vault(tmp_path: Path) -> None:
    one, two = _vault(tmp_path / "one", "a"), _vault(tmp_path / "two", "a", "b")
    data = tmp_path / "data"
    added = config.add_vault(data, one, _make)
    assert (added.vaults, added.markdown_files, added.new) == ([one.resolve()], 1, True)
    assert added.scanner.vault_id == vault_id_for(one.resolve())
    again = config.add_vault(data, two, _make)
    assert (again.vaults, again.markdown_files, again.new) == (
        [one.resolve(), two.resolve()],
        2,
        True,
    )
    assert config.add_vault(data, two, _make).new is False  # already there
    if not sys.platform.startswith("win"):
        link = tmp_path / "link-to-two"
        link.symlink_to(two)
        assert config.add_vault(data, link, _make).new is False  # the same canonical vault
    assert config.load_vaults(data) == [one.resolve(), two.resolve()]
    saved = data / config.CONFIG_NAME
    assert json.loads(saved.read_text(encoding="utf-8")) == {
        "vaults": [str(one.resolve()), str(two.resolve())]
    }
    if os.name == "posix":
        assert (saved.stat().st_mode & 0o777) == 0o600  # owner-readable only

    kept, removed = config.remove_vault(data, one)
    assert (kept, removed) == ([two.resolve()], {vault_id_for(one.resolve())})
    assert config.load_vaults(data) == [two.resolve()]


def test_a_vault_is_refused_with_the_reason_before_it_is_saved(tmp_path: Path) -> None:
    data = tmp_path / "data"
    with pytest.raises(config.VaultError, match="does not exist") as missing:
        config.add_vault(data, tmp_path / "missing", _make)
    assert missing.value.status == 422
    file = tmp_path / "note.md"
    file.write_text("x", encoding="utf-8")
    with pytest.raises(config.VaultError, match="must be a directory"):
        config.add_vault(data, file, _make)
    big = _vault(tmp_path / "big", "a", "b", "c")
    with pytest.raises(config.VaultError, match="exceeds the 2 Markdown-file limit"):
        config.add_vault(data, big, _make)  # refused by the count, before any scan
    assert config.load_vaults(data) == []


def test_a_relative_spelling_is_resolved_like_the_scanner_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--vault notes`` and ``--vault .`` worked before the list existed; they still do (F2)."""
    notes = _vault(tmp_path / "notes", "a")
    monkeypatch.chdir(tmp_path)
    added = config.add_vault(tmp_path / "data", Path("notes"), _make)
    assert added.vaults == [notes.resolve()]
    assert config.add_vault(tmp_path / "data", Path("./notes"), _make).new is False


def test_the_last_vault_and_an_unknown_one_are_not_removed(tmp_path: Path) -> None:
    one = _vault(tmp_path / "one", "a")
    data = tmp_path / "data"
    config.add_vault(data, one, _make)
    with pytest.raises(config.VaultError, match="not a selected vault") as unknown:
        config.remove_vault(data, tmp_path / "other")
    assert unknown.value.status == 404
    with pytest.raises(config.VaultError, match="Keep at least one") as last:
        config.remove_vault(data, one)
    assert last.value.status == 409
    assert config.load_vaults(data) == [one.resolve()]


def test_a_vault_gone_from_disk_is_still_removable_by_its_saved_spelling(tmp_path: Path) -> None:
    one, gone = _vault(tmp_path / "one", "a"), _vault(tmp_path / "gone", "a")
    data = tmp_path / "data"
    config.add_vault(data, one, _make)
    config.add_vault(data, gone, _make)
    (gone / "a.md").unlink()
    gone.rmdir()
    kept, _ = config.remove_vault(data, gone)
    assert kept == [one.resolve()]


def test_an_unreadable_or_untyped_list_counts_as_empty(tmp_path: Path) -> None:
    """The file is read as data (F1): a string is not a list of one vault, and ``/`` is a dir."""
    data = tmp_path / "data"
    data.mkdir()
    saved = data / config.CONFIG_NAME
    saved.write_text("not json", encoding="utf-8")
    assert config.load_vaults(data) == []
    for untyped in ("/Users/me/Notes", None, 7, {"path": "/v"}):
        saved.write_text(json.dumps({"vaults": untyped}), encoding="utf-8")
        assert config.load_vaults(data) == []
    absolute = str(tmp_path / "v")  # absolute on this platform (a drive on Windows, F9)
    saved.write_text(
        json.dumps({"vaults": [1, "", "relative/v", None, absolute]}), encoding="utf-8"
    )
    assert config.load_vaults(data) == [Path(absolute)]
    saved.write_text(json.dumps([absolute]), encoding="utf-8")
    assert config.load_vaults(data) == []


def test_a_path_the_filesystem_rejects_is_refused_with_a_reason(tmp_path: Path) -> None:
    """A NUL byte makes Path.resolve raise ValueError: a 422, not a 500 (F10)."""
    data = tmp_path / "data"
    with pytest.raises(config.VaultError, match="could not be read") as error:
        config.add_vault(data, tmp_path / "nul\x00vault", _make)
    assert error.value.status == 422
    with pytest.raises(config.VaultError, match="not a selected vault"):
        config.remove_vault(data, tmp_path / "nul\x00vault")


# ----------------------------------------------------------------------------------- the CLI


def test_check_runs_the_saved_vaults_plus_the_given_ones_without_saving(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    one, two = _vault(tmp_path / "one", "a"), _vault(tmp_path / "two", "a", "b")
    data = tmp_path / "data"
    config.save_vaults(data, [one])
    monkeypatch.setattr(
        sys,
        "argv",
        ["ppma-obsidian", "--data-dir", str(data), "--vault", str(two), "--check"],
    )
    main()
    report = json.loads(capsys.readouterr().out)
    assert (report["vaults"], report["markdown_files"]) == (2, 3)
    assert config.load_vaults(data) == [one]  # --check saves nothing

    monkeypatch.setattr(sys, "argv", ["ppma-obsidian", "--data-dir", str(data), "--check"])
    main()  # with nothing given, the saved list is what runs
    assert json.loads(capsys.readouterr().out)["vaults"] == 1


def test_a_start_with_nothing_saved_or_given_says_how_to_select(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "argv", ["ppma-obsidian", "--data-dir", str(tmp_path), "--check"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    err = capsys.readouterr().err
    assert "select at least one vault with --vault PATH" in err
    assert "Configure app" in err


def test_a_start_adds_the_given_vaults_and_skips_a_saved_one_that_is_gone(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    import argparse

    from ppma_obsidian import main as cli

    one, two, gone = _vault(tmp_path / "one", "a"), _vault(tmp_path / "two", "a"), tmp_path / "gone"
    data = tmp_path / "data"
    config.save_vaults(data, [one, gone])
    args = argparse.Namespace(
        vault=[two, two],
        data_dir=data,
        max_files=5000,
        max_note_bytes=1_000_000,
        include_excerpts=False,
        exclude=[],
    )
    with caplog.at_level(logging.WARNING):
        scanners = cli._select(args, save=True)
    assert [scanner.root for scanner in scanners] == [one.resolve(), two.resolve()]
    assert config.load_vaults(data) == [one, gone, two.resolve()]  # saved, gone kept, two added
    assert "saved vault" in caplog.text
    assert str(gone) in caplog.text

    big = _vault(tmp_path / "big", "a", "b", "c")
    args.vault = [big]
    args.max_files = 2
    with pytest.raises(ValueError, match="exceeds the 2 Markdown-file limit"):
        cli._select(args, save=True)
    assert config.load_vaults(data) == [one, gone, two.resolve()]

    # A --vault that is saved already is not walked again: a vault that grew past the cap still
    # starts, and its scan reports the excess per vault, as a start without --vault would (F6).
    config.save_vaults(data, [big])
    (scanner,) = cli._select(args, save=True)
    assert scanner.root == big.resolve()
