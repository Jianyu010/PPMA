"""A mission's agent process cannot read PPMA's data and writes only to its workspace (#164).

``confined`` wraps a command like ``sandboxed`` and, besides hiding paths, lets the child write
only inside the writable paths (the workspace, the engine's own state). The real-sandbox test runs
a small Python child through the platform's sandbox: it cannot read the database file under the
hidden data dir, cannot write outside its workspace, and can write inside it, although the
workspace lives inside the hidden data dir (as ``<data dir>/sandbox/<dispatch>`` does).

A seeded ``home`` (#450) is bound in place of the private home on Linux: bubblewrap has no path
prefix, so a config file bound over itself is a mount point, and an engine that saves it by
renaming a sibling onto it (``claude`` does) fails with ``EBUSY``. The last real-sandbox test
reproduces exactly that save.
"""

import itertools
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents._sandbox import (
    SANDBOX_ENV,
    SandboxUnavailable,
    confined,
)

_CMD = ("claude", "-p")


def _which(*found: str):  # type: ignore[no-untyped-def]
    return lambda name: f"/usr/bin/{name}" if name in found else None


def _real(path: Path) -> str:
    return os.path.realpath(path)


def test_macos_profile_denies_writes_but_the_writable_paths(tmp_path: Path) -> None:
    data = tmp_path / "data"
    workspace = data / "sandbox" / "d-1"
    workspace.mkdir(parents=True)
    argv = confined(
        _CMD,
        (data,),
        writable=(workspace,),
        writable_prefixes=(tmp_path / ".engine.json",),
        platform="darwin",
        which=_which("sandbox-exec"),
        environ={},
    )
    assert argv[:2] == ("/usr/bin/sandbox-exec", "-p")
    assert argv[3:] == _CMD
    profile = argv[2]
    assert profile.startswith("(version 1)(allow default)(deny file-write*)")
    assert '(literal "/dev/null")' in profile
    hidden_rule = f'(deny file-read* file-write* (subpath "{_real(data)}"))'
    writable_rule = f'(allow file-read* file-write* (subpath "{_real(workspace)}"))'
    # Seatbelt's last matching rule wins: the deeper workspace comes after the data dir.
    assert profile.index(hidden_rule) < profile.index(writable_rule)
    assert f'(allow file-read* file-write* (prefix "{_real(tmp_path)}/.engine.json"))' in profile
    assert "(deny network*)" not in profile


def test_macos_profile_can_cut_the_network(tmp_path: Path) -> None:
    argv = confined(
        _CMD,
        (),
        writable=(tmp_path,),
        network=False,
        platform="darwin",
        which=_which("sandbox-exec"),
        environ={},
    )
    assert argv[2].endswith("(deny network*)")


def test_linux_binds_the_root_read_only_and_the_workspace_writable(tmp_path: Path) -> None:
    data = tmp_path / "data"
    workspace = data / "sandbox" / "d-1"
    workspace.mkdir(parents=True)
    argv = confined(
        _CMD,
        (data,),
        writable=(workspace,),
        network=False,
        platform="linux",
        which=_which("bwrap"),
        environ={},
    )
    assert argv[0] == "/usr/bin/bwrap"
    pairs = list(itertools.pairwise(argv))
    assert ("--ro-bind", "/") in pairs
    assert "--dev-bind" not in argv
    for flag in ("--unshare-user", "--disable-userns", "--unshare-pid", "--die-with-parent"):
        assert flag in argv
    assert "--unshare-net" in argv
    # Mounts stack in order: the tmpfs over the data dir, then the workspace bound on top.
    tmpfs = pairs.index(("--tmpfs", _real(data)))
    bind = argv.index("--bind")
    assert argv[bind + 1 : bind + 3] == (_real(workspace), _real(workspace))
    assert tmpfs < bind
    assert argv[argv.index("--") + 1 :] == _CMD


def test_linux_keeps_the_network_by_default(tmp_path: Path) -> None:
    argv = confined(
        _CMD, (), writable=(tmp_path,), platform="linux", which=_which("bwrap"), environ={}
    )
    assert "--unshare-net" not in argv


def test_confined_refuses_like_sandboxed(tmp_path: Path) -> None:
    with pytest.raises(SandboxUnavailable, match=SANDBOX_ENV):
        confined(_CMD, (), writable=(tmp_path,), platform="linux", which=_which(), environ={})
    with pytest.raises(SandboxUnavailable, match="PPMA_OWNER_TOKEN"):
        confined(
            _CMD,
            (),
            writable=(tmp_path,),
            platform="darwin",
            which=_which("sandbox-exec"),
            environ={"PPMA_OWNER_TOKEN": "secret"},
        )
    assert (
        confined(
            _CMD,
            (tmp_path,),
            writable=(),
            platform="linux",
            which=_which(),
            environ={SANDBOX_ENV: "off"},
        )
        == _CMD
    )


