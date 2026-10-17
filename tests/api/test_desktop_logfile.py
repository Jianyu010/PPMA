"""The desktop shell's sidecar log stays bounded (#456): ``desktop/logfile.js``. Run with node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _run(script: str) -> None:
    module = json.dumps(str(DESKTOP / "logfile.js"))
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=f"const l = require({module});\n{script}",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def _files(directory: Path) -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(directory.iterdir())}


def test_the_default_cap_is_five_files_of_five_megabytes() -> None:
    _run("if (l.MAX_BYTES !== 5 * 1024 * 1024 || l.KEEP !== 5) process.exit(1);")


def test_the_log_rotates_at_the_limit_and_drops_files_beyond_the_count(tmp_path: Path) -> None:
    log = json.dumps(str(tmp_path / "ppma.log"))
    _run(
        f"""
        const w = l.rotatingLog({log}, {{ maxBytes: 10, keep: 3 }});
        for (const line of ["aaaa", "bbbb", "cccc", "dddd", "eeee", "ffff", "gg"]) {{
          w.write(`${{line}}\\n`);
        }}
        w.close();
        """
    )
    assert _files(tmp_path) == {
        "ppma.log": "gg\n",
        "ppma.log.1": "eeee\nffff\n",
        "ppma.log.2": "cccc\ndddd\n",
    }


def _write(log: Path, max_bytes: int, *chunks: str) -> None:
    writes = "".join(f"w.write({json.dumps(chunk)});\n" for chunk in chunks)
    opened = f"const w = l.rotatingLog({json.dumps(str(log))}, {{ maxBytes: {max_bytes} }});"
    _run(f"{opened}\n{writes}w.close();")


def test_a_start_appends_and_rotates_a_log_already_past_the_limit(tmp_path: Path) -> None:
    (tmp_path / "ppma.log").write_text("old run\n")
    _write(tmp_path / "ppma.log", 100, "new\n")
    assert _files(tmp_path) == {"ppma.log": "old run\nnew\n"}

    (tmp_path / "ppma.log").write_text("x" * 200)
    _write(tmp_path / "ppma.log", 100, "new\n")
    assert _files(tmp_path) == {"ppma.log": "new\n", "ppma.log.1": "x" * 200}


def test_a_chunk_larger_than_the_limit_is_written_whole(tmp_path: Path) -> None:
    _write(tmp_path / "ppma.log", 4, "ab", "cdefgh")
    assert _files(tmp_path) == {"ppma.log": "cdefgh", "ppma.log.1": "ab"}
