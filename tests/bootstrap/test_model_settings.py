"""Model settings must stay private, explicit and adapter-compatible."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from pydantic import ValidationError

from ppma.bootstrap import build_llm_client
from ppma.bootstrap.model_settings import ModelSettings, read_settings, write_settings


def test_settings_are_private_and_redacted(tmp_path: Path) -> None:
    path = tmp_path / "config" / "models.json"
    written = write_settings(
        ModelSettings(
            primary_base_url="https://models.example/v1",
            primary_model="test-chat",
            primary_api_key="super-secret-sample",
            system1_mode="jev",
            system1_api_key="jev-secret-value",
        ),
        path=path,
    )
    assert written.primary_api_key == "super-secret-sample"
    assert "super-secret" not in str(written.public())
    assert "jev-secret" not in str(written.public())
    assert written.public()["has_primary_api_key"] is True
    assert written.public()["system1_status"] == "not_implemented"
    assert read_settings(path).primary_model == "test-chat"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_blank_key_preserves_previous_secret_and_clear_is_explicit(tmp_path: Path) -> None:
    path = tmp_path / "models.json"
    write_settings(ModelSettings(primary_api_key="saved"), path=path)
    write_settings(ModelSettings(primary_model="changed"), path=path)
    assert read_settings(path).primary_api_key == "saved"
    write_settings(ModelSettings(primary_model="changed"), path=path, clear_keys=True)
    assert read_settings(path).primary_api_key == ""


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/models", "http://models.example/v1",
        "https://user:password@example.com/v1", "https://example.com/v1?api_key=key",
        "https://example.com/v1#fragment",
    ],
)
def test_unsafe_model_urls_are_rejected(url: str) -> None:
    with pytest.raises(ValidationError):
        ModelSettings(primary_base_url=url)


def test_loopback_http_remains_allowed() -> None:
    assert ModelSettings(primary_base_url="http://127.0.0.1:11434/v1").primary_base_url == (
        "http://127.0.0.1:11434/v1"
    )


def test_insecure_saved_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"primary_mode":"api"}')
    if os.name == "posix":
        path.chmod(0o644)
        with pytest.raises(ValueError, match="chmod 600"):
            read_settings(path)


def test_settings_feed_existing_llm_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "models.json"
    monkeypatch.setenv("PPMA_MODEL_SETTINGS_FILE", str(path))
    for name in ("PPMA_LLM_BASE_URL", "PPMA_LLM_MODEL", "PPMA_LLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    write_settings(
        ModelSettings(
            primary_base_url="https://models.example/v1",
            primary_model="configured",
            primary_api_key="saved-key",
        ),
        path=path,
    )
    client = build_llm_client()
    assert client._base_url == "https://models.example/v1"
    assert client._model == "configured"
    assert client._api_key == "saved-key"
    monkeypatch.setenv("PPMA_LLM_MODEL", "environment-wins")
    assert build_llm_client()._model == "environment-wins"


def test_cli_is_not_misrepresented_as_active_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "models.json"
    monkeypatch.setenv("PPMA_MODEL_SETTINGS_FILE", str(path))
    monkeypatch.delenv("PPMA_LLM_BASE_URL", raising=False)
    write_settings(ModelSettings(primary_mode="cli"), path=path)
    with pytest.raises(ValueError, match="preview"):
        build_llm_client()
