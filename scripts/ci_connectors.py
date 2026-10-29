"""Signed connector downloads on the newest releases (#543).

Runs as a step of ``.github/workflows/release-ppma.yml`` after ``ci_release publish`` (main's
code, a ``ppma-gate`` runner, which never runs PR code), from the fetched scripts' root::

    uv run --no-project --with 'cryptography>=44' python -m scripts.ci_connectors

For each of the newest ``REPAIR`` ``ppma-vX.Y.Z`` releases — stable or nightly, both are tagged —
that has no ``connectors.json`` yet (so one whose run failed is redone on a later run, also after a
newer release), it fetches the tag's tree as an API tarball (git to github.com stalls on hp-laptop,
#518), builds the wheel of every
connector that declares a ``ppma.connectors`` entry point, and attaches to the release:

- each wheel;
- ``connectors.json``: ``{format, tag, ppma, connectors: [{app, version, wheel, sha256, ppma,
  distribution, description, requires}]}``, every entry's ``ppma`` the release's version;
- ``connectors.json.sig``: the raw 64-byte Ed25519 signature over the index's exact bytes, made
  with ``PPMA_CONNECTOR_SIGNING_KEY`` (the raw 32-byte private key, base64). The Bridge ships the
  public key (``ppma_bridge.connector_download.PUBLIC_KEY``) and installs a downloaded connector
  only from its own version's release, after the signature and then the wheel's sha256 verify.

The index goes up last, so a release that has one is complete and a failed run is simply redone
(assets it left are replaced). Without the key it attaches nothing and says so: the release
itself is never held up by its connectors.
"""

from __future__ import annotations

import argparse
import base64
import configparser
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from email.parser import HeaderParser
from pathlib import Path, PurePosixPath
from typing import Any

from scripts import ci_upgrade
from scripts.ci_gate import API, GitHub
from scripts.ci_release import TAG_PREFIX, Release, _text, released

GROUP = "ppma.connectors"
INDEX = "connectors.json"
SIGNATURE = "connectors.json.sig"
KEY_ENV = "PPMA_CONNECTOR_SIGNING_KEY"
ENTRY_POINTS = f'[project.entry-points."{GROUP}"]'
PUBLIC_KEY = "chWHnXRMM/rsoq1eQlLi1JFiXbe69XmzbSzoCmLuM6A="
"""The key the Bridge ships (``ppma_bridge.connector_download.PUBLIC_KEY``; a test keeps them
equal). A secret that does not match it would sign an index every Bridge refuses."""
APP_ID = re.compile(r"^[a-z][a-z0-9]*$")
"""The contract's app id (``ppma_contracts.base.APP_ID_PATTERN``); a Bridge refuses any other."""
REPAIR = 5


def connector_dirs(tree: Path) -> list[Path]:
    """The connector projects of a tree that register a ``ppma.connectors`` entry point."""
    found = []
    for pyproject in sorted((tree / "connectors").glob("*/pyproject.toml")):
        if ENTRY_POINTS in pyproject.read_text(encoding="utf-8").splitlines():
            found.append(pyproject.parent)
    return found


def build_wheels(tree: Path, out: Path) -> list[Path]:
    """Build each connector's wheel into ``out``, as ``install.sh`` does for shipped ones."""
    # The build backend never sees the signing key.
    env = {k: v for k, v in os.environ.items() if k != KEY_ENV}
    for project in connector_dirs(tree):
        command = ["uv", "build", "--quiet", "--wheel", "--python", "3.12", "--out-dir", str(out)]
        done = subprocess.run(
            [*command, str(project)],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
            env=env,
        )
        if done.returncode != 0:
            raise ValueError(
                f"building {project.name} failed: {(done.stderr or done.stdout)[-800:]}"
            )
    return sorted(out.glob("*.whl"))


def describe(path: Path, ppma: str) -> dict[str, Any]:
    """One index entry, read from the wheel as the Bridge's installer reads it."""
    with zipfile.ZipFile(path) as wheel:
        names = wheel.namelist()
        infos = {
            PurePosixPath(name).parts[0] for name in names if name.endswith(".dist-info/METADATA")
        }
        if len(infos) != 1:
            raise ValueError(f"{path.name}: not a wheel with one .dist-info")
        info = infos.pop()
        meta = HeaderParser().parsestr(wheel.read(f"{info}/WHEEL").decode("utf-8"))
        if meta.get("Root-Is-Purelib", "").strip().lower() != "true":
            raise ValueError(f"{path.name}: not a pure-Python wheel")
        metadata = HeaderParser().parsestr(wheel.read(f"{info}/METADATA").decode("utf-8"))
        points = configparser.ConfigParser(delimiters=("=",), interpolation=None)
        points.optionxform = str  # type: ignore[assignment,method-assign]
        points.read_string(wheel.read(f"{info}/entry_points.txt").decode("utf-8"))
        apps = list(points[GROUP]) if points.has_section(GROUP) else []
        if len(apps) != 1:
            raise ValueError(f"{path.name}: declares {len(apps)} {GROUP} entry points, not one")
    if not APP_ID.fullmatch(apps[0]):
        raise ValueError(f"{path.name}: {apps[0]!r} is not an app id")
    return {
        "app": apps[0],
        "version": metadata["Version"],
        "wheel": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "ppma": ppma,
        "distribution": metadata["Name"],
        "description": metadata.get("Summary", ""),
        "requires": list(metadata.get_all("Requires-Dist") or ()),
    }


