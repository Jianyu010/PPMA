"""Run isolated conformance profiles with a bounded amount of parallelism.

Each profile runs dev then strict auth in sequence; the two profiles use their
own process, ephemeral port and (for default) temporary data directory. The
required CI check fails if either profile fails; no case is silently skipped.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("fake", "default")
AUTH_MODES = ("dev", "strict")
Execute = Callable[..., subprocess.CompletedProcess[str]]


def run_profile(profile: str, *, execute: Execute = subprocess.run) -> tuple[int, str]:
    """Run all auth modes for one profile, stopping on that profile's first failure."""
    if profile not in PROFILES:
        raise ValueError(f"unsupported conformance profile: {profile}")
    output: list[str] = []
    for auth in AUTH_MODES:
        command = [
            sys.executable,
            str(ROOT / "scripts/conformance_serve.py"),
            "--profile",
            profile,
            "--auth",
            auth,
        ]
        try:
            result = execute(
                command,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
        except OSError as exc:
            # A failed launch must still make the required check red. Do not log
            # environment variables or other secrets from the runner.
            output.append(f"=== {profile}/{auth}: launch failed ({type(exc).__name__}) ===")
            return 1, "\n".join(output)
        output.append(f"=== {profile}/{auth}: exit {result.returncode} ===")
        if result.stdout:
            output.append(result.stdout.rstrip("\n"))
        if result.returncode != 0:
            return result.returncode, "\n".join(output)
    return 0, "\n".join(output)


def run(*, workers: int = 2, execute: Execute = subprocess.run) -> int:
    """Join both profiles, print grouped logs, and fail closed on any error."""
    if workers not in (1, 2):
        raise ValueError("conformance workers must be 1 or 2")
    failed = False
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            profile: pool.submit(run_profile, profile, execute=execute) for profile in PROFILES
        }
        for profile, future in futures.items():
            try:
                code, log = future.result()
            except Exception as exc:
                code, log = 1, f"=== {profile}: failed ({type(exc).__name__}) ==="
            print(log, flush=True)
            failed |= code != 0
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    args = parser.parse_args(argv)
    return run(workers=args.workers)


if __name__ == "__main__":
    raise SystemExit(main())
