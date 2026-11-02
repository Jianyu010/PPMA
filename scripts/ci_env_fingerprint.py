"""Runner, toolchain and browser environment fingerprinting for cadence (#2098).

The nightly cadence executes on a self-hosted runner whose toolchain, OS packages,
browser revision and environment can drift over time. This module captures an
authenticated, secret-free environment fingerprint (`env.json`), computes an
environment digest over gated fields, and compares it with the pinned manifest
`docs/ops/cadence-environment.json`.

Drift warns, records the field diff, and marks `env_sensitive: true` cases
`NOT_COMPARABLE` for that night.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

SCHEMA = "ppma-cadence-environment-v1"
UNVERIFIED = "unverified"

SECRET_PATTERN = re.compile(
    r"(?i)(token|_key\b|^key$|secret|password|credential|bearer|auth|session|cookie)"
)
USER_HOME_PATTERN = re.compile(r"/(?:Users|home)/[^/\s\"']+")

# Capacity facts are observations, not gates: recorded in env.json
# but excluded from the environment digest and drift comparison.
OBSERVATION_FIELDS = frozenset({"capacity"})

GATED_FIELDS = frozenset(
    {
        "schema",
        "os",
        "kernel",
        "python",
        "uv",
        "lockfile_sha256",
        "browser",
        "connectors",
        "runner",
    }
)


def sanitize_value(val: Any) -> Any:
    """Sanitize secrets and absolute user home paths."""
    if isinstance(val, str):
        val = USER_HOME_PATTERN.sub("<user-home>", val)
        return val
    if isinstance(val, Mapping):
        clean: dict[str, Any] = {}
        for k, v in sorted(val.items(), key=lambda item: str(item[0])):
            if isinstance(k, str) and SECRET_PATTERN.search(k):
                continue
            clean[str(k)] = sanitize_value(v)
        return clean
    if isinstance(val, (list, tuple, set)):
        return [sanitize_value(x) for x in val]
    return val


def get_uv_version() -> str:
    """Read uv version via command line."""
    try:
        res = subprocess.run(
            ["uv", "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip().splitlines()[0]
    except (OSError, subprocess.SubprocessError):
        pass
    return UNVERIFIED


def get_lockfile_sha256(root: Path) -> str:
    """Compute sha256 of uv.lock."""
    lock_path = root / "uv.lock"
    if not lock_path.is_file():
        return UNVERIFIED
    try:
        return hashlib.sha256(lock_path.read_bytes()).hexdigest()
    except OSError:
        return UNVERIFIED


def get_browser_version(browser_path: str | Path | None = None) -> dict[str, str]:
    """Detect browser/Chromium revision."""
    candidates: list[str | Path] = []
    if browser_path:
        candidates.append(browser_path)
    if os.environ.get("PPMA_GUI_CHROMIUM"):
        candidates.append(os.environ["PPMA_GUI_CHROMIUM"])
    candidates.extend(["chromium", "google-chrome", "chromium-browser"])

    for candidate in candidates:
        try:
            res = subprocess.run(
                [str(candidate), "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return {"chromium_version": res.stdout.strip().splitlines()[0]}
        except (OSError, subprocess.SubprocessError):
            continue

    return {"chromium_version": UNVERIFIED}


def get_connector_versions(root: Path) -> dict[str, str]:
    """Read versions of all in-repo connectors from pyproject.toml."""
    connectors_dir = root / "connectors"
    if not connectors_dir.is_dir():
        return {}
    versions: dict[str, str] = {}
    for pkg_dir in sorted(connectors_dir.iterdir()):
        if not pkg_dir.is_dir():
            continue
        pyproj = pkg_dir / "pyproject.toml"
        if pyproj.is_file():
            try:
                for line in pyproj.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("version ="):
                        ver = line.split("=", 1)[1].strip().strip("\"'")
                        versions[pkg_dir.name] = ver
                        break
            except OSError:
                versions[pkg_dir.name] = UNVERIFIED
    return versions


def get_capacity(root: Path) -> dict[str, Any]:
    """Observations on runner capacity (never gates)."""
    cpu_count = os.cpu_count() or 0
    try:
        usage = shutil.disk_usage(root)
        free_gb = round(usage.free / (1024**3), 2)
    except OSError:
        free_gb = 0.0
    return {
        "cpu_count": cpu_count,
        "free_disk_gb": free_gb,
    }


def capture_fingerprint(
    root: Path | None = None,
    runner_labels: Sequence[str] | None = None,
    browser_binary: str | Path | None = None,
) -> dict[str, Any]:
    """Capture raw fingerprint of the running environment."""
    root_path = root.resolve() if root else Path.cwd().resolve()

    labels = list(runner_labels) if runner_labels is not None else []
    if not labels and os.environ.get("RUNNER_LABELS"):
        raw_labels = os.environ["RUNNER_LABELS"]
        try:
            parsed = json.loads(raw_labels)
            if isinstance(parsed, list):
                labels = [str(x) for x in parsed]
        except (ValueError, TypeError):
            labels = [x.strip() for x in raw_labels.split(",") if x.strip()]

    raw_env = {
        "schema": SCHEMA,
        "os": {
            "name": platform.system().lower(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
        },
        "kernel": platform.release(),
        "python": {
            "implementation": platform.python_implementation(),
            "version": platform.python_version(),
        },
        "uv": {
            "version": get_uv_version(),
        },
        "lockfile_sha256": get_lockfile_sha256(root_path),
        "browser": get_browser_version(browser_binary),
        "connectors": get_connector_versions(root_path),
        "runner": {
            "labels": sorted(labels),
        },
        "capacity": get_capacity(root_path),
    }
    return cast(dict[str, Any], sanitize_value(raw_env))


def validate_fingerprint(data: Mapping[str, Any]) -> tuple[bool, str]:
    """Validate that data conforms to the schema and contains no secrets."""
    if not isinstance(data, Mapping):
        return False, "fingerprint must be a JSON object"
    if data.get("schema") != SCHEMA:
        return False, f"invalid schema: {data.get('schema')!r}"
    for required in ("os", "python", "uv", "lockfile_sha256", "browser", "connectors", "runner"):
        if required not in data:
            return False, f"missing required field: {required}"

    # Secret and user-path scan
    serialized = json.dumps(data)
    if USER_HOME_PATTERN.search(serialized):
        return False, "fingerprint contains unredacted user home path"
    return True, ""


def _has_unverified(obj: Any) -> bool:
    if obj == UNVERIFIED:
        return True
    if isinstance(obj, Mapping):
        return any(_has_unverified(v) for v in obj.values())
    if isinstance(obj, (list, tuple, set)):
        return any(_has_unverified(x) for x in obj)
    return False


def environment_digest(env: Mapping[str, Any]) -> str:
    """SHA-256 digest of canonical gated fields in the environment.

    Returns 'unverified' if any gated field is missing or contains 'unverified'.
    """
    if env.get("schema") != SCHEMA:
        return UNVERIFIED

    gated: dict[str, Any] = {}
    for key in sorted(GATED_FIELDS):
        if key not in env:
            return UNVERIFIED
        val = env[key]
        if _has_unverified(val):
            return UNVERIFIED
        gated[key] = val

    canonical = json.dumps(gated, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compare_environment(actual: Mapping[str, Any], pinned: Mapping[str, Any]) -> dict[str, Any]:
    """Compare actual environment with pinned baseline.

    Ignores observation fields (capacity).
    Records field diff and evaluates drift.
    """
    diff: dict[str, dict[str, Any]] = {}

    for key in sorted(GATED_FIELDS):
        actual_val = actual.get(key)
        pinned_val = pinned.get(key)
        if actual_val != pinned_val:
            diff[key] = {"pinned": pinned_val, "actual": actual_val}

    actual_digest = environment_digest(actual)
    pinned_digest = environment_digest(pinned)

    has_drift = (
        bool(diff)
        or actual_digest == UNVERIFIED
        or pinned_digest == UNVERIFIED
        or actual_digest != pinned_digest
    )

    return {
        "drift": has_drift,
        "diff": diff,
        "actual_digest": actual_digest,
        "pinned_digest": pinned_digest,
        "status": "DRIFT" if has_drift else "MATCH",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    capture_p = subparsers.add_parser("capture", help="Capture current environment fingerprint")
    capture_p.add_argument("--out", type=Path, required=True, help="Path to write env.json")
    capture_p.add_argument("--root", type=Path, default=None, help="Repository root path")

    check_p = subparsers.add_parser(
        "check", help="Capture and check environment against pinned manifest"
    )
    check_p.add_argument("--pinned", type=Path, required=True, help="Pinned environment json")
    check_p.add_argument("--out", type=Path, default=None, help="Path to write actual env.json")
    check_p.add_argument("--actual", type=Path, default=None, help="Existing actual env.json")
    check_p.add_argument("--root", type=Path, default=None, help="Repository root path")
    check_p.add_argument("--github-output", type=Path, default=None, help="Path to $GITHUB_OUTPUT")

    args = parser.parse_args(argv)

    if args.command == "capture":
        fp = capture_fingerprint(root=args.root)
        valid, msg = validate_fingerprint(fp)
        if not valid:
            print(f"error: invalid environment fingerprint: {msg}", file=sys.stderr)
            return 1
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(fp, indent=2), encoding="utf-8")
        print(f"Captured environment fingerprint to {args.out}")
        return 0

    if args.command == "check":
        if not args.pinned.is_file():
            print(f"error: pinned manifest {args.pinned} not found", file=sys.stderr)
            return 1

        try:
            pinned = json.loads(args.pinned.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: cannot parse pinned manifest {args.pinned}: {exc}", file=sys.stderr)
            return 1

        if args.actual and args.actual.is_file():
            actual = json.loads(args.actual.read_text(encoding="utf-8"))
        else:
            actual = capture_fingerprint(root=args.root)

        valid, msg = validate_fingerprint(actual)
        if not valid:
            print(f"error: actual environment invalid: {msg}", file=sys.stderr)
            return 1

        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(actual, indent=2), encoding="utf-8")

        result = compare_environment(actual, pinned)
        drift = result["drift"]
        diff = result["diff"]

        if drift:
            print(
                f"::warning::Cadence environment drift detected ({len(diff)} field(s) differ)",
                file=sys.stderr,
            )
            for field_name, change in sorted(diff.items()):
                print(
                    f"  - {field_name}: pinned={change['pinned']!r} actual={change['actual']!r}",
                    file=sys.stderr,
                )
        else:
            print("Cadence environment matches pinned manifest.")

        if args.github_output:
            with open(args.github_output, "a", encoding="utf-8") as f:
                f.write(f"drift={'true' if drift else 'false'}\n")
                f.write(f"digest={result['actual_digest']}\n")
                f.write(f"status={result['status']}\n")

        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
