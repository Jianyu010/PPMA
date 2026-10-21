"""Can PPMA's notifications reach the owner? (#908): ``desktop/notifycheck.js`` and its wiring.

The OS can hide PPMA's notifications while Electron still reports them shown (#891), so the owner
confirms a test notification; the check is kept on disk and offered until the answer is yes.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop"
GUI = ROOT / "src/ppma/api/gui_assets/js"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _node(script: str) -> Any:
    """Run ``script`` with ``c`` (notifycheck.js); return what it printed as JSON."""
    prelude = f"const c = require({json.dumps(str(DESKTOP / 'notifycheck.js'))});\n"
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=prelude + script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _steps(file: Path, script: str) -> Any:
    return _node(
        f"""
        let t = Date.parse("2026-10-20T05:00:00Z");
        const check = c.notifyCheck({{
          file: {json.dumps(str(file))}, now: () => new Date(t += 1000),
        }});
        const out = [];
        {script}
        console.log(JSON.stringify(out));
        """
    )


@needs_node
def test_never_answered_is_unknown_and_a_test_alone_does_not_answer(tmp_path: Path) -> None:
    file = tmp_path / "d" / "notify-check.json"
    out = _steps(file, "out.push(check.status()); check.recordTest(); out.push(check.status());")
    assert out == ["unknown", "unknown"]
    assert json.loads(file.read_text())["tested_at"]


@needs_node
def test_the_newest_answer_wins(tmp_path: Path) -> None:
    out = _steps(
        tmp_path / "notify-check.json",
        """
        out.push(check.recordAnswer(false), check.status());
        out.push(check.recordAnswer(true), check.status());
        out.push(check.recordAnswer(false));
        """,
    )
    assert out == ["off", "off", "ok", "ok", "off"]


@needs_node
def test_only_true_counts_as_seen(tmp_path: Path) -> None:
    out = _steps(tmp_path / "notify-check.json", 'out.push(check.recordAnswer("yes"));')
    assert out == ["off"]


@needs_node
def test_the_answer_survives_a_restart(tmp_path: Path) -> None:
    file = tmp_path / "notify-check.json"
    _steps(file, "check.recordAnswer(true);")
    assert _steps(file, "out.push(check.status());") == ["ok"]


@needs_node
def test_a_corrupt_or_odd_file_reads_as_unknown(tmp_path: Path) -> None:
    file = tmp_path / "notify-check.json"
    for content in ["{not json", "[]", '"x"', '{"confirmed_at": "yesterday"}']:
        file.write_text(content)
        assert _steps(file, "out.push(check.status());") == ["unknown"], content


@needs_node
def test_the_file_is_private(tmp_path: Path) -> None:
    file = tmp_path / "d" / "notify-check.json"
    _steps(file, "check.recordAnswer(true);")
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert stat.S_IMODE(file.parent.stat().st_mode) == 0o700


@needs_node
def test_the_settings_link_per_platform() -> None:
    out = _node(
        'console.log(JSON.stringify(["darwin", "win32", "linux"].map((p) => c.settingsUrl(p))));'
    )
    assert out == [
        "x-apple.systempreferences:com.apple.Notifications-Settings.extension",
        "ms-settings:notifications",
        None,
    ]


@needs_node
def test_the_home_card_shows_while_the_answer_is_no_or_missing_with_items() -> None:
    script = f"""
    globalThis.Node = class {{}};
    globalThis.document = {{}};
    globalThis.window = {{ location: {{ search: "" }} }};
    const n = await import({json.dumps((GUI / "notifications.js").as_uri())});
    const cases = [["off", null], ["off", []], ["unknown", []], ["unknown", [{{}}]],
                   ["unknown", null], ["ok", [{{}}]], [undefined, [{{}}]]];
    console.log(JSON.stringify(cases.map(([s, items]) => n.cardShown(s, items))));
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert json.loads(result.stdout) == [True, True, False, True, False, False, False]


def test_main_and_preload_wire_the_check() -> None:
    main = (DESKTOP / "main.js").read_text()
    channels = ("notify-check", "notify-test", "notify-answer", "open-notify-settings")
    for channel in (f"ppma:{name}" for name in channels):
        assert f'ipcMain.handle("{channel}", ' in main
        assert f'"{channel}"' in (DESKTOP / "preload.js").read_text()
    # every handler checks that PPMA's own page asked
    section = main.split("can PPMA notify you? (#908)")[1]
    section = section.split("function openNotifyCheck()")[0]
    assert section.count("fromPage(event)") == 4
    assert 'notifyState.status() !== "ok" && { label: t("Check that PPMA can notify you…")' in main
    assert 'webContents.send("ppma:open-notify-check")' in main
    # after a failed start showWindow() opens nothing, so the tray item must not touch a null win
    opener = main.split("function openNotifyCheck()")[1].split("\n}\n")[0]
    assert opener.index("if (!win || win.isDestroyed()) return;") < opener.index("webContents")
    preload = (DESKTOP / "preload.js").read_text()
    names = ("notifyCheck", "notifyTest", "notifyAnswer", "openNotifySettings", "onOpenNotifyCheck")
    for name in names:
        assert f"{name}:" in preload
    page = (GUI / "main.js").read_text()
    assert "renderNotifyCard(notifyRoot)" in page
    assert 'shell?.onOpenNotifyCheck?.(() => openSheet("notifications"))' in page