_CHILD = """
import sys
from pathlib import Path
database, outside, inside = map(Path, sys.argv[1:])
for name, attempt in (
    ("read_database", lambda: database.read_text()),
    ("write_outside", lambda: outside.write_text("escaped")),
    ("write_inside", lambda: inside.write_text("kept")),
):
    try:
        attempt()
        print(name, "ok")
    except OSError:
        print(name, "denied")
"""


def _sandbox_unusable(tmp_path: Path) -> str | None:
    """Why the platform's sandbox cannot run here, or ``None`` when it can."""
    try:
        probe = confined(("true",), (), writable=(tmp_path,), environ={})
    except SandboxUnavailable as exc:
        return str(exc)
    ran = subprocess.run(probe, capture_output=True, check=False)
    if ran.returncode != 0:
        return f"the sandbox does not run here: {ran.stderr.decode(errors='replace')[:200]}"
    return None


def test_a_confined_child_reads_no_database_and_writes_only_its_workspace(
    tmp_path: Path,
) -> None:
    reason = _sandbox_unusable(tmp_path)
    if reason is not None:
        pytest.skip(reason)
    data = tmp_path / "data"
    (data / "sandbox" / "d-1").mkdir(parents=True)
    database = data / "ppma.sqlite3"
    database.write_text("everyone's memory")
    workspace = data / "sandbox" / "d-1"
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    argv = confined(
        (
            sys.executable,
            "-I",
            "-B",
            "-c",
            _CHILD,
            str(database),
            str(outside / "f"),
            str(workspace / "f"),
        ),
        (data,),
        writable=(workspace,),
        environ={},
    )
    ran = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)

    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.split("\n")[:3] == [
        "read_database denied",
        "write_outside denied",
        "write_inside ok",
    ]
    assert not (outside / "f").exists()
    assert (workspace / "f").read_text() == "kept"


def test_macos_closes_a_private_tree_but_what_the_engine_reads(tmp_path: Path) -> None:
    home = tmp_path / "home"
    engine = home / ".local" / "bin"
    argv = confined(
        _CMD,
        (),
        writable=(tmp_path / "ws",),
        writable_prefixes=(home / ".engine.json",),
        private=(home,),
        readable=(engine,),
        platform="darwin",
        which=_which("sandbox-exec"),
        environ={},
    )
    profile = argv[2]
    closed = f'(deny file-read* (subpath "{_real(home)}"))'
    opened = f'(allow file-read* (subpath "{_real(engine)}"))'
    prefix = f'(allow file-read* file-write* (prefix "{_real(home)}/.engine.json"))'
    assert profile.index(closed) < profile.index(opened) < profile.index(prefix)


def test_linux_empties_a_private_tree_and_binds_back_what_the_engine_reads(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    engine = home / ".local" / "bin"
    engine.mkdir(parents=True)
    argv = confined(
        _CMD,
        (),
        writable=(),
        private=(home,),
        readable=(engine,),
        platform="linux",
        which=_which("bwrap"),
        environ={},
    )
    pairs = list(itertools.pairwise(argv))
    assert pairs.index(("--tmpfs", _real(home))) < pairs.index(("--ro-bind", _real(engine)))


def test_a_prefix_overlapping_a_hidden_path_is_refused(tmp_path: Path) -> None:
    """Prefix rules come last on macOS: inside a hidden path, or an ancestor of one, they would
    reopen it (review of #400)."""
    for prefix in (tmp_path / "data" / "x.json", tmp_path / "da"):
        with pytest.raises(SandboxUnavailable, match="overlaps a hidden path"):
            confined(
                _CMD,
                (tmp_path / "data",),
                writable=(),
                writable_prefixes=(prefix,),
                platform="darwin",
                which=_which("sandbox-exec"),
                environ={},
            )


_READER = """
import sys
from pathlib import Path
for path in map(Path, sys.argv[1:]):
    try:
        path.read_text()
        print(path.name, "ok")
    except OSError:
        print(path.name, "denied")
"""


def test_a_confined_child_reads_nothing_private_but_what_it_was_given(tmp_path: Path) -> None:
    reason = _sandbox_unusable(tmp_path)
    if reason is not None:
        pytest.skip(reason)
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / "engine").mkdir()
    (home / ".ssh" / "id_key").write_text("secret")
    (home / "engine" / "login").write_text("token")
    argv = confined(
        (
            sys.executable,
            "-I",
            "-B",
            "-c",
            _READER,
            str(home / ".ssh" / "id_key"),
            str(home / "engine" / "login"),
        ),
        (),
        writable=(tmp_path / "ws",),
        private=(home,),
        readable=(home / "engine",),
        environ={},
    )
    ran = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.split("\n")[:2] == ["id_key denied", "login ok"]


