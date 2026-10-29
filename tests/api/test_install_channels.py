"""Install channels (ADR-0021 Amendment 4 point 6, Amendments 14 and 19): nightly by default;
stable, main or a ref on request.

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
        [
            "contracts-v0.4.0",
            "ppma-v0.1.0",
            "ppma-v0.9.0",
            "ppma-v0.10.0",
            "ppma-v0.10.2",
            "ppma-v0.10.10",
            "ppma-v0.11.0-rc1",
        ]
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
    result = _resolve(tmp_path, git=f'cat "{listing}"\n', env={"PPMA_CHANNEL": "stable"})
    assert result.returncode == 0, result.stderr
    # Numeric order (0.10 after 0.9); contracts tags, pre-releases and nightly builds
    # (X.Y.Z with Z > 0, ADR-0021 Amendment 14) are not stable versions.
    assert result.stdout == "stable ppma-v0.10.0\n"


def test_nightly_is_the_default_channel(tmp_path: Path) -> None:
    """ADR-0021 Amendment 19: without PPMA_CHANNEL the installer takes the newest release."""
    listing = tmp_path / "ls-remote.txt"
    listing.write_text(LS_REMOTE + "\n")
    result = _resolve(tmp_path, git=f'cat "{listing}"\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout == "nightly ppma-v0.10.10\n"


def test_nightly_installs_the_newest_version_tag(tmp_path: Path) -> None:
    listing = tmp_path / "ls-remote.txt"
    listing.write_text(LS_REMOTE + "\n")
    result = _resolve(tmp_path, git=f'cat "{listing}"\n', env={"PPMA_CHANNEL": "nightly"})
    assert result.returncode == 0, result.stderr
    assert result.stdout == "nightly ppma-v0.10.10\n"  # numeric patch order, 10 after 2
    stable_newer = tmp_path / "stable-newer.txt"
    stable_newer.write_text(LS_REMOTE + "\n" + f"{'f' * 40}\trefs/tags/ppma-v0.11.0\n")
    newer = _resolve(tmp_path, git=f'cat "{stable_newer}"\n', env={"PPMA_CHANNEL": "nightly"})
    assert newer.stdout == "nightly ppma-v0.11.0\n"  # a stable release newer than every nightly
    none = _resolve(
        tmp_path,
        git="printf '%s\\trefs/tags/contracts-v0.4.0\\n' abc\n",
        env={"PPMA_CHANNEL": "nightly"},
    )
    assert (none.returncode, none.stdout) == (0, "nightly main\n")
    assert "no nightly or stable version" in none.stderr


def test_stable_falls_back_to_main_with_a_warning_before_the_first_tag(tmp_path: Path) -> None:
    result = _resolve(
        tmp_path,
        git="printf '%s\\trefs/tags/contracts-v0.4.0\\n' abc\n",
        env={"PPMA_CHANNEL": "stable"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "stable main\n"
    assert "no stable version" in result.stderr


def test_stable_without_access_to_the_repo_fails(tmp_path: Path) -> None:
    result = _resolve(tmp_path, git="exit 128\n", env={"PPMA_CHANNEL": "stable"})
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
    # The build version (ADR-0021 Amendment 14), not the pyproject.toml floor.
    assert 'python -I "$SRC/src/ppma/common/version.py"' in text
    assert 'VERSION="${FLOOR:-0.0.0}+unknown"' in text
    # #1269 F1: the warning must also fire when version.py returns <floor>+unknown, not only
    # when it prints nothing.
    assert 'case "$VERSION" in' in text
    assert "*+unknown)" in text
    assert "couldn't read $REPO's history" in text
    assert 'CHANNEL="${PPMA_CHANNEL:-nightly}"' in text


@pytest.mark.skipif(shutil.which("awk") is None, reason="needs awk")
def test_the_installer_reads_the_floor_only_from_the_project_table(tmp_path: Path) -> None:
    """#1269 F4: the installer's awk takes ``[project] version``, not another table's."""
    text = INSTALL.read_text(encoding="utf-8")
    program = re.search(r"""FLOOR="\$\(awk '(.*?)' "\$SRC/pyproject.toml"\)\"""", text, re.S)
    assert program is not None
    pyproject = tmp_path / "pyproject.toml"

    def floor(body: str) -> str:
        pyproject.write_text(body, encoding="utf-8")
        done = subprocess.run(
            ["awk", program.group(1), str(pyproject)],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    # A tool table before [project] would win under a first-line search.
    assert (
        floor('[tool.x]\nversion = "9.9.9"\n\n[project]\nname = "ppma"\nversion = "0.1.0"\n')
        == "0.1.0"
    )
    assert floor('[tool.x]\nversion = "9.9.9"\n\n[project]\nname = "ppma"\n') == ""
    assert floor('[project]\nname = "ppma"\ndynamic = ["version"]\n') == ""


def test_the_installer_takes_a_tag_version_when_the_module_cannot_run() -> None:
    """#1559 F1: a ``ppma-vX.Y.Z`` install is that version without asking anyone (ADR-0021
    Amendment 13 point 5), and a tag older than ``version.py`` — the current stable — has no
    module to run. The fallback block runs as the shell does, from stdin (no argument quoting)."""
    text = INSTALL.read_text(encoding="utf-8")
    block = re.search(r'case "\$VERSION" in\n  "" \| \*\+unknown\).*?\nesac\n', text, re.S)
    assert block is not None
    script = "\n".join(
        ('warn() { printf "warn: %s\\n" "$1" >&2; }', block.group(0), 'printf "%s" "$VERSION"')
    )

    def version(ref: str, found: str = "", floor: str = "0.1.0") -> tuple[str, str]:
        done = subprocess.run(
            ["sh", "-s"],
            input=script,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            env={**os.environ, "REF": ref, "VERSION": found, "FLOOR": floor},
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip(), done.stderr

    assert version("ppma-v0.1.0") == ("0.1.0", "")  # no warning: the tag is the answer
    assert version("ppma-v0.2.10")[0] == "0.2.10"
    assert version("ppma-v0.1.0", found="0.1.0+unknown")[0] == "0.1.0"
    assert version("ppma-v0.1.0", found="0.1.4.dev8")[0] == "0.1.4.dev8"  # the module wins
    assert version("main") == ("0.1.0+unknown", version("main")[1])
    assert version("main")[1].startswith("warn: couldn't read")
    assert version("main", floor="")[0] == "0.0.0+unknown"
    assert version("ppma-v0.2.0-rc1")[0] == "0.1.0+unknown"
    assert version("ppma-v0.1.0.1")[0] == "0.1.0+unknown"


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
    assert env('{ channel: "nightly", ref: "ppma-v0.1.3" }') == {
        "PATH": "/p",
        "PPMA_CHANNEL": "nightly",
    }
    assert env('{ channel: "ref", ref: "feat/x" }') == {"PATH": "/p", "PPMA_REF": "feat/x"}
    assert env('{ channel: "source", source: "/src" }') == {"PATH": "/p", "PPMA_SOURCE": "/src"}
    # The installer's hand-over state never reaches the next update (#659).
    handed = '{ PPMA_HANDED_OVER: "1", PPMA_HANDOVER_SRC: "/tmp/gone", PPMA_HANDOVER_REF: "main" }'
    main = 'u.installInfo({ install: { channel: "main" } })'
    assert _update(f"u.updateEnv({main}, {handed})") == {"PPMA_CHANNEL": "main"}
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
    nightly = f'{{ channel: "nightly", ref: "ppma-v0.1.3", version: "0.1.3", commit: {commit} }}'
    assert label(nightly) == "PPMA 0.1.3 · nightly"
    assert _update(f"u.updateLabel(u.installInfo({{ install: {nightly} }}))") == (
        "Update to the newest nightly build…"
    )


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


# The hand-over (#659): the installer runs the fetched version's own installer, at most once.

# A newer installer that knows the hand-over: it reports what it was handed and exits 7.
NEXT_INSTALLER = """#!/bin/sh
# knows PPMA_HANDOVER_SRC
if [ "${1:-}" = --print-ref ]; then echo "$PPMA_HANDOVER_CHANNEL $PPMA_HANDOVER_REF"; exit 0; fi
echo "next: $PPMA_HANDED_OVER|$PPMA_HANDOVER_CHANNEL|$PPMA_HANDOVER_REF|$PPMA_HANDOVER_SRC|$*"
exit 7
"""

# Writes what is left of the hand-over state in a child's environment, where an opened app would
# see it, to $HOME/leak.txt.
LEAK_CHECK = (
    'echo "${PPMA_HANDED_OVER:-}${PPMA_HANDOVER_SRC:-}${PPMA_HANDOVER_CHANNEL:-}'
    '${PPMA_HANDOVER_REF:-}|" >"$HOME/leak.txt"\n'
    "exit 1\n"
)


def _tree(path: Path, installer: str) -> Path:
    """A fetched source with only an installer (no desktop/, so the running one stops early)."""
    (path / "scripts").mkdir(parents=True)
    (path / "scripts" / "install.sh").write_text(installer, encoding="utf-8")
    return path


def _install(
    tmp_path: Path,
    *,
    env: dict[str, str],
    script: Path = INSTALL,
    stdin: bool = False,
    git: str = "echo git called >&2; exit 1\n",
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _stub(bin_dir, "gh", "exit 1\n")
    _stub(bin_dir, "git", git)
    for name in ("uv", "curl", "unzip"):  # present, never reached before the hand-over
        _stub(bin_dir, name, f"echo {name} called >&2; exit 1\n")
    command = ["sh", "-s"] if stdin else ["sh", str(script)]
    return subprocess.run(
        command,
        input=script.read_text(encoding="utf-8") if stdin else None,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        cwd=tmp_path,
    )


def test_an_update_hands_over_to_the_fetched_installer(tmp_path: Path) -> None:
    """The tray feeds the old installer on stdin; the new one runs with the fetched source."""
    fetched = tmp_path / "fetched"
    clone = (
        'if [ "$1" = clone ]; then for last; do :; done; mkdir -p "$last/scripts"; '
        f'cp "{fetched}" "$last/scripts/install.sh"; exit 0; fi; exit 1\n'
    )
    fetched.write_text(NEXT_INSTALLER, encoding="utf-8")
    result = _install(tmp_path, env={"PPMA_CHANNEL": "main"}, stdin=True, git=clone)
    assert result.returncode == 7, result.stderr  # its exit status is the update's
    line = result.stdout.strip().splitlines()[-1]
    guard, channel, ref, src, args = line.removeprefix("next: ").split("|")
    # The resolved channel and ref, and the clone itself: nothing is resolved or fetched again.
    assert (guard, channel, ref, args) == ("1", "main", "main", "")
    assert src.endswith("/ppma")
    assert "uv called" not in result.stderr


def test_the_hand_over_comes_before_the_prerequisites(tmp_path: Path) -> None:
    """No uv and a failing curl: the installer being installed owns those steps (#659 F3)."""
    source = _tree(tmp_path / "src", NEXT_INSTALLER)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "curl", "echo curl called >&2; exit 1\n")
    result = subprocess.run(
        ["sh", str(INSTALL)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "PPMA_SOURCE": str(source)},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 7, result.stderr
    assert "curl called" not in result.stderr
    assert "Installing uv" not in result.stdout


def test_a_local_checkout_hands_over_to_its_own_installer(tmp_path: Path) -> None:
    source = _tree(tmp_path / "src", NEXT_INSTALLER)
    result = _install(tmp_path, env={"PPMA_SOURCE": str(source)})
    assert result.returncode == 7, result.stderr
    assert f"next: 1|source||{source}|" in result.stdout


def test_the_same_installer_runs_on_without_a_hand_over(tmp_path: Path) -> None:
    """`PPMA_SOURCE=. sh scripts/install.sh`: the running script is the source's own."""
    source = _tree(tmp_path / "src", INSTALL.read_text(encoding="utf-8"))
    result = _install(
        tmp_path, env={"PPMA_SOURCE": str(source)}, script=source / "scripts" / "install.sh"
    )
    assert result.returncode != 0
    assert "Handing over" not in result.stdout
    assert "has no desktop/ shell" in result.stderr


def test_the_hand_over_happens_at_most_once(tmp_path: Path) -> None:
    source = _tree(tmp_path / "src", NEXT_INSTALLER)
    result = _install(tmp_path, env={"PPMA_SOURCE": str(source), "PPMA_HANDED_OVER": "1"})
    assert "next:" not in result.stdout
    assert "has no desktop/ shell" in result.stderr


def test_an_installer_without_the_hand_over_is_not_handed_to(tmp_path: Path) -> None:
    """An older pinned ref's installer would resolve and fetch again; this one carries on."""
    source = _tree(tmp_path / "src", "#!/bin/sh\necho old installer ran\nexit 7\n")
    result = _install(tmp_path, env={"PPMA_SOURCE": str(source)})
    assert "old installer ran" not in result.stdout
    assert "has no desktop/ shell" in result.stderr


def test_an_installer_that_only_names_the_hand_over_is_not_handed_to(tmp_path: Path) -> None:
    """It must say it would install what it is handed, not merely mention the variable."""
    ignores = '#!/bin/sh\n# PPMA_HANDOVER_SRC\necho "stable ppma-v9.9.9"\necho ran >&2\nexit 7\n'
    source = _tree(tmp_path / "src", ignores)
    result = _install(tmp_path, env={"PPMA_SOURCE": str(source)})
    assert "Handing over" not in result.stdout
    assert "has no desktop/ shell" in result.stderr


def test_a_hand_over_with_a_bad_channel_fails(tmp_path: Path) -> None:
    source = _tree(tmp_path / "src", "")
    for channel, ref in (("", "main"), ("beta", "main"), ("stable", "")):
        handed = {
            "PPMA_HANDED_OVER": "1",
            "PPMA_HANDOVER_SRC": str(source),
            "PPMA_HANDOVER_CHANNEL": channel,
            "PPMA_HANDOVER_REF": ref,
        }
        result = _resolve(tmp_path, git="exit 1\n", env=handed)
        assert result.returncode != 0
        assert "handed over" in result.stderr


def test_a_handed_over_installer_uses_what_it_was_handed(tmp_path: Path) -> None:
    source = _tree(tmp_path / "src", "")
    handed = {
        "PPMA_HANDED_OVER": "1",
        "PPMA_HANDOVER_SRC": str(source),
        "PPMA_HANDOVER_CHANNEL": "stable",
        "PPMA_HANDOVER_REF": "ppma-v0.10.0",
        "PPMA_CHANNEL": "stable",  # would list tags; the stub git fails if it is asked
    }
    printed = _install(tmp_path, env=handed, script=INSTALL)
    assert printed.returncode != 0
    assert "git called" not in printed.stderr  # no tag listing, no clone
    assert f"{source} has no desktop/ shell" in printed.stderr
    ref = _resolve(tmp_path, git="echo git called >&2; exit 1\n", env=handed)
    assert (ref.returncode, ref.stdout) == (0, "stable ppma-v0.10.0\n")


def test_the_hand_over_state_does_not_reach_the_opened_app(tmp_path: Path) -> None:
    """The installer's children (and the app it opens, so its next tray update) never see it."""
    source = _tree(tmp_path / "src", "")
    (source / "desktop").mkdir()
    (source / "desktop" / "main.js").write_text("", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "git", LEAK_CHECK)  # `git rev-parse`, a child
    for name in ("osascript", "pgrep", "pkill"):  # quitting the app is never real here
        _stub(bin_dir, name, "exit 1\n")
    for name in ("uv", "curl", "unzip"):  # stops the run at the first build
        _stub(bin_dir, name, "exit 1\n")
    result = subprocess.run(
        ["sh", str(INSTALL)],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "PPMA_HANDED_OVER": "1",
            "PPMA_HANDOVER_SRC": str(source),
            "PPMA_HANDOVER_CHANNEL": "main",
            "PPMA_HANDOVER_REF": "main",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    leak = tmp_path / "leak.txt"
    assert leak.exists(), result.stderr  # the child ran
    assert leak.read_text(encoding="utf-8") == "|\n"


def test_uninstall_keeps_desktop_json(tmp_path: Path) -> None:
    """--uninstall promises to keep settings, and desktop.json holds the port, auth and app ones."""
    config = tmp_path / ".config" / "ppma"
    config.mkdir(parents=True)
    settings = config / "desktop.json"
    settings.write_text('{"port": 8765, "auth": "strict"}\n', encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("osascript", "pkill", "uv"):  # quitting the app is never real here
        _stub(bin_dir, name, "exit 0\n")
    result = subprocess.run(
        ["sh", str(INSTALL), "--uninstall"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert settings.read_text(encoding="utf-8") == '{"port": 8765, "auth": "strict"}\n'


def test_the_installer_says_how_to_reach_ppma_from_a_new_terminal(tmp_path: Path) -> None:
    """uv is installed without editing shell startup files, so a fresh shell may not find ppma.

    #344 F2: the hint reads the PATH the shell started with. Step 2 adds uv's bin directory — where
    ppma usually lands — to `$PATH`, so a hint that asked `$PATH` would never fire.
    """
    text = INSTALL.read_text(encoding="utf-8")
    assert text.index('PATH_AT_START="$PATH"') < text.index("if ! command -v uv")
    block = re.search(r'case ":\$PATH_AT_START:" in\n.*?\nesac\n', text, re.S)
    assert block is not None
    script = 'warn() { printf "warn: %s\\n" "$1" >&2; }\n' + block.group(0)

    def hint(path_at_start: str, bindir: Path) -> str:
        done = subprocess.run(
            ["sh", "-s"],
            input=script,
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
            env={
                "PATH": "/usr/bin:/bin",
                "PATH_AT_START": path_at_start,
                "PPMA_BIN": str(bindir / "ppma"),
            },
        )
        assert done.returncode == 0, done.stderr
        return done.stderr

    bindir = tmp_path / ".local" / "bin"
    fresh = hint("/usr/bin:/bin", bindir)  # what uv's installer leaves a new terminal with
    assert "To run 'ppma' from a new terminal" in fresh
    assert "uv tool update-shell" in fresh
    assert hint(f"{bindir}:/usr/bin:/bin", bindir) == ""  # already on PATH: nothing to say


def test_every_installer_download_gives_up_on_a_stalled_transfer() -> None:
    """#1922: a Weekly clean install burned its whole window on a fetch that never moved.

    The installer's own downloads must bound the *wait*, not the throughput: a transfer that
    stops making progress aborts within the stall window, while a slow link that keeps moving
    still gets the full attempt. uv's installer is downloaded first, so a refused fetch is this
    script's error rather than a piped installer's silent no-op.
    """
    text = INSTALL.read_text(encoding="utf-8")
    stall = "--speed-limit 1024 --speed-time 30"
    assert f"{stall} https://astral.sh/uv/install.sh" in text
    assert '-o "$WORK/uv-install.sh"' in text
    assert 'sh "$WORK/uv-install.sh"' in text
    assert f'{stall} "$BASE/$ZIP"' in text
    assert f'{stall} "$BASE/SHASUMS256.txt"' in text


def test_every_installer_download_retries_a_dropped_stream() -> None:
    """#1922 F1: `--retry` retries a timeout, not a dropped stream, which is what the Weekly hit.

    `--retry-all-errors` needs curl >= 7.71 and end users install on macOS images older than that,
    so it is probed once and passed only where the local curl accepts it — an empty value must
    expand to no argument, not to an empty one curl would read as a URL.
    """
    text = INSTALL.read_text(encoding="utf-8")
    assert "RETRY_ALL=''" in text  # empty by default, so an old curl is never handed the flag
    probe = text.index("if curl --retry-all-errors --version")  # parses options, no transfer
    assert "RETRY_ALL=--retry-all-errors" in text
    assert probe < text.index("Installing uv (Python package manager)")
    # uv installer, Electron zip, SHASUMS256.txt — every download the script makes itself.
    assert text.count("curl $RETRY_ALL") == 3
