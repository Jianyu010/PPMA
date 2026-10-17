"""The connector's configured repositories, in ``<data dir>/config.json`` (0600, PPMA#430).

``--repo PATH`` (repeatable) replaces the saved list; with none saved and none given the connector
exits with a clear message rather than sensing nothing.
"""

import json
from pathlib import Path

from ppma_bridge.sdk.files import write_private

CONFIG_NAME = "config.json"


def load_repos(data_dir: Path) -> list[Path]:
    """The saved repository paths, or an empty list when nothing is configured yet."""
    path = data_dir / CONFIG_NAME
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    repos = raw.get("repos", []) if isinstance(raw, dict) else []
    return [Path(item).expanduser() for item in repos if isinstance(item, str)]


def save_repos(data_dir: Path, repos: list[Path]) -> None:
    """Atomically replace the saved repository list, owner-readable only."""
    write_private(data_dir / CONFIG_NAME, {"repos": [str(path) for path in repos]})
