"""Offline scanner acceptance: no model, network, or real vault is used."""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma_obsidian.scanner import Change, ScanError, Scanner, VaultState


def _stable(
    scanner: Scanner, state: VaultState, passes: int = 2
) -> tuple[VaultState, list[Change]]:
    changes: list[Change] = []
    for _ in range(passes):
        result = scanner.observe(state)
        state = result.state
        changes.extend(result.changes)
    return state, changes


def _types(changes: list[Change] | tuple[Change, ...]) -> list[str]:
    return [change.type for change in changes]


def test_initial_scan_unicode_tags_and_link_provenance(tmp_path: Path) -> None:
    root = tmp_path / "学习 Vault"
    root.mkdir()
    note = root / "机器学习.md"
    note.write_text(
        "# 机器学习\n\n关联 [[线性代数]] 与 [概率](概率.md)。 #study\n",
        encoding="utf-8",
    )
    scanner = Scanner(root)
    state, changes = _stable(scanner, VaultState())

    assert _types(changes) == ["obsidian.note_observed"]
    payload = changes[0].payload
    assert payload["path"] == "机器学习.md"
    assert payload["vault_label"] == "学习 Vault"  # the name PPMA can use for the vault (#1691)
    assert changes[0].occurred_at.isoformat() == payload["modified_at"]
    assert payload["title"] == "机器学习"
    assert payload["tags"] == ["study"]
    assert payload["links"] == ["线性代数", "概率.md"]
    assert payload["relations"][0]["kind"] == "links_to"
    assert payload["relations"][0]["source_path"] == "机器学习.md"
    assert payload["relations"][0]["line"] == 3
    assert payload["relations"][0]["evidence"] == "[[线性代数]]"
    assert any(
        relation["kind"] == "tagged_with"
        and relation["target"] == "#study"
        and relation["source_path"] == "机器学习.md"
        and relation["line"] == 3
        for relation in payload["relations"]
    )
    assert state.initialized


