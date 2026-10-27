"""A new install clears the desktop window's GUI caches (#1079): ``desktop/guicache.js``.

Run with node.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

INSTALL = {
    "channel": "source",
    "version": "0.4.1.dev3",
    "commit": "7be67ab",
    "installed_at": "2026-10-22T08:00:00Z",
}


def _start(
    user_data: Path, install: dict[str, str], app_version: str = "0.1.0", fail: bool = False
) -> bool:
    """One shell start: returns whether it cleared the caches."""
    module = json.dumps(str(DESKTOP / "guicache.js"))
    config = json.dumps({"install": install})
    dir_ = json.dumps(str(user_data))
    version = json.dumps(app_version)
    script = f"""
    const g = require({module});
    let cleared = false;
    const clear = async () => {{
      if ({json.dumps(fail)}) throw new Error("busy");
      cleared = true;
    }};
    const stamp = g.buildStamp({config}, {version});
    g.freshenGuiCache({{ dir: {dir_}, stamp, clear }})
      .then((did) => {{
        if (did !== cleared) process.exit(3);
        console.log(JSON.stringify(cleared));
      }})
      .catch(() => console.log(JSON.stringify(cleared)));
    """
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return bool(json.loads(result.stdout))


def test_the_first_start_clears_and_an_unchanged_build_does_not(tmp_path: Path) -> None:
    assert _start(tmp_path, INSTALL) is True
    assert json.loads((tmp_path / "gui-build.json").read_text())["commit"] == "7be67ab"
    assert _start(tmp_path, INSTALL) is False


@pytest.mark.parametrize(
    "change",
    [{"commit": "0d4a952"}, {"version": "0.4.2"}, {"installed_at": "2026-10-27T09:00:00Z"}],
)
def test_a_new_install_clears_the_caches(tmp_path: Path, change: dict[str, str]) -> None:
    _start(tmp_path, INSTALL)
    assert _start(tmp_path, {**INSTALL, **change}) is True
    assert _start(tmp_path, {**INSTALL, **change}) is False


def test_a_new_shell_version_clears_the_caches(tmp_path: Path) -> None:
    _start(tmp_path, INSTALL)
    assert _start(tmp_path, INSTALL, app_version="0.2.0") is True


def test_a_failed_clear_is_tried_again_on_the_next_start(tmp_path: Path) -> None:
    _start(tmp_path, INSTALL)
    new = {**INSTALL, "commit": "0d4a952"}
    assert _start(tmp_path, new, fail=True) is False
    assert _start(tmp_path, new) is True


def test_the_shell_clears_both_caches_before_it_loads_the_gui() -> None:
    main = (DESKTOP / "main.js").read_text(encoding="utf-8")
    ready = main.index("app.whenReady()")
    assert ready < main.index("freshenGuiCache(", ready) < main.index("showStartup()", ready)
    cache = (DESKTOP / "guicache.js").read_text(encoding="utf-8")
    assert "clearCache()" in cache
    assert "clearCodeCaches(" in cache
