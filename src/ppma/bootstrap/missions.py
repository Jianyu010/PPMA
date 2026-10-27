"""Owner-controlled rollout of the managed Missions execution path."""

import json
from collections.abc import Mapping
from pathlib import Path

from ppma.missions.checkout import repository_key

MISSION_REPOS = "PPMA_MISSION_REPOS"
"""The repositories a mission may check out, as a JSON ``{"owner/name": "/absolute/path"}``."""
MISSION_CODE = "PPMA_MISSION_CODE"
"""Opt in with ``on`` to run commands and make local commits in an approved checkout."""


def mission_code(environ: Mapping[str, str]) -> bool:
    """Whether missions may run commands and commit locally in an owner-approved checkout.

    Default off: an approved repository is read and edited as before. ``on`` gives a mission a
    shallow clone with its own ``.git`` and the Bash tool, so it can run tests and commit on a
    local branch; it still holds no credentials and cannot push. An invalid setting fails before
    serving starts.
    """
    setting = environ.get(MISSION_CODE)
    if setting is None:
        return False
    if setting == "on":
        return True
    if setting == "off":
        return False
    raise ValueError(f"{MISSION_CODE} must be on or off")


def missions_enabled(environ: Mapping[str, str], *, injected_peer: bool = False) -> bool:
    """Opt in with ``PPMA_MISSIONS=on`` or an explicitly supplied internal peer.

    The default keeps legacy dispatch execution available until live acceptance. An explicit
    ``off`` wins over peer injection, and invalid settings fail before any process is started.
    Existing managed task records remain durable; disabling the Host never authorizes their
    replay through the legacy runner.
    """
    setting = environ.get("PPMA_MISSIONS")
    if setting is None:
        return injected_peer
    if setting == "on":
        return True
    if setting == "off":
        return False
    raise ValueError("PPMA_MISSIONS must be on or off")


def mission_repos(environ: Mapping[str, str]) -> Mapping[str, Path]:
    """The repositories the owner approved for mission checkouts, keyed by ``owner/name``.

    ``PPMA_MISSION_REPOS`` is a JSON object mapping a GitHub repository (``owner/name``,
    case-insensitive) to an absolute local Git work tree. Unset approves none. A malformed
    setting, a relative path or a path that is not a Git work tree fails before serving starts:
    a mistyped approval must not silently leave a mission without the repository it needs.
    """
    raw = environ.get(MISSION_REPOS)
    if raw is None or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{MISSION_REPOS} must be a JSON object") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{MISSION_REPOS} must be a JSON object")
    approved: dict[str, Path] = {}
    for key, value in parsed.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError(f"{MISSION_REPOS} maps repository names to paths")
        repository = repository_key(key)
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError(f"{MISSION_REPOS}: {key!r} must be an absolute path")
        if not (path / ".git").exists():
            raise ValueError(f"{MISSION_REPOS}: {key!r} is not a Git work tree: {path}")
        if repository in approved:
            raise ValueError(f"{MISSION_REPOS}: {repository!r} is listed twice")
        approved[repository] = path
    return approved
