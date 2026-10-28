"""Read-only Obsidian Nightly runner capability probe (Part of #1708).

An installed executable, GUI session and owner-marked vault are *prerequisites*,
not a real-app receipt. This module never opens Obsidian or writes into a vault.
The trusted Nightly classifier must remain BLOCKED until an independently
verified external event, PPMA command, app ACK and readback actually occur.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Literal, TypedDict

MARKER = ".ppma-e2e-test-vault"
MARKER_TEXT = "PPMA_OBSIDIAN_E2E_TEST_VAULT_V1\n"
EXECUTABLE_ENV = "LIVE_APP_E2E_OBSIDIAN_BIN"
"""Where the owner pins the executable when a desktop install is not on the runner's ``PATH``."""
X11_SOCKET_DIR = "/tmp/.X11-unix"
_X_DISPLAY = re.compile(r"(?:unix)?:(\d{1,3})(?:\.\d{1,2})?\Z")
INSTALL_LOCATIONS = (
    "/opt/Obsidian/obsidian",
    "/usr/bin/obsidian",
    "/usr/local/bin/obsidian",
    "/snap/bin/obsidian",
    "~/.local/bin/obsidian",
    "/Applications/Obsidian.app/Contents/MacOS/Obsidian",
)
"""Where a normal desktop install leaves Obsidian off the runner service's ``PATH`` (#1708)."""
APPIMAGE_GLOB = "~/Applications/Obsidian*.AppImage"

Code = Literal[
    "disabled",
    "vault_unconfigured",
    "vault_not_absolute",
    "vault_missing",
    "vault_symlink",
    "vault_not_marked",
    "obsidian_not_installed",
    "gui_unavailable",
    "gui_not_in_environment",
    "prerequisites_present",
]

REASONS: dict[Code, str] = {
    "disabled": "Real-app Nightly has not been enabled by the owner",
    "vault_unconfigured": (
        "Set LIVE_APP_E2E_OBSIDIAN_VAULT to a dedicated vault on the Nightly runner"
    ),
    "vault_not_absolute": "The Nightly test Vault must have an absolute path",
    "vault_missing": "The configured Nightly test Vault directory is absent or inaccessible",
    "vault_symlink": (
        "The test Vault itself must be a real directory, not a symlink; a symlinked parent "
        "directory is allowed"
    ),
    "vault_not_marked": (
        "Mark a dedicated test Vault with .ppma-e2e-test-vault; production vaults are refused"
    ),
    "obsidian_not_installed": (
        "The Nightly runner has no discoverable Obsidian executable; install it or set "
        "LIVE_APP_E2E_OBSIDIAN_BIN to its absolute path"
    ),
    "gui_unavailable": (
        "The Nightly runner has no graphical session: no DISPLAY/WAYLAND_DISPLAY and no live "
        "display server socket on the machine"
    ),
    "gui_not_in_environment": (
        "A display server is running on the machine, but this runner process carries no "
        "DISPLAY/WAYLAND_DISPLAY; export them into the runner service"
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


def _usable(executable: str) -> bool:
    """Whether a pin names an absolute, executable file (#1708 review F1).

    A typo, a directory, a relative path or a pin left behind after an uninstall must not read as
    "the prerequisites are present": the lane would then blame the missing real-app receipt."""
    path = Path(executable)
    try:
        return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def _discover() -> str | None:
    """The executable an installed desktop left behind (#1708).

    A self-hosted runner usually runs as a service, whose ``PATH`` is not the desktop session's, so
    ``which`` alone reports a machine that does have Obsidian as one that does not."""
    found = shutil.which("obsidian")
    if found:
        return found
    appimage = Path(APPIMAGE_GLOB).expanduser()
    candidates = [Path(location).expanduser() for location in INSTALL_LOCATIONS]
    candidates += sorted(appimage.parent.glob(appimage.name))
    for candidate in candidates:
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


def _socket(path: str) -> bool:
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def _named_display() -> bool:
    """Whether this process names a local display whose server socket is really there."""
    display = (os.environ.get("DISPLAY") or "").strip()
    match = _X_DISPLAY.fullmatch(display)
    if match and _socket(os.path.join(X11_SOCKET_DIR, f"X{match.group(1)}")):
        return True
    runtime = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
    wayland = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
    return bool(runtime and wayland and "/" not in wayland) and _socket(
        os.path.join(runtime, wayland)
    )


def _display_sockets() -> bool:
    """Whether a display server is running on the machine at all, whoever started this process."""
    if any(_socket(path) for path in glob.glob(os.path.join(X11_SOCKET_DIR, "X*"))):
        return True
    runtimes = [os.environ.get("XDG_RUNTIME_DIR") or "", *sorted(glob.glob("/run/user/*"))]
    return any(
        _socket(path)
        for runtime in runtimes
        if runtime
        for path in glob.glob(os.path.join(runtime, "wayland-*"))
    )


def _display() -> Literal["ready", "elsewhere", "absent"]:
    """``ready`` for a GUI this process can open, ``elsewhere`` for one only the machine has.

    The sockets are a Linux answer, which is what the lane's runner is. Elsewhere the two
    environment variables are the only signal this stand-alone script may read (it is fetched
    alone, so it cannot borrow ``ci_capability_probe``'s display-server probes), and the absence
    of both stays ``gui_unavailable``."""
    if _named_display():
        return "ready"
    return "elsewhere" if _display_sockets() else "absent"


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
        # Only the Vault itself has to be a real directory: a symlinked *ancestor* is an ordinary
        # layout (macOS' ``/tmp``, a home on another mount), not a redirect into production.
        if path.is_symlink():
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
    if executable is None or not _usable(executable):
        # A stale or wrong pin falls back to discovery rather than making a working machine look
        # unprovisioned; discovery failing is what reports ``obsidian_not_installed``.
        executable = _discover()
    if not executable:
        return _probe("obsidian_not_installed")
    if gui_available is None:
        display = _display()
        if display != "ready":
            return _probe("gui_unavailable" if display == "absent" else "gui_not_in_environment")
    elif not gui_available:
        return _probe("gui_unavailable")
    return _probe("prerequisites_present")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enabled", choices=("true", "false"), required=True)
    parser.add_argument("--vault", default="")
    parser.add_argument("--executable", help=f"absolute Obsidian path (else ${EXECUTABLE_ENV})")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    executable = args.executable or os.environ.get(EXECUTABLE_ENV) or None
    result = inspect(enabled=args.enabled == "true", vault=args.vault, executable=executable)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"obsidian-e2e-preflight: {result['code']}: {result['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
