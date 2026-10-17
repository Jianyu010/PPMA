"""Where a suite app keeps its data: one fixed per-user directory, no configuration.

Every app saves into ``~/.local/share/ppma-suite/<app>``. ``PPMA_SUITE_DATA`` moves the root, and
exists only so tests and the live smoke can run against a temporary directory.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

DATA_ROOT_ENV = "PPMA_SUITE_DATA"
"""Overrides the data root (tests and the live smoke only)."""

DEFAULT_DATA_ROOT = Path("~/.local/share/ppma-suite")


def app_data_dir(app: str, env: Mapping[str, str] | None = None) -> Path:
    """Return ``app``'s data directory (not created): ``<root>/<app>``."""
    values = os.environ if env is None else env
    root = values.get(DATA_ROOT_ENV) or str(DEFAULT_DATA_ROOT)
    return Path(root).expanduser() / app