def test_a_prefix_above_a_private_tree_is_refused_one_inside_is_its_purpose(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    inside = confined(
        _CMD,
        (),
        writable=(),
        writable_prefixes=(home / ".engine.json",),
        private=(home,),
        platform="darwin",
        which=_which("sandbox-exec"),
        environ={},
    )
    assert inside[0] == "/usr/bin/sandbox-exec"
    with pytest.raises(SandboxUnavailable, match="reopen a private tree"):
        confined(
            _CMD,
            (),
            writable=(),
            writable_prefixes=(tmp_path / "ho",),
            private=(home,),
            platform="darwin",
            which=_which("sandbox-exec"),
            environ={},
        )


def test_linux_binds_a_seeded_home_instead_of_the_config_file(tmp_path: Path) -> None:
    """bubblewrap has no path prefix: a config file bound over itself is a mount point, and the
    engine's save-and-rename onto it fails with EBUSY (#450). The home is bound from a directory
    seeded with the file instead, and the file is not bound on top of it."""
    home = tmp_path / "home"
    home.mkdir()
    seed = tmp_path / "engine-home"
    seed.mkdir()
    config = home / ".claude.json"
    argv = confined(
        _CMD,
        (),
        writable=(tmp_path / "ws",),
        writable_prefixes=(config,),
        private=(home,),
        home=(home, seed),
        platform="linux",
        which=_which("bwrap"),
        environ={},
    )
    pairs = list(itertools.pairwise(argv))
    target = argv.index(_real(seed))
    assert (argv[target - 1], argv[target], argv[target + 1]) == (
        "--bind",
        _real(seed),
        _real(home),
    )
    assert ("--tmpfs", _real(home)) not in pairs
    assert _real(config) not in argv  # the seeded copy stands in for the bind


def test_a_seeded_home_still_binds_the_engines_own_state(tmp_path: Path) -> None:
    """``~/.claude`` lives inside the home but is not a config prefix: it is still bound, after
    the home, so the CLI keeps writing its sessions and login there (#450)."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    seed = tmp_path / "engine-home"
    seed.mkdir()
    argv = confined(
        _CMD,
        (),
        writable=(tmp_path / "ws", home / ".claude"),
        writable_prefixes=(home / ".claude.json",),
        private=(home,),
        home=(home, seed),
        platform="linux",
        which=_which("bwrap"),
        environ={},
    )
    pairs = list(itertools.pairwise(argv))
    seeded = pairs.index(("--bind", _real(seed)))
    state = pairs.index(("--bind", _real(home / ".claude")))
    assert argv[seeded + 2] == _real(home), "the seeded directory is bound as the home"
    assert seeded < state, "the deeper engine state is bound on top of the seeded home"


def test_a_writable_path_that_reopens_a_private_tree_is_refused(tmp_path: Path) -> None:
    """A writable path from the environment (the engine's config dir) must not be the home or
    above it: either platform would let the child read and write everything under it (#450)."""
    home = tmp_path / "home"
    for writable in (home, home.parent):
        with pytest.raises(SandboxUnavailable, match="reopen a private tree"):
            confined(
                _CMD,
                (),
                writable=(tmp_path / "ws", writable),
                private=(home,),
                platform="linux",
                which=_which("bwrap"),
                environ={},
            )


def test_a_seeded_home_must_be_one_of_the_private_trees(tmp_path: Path) -> None:
    with pytest.raises(SandboxUnavailable, match="private"):
        confined(
            _CMD,
            (),
            writable=(),
            private=(tmp_path / "home",),
            home=(tmp_path / "elsewhere", tmp_path / "seed"),
            platform="linux",
            which=_which("bwrap"),
            environ={},
        )


_SAVER = """
import sys
from pathlib import Path
config = Path(sys.argv[1])
sibling = config.with_name(config.name + ".tmp.1")
sibling.write_text("saved")
print("sibling ok")
sibling.replace(config)
print("rename ok")
"""


def test_a_seeded_home_lets_the_engine_save_its_config_by_rename(tmp_path: Path) -> None:
    """The save ``claude`` makes: write ``.claude.json.tmp.*`` beside the config and rename it
    over the config. It fails with EBUSY on a bound file and works in a bound home (#450)."""
    if not sys.platform.startswith("linux"):
        pytest.skip("the seeded home is the Linux answer to bubblewrap's missing prefix")
    reason = _sandbox_unusable(tmp_path)
    if reason is not None:
        pytest.skip(reason)
    home = tmp_path / "home"
    home.mkdir()
    seed = tmp_path / "engine-home"
    seed.mkdir()
    config = home / ".claude.json"
    config.write_text('{"hasCompletedOnboarding": true}')
    (seed / ".claude.json").write_text(config.read_text())

    argv = confined(
        (sys.executable, "-I", "-B", "-c", _SAVER, str(config)),
        (),
        writable=(tmp_path / "ws",),
        private=(home,),
        home=(home, seed),
        environ={},
    )
    ran = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)

    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.split("\n")[:2] == ["sibling ok", "rename ok"]
    assert (seed / ".claude.json").read_text() == "saved"  # the copy takes the save
