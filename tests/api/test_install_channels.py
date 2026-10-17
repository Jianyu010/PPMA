"""Install channels (ADR-0021 Amendment 4 point 6): stable by default, main on request, or a ref.

``scripts/install.sh --print-ref`` resolves the channel with stub ``gh`` and ``git`` commands, so
nothing here touches the network. The desktop.json merge is the installer's own Python, run with
this interpreter; the desktop's update module runs under node.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
INSTALL = REPO / "scripts" / "install.sh"
UPDATE = REPO / "desktop" / "update.js"

LS_REMOTE = "\n".join(
    f"{i:040x}\trefs/tags/{tag}"
    for i, tag in enumerate(
        ["contracts-v0.4.0", "ppma-v0.1.0", "ppma-v0.9.0", "ppma-v0.10.0", "ppma-v0.11.0-rc1"]
    )
)


def _stub(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _resolve(
    tmp_path: Path, *, git: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _stub(bin_dir, "gh", "exit 1\n")  # not logged in: the script moves on to git
    _stub(bin_dir, "git", git)
    return subprocess.run(
        ["sh", str(INSTALL), "--print-ref"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), **(env or {})},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_stable_installs_the_newest_release_tag(tmp_path: Path) -> None:
    listing = tmp_path / "ls-remote.txt"
    listing.write_text(LS_REMOTE + "\n")
    result = _resolve(tmp_path, git=f'cat "{listing}"\n')
    assert result.returncode == 0, result.stderr
    # Numeric order (0.10 after 0.9); contracts tags and pre-releases are not stable versions.
    assert result.stdout == "stable ppma-v0.10.0\n"


def test_stable_falls_back_to_main_with_a_warning_before_the_first_tag(tmp_path: Path) -> None:
    result = _resolve(tmp_path, git="printf '%s\\trefs/tags/contracts-v0.4.0\\n' abc\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "stable main\n"
    assert "no stable version" in result.stderr


def test_stable_without_access_to_the_repo_fails(tmp_path: Path) -> None:
    result = _resolve(tmp_path, git="exit 128\n")
    assert result.returncode != 0
    assert "couldn't list" in result.stderr


def test_main_and_a_pinned_ref_need_no_tag_listing(tmp_path: Path) -> None:
    never = "echo called >&2; exit 1\n"
    main = _resolve(tmp_path, git=never, env={"PPMA_CHANNEL": "main"})
    assert (main.returncode, main.stdout) == (0, "main main\n")
    pinned = _resolve(
        tmp_path, git=never, env={"PPMA_CHANNEL": "stable", "PPMA_REF": "ppma-v0.1.0"}
    )
    assert (pinned.returncode, pinned.stdout) == (0, "ref ppma-v0.1.0\n")
    source = _resolve(tmp_path, git=never, env={"PPMA_SOURCE": str(REPO)})
    assert (source.returncode, source.stdout) == (0, "source \n")
    unknown = _resolve(tmp_path, git=never, env={"PPMA_CHANNEL": "beta"})
    assert unknown.returncode != 0
    assert "unknown PPMA_CHANNEL" in unknown.stderr


def _merge(config: Path, *args: str) -> dict[str, object]:
    text = INSTALL.read_text(encoding="utf-8")
    program = re.search(r"<<'PY'\n(.*?)\nPY\n", text, re.DOTALL)
    assert program is not None
    subprocess.run(
        [sys.executable, "-", str(config), *args],
        input=program.group(1),
        text=True,
        check=True,
        timeout=30,
    )
    assert stat.S_IMODE(os.stat(config).st_mode) == 0o600
    loaded = json.loads(config.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_installer_records_channel_and_commit_and_keeps_app_settings(tmp_path: Path) -> None:
    config = tmp_path / "desktop.json"
    config.write_text(json.dumps({"port": 9000, "backup_dir": "/Volumes/x/ppma-backup"}))
    commit = "a" * 40
    written = _merge(
        config, "/bin/ppma", "9000", "strict", "configured", "", "main", "main", commit, "0.1.0", ""
    )
    assert written["backup_dir"] == "/Volumes/x/ppma-backup"  # the app's setting survives
    assert (written["ppma"], written["port"], written["auth"]) == ("/bin/ppma", 9000, "strict")
    install = written["install"]
    assert isinstance(install, dict)
    assert install["channel"] == "main"
    assert install["ref"] == "main"
    assert install["commit"] == commit
    assert install["version"] == "0.1.0"
    assert install["source"] is None
    # A broken file is replaced, not fatal.
    config.write_text("{not json")
    fresh = _merge(
        config, "/bin/ppma", "8765", "strict", "configured", "/n", "source", "", "", "", "/c"
    )
    assert fresh["path"] == "/n"
    install = fresh["install"]
    assert isinstance(install, dict)
    assert (install["channel"], install["ref"], install["source"]) == ("source", None, "/c")


def test_the_installer_ships_itself_and_records_what_it_installed() -> None:
    text = INSTALL.read_text(encoding="utf-8")
    assert 'cp "$SRC/scripts/install.sh" "$1/app/install.sh"' in text
    assert 'COMMIT="$(git -C "$SRC" rev-parse HEAD' in text
    assert 'CHANNEL="${PPMA_CHANNEL:-stable}"' in text


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _update(call: str) -> object:
    module = json.dumps(str(UPDATE))
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=f"const u = require({module}); console.log(JSON.stringify({call}));",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@needs_node
def test_the_desktop_updates_within_its_channel() -> None:
    def env(install: str) -> object:
        return _update(
            f"u.updateEnv(u.installInfo({{ install: {install} }}), "
            '{ PATH: "/p", PPMA_REF: "stale", PPMA_NO_OPEN: "1" })'
        )

    assert env('{ channel: "stable", ref: "ppma-v0.1.0" }') == {
        "PATH": "/p",
        "PPMA_CHANNEL": "stable",
    }
    assert env('{ channel: "main", ref: "main" }') == {"PATH": "/p", "PPMA_CHANNEL": "main"}
    assert env('{ channel: "ref", ref: "feat/x" }') == {"PATH": "/p", "PPMA_REF": "feat/x"}
    assert env('{ channel: "source", source: "/src" }') == {"PATH": "/p", "PPMA_SOURCE": "/src"}
    # An install made before channels fetched main, so it keeps updating from main.
    assert _update("u.updateEnv(u.installInfo({}), {})") == {"PPMA_CHANNEL": "main"}
    assert _update('u.installInfo({ install: { channel: "beta" } }).channel') == "main"


@needs_node
def test_the_tray_shows_version_channel_and_commit() -> None:
    def label(install: str) -> object:
        return _update(f"u.versionLabel(u.installInfo({{ install: {install} }}))")

    commit = '"0123456789abcdef"'
    stable = f'{{ channel: "stable", ref: "ppma-v0.1.0", version: "0.1.0", commit: {commit} }}'
    assert label(stable) == ("PPMA 0.1.0 · stable")
    assert label(f'{{ channel: "stable", ref: "main", version: "0.0.0", commit: {commit} }}') == (
        "PPMA 0.0.0 · stable (no release yet: main @ 0123456)"
    )
    assert label(f'{{ channel: "main", ref: "main", version: "0.1.0", commit: {commit} }}') == (
        "PPMA 0.1.0 · main @ 0123456"
    )
    assert _update("u.versionLabel(u.installInfo({}))") == "PPMA · main"


def test_the_installer_records_what_it_installed_for_the_bridge(tmp_path: Path) -> None:
    """The bridge downloads connectors only for an install of exactly a release tag (#543)."""
    text = INSTALL.read_text(encoding="utf-8")
    program = re.search(r"<<'RECORD'\n(.*?)\nRECORD\n", text, re.DOTALL)
    assert program is not None
    record = tmp_path / "install.json"
    for args, expected in (
        (("stable", "ppma-v1.2.0", "1.2.0", "a" * 40), "ppma-v1.2.0"),
        (("source", "", "1.2.0", ""), None),
    ):
        subprocess.run(
            [sys.executable, "-", str(record), *args],
            input=program.group(1),
            text=True,
            check=True,
            timeout=30,
        )
        loaded = json.loads(record.read_text(encoding="utf-8"))
        assert (loaded["channel"], loaded["ref"], loaded["version"]) == (
            args[0],
            expected,
            "1.2.0",
        )
