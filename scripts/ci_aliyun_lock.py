"""Map locked PyPI artifact URLs to Aliyun after checking the original lock (#1985)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

PYPI = "https://pypi.org/simple"
FILES = "https://files.pythonhosted.org/packages/"
MIRROR = "https://mirrors.aliyun.com/pypi/"


def mapped_lock(original: str) -> str:
    """Rewrite only PyPI registry and its canonical distribution URLs."""
    return original.replace(f'registry = "{PYPI}"', f'registry = "{MIRROR}simple/"').replace(
        f'url = "{FILES}', f'url = "{MIRROR}packages/'
    )


def main() -> None:
    """Validate the committed lock with PyPI, then map this job's disposable checkout."""
    environment = os.environ.copy()
    for key in ("UV_DEFAULT_INDEX", "UV_INDEX_URL", "UV_INDEX", "UV_EXTRA_INDEX_URL"):
        environment.pop(key, None)
    environment["UV_DEFAULT_INDEX"] = PYPI
    subprocess.run(["uv", "lock", "--check"], env=environment, check=True)
    path = Path("uv.lock")
    original = path.read_text(encoding="utf-8")
    mapped = mapped_lock(original)
    if mapped == original:
        raise RuntimeError("Expected PyPI registry or distribution URLs in uv.lock")
    # Written aside and renamed: a step killed mid-write would otherwise hand `uv sync` a
    # half-rewritten lock, which fails like a dead mirror and costs the lane its whole budget
    # before anyone can tell the two apart (#1284 review F2).
    staged = path.with_name("uv.lock.aliyun")
    staged.write_text(mapped, encoding="utf-8", newline="\n")
    os.replace(staged, path)
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as output:
        output.write(f"UV_DEFAULT_INDEX={MIRROR}simple/\n")


if __name__ == "__main__":
    main()
