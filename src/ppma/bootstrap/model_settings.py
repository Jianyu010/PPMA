"""Server-side model configuration for the local PPMA settings console."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


def settings_path() -> Path:
    """Resolve the private configuration file; override for test/deployment."""
    configured = os.environ.get("PPMA_MODEL_SETTINGS_FILE")
    if configured:
        return Path(configured).expanduser()
    root = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser()
    return root / "ppma" / "model-settings.json"


class ModelSettings(BaseModel):
    """Primary model plus independent, not-yet-wired System 1 preferences."""

    model_config = ConfigDict(extra="forbid")
    primary_mode: Literal["api", "cli", "local"] = "api"
    primary_base_url: str = ""
    primary_model: str = "DeepSeek-V4.1-Flash"
    primary_api_key: str = Field(default="", repr=False)
    cli_tool: Literal["claude", "codex", "gemini"] = "claude"
    local_model_path: str = ""
    system1_mode: Literal["inherit", "jev", "api", "local"] = "inherit"
    system1_base_url: str = ""
    system1_model: str = "JEV"
    system1_api_key: str = Field(default="", repr=False)

    @field_validator("primary_base_url", "system1_base_url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        """Allow HTTPS or local HTTP; forbid credentials and URL fragments."""
        value = value.strip().rstrip("/")
        if not value:
            return ""
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or (url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"})
            or url.username is not None
            or url.password is not None
            or url.fragment
            or url.query
        ):
            raise ValueError("Use an HTTPS base URL or loopback HTTP without credentials")
        return value

    @field_validator("primary_model", "system1_model", "local_model_path")
    @classmethod
    def bounded_text(cls, value: str) -> str:
        """Keep saved model identifiers and paths short and printable."""
        value = value.strip()
        if len(value) > 256 or any(ord(char) < 32 for char in value):
            raise ValueError("Invalid model name or path")
        return value

    def public(self) -> dict[str, str | bool]:
        """Expose only the presence of credentials, not their values."""
        result: dict[str, str | bool] = self.model_dump(
            exclude={"primary_api_key", "system1_api_key"}
        )
        result["has_primary_api_key"] = bool(self.primary_api_key)
        result["has_system1_api_key"] = bool(self.system1_api_key)
        result["primary_status"] = (
            "available_after_restart" if self.primary_mode == "api" else "not_implemented"
        )
        result["system1_status"] = (
            "inherited" if self.system1_mode == "inherit" else "not_implemented"
        )
        return result


def read_settings(path: Path | None = None) -> ModelSettings:
    """Read a private JSON file and refuse unsafe existing permissions."""
    path = settings_path() if path is None else path
    if not path.exists() and not path.is_symlink():
        return ModelSettings()
    if path.is_symlink() or not path.is_file():
        raise ValueError("Model settings must be a regular file, not a symlink")
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Settings file is not private: chmod 600 first")
    return ModelSettings.model_validate_json(path.read_text(encoding="utf-8"))


def write_settings(
    incoming: ModelSettings, *, path: Path | None = None, clear_keys: bool = False
) -> ModelSettings:
    """Save atomically with mode 0600; blank secrets retain existing keys."""
    path = settings_path() if path is None else path
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    old = read_settings(path)
    merged = incoming.model_copy(
        update={
            "primary_api_key": incoming.primary_api_key
            or ("" if clear_keys else old.primary_api_key),
            "system1_api_key": incoming.system1_api_key
            or ("" if clear_keys else old.system1_api_key),
        }
    )
    fd, temporary = tempfile.mkstemp(prefix=".model-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(merged.model_dump(), stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return merged
