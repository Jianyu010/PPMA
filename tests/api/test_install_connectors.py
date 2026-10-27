"""Standalone connectors in the installer (#627, ADR-0037), with stub ``uv`` and connector commands.

``scripts/install-connectors.sh`` runs against a fake source tree. The stub ``uv`` records what it
is asked and "builds" an empty wheel; each stub ``ppma-<name>`` records its ``--login`` call.
Nothing is installed and nothing touches launchd or the network.
"""

import stat
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "install-connectors.sh"

STANDALONE = (
    '[project]\nname = "ppma-connector-{name}"\n\n[tool.ppma-connector]\nkind = "standalone"\n'
)
SAVED = STANDALONE + 'login = "saved"\n'  # starts at login on the owner's saved command (#1686)
MANUAL = STANDALONE + 'login = "manual"\n'  # no login item at all
HOSTED = '[project]\nname = "ppma-{name}"\n\n[project.entry-points."ppma.connectors"]\n'

UV = """#!/bin/sh
echo "uv $*" >> "$LOG"
case "$1 $2" in
  "tool dir") echo "$BIN" ;;
  "tool list") cat "$TOOLS" ;;
  "tool install") ;;
  build*)
    while [ $# -gt 0 ]; do
      if [ "$1" = --out-dir ]; then touch "$2/x-0.1.0-py3-none-any.whl"; fi
      shift
    done ;;
esac
"""

CONNECTOR = '#!/bin/sh\necho "$(basename "$0") $*" >> "$LOG"\n'


def _exe(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run(
    tmp_path: Path, *, requested: str = "", tools: str = "", platform: str = "darwin"
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    src = tmp_path / "src"
    tree = [
        ("eventkit", STANDALONE),
        ("code", STANDALONE),
        ("obsidian", SAVED),
        ("anki", MANUAL),
        ("gcal", HOSTED),
    ]
    for name, body in tree:
        (src / "connectors" / name).mkdir(parents=True)
        (src / "connectors" / name / "pyproject.toml").write_text(body.format(name=name))
    stubs = tmp_path / "stubs"
    tool_bin = tmp_path / "tool-bin"
    stubs.mkdir()
    tool_bin.mkdir()
    _exe(stubs / "uv", UV)
    for name in ("eventkit", "code", "obsidian", "anki"):
        _exe(tool_bin / f"ppma-{name}", CONNECTOR)
    listing = tmp_path / "tools.txt"
    listing.write_text(tools)
    log = tmp_path / "log.txt"
    log.touch()
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for wheel in ("ppma_contracts-0.4.0-py3-none-any.whl", "ppma_bridge-0.1.0-py3-none-any.whl"):
        (wheels / wheel).touch()
    result = subprocess.run(
        ["sh", str(SCRIPT), str(src), str(tmp_path / "wheels")],
        env={
            "PATH": f"{stubs}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "LOG": str(log),
            "BIN": str(tool_bin),
            "TOOLS": str(listing),
            "PPMA_CONNECTORS": requested,
            "PPMA_CONNECTOR_PLATFORM": platform,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return result, log.read_text().splitlines()


def test_nothing_asked_and_nothing_installed_only_offers(tmp_path: Path) -> None:
    result, calls = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert not [c for c in calls if c.startswith(("uv build", "uv tool install", "ppma-"))]
    assert "Connectors you can add: anki code eventkit obsidian" in result.stdout


def test_an_asked_connector_is_its_own_tool_and_starts_at_login(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, requested="eventkit")
    assert result.returncode == 0, result.stderr
    installs = [c for c in calls if c.startswith("uv tool install")]
    assert len(installs) == 1
    assert "/wheels/ppma_contracts-0.4.0-py3-none-any.whl" in installs[0]
    assert "/wheels/ppma_bridge-0.1.0-py3-none-any.whl" in installs[0]
    assert "ppma-eventkit --login on" in calls
    assert not [c for c in calls if c.startswith("ppma-code")]


def test_an_installed_connector_upgrades_and_restarts_with_ppma(tmp_path: Path) -> None:
    tools = "ppma\n- ppma\nppma-connector-code v0.1.0\n- ppma-code\n"
    result, calls = _run(tmp_path, requested="eventkit,code", tools=tools)
    assert result.returncode == 0, result.stderr
    assert "ppma-code --login refresh" in calls
    assert "ppma-eventkit --login on" in calls
    assert "Upgrading the code connector" in result.stdout


def test_a_saved_login_connector_is_installed_and_told_how_to_turn_on(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, requested="obsidian")
    assert result.returncode == 0, result.stderr
    assert len([c for c in calls if c.startswith("uv tool install")]) == 1
    assert not [c for c in calls if c.startswith("ppma-")]  # its vaults are the owner's choice
    assert "ppma-obsidian --vault PATH --login on" in result.stdout


def test_installed_saved_login_and_manual_connectors_upgrade_differently(tmp_path: Path) -> None:
    tools = (
        "ppma\n- ppma\nppma-connector-obsidian v0.2.0\n- ppma-obsidian\n"
        "ppma-connector-anki v0.1.0\n- ppma-anki\n"
    )
    result, calls = _run(tmp_path, tools=tools)
    assert result.returncode == 0, result.stderr
    assert "ppma-obsidian --login refresh" in calls  # the owner's saved command, on new code
    assert not [c for c in calls if c.startswith("ppma-anki")]  # no login item to refresh
    assert "Upgrading the obsidian connector" in result.stdout
    assert "Run it with: ppma-anki" in result.stdout


def test_a_bridge_hosted_or_unknown_name_is_never_installed_here(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, requested="gcal nope")
    assert result.returncode == 0
    assert not [c for c in calls if c.startswith(("uv build", "uv tool install"))]
    assert "no standalone connector named 'gcal'" in result.stderr
    assert "no standalone connector named 'nope'" in result.stderr


def test_off_macos_the_tool_is_installed_but_never_started(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, requested="code", platform="linux")
    assert result.returncode == 0, result.stderr
    assert [c for c in calls if c.startswith("uv tool install")]
    assert not [c for c in calls if c.startswith("ppma-")]
    assert "macOS only" in result.stdout


def test_the_installer_hands_standalone_connectors_to_the_helper() -> None:
    text = (REPO / "scripts" / "install.sh").read_text()
    assert 'sh "$SRC/scripts/install-connectors.sh" "$SRC" "$WORK/wheels"' in text
    assert "--login off" in text  # --uninstall stops each connector before removing its tool
    assert "obsidian | anki) ;;" not in text  # Obsidian's login item is turned off too
    for name in ("eventkit", "code", "obsidian"):
        pyproject = (REPO / "connectors" / name / "pyproject.toml").read_text()
        assert 'kind = "standalone"' in pyproject
        assert "ppma.connectors" not in pyproject
