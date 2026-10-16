"""Identify the actual tested source, including uncommitted/untracked local implementation."""

import hashlib
import subprocess
from pathlib import Path
from typing import Any


def source_identity() -> dict[str, Any]:
    """Digest tracked and nonignored untracked files; never include ignored credentials/data."""
    root = Path(__file__).resolve().parents[1]
    paths = (
        subprocess.check_output(
            ["git", "ls-files", "-c", "-o", "--exclude-standard", "-z"],
            cwd=root,
        )
        .decode()
        .split("\0")
    )
    digest = hashlib.sha256()
    for name in sorted(set(paths) - {""}):
        path = root / name
        if path.is_file():
            digest.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return {
        "sha": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
        "worktree_dirty": bool(
            subprocess.check_output(
                ["git", "status", "--porcelain"],
                cwd=root,
            )
        ),
        "source_sha256": digest.hexdigest(),
    }
