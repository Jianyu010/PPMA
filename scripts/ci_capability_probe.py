"""Probe the session an executor can really prove, before evidence may claim it (#1288).

The release matrix names a required capability per row (``executor.session``) and a route that
is supposed to prove it, but a route name is not a machine. This probe records what the machine
under it actually has, and only what it can positively confirm:

- an **interactive desktop** needs an attached display on a desktop session; every other answer,
  including a probe that fails, is ``headless``. A Linux x11/wayland session, a Windows window
  station with a monitor and a macOS main display are the only proofs today.
- nothing here is inferred from a runner label, an environment guess or a workflow input, so a
  hosted shim cannot claim a desktop by naming one (§13 D10).

The record is plain JSON with no clock-free claim of its own: ``probed_at`` is when the probe ran,
and only the owning job can say whether that was the same session as the evidence. Report-only —
a probe never permits a release, and a missing probe is never a pass.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = "ppma-executor-capability-v1"
SESSIONS = ("interactive-desktop", "headless")
KEYS = frozenset({"schema", "platform", "session", "display", "method", "probed_at"})
_MAX_METHOD = 160
X11_SOCKET_DIR = "/tmp/.X11-unix"
X_DISPLAY = re.compile(r"(?:unix)?:(\d{1,3})(?:\.\d{1,2})?\Z")


def platform_name(runner_os: str) -> str:
    """A platform in the one vocabulary this probe, the manifest and the matrix share.

    GitHub spells ``runner.os`` as ``Linux``/``macOS``/``Windows``; a row in
    ``docs/specs/release-matrix-v2.json`` and the probe beside it say ``linux``/``macos``/
    ``windows``. Evidence that kept GitHub's spelling could never match a row (#1284: the first
    passing receipt said ``Linux`` and ``_receipt_status`` refused it), so both the writer and the
    comparison normalise through here — including receipts published before that.
    """
    return runner_os.strip().casefold()


@dataclass(frozen=True)
class Machine:
    """What a probe could confirm about the machine it ran on; unproven stays headless."""

    platform: str | None
    desktop: bool
    method: str


def _linux() -> Machine:
    kind = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
    if kind not in {"x11", "wayland"}:
        return Machine("linux", False, "no x11 or wayland session in the environment")
    socket_path = _display_socket(kind)
    if socket_path is None:
        return Machine("linux", False, f"{kind} session with no local display socket")
    return Machine("linux", True, f"{kind} session with a live display socket")


def _display_socket(kind: str) -> str | None:
    """The socket a live display server must be listening on, or None when none is named.

    An environment variable alone is a claim, not a display: it can be exported by anything that
    runs on the machine. The socket has to exist, so a runner that merely carries ``DISPLAY`` is
    still headless (review F1).
    """
    if kind == "wayland":
        runtime = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
        name = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
        if not runtime or not name or "/" in name:
            return None
        candidate = os.path.join(runtime, name)
    else:
        number = _x_number((os.environ.get("DISPLAY") or "").strip())
        if number is None:
            return None
        candidate = os.path.join(X11_SOCKET_DIR, f"X{number}")
    try:
        return candidate if stat.S_ISSOCK(os.stat(candidate).st_mode) else None
    except OSError:
        return None


def _x_number(display: str) -> str | None:
    """``:0``, ``:0.0`` and ``unix:1`` name a local X server; a remote or empty one does not."""
    match = X_DISPLAY.fullmatch(display)
    return None if match is None else match.group(1)


def _windows() -> Machine:
    try:
        # SM_CMONITORS = 80: a monitor is attached to the window station this process owns.
        monitors = int(ctypes.windll.user32.GetSystemMetrics(80))  # type: ignore[attr-defined]
    except (AttributeError, OSError, ValueError) as exc:
        return Machine("windows", False, f"display probe failed ({type(exc).__name__})")
    if monitors < 1:
        return Machine("windows", False, "no monitor is attached to the window station")
    return Machine("windows", True, f"{monitors} monitor(s) on the window station")


def _macos() -> Machine:
    try:
        framework = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        display_id = int(framework.CGMainDisplayID())
    except (OSError, AttributeError, ValueError) as exc:
        return Machine("macos", False, f"display probe failed ({type(exc).__name__})")
    if display_id == 0:
        return Machine("macos", False, "CoreGraphics reports no main display")
    return Machine("macos", True, "CoreGraphics reports a main display")


def inspect() -> Machine:
    """Probe this machine; an unknown platform is headless rather than a guess."""
    if sys.platform.startswith("linux"):
        return _linux()
    if sys.platform == "darwin":
        return _macos()
    if sys.platform == "win32":
        return _windows()
    return Machine(None, False, f"unknown platform {sys.platform!r}")


def capability(facts: Machine | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """The record the executor attests: one session, its proof, and when it was probed."""
    probed = inspect() if facts is None else facts
    # ``timezone.utc``, not ``datetime.UTC``: the executor's system python3 may be 3.10 (#988 F20).
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)  # noqa: UP017
    return {
        "schema": SCHEMA,
        "platform": probed.platform,
        "session": "interactive-desktop" if probed.desktop else "headless",
        "display": probed.desktop,
        "method": probed.method[:_MAX_METHOD],
        "probed_at": stamp.isoformat(),
    }


def _stamp(value: Any) -> bool:
    """A probe carries the instant it ran: no stamp, or one without a zone, proves nothing."""
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None


def session_problem(expected: str, record: Any, platform: str) -> str | None:
    """Why ``record`` cannot stand behind ``expected`` on ``platform``; ``None`` when it can.

    ``expected`` is a minimum, not an equality: a machine with a proven desktop can also run a
    headless row, so only a desktop row requires the desktop session (review F2).
    """
    if not isinstance(record, Mapping):
        return "evidence carries no executor capability probe"
    if set(record) - KEYS:
        return "the capability probe names unknown keys"
    missing = sorted(KEYS - set(record))
    if missing:
        return f"the capability probe omits {', '.join(missing)}"
    if record.get("schema") != SCHEMA:
        return "the capability probe is not ppma-executor-capability-v1"
    probed_on = record.get("platform")
    if probed_on != platform:
        return f"the capability probe ran on {probed_on!r}, not {platform}"
    session = record.get("session")
    if session not in SESSIONS:
        return "the capability probe names no known session"
    display = record.get("display")
    if not isinstance(display, bool) or display is not (session == "interactive-desktop"):
        return "the capability probe contradicts its own session and display"
    if expected == "interactive-desktop" and session != "interactive-desktop":
        return f"the capability probe proves a {session} session, not {expected}"
    method = record.get("method")
    if not isinstance(method, str) or not method.strip():
        return "the capability probe does not say how it proved the session"
    if not _stamp(record.get("probed_at")):
        return "the capability probe has no usable timestamp"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="write the record here instead of stdout")
    args = parser.parse_args(argv)
    record = capability()
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    if args.out is None:
        print(text, end="")
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(f"capability: {record['session']} on {record['platform']} ({record['method']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