def test_unchanged_content_is_not_repeated_and_edit_is_debounced(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "note.md"
    note.write_text("# First\n", encoding="utf-8")
    scanner = Scanner(root)
    state, initial = _stable(scanner, VaultState())
    assert _types(initial) == ["obsidian.note_observed"]

    unchanged = scanner.observe(state)
    assert unchanged.changes == ()

    note.write_text("# Second\n", encoding="utf-8")
    first = scanner.observe(state)
    assert first.changes == ()
    second = scanner.observe(first.state)
    assert _types(second.changes) == ["obsidian.note_updated"]
    assert second.changes[0].payload["title"] == "Second"
    assert second.changes[0].payload["note_id"] == initial[0].payload["note_id"]
    assert scanner.observe(second.state).changes == ()


def test_older_source_timestamp_still_updates_same_note_identity(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "note.md"
    note.write_text("# First\n", encoding="utf-8")
    scanner = Scanner(root)
    state, initial = _stable(scanner, VaultState())
    original_time = initial[0].occurred_at

    note.write_text("# Second\n", encoding="utf-8")
    older = original_time.timestamp() - 3600
    os.utime(note, (older, older))
    first = scanner.observe(state)
    assert first.changes == ()
    second = scanner.observe(first.state)
    assert _types(second.changes) == ["obsidian.note_updated"]
    assert second.changes[0].occurred_at.timestamp() < original_time.timestamp()
    assert second.changes[0].payload["note_id"] == initial[0].payload["note_id"]


def test_rename_preserves_identity_and_atomic_identical_replace_is_noop(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    old = root / "old.md"
    old.write_text("# Same\n", encoding="utf-8")
    scanner = Scanner(root)
    state, initial = _stable(scanner, VaultState())
    note_id = initial[0].payload["note_id"]

    temporary = root / "replacement.tmp"
    temporary.write_text("# Same\n", encoding="utf-8")
    os.replace(temporary, old)
    state, changes = _stable(scanner, state)
    assert changes == []

    old.rename(root / "renamed.md")
    first = scanner.observe(state)
    assert first.changes == ()
    second = scanner.observe(first.state)
    assert _types(second.changes) == ["obsidian.note_renamed"]
    assert second.changes[0].payload["old_path"] == "old.md"
    assert second.changes[0].payload["path"] == "renamed.md"
    assert second.changes[0].payload["note_id"] == note_id


def test_create_and_delete_require_stable_observations(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    scanner = Scanner(root)
    state, changes = _stable(scanner, VaultState())
    assert changes == []

    note = root / "new.md"
    note.write_text("new", encoding="utf-8")
    first = scanner.observe(state)
    assert first.changes == ()
    second = scanner.observe(first.state)
    assert _types(second.changes) == ["obsidian.note_created"]

    note.unlink()
    first_missing = scanner.observe(second.state)
    assert first_missing.changes == ()
    second_missing = scanner.observe(first_missing.state)
    assert _types(second_missing.changes) == ["obsidian.note_deleted"]
    assert second_missing.changes[0].payload["path"] == "new.md"


def test_private_notes_and_observable_notes_becoming_private_are_excluded(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "note.md"
    note.write_text("# Public\n", encoding="utf-8")
    scanner = Scanner(root)
    state, _ = _stable(scanner, VaultState())
    note.write_text("---\nprivate: true\n---\n# Secret\n", encoding="utf-8")
    first = scanner.observe(state)
    assert first.changes == ()
    second = scanner.observe(first.state)
    assert _types(second.changes) == ["obsidian.note_excluded"]
    assert "Secret" not in str(second.changes[0].payload)
    assert scanner.observe(second.state).changes == ()

    private = root / "hidden.md"
    private.write_text("---\nppma_private: true\n---\n# Not sent\n", encoding="utf-8")
    state, changes = _stable(scanner, second.state)
    assert all(change.payload.get("path") != "hidden.md" for change in changes)


def test_private_yaml_tag_lists_are_excluded(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "private.md").write_text(
        "---\ntags:\n  - private\n---\n# Do not send\n", encoding="utf-8"
    )
    (root / "public.md").write_text(
        "---\ntags: [study, research]\n---\n# Public\n", encoding="utf-8"
    )
    scanner = Scanner(root)
    state, changes = _stable(scanner, VaultState())
    assert [change.payload["path"] for change in changes] == ["public.md"]
    assert state.notes["public.md"].tags == ("study", "research")


def test_private_tag_list_items_with_comments_or_no_indent_are_excluded(tmp_path: Path) -> None:
    """A YAML tag-list item is an item whether indented or not, and its trailing comment
    is not part of the value (#1000 review F25)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "commented.md").write_text(
        "---\ntags:\n  - private  # keep local\n---\n# Secret one\n", encoding="utf-8"
    )
    (root / "unindented.md").write_text(
        "---\ntags:\n- private\n---\n# Secret two\n", encoding="utf-8"
    )
    (root / "public.md").write_text(
        "---\ntags:\n- study  # public notes\n---\n# Public\n", encoding="utf-8"
    )
    state, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    assert [change.payload["path"] for change in changes] == ["public.md"]
    assert set(state.notes) == {"public.md"}
    assert state.notes["public.md"].tags == ("study",)


def test_private_tags_survive_a_comment_after_the_key_or_before_the_items(
    tmp_path: Path,
) -> None:
    """`tags:  # my tags` and a comment line before the items still open a tag list
    (#1000 review F25)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "after_key.md").write_text(
        "---\ntags:  # my tags\n  - private\n---\n# Secret one\n", encoding="utf-8"
    )
    (root / "before_items.md").write_text(
        "---\ntags:\n  # my tags\n  - private\n---\n# Secret two\n", encoding="utf-8"
    )
    (root / "public.md").write_text(
        "---\ntags:  # my tags\n  - study\n---\n# Public\n", encoding="utf-8"
    )
    state, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    assert [change.payload["path"] for change in changes] == ["public.md"]
    assert state.notes["public.md"].tags == ("study",)


def test_obvious_private_and_configuration_paths_are_never_indexed(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    (root / ".obsidian").mkdir(parents=True)
    (root / "private").mkdir()
    (root / ".obsidian" / "app.json").write_text('{"secret":"never read"}', encoding="utf-8")
    (root / "private" / "secret.md").write_text("private", encoding="utf-8")
    (root / "visible.md").write_text("visible", encoding="utf-8")
    (root / ".gitignore").write_text("private/\n*.draft.md\n", encoding="utf-8")
    (root / "note.draft.md").write_text("draft", encoding="utf-8")
    scanner = Scanner(root)

    state, changes = _stable(scanner, VaultState())
    assert [change.payload["path"] for change in changes] == ["visible.md"]
    assert set(state.notes) == {"visible.md"}


def test_obvious_private_paths_are_excluded_without_ignore_file(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    (root / "Private").mkdir(parents=True)
    (root / "Private" / "note.md").write_text("private folder", encoding="utf-8")
    (root / "secret.md").write_text("private file", encoding="utf-8")
    (root / "private-notes.md").write_text("private prefix", encoding="utf-8")
    (root / "public.md").write_text("public", encoding="utf-8")
    scanner = Scanner(root)

    state, changes = _stable(scanner, VaultState())
    assert [change.payload["path"] for change in changes] == ["public.md"]
    assert set(state.notes) == {"public.md"}


def test_symlink_escape_is_skipped(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.md").write_text("secret", encoding="utf-8")
    try:
        (root / "escape").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are unavailable for this test account")
    (root / "visible.md").write_text("visible", encoding="utf-8")

    scanner = Scanner(root)
    _state, changes = _stable(scanner, VaultState())
    assert [change.payload["path"] for change in changes] == ["visible.md"]
    assert all("secret" not in str(change.payload) for change in changes)


def test_windows_junction_outside_approved_vault_is_not_traversed(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows junction behavior is Windows-specific")
    root = tmp_path / "vault"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / ".gitignore").write_text("*.md\n", encoding="utf-8")
    (outside / "secret.md").write_text("# Outside secret\n", encoding="utf-8")
    junction = root / "linked"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        pytest.skip("this Windows runner cannot create a directory junction")
    (root / "visible.md").write_text("# Visible\n", encoding="utf-8")
    _, changes = _stable(Scanner(root), VaultState())
    assert [change.payload["path"] for change in changes] == ["visible.md"]
    assert "Outside secret" not in str(changes)


def test_scan_limit_fails_without_partial_results(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "one.md").write_text("one", encoding="utf-8")
    (root / "two.md").write_text("two", encoding="utf-8")
    scanner = Scanner(root, max_files=1)

    with pytest.raises(ScanError, match="no cursor advanced"):
        scanner.observe(VaultState())


def test_link_provenance_does_not_copy_unrelated_secrets(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "safe.md").write_text(
        "# Safe\n[[Algebra]] password=sensitive-123 #math\n", encoding="utf-8"
    )
    scanner = Scanner(root)
    _, changes = _stable(scanner, VaultState())
    payload = changes[0].payload
    assert "sensitive-123" not in str(payload)
    assert payload["relations"][0]["evidence"] == "[[Algebra]]"
    assert payload["relations"][1]["evidence"] == "#math"


def test_oversized_link_target_cannot_escape_event_size_bound(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "safe.md").write_text("[[" + ("x" * 10_000) + "]]", encoding="utf-8")
    _, changes = _stable(Scanner(root), VaultState())
    assert _types(changes) == ["obsidian.note_observed"]
    assert changes[0].payload["links"] == []
    assert changes[0].payload["relations"] == []


def test_gitignore_symlink_must_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    outside = tmp_path / "ignore"
    outside.write_text("*.md\\n", encoding="utf-8")
    try:
        (root / ".gitignore").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are unavailable for this test account")
    with pytest.raises(ScanError, match="symlink"):
        Scanner(root).observe(VaultState())


def test_excluded_note_is_cached_until_its_signature_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "hidden.md"
    note.write_text("---\nprivate: true\n---\n# Private\n", encoding="utf-8")
    scanner = Scanner(root)
    state, changes = _stable(scanner, VaultState())
    assert changes == []
    assert state.excluded["hidden.md"]

    def must_not_read(*args: object) -> None:
        raise AssertionError("an unchanged private note must not be reopened")

    with monkeypatch.context() as patch:
        patch.setattr(scanner, "_read_note", must_not_read)
        state = scanner.observe(state).state
        state = scanner.observe(state).state
    assert state.excluded["hidden.md"]

    recovered = VaultState.load(state.dump())
    assert recovered.excluded == state.excluded
    note.write_text("# Now public\n", encoding="utf-8")
    next_scan = scanner.observe(recovered)
    assert next_scan.changes == ()
    last = scanner.observe(next_scan.state)
    assert _types(last.changes) == ["obsidian.note_created"]
    assert last.changes[0].payload["title"] == "Now public"


def test_unstable_read_uses_bounded_retry_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "retry.md").write_text("# Waiting\n", encoding="utf-8")
    scanner = Scanner(root)
    attempts = 0

    def unreadable(*args: object) -> tuple[None, None, bool]:
        nonlocal attempts
        attempts += 1
        return None, None, False

    monkeypatch.setattr(scanner, "_read_note", unreadable)
    state = scanner.observe(VaultState()).state
    state = scanner.observe(state).state
    assert attempts == 1
    assert state.pending["retry.md"]["failures"] == 1
    state = scanner.observe(state).state
    assert attempts == 1
    state.pending["retry.md"]["retry_after"] = 0
    state = scanner.observe(state).state
    assert attempts == 2
    assert state.pending["retry.md"]["failures"] == 2


def test_windows_dir_entry_without_file_identity_still_reads_stable_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows may expose identity only through Path.stat(), not DirEntry.stat()."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "windows.md").write_text("# Windows note\n", encoding="utf-8")
    scanner = Scanner(root)
    entries = scanner._walk()
    original = entries["windows.md"]
    signature = (original.signature[0], original.signature[1], 0, 0)
    without_identity = replace(original, signature=signature, file_id=None)
    monkeypatch.setattr(scanner, "_walk", lambda: {"windows.md": without_identity})

    state, changes = _stable(scanner, VaultState())

    assert state.pending == {}
    assert _types(changes) == ["obsidian.note_observed"]


def test_cli_directory_exclusion_pattern_honors_trailing_slash(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "Journal").mkdir()
    (root / "Journal" / "private.md").write_text("# Hidden\n", encoding="utf-8")
    (root / "Journal" / "public.md").write_text("# Hidden\n", encoding="utf-8")
    (root / "visible.md").write_text("# Visible\n", encoding="utf-8")
    _, changes = _stable(Scanner(root, excludes=("Journal/",)), VaultState())
    assert [change.payload["path"] for change in changes] == ["visible.md"]


def test_a_slash_free_directory_pattern_matches_nested_directories(tmp_path: Path) -> None:
    """`drafts/` names a directory at any level, as it does in Git, so a nested drafts
    directory is excluded too (#1000 review F26)."""
    root = tmp_path / "vault"
    (root / "notes" / "drafts").mkdir(parents=True)
    (root / "notes" / "kept.md").write_text("# Kept\n", encoding="utf-8")
    (root / "notes" / "drafts" / "nested.md").write_text("# Nested\n", encoding="utf-8")
    (root / ".gitignore").write_text("drafts/\n", encoding="utf-8")

    _, changes = _stable(Scanner(root), VaultState())
    assert [change.payload["path"] for change in changes] == ["notes/kept.md"]

    (root / ".gitignore").unlink()
    _, excluded = _stable(Scanner(root, excludes=("drafts/",)), VaultState())
    assert [change.payload["path"] for change in excluded] == ["notes/kept.md"]


def test_a_directory_pattern_with_a_slash_glob_matches(tmp_path: Path) -> None:
    """An anchored directory pattern such as `**/drafts/` still glob-matches the whole
    path, so the ignored directory is never walked (#1000 review F27)."""
    root = tmp_path / "vault"
    for directory in ("drafts", "notes/drafts", "docs/v1/generated"):
        (root / directory).mkdir(parents=True, exist_ok=True)
        (root / directory / "hidden.md").write_text("# Hidden\n", encoding="utf-8")
    (root / "notes" / "kept.md").write_text("# Kept\n", encoding="utf-8")
    (root / ".gitignore").write_text("**/drafts/\ndocs/*/generated/\n", encoding="utf-8")

    _, changes = _stable(Scanner(root), VaultState())
    assert [change.payload["path"] for change in changes] == ["notes/kept.md"]

    (root / ".gitignore").unlink()
    _, excluded = _stable(Scanner(root, excludes=("**/drafts/",)), VaultState())
    assert sorted(change.payload["path"] for change in excluded) == [
        "docs/v1/generated/hidden.md",
        "notes/kept.md",
    ]


def test_an_interior_double_star_matches_zero_directories(tmp_path: Path) -> None:
    """`docs/**/generated/` excludes `docs/generated/` as well as `docs/v1/generated/`,
    since Git reads `**/` as zero or more directories (#1000 review F29)."""
    root = tmp_path / "vault"
    for directory in ("docs/generated", "docs/v1/generated"):
        (root / directory).mkdir(parents=True, exist_ok=True)
        (root / directory / "hidden.md").write_text("# Hidden\n", encoding="utf-8")
    (root / "docs" / "kept.md").write_text("# Kept\n", encoding="utf-8")
    (root / ".gitignore").write_text("docs/**/generated/\n", encoding="utf-8")

    _, changes = _stable(Scanner(root), VaultState())
    assert [change.payload["path"] for change in changes] == ["docs/kept.md"]

    (root / ".gitignore").unlink()
    _, excluded = _stable(Scanner(root, excludes=("docs/**/generated/",)), VaultState())
    assert [change.payload["path"] for change in excluded] == ["docs/kept.md"]


def test_every_double_star_segment_matches_zero_directories(tmp_path: Path) -> None:
    """A pattern with two `**` segments expands every combination, not just the ones
    reached by dropping the first (#1000 review F31)."""
    root = tmp_path / "vault"
    hidden = ("a/x/b/c", "a/b/c", "a/x/b/y/c", "build/tmp", "build/deep/tmp")
    for directory in hidden:
        (root / directory).mkdir(parents=True, exist_ok=True)
        (root / directory / "hidden.md").write_text("# Hidden\n", encoding="utf-8")
    (root / "build" / "kept.md").write_text("# Kept\n", encoding="utf-8")
    (root / ".gitignore").write_text("a/**/b/**/c/\n**/build/**/tmp/\n", encoding="utf-8")

    _, changes = _stable(Scanner(root), VaultState())
    assert [change.payload["path"] for change in changes] == ["build/kept.md"]

    (root / ".gitignore").unlink()
    _, excluded = _stable(
        Scanner(root, excludes=("a/**/b/**/c/", "**/build/**/tmp/")), VaultState()
    )
    assert [change.payload["path"] for change in excluded] == ["build/kept.md"]


def test_a_leading_slash_anchors_a_directory_pattern_to_its_own_directory(
    tmp_path: Path,
) -> None:
    """`/drafts/` applies at the rule's directory only, so a deeper drafts directory is
    still indexed (#1000 review F28)."""
    root = tmp_path / "vault"
    (root / "drafts").mkdir(parents=True)
    (root / "notes" / "drafts").mkdir(parents=True)
    (root / "drafts" / "root.md").write_text("# Root draft\n", encoding="utf-8")
    (root / "notes" / "drafts" / "nested.md").write_text("# Nested\n", encoding="utf-8")
    (root / ".gitignore").write_text("/drafts/\n", encoding="utf-8")

    _, changes = _stable(Scanner(root), VaultState())
    assert [change.payload["path"] for change in changes] == ["notes/drafts/nested.md"]

    (root / ".gitignore").unlink()
    _, excluded = _stable(Scanner(root, excludes=("/drafts/",)), VaultState())
    assert [change.payload["path"] for change in excluded] == ["notes/drafts/nested.md"]


def test_private_frontmatter_with_yaml_comment_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "note.md").write_text(
        "---\nprivate: true # owner's private note\n---\n# Secret\n",
        encoding="utf-8",
    )
    _, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    assert changes == []


def test_provenance_lines_include_yaml_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "note.md").write_text(
        "---\ntags: [study]\n---\n# Heading\n[[Algebra]] #math\n",
        encoding="utf-8",
    )
    _, changes = _stable(Scanner(root), VaultState())
    relations = changes[0].payload["relations"]
    assert any(
        relation["kind"] == "links_to" and relation["target"] == "Algebra" and relation["line"] == 5
        for relation in relations
    )
    assert any(
        relation["kind"] == "tagged_with"
        and relation["target"] == "#math"
        and relation["line"] == 5
        for relation in relations
    )


def test_bearer_after_authorization_is_not_leaked_in_excerpt(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "note.md").write_text(
        "# Heading\nAuthorization: Bearer secret-token-123\n"
        "access_token: Bearer second-token-456\n",
        encoding="utf-8",
    )
    _, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    excerpt = changes[0].payload["excerpt"]
    assert "secret-token-123" not in excerpt
    assert "second-token-456" not in excerpt
    assert "[redacted]" in excerpt


def test_rename_event_occurs_when_detected_not_at_old_edit_time(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    old = root / "old.md"
    old.write_text("# Old\n", encoding="utf-8")
    historic = datetime(2020, 1, 1, tzinfo=UTC).timestamp()
    os.utime(old, (historic, historic))
    scanner = Scanner(root)
    state, initial = _stable(scanner, VaultState())
    start = datetime.now(UTC)
    old.rename(root / "renamed.md")
    _, changes = _stable(scanner, state)
    end = datetime.now(UTC)
    assert _types(changes) == ["obsidian.note_renamed"]
    assert start <= changes[0].occurred_at <= end
    assert changes[0].payload["modified_at"] == initial[0].payload["modified_at"]


def test_excerpt_is_opt_in_bounded_and_redacts_common_secrets(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "note.md").write_text(
        "# Heading\napi_key=sk-test-secret\nBearer abc.def\n" + ("word " * 400),
        encoding="utf-8",
    )
    default = Scanner(root)
    _, changes = _stable(default, VaultState())
    assert "excerpt" not in changes[0].payload

    enabled = Scanner(root, include_excerpts=True)
    _, included = _stable(enabled, VaultState())
    excerpt = included[0].payload["excerpt"]
    assert len(excerpt) <= 800
    assert "sk-test-secret" not in excerpt
    assert "abc.def" not in excerpt
    assert "[redacted]" in excerpt


def test_underscore_prefixed_credential_fields_are_redacted(tmp_path: Path) -> None:
    """The field name needs no word boundary and its value runs to end of line, so
    openai_api_key, db_password and bare token: are redacted whole (#1000 review F15)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "note.md").write_text(
        "# Heading\nopenai_api_key: sk-live-abc\ndb_password: hunter two words\n"
        "aws_secret_access_key: AKIAEXAMPLE\ntoken: ghp_example\n",
        encoding="utf-8",
    )
    _, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    excerpt = changes[0].payload["excerpt"]
    for credential in ("sk-live-abc", "hunter", "words", "AKIAEXAMPLE", "ghp_example"):
        assert credential not in excerpt
    assert "[redacted]" in excerpt


def test_non_bearer_authorization_credentials_are_not_leaked(tmp_path: Path) -> None:
    """Only the scheme word used to be replaced, leaving Basic/Digest credentials in
    place (#1000 review F13)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "basic.md").write_text(
        "# Heading\nAuthorization: Basic dXNlcjpwYXNz\nsome later prose\n",
        encoding="utf-8",
    )
    (root / "digest.md").write_text(
        "# Heading\nProxy-Authorization: Digest opaque-token\n",
        encoding="utf-8",
    )
    _, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    excerpts = {change.payload["path"]: change.payload["excerpt"] for change in changes}
    assert "dXNlcjpwYXNz" not in excerpts["basic.md"]
    assert "some later prose" in excerpts["basic.md"], "only the header value is dropped"
    assert "opaque-token" not in excerpts["digest.md"]
    assert "[redacted]" in excerpts["basic.md"]


def test_quoted_json_style_credential_fields_are_redacted(tmp_path: Path) -> None:
    """A quoted field name is closed by its own quote before the separator, so inline
    JSON/config snippets and a bare quoted key are redacted too (#1000 review F18)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "note.md").write_text(
        "# Heading\n"
        'API: {"api_key": "sk-live-abc"}\n'
        'AUTH: {"Authorization": "Basic dXNlcjpwYXNz"}\n'
        'BARE: {"key": "hunter-two-words"}\n'
        "KEEP: ordinary prose stays\n",
        encoding="utf-8",
    )
    _, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    excerpt = changes[0].payload["excerpt"]
    for credential in ("sk-live-abc", "dXNlcjpwYXNz", "hunter-two-words"):
        assert credential not in excerpt
    assert "ordinary prose stays" in excerpt
    assert "[redacted]" in excerpt


def test_plural_credential_field_names_are_redacted(tmp_path: Path) -> None:
    """A trailing plural is part of the field name, so api_keys:, tokens:, secrets: and
    passwords: are redacted as well (#1000 review F22)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "note.md").write_text(
        "# Heading\n"
        "api_keys: sk-live-abc\n"
        "tokens: ghp_example\n"
        "secrets: opaque-secret\n"
        "passwords: hunter two words\n"
        'JSON: {"api_keys": "sk-json-abc"}\n'
        "KEEP: ordinary prose stays\n",
        encoding="utf-8",
    )
    _, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    excerpt = changes[0].payload["excerpt"]
    for credential in ("sk-live-abc", "ghp_example", "opaque-secret", "hunter", "sk-json-abc"):
        assert credential not in excerpt
    assert "ordinary prose stays" in excerpt


def test_a_long_unbroken_line_does_not_stall_redaction(tmp_path: Path) -> None:
    """The field-name prefix is bounded, so one long alphanumeric line costs a constant per
    offset instead of backtracking over the whole run at every offset
    (#1000 review F23)."""
    root = tmp_path / "vault"
    root.mkdir()
    # The credential sits inside the excerpt window, so the assertions below fail if
    # redaction stops working; the run follows it and is what the timing bound covers
    # (#1000 review F24).
    (root / "note.md").write_text(
        "# Heading\napi_key: sk-live-abc\n" + "abcdef0123456789" * 50_000 + "\n",
        encoding="utf-8",
    )
    started = time.perf_counter()
    _, changes = _stable(Scanner(root, include_excerpts=True), VaultState())
    elapsed = time.perf_counter() - started
    excerpt = changes[0].payload["excerpt"]
    assert "sk-live-abc" not in excerpt
    assert "[redacted]" in excerpt
    # Quadratic backtracking over an 800 kB run takes many minutes; a linear scan is well
    # under a second, so this bound separates the two without being timing-sensitive.
    assert elapsed < 10, f"redaction took {elapsed:.1f}s on an 800 kB single line"


def test_a_carried_rename_rewrites_relation_provenance(tmp_path: Path) -> None:
    """A carried note's relations must cite the spelling the note now has, not the one it
    was last read under (#1000 review F21)."""
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "note.md"
    note.write_text("# Note\n[[Algebra]] #math\n", encoding="utf-8")
    scanner = Scanner(root)
    state, _ = _stable(scanner, VaultState())

    note.rename(root / "Note.md")
    _, changes = _stable(scanner, state)
    assert _types(changes) == ["obsidian.note_renamed"]
    assert changes[0].payload["path"] == "Note.md"
    assert {relation["source_path"] for relation in changes[0].payload["relations"]} == {"Note.md"}


def test_a_case_only_rename_of_a_replaced_file_keeps_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An editor that replaces the file in the same poll as the case-only rename must not
    produce a false exclusion plus a duplicate identity (#1000 review F19)."""
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "note.md"
    note.write_text("# Same\n", encoding="utf-8")
    scanner = Scanner(root)
    state, initial = _stable(scanner, VaultState())
    note_id = initial[0].payload["note_id"]

    # Two steps so the case change lands on every filesystem, then an atomic replace as
    # an editor or sync client does it: a new file identity and new content in the poll
    # that first sees the other spelling.
    note.rename(root / "settle.tmp.md")
    (root / "settle.tmp.md").rename(root / "Note.md")
    replacement = root / "replacement.tmp"
    replacement.write_text("# Changed\n", encoding="utf-8")
    os.replace(replacement, root / "Note.md")
    # A case-insensitive host resolves the retired spelling to the same file, which is what
    # the scanner asks; state that so the branch also runs on a case-sensitive filesystem.
    monkeypatch.setattr(Scanner, "_names_same_file", lambda _self, _first, _second: True)

    _, changes = _stable(scanner, state)
    assert "obsidian.note_excluded" not in _types(changes)
    renamed = [change for change in changes if change.type == "obsidian.note_renamed"]
    assert len(renamed) == 1
    assert renamed[0].payload["path"] == "Note.md"
    assert renamed[0].payload["old_path"] == "note.md"
    assert renamed[0].payload["note_id"] == note_id
    updated = [change for change in changes if change.type == "obsidian.note_updated"]
    assert [change.payload["note_id"] for change in updated] == [note_id]
    assert [change.payload["title"] for change in updated] == ["Changed"]


def test_a_case_only_rename_keeps_identity_without_a_false_exclusion(tmp_path: Path) -> None:
    """Paths are matched case-folded plus by file identity, so a case-only rename keeps
    the note on Windows and on macOS, never an exclusion plus a new note
    (#1000 review F11)."""
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "note.md"
    note.write_text("# Same\n", encoding="utf-8")
    scanner = Scanner(root)
    state, initial = _stable(scanner, VaultState())
    note_id = initial[0].payload["note_id"]

    note.rename(root / "Note.md")
    _, changes = _stable(scanner, state)
    assert _types(changes) == ["obsidian.note_renamed"]
    assert changes[0].payload["old_path"] == "note.md"
    assert changes[0].payload["path"] == "Note.md"
    assert changes[0].payload["note_id"] == note_id


def test_a_pending_read_follows_a_case_only_rename(tmp_path: Path) -> None:
    """The owed read is keyed by the previous spelling, so a mode change plus a case-only
    rename in the same window still re-reads the note (#1000 review F16)."""
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "note.md"
    note.write_text("# Note\n", encoding="utf-8")
    state, _ = _stable(Scanner(root), VaultState())

    restarted = Scanner(root, include_excerpts=True)
    state = restarted.observe(state).state  # every note is pending after the mode change
    note.rename(root / "Note.md")
    result = restarted.observe(state)
    assert result.state.notes["Note.md"].excerpt is not None
    assert _types(result.changes) == ["obsidian.note_renamed"]


def test_a_case_only_rename_that_becomes_private_is_reported_as_excluded(
    tmp_path: Path,
) -> None:
    """The renamed note is excluded under the identity PPMA already knows instead of
    leaving the snapshot silently (#1000 review F17)."""
    root = tmp_path / "vault"
    root.mkdir()
    note = root / "note.md"
    note.write_text("# " + ("word " * 40), encoding="utf-8")
    state, initial = _stable(Scanner(root), VaultState())
    note_id = initial[0].payload["note_id"]

    lowered = Scanner(root, max_note_bytes=16)
    state = lowered.observe(state).state  # the cap change leaves the note pending
    note.rename(root / "Note.md")
    result = lowered.observe(state)
    excluded = [change for change in result.changes if change.type == "obsidian.note_excluded"]
    assert [change.payload["path"] for change in excluded] == ["Note.md"]
    assert excluded[0].payload["note_id"] == note_id
    assert excluded[0].payload["reason"] == "oversized"


def test_raising_the_note_size_limit_reindexes_a_cached_oversized_note(tmp_path: Path) -> None:
    """The exclusion cache also depends on --max-note-bytes, so raising the cap must
    re-open notes it had hidden (#1000 review F12)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "big.md").write_text("# " + ("word " * 40), encoding="utf-8")
    state, changes = _stable(Scanner(root, max_note_bytes=16), VaultState())
    assert changes == []
    assert "big.md" in state.excluded

    _, changes = _stable(Scanner(root, max_note_bytes=10_000), state)
    assert _types(changes) == ["obsidian.note_created"]
    assert changes[0].payload["path"] == "big.md"


def test_toggling_excerpts_rewrites_the_snapshot_without_reemitting_notes(tmp_path: Path) -> None:
    """The excerpt is a projection, not a change: a mode switch must not look like the
    whole vault was edited (#1000 review F14)."""
    root = tmp_path / "vault"
    root.mkdir()
    (root / "note.md").write_text("# Note\n", encoding="utf-8")
    state, initial = _stable(Scanner(root), VaultState())
    assert _types(initial) == ["obsidian.note_observed"]

    state, changes = _stable(Scanner(root, include_excerpts=True), state)
    assert changes == []
    assert state.include_excerpts is True
    assert state.notes["note.md"].excerpt is not None

    _, changes = _stable(Scanner(root), state)
    assert changes == []