def index_bytes(tag: str, ppma: str, entries: list[dict[str, Any]]) -> bytes:
    """``connectors.json``: what the signature covers, byte for byte."""
    rows = sorted(entries, key=lambda row: str(row["app"]))
    apps = [row["app"] for row in rows]
    if len(set(apps)) != len(apps):
        raise ValueError(f"a connector is built twice: {apps}")
    body = {"format": 1, "tag": tag, "ppma": ppma, "connectors": rows}
    return (json.dumps(body, indent=2, sort_keys=True) + "\n").encode("utf-8")


def sign(key: str, data: bytes, public: str = PUBLIC_KEY) -> bytes:
    """The raw Ed25519 signature of ``data`` with the base64 raw private ``key``.

    Refused unless the key's public half is ``public``, the one the Bridge ships.
    """
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    raw = base64.b64decode(key.strip(), validate=True)
    private = Ed25519PrivateKey.from_private_bytes(raw)
    derived = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    if base64.b64encode(derived).decode() != public:
        raise ValueError(f"{KEY_ENV} does not match the public key the Bridge ships")
    return private.sign(data)


class Assets:
    """The newest release and its assets, through the REST API."""

    def __init__(self, gh: GitHub) -> None:
        self.gh = gh

    def newest_tags(self, count: int = REPAIR) -> list[str]:
        """The newest ``count`` release tags, newest first: a nightly ``X.Y.Z`` is as much a
        release as a stable ``X.Y.0``, and each index names its own tag's version, so a nightly
        install downloads from it (ADR-0021 Amendment 19)."""
        versions = released(list(Release(self.gh).tags()))
        return [TAG_PREFIX + _text(v) for v in reversed(versions[-count:])]

    def release(self, tag: str) -> dict[str, Any] | None:
        try:
            data: dict[str, Any] = self.gh.call("GET", f"/releases/tags/{tag}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        return data

    def delete(self, asset: dict[str, Any]) -> None:
        self.gh.call("DELETE", f"/releases/assets/{asset['id']}")

    def upload(self, release: dict[str, Any], name: str, data: bytes) -> None:
        base = str(release["upload_url"]).split("{", 1)[0]
        request = urllib.request.Request(
            f"{base}?{urllib.parse.urlencode({'name': name})}", data=data, method="POST"
        )
        request.add_header("Authorization", f"Bearer {self.gh.token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("Content-Type", "application/octet-stream")
        with urllib.request.urlopen(request, timeout=300) as response:
            response.read()


def attach_all(
    assets: Assets,
    key: str,
    *,
    tree_of: Callable[[str, Path], Path],
    build: Callable[[Path, Path], list[Path]] = build_wheels,
    dry_run: bool = False,
    public: str = PUBLIC_KEY,
) -> list[str]:
    """Attach signed connectors to each recent release that has none; returns what it did."""
    tags = assets.newest_tags()
    if not tags:
        return ["connectors: no release yet"]
    return [
        attach(assets, key, tag, tree_of=tree_of, build=build, dry_run=dry_run, public=public)
        for tag in tags
    ]


def attach(
    assets: Assets,
    key: str,
    tag: str,
    *,
    tree_of: Callable[[str, Path], Path],
    build: Callable[[Path, Path], list[Path]] = build_wheels,
    dry_run: bool = False,
    public: str = PUBLIC_KEY,
) -> str:
    """Attach signed connectors to ``tag``'s release unless it has them; returns what it did."""
    release = assets.release(tag)
    if release is None:
        return f"connectors: {tag} has no GitHub Release yet"
    present = {str(a["name"]): a for a in release.get("assets", [])}
    if INDEX in present:
        return f"connectors: {tag} already has {INDEX}"
    version = tag.removeprefix(TAG_PREFIX)
    with tempfile.TemporaryDirectory() as work:
        tree = tree_of(tag, Path(work) / "src")
        wheels = build(tree, Path(work) / "wheels")
        entries = [describe(path, version) for path in wheels]
        index = index_bytes(tag, version, entries)
        signature = sign(key, index, public)
        if dry_run:
            return f"connectors: would attach {len(wheels)} to {tag}"
        uploads = [(path.name, path.read_bytes()) for path in wheels]
        uploads += [(SIGNATURE, signature), (INDEX, index)]  # the index last: it marks done
        for name, data in uploads:
            if name in present:
                assets.delete(present[name])
            assets.upload(release, name, data)
    apps = ", ".join(sorted(str(row["app"]) for row in entries)) or "none"
    return f"connectors: attached {apps} to {tag}"


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``release-ppma.yml``."""
    parser = argparse.ArgumentParser(prog="ci_connectors", description="signed connector assets")
    parser.add_argument("--dry-run", action="store_true", help="build and sign, upload nothing")
    args = parser.parse_args(argv)
    # Out of the environment before anything runs: subprocesses (the builds) never inherit it.
    key = os.environ.pop(KEY_ENV, "").strip()
    if not key:
        print(f"::warning::connectors: {KEY_ENV} is not set; no connectors attached")
        return 0
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])

    def tree_of(tag: str, dest: Path) -> Path:
        return ci_upgrade.fetch(gh.repo, gh.token, tag, dest, api=API)

    try:
        for line in attach_all(Assets(gh), key, tree_of=tree_of, dry_run=args.dry_run):
            print(line)
    except (ValueError, urllib.error.HTTPError, ci_upgrade.UpgradeError) as exc:
        print(f"::error::connectors: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
