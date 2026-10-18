"""The host's IANA timezone: the user's zone until the PPMA app reports one (#668)."""

import os
from pathlib import Path

from ppma.core.user_zone import zone

LOCALTIME = Path("/etc/localtime")
"""The system zone link on macOS and most Linux systems (``…/zoneinfo/<Area>/<City>``)."""


def host_zone(*, environ: dict[str, str] | None = None, localtime: Path = LOCALTIME) -> str:
    """``TZ`` when it names an IANA zone, else the zone ``/etc/localtime`` links to, else
    ``UTC``. Never raises: an unreadable or unknown zone is UTC."""
    env = os.environ if environ is None else environ
    for candidate in (env.get("TZ", "").lstrip(":"), _linked(localtime)):
        if not candidate:
            continue
        try:
            zone(candidate)
        except ValueError:
            continue
        return candidate
    return "UTC"


def _linked(localtime: Path) -> str:
    try:
        target = str(localtime.resolve(strict=True))
    except OSError:
        return ""
    _, found, name = target.partition("zoneinfo/")
    return name if found else ""
