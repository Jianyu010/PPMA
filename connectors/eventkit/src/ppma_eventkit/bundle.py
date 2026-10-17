"""Wrap the connector in a small macOS app, so macOS can ask for Calendar and Reminders access.

Since macOS 14 a process gets the access prompt only if the app responsible for it declares why
it wants access (``NS*UsageDescription``). A Python process started from Terminal, an IDE or
Claude inherits that app's declarations, which have none, so the request is refused without a
prompt. Launched with ``open``, this bundle is its own responsible app: macOS asks once, and the
answer sticks to the bundle.
"""

import plistlib
import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path

BUNDLE_ID = "com.ppma.connector.eventkit"
NAME = "PPMA Calendar Connector"
CALENDARS = (
    "PPMA reads your calendars to manage your schedule, and writes only to its own PPMA calendar."
)
REMINDERS = "PPMA reads your reminders, and writes only to its own PPMA list."


def make_bundle(
    path: Path, python: Path, args: Sequence[str], log: Path, *, sign: bool = True
) -> Path:
    """Write the bundle at ``path`` that runs ``python -m ppma_eventkit.main *args``.

    Arguments given at launch (``open <bundle> --args --check``) follow ``args``.
    """
    executable = path / "Contents" / "MacOS" / "run"
    executable.parent.mkdir(parents=True, exist_ok=True)
    info = {
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleName": NAME,
        "CFBundleExecutable": "run",
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": "0.1.0",
        "LSUIElement": True,
        "NSCalendarsFullAccessUsageDescription": CALENDARS,
        "NSCalendarsUsageDescription": CALENDARS,
        "NSRemindersFullAccessUsageDescription": REMINDERS,
        "NSRemindersUsageDescription": REMINDERS,
    }
    with (path / "Contents" / "Info.plist").open("wb") as stream:
        plistlib.dump(info, stream)
    command = shlex.join([str(python), "-m", "ppma_eventkit.main", *args])
    executable.write_text(
        f'#!/bin/sh\nexec {command} "$@" >> {shlex.quote(str(log))} 2>&1\n', encoding="utf-8"
    )
    executable.chmod(0o755)
    if sign:
        subprocess.run(["codesign", "--sign", "-", "--force", str(path)], check=True)
    return path
