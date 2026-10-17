"""The app bundle declares why it wants access and runs the connector with the given arguments."""

import plistlib
from pathlib import Path

from ppma_eventkit.bundle import BUNDLE_ID, make_bundle


def test_bundle_declares_access_reasons_and_runs_the_connector(tmp_path: Path) -> None:
    app = make_bundle(
        tmp_path / "PPMA Calendar Connector.app",
        Path("/opt/py dir/python"),
        ["--port", "8790"],
        tmp_path / "log file.log",
        sign=False,
    )
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == BUNDLE_ID
    assert info["NSCalendarsFullAccessUsageDescription"]
    assert info["NSRemindersFullAccessUsageDescription"]
    run = (app / "Contents" / "MacOS" / "run").read_text()
    assert "'/opt/py dir/python' -m ppma_eventkit.main --port 8790 \"$@\"" in run
    assert (app / "Contents" / "MacOS" / "run").stat().st_mode & 0o111
