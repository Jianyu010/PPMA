"""Read-only Obsidian Nightly runner capability probe (Part of #1708).

An installed executable, GUI session and owner-marked vault are *prerequisites*,
not a real-app receipt. This module never opens Obsidian or writes into a vault.
The trusted Nightly classifier must remain BLOCKED until an independently
verified external event, PPMA command, app ACK and readback actually occur.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from typing import Literal, TypedDict

MARKER = ".ppma-e2e-test-vault"
MARKER_TEXT = "PPMA_OBSIDIAN_E2E_TEST_VAULT_V1\n"

Code = Literal[
    "disabled",
    "vault_unconfigured",
    "vault_not_absolute",
    "vault_missing",
    "vault_symlink",
    "vault_not_marked",
    "obsidian_not_installed",
    "gui_unavailable",
    "prerequisites_present",
]

REASONS: dict[Code, str] = {
    "disabled": "Real-app Nightly has not been enabled by the owner",
    "vault_unconfigured": (
        "Set LIVE_APP_E2E_OBSIDIAN_VAULT to a dedicated vault on the Nightly runner"
    ),
    "vault_not_absolute": "The Nightly test Vault must have an absolute path",
    "vault_missing": "The configured Nightly test Vault directory is absent or inaccessible",
    "vault_symlink": "The test Vault and its directory components may not be symlinks",
    "vault_not_marked": (
        "Mark a dedicated test Vault with .ppma-e2e-test-vault; production vaults are refused"
    ),
    "obsidian_not_installed": "The Nightly runner has no discoverable Obsidian executable",
    "gui_unavailable": (
        "The Nightly runner has no graphical Obsidian session (DISPLAY/WAYLAND_DISPLAY)"
    ),
    "prerequisites_present": (
        "Obsidian prerequisites found, but no authenticated app event, PPMA command, "
        "app ACK and independent readback were executed"
    ),
}


class Probe(TypedDict):
    app: Literal["obsidian"]
    ready: bool
    code: Code
    reason: str
    vault_path_redacted: Literal[True]
    real_app_execution_verified: Literal[False]


def _probe(code: Code) -> Probe:
    return {
        "app": "obsidian",
        "ready": code == "prerequisites_present",
        "code": code,
        "reason": REASONS[code],
        "vault_path_redacted": True,
        "real_app_execution_verified": False,
    }


def inspect(
    *,
    enabled: bool,
    vault: str,
    executable: str | None = None,
    gui_available: bool | None = None,
) -> Probe:
    """Inspect only explicit runner-owned test assets; never infer E2E PASS."""
    if not enabled:
        return _probe("disabled")
    if not vault.strip():
        return _probe("vault_unconfigured")
    path = Path(vault)
    if not path.is_absolute() or ".." in path.parts or path == Path(path.anchor):
        return _probe("vault_not_absolute")
    try:
        if any(part.is_symlink() for part in (path, *path.parents)):
            return _probe("vault_symlink")
        settings = path / ".obsidian"
        if not path.is_dir() or settings.is_symlink() or not settings.is_dir():
            return _probe("vault_missing")
        marker = path / MARKER
        if (
            marker.is_symlink()
            or not marker.is_file()
            or marker.stat().st_size != len(MARKER_TEXT.encode("utf-8"))
            or marker.read_text(encoding="utf-8") != MARKER_TEXT
        ):
            return _probe("vault_not_marked")
    except (OSError, UnicodeError):
        return _probe("vault_missing")
    if executable is None:
        executable = shutil.which("obsidian")
    if not executable:
        return _probe("obsidian_not_installed")
    if gui_available is None:
        gui_available = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if not gui_available:
        return _probe("gui_unavailable")
    return _probe("prerequisites_present")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enabled", choices=("true", "false"), required=True)
    parser.add_argument("--vault", default="")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = inspect(enabled=args.enabled == "true", vault=args.vault)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"obsidian-e2e-preflight: {result['code']}: {result['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
