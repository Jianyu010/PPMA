"""Suite guide configuration is explicit, readable data with early path validation."""

from pathlib import Path

import pytest

from ppma.bootstrap.suite_guide import load_guide


def test_explicit_guide_preserves_markdown_and_frontmatter(tmp_path: Path) -> None:
    path = tmp_path / "health.md"
    text = "---\nsuite: health\n---\n# Learnable procedures\n"
    path.write_text(text, encoding="utf-8")
    guide = load_guide(path)
    assert guide is not None
    assert guide.path == path.resolve()
    assert guide.content == text


def test_environment_guide_and_explicit_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "guide.md"
    path.write_text("guide data", encoding="utf-8")
    monkeypatch.setenv("PPMA_SUITE_GUIDE", str(path))
    assert load_guide() is not None
    with pytest.raises(FileNotFoundError):
        load_guide(tmp_path / "missing.md")


def test_no_configuration_means_no_implicit_pinned_playbook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PPMA_SUITE_GUIDE", raising=False)
    assert load_guide() is None
