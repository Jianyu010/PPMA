"""Durable, offline-verifiable Weekly and biweekly checkpoint manifests (#2100).

Actions artifacts live 30 days (``retention-days: 30``), but a rollback point or a frozen biweekly
candidate may need re-verifying months later, when the artifact that proved it is gone. This module
records what a checkpoint rested on, as one small JSON document, and verifies that document years
later without network access, GitHub credentials or the artifacts themselves:

    python -m scripts.ci_checkpoint verify weekly-2026-10-31

A manifest names the commit, the version, the digests of the case tree, the dependency lock and the
fixtures, the backend/model/judge pins, the runner environment, the artifact digests and the
aggregate verdict. :func:`verify` recomputes every digest it can from the tag's own tree and answers
one of three verdicts:

* ``VERIFIED`` — the manifest matches the tag, every tree digest still holds and the evidence is
  inside its retention window;
* ``STALE`` — the tag names another commit, or the manifest, the case tree, the lock or the
  fixtures changed under the checkpoint (the manifest is not what the tag was made from);
* ``BLOCKED`` — the verdict cannot be established: the tag or the manifest is missing, the manifest
  is malformed, the evidence came from an artifact whose provenance was never authenticated, the
  checkpoint's own verdict was not PASS, or its retention window has ended.

The window follows the standard's tiers: a Weekly checkpoint is kept at least one year; a biweekly
candidate until two stable releases have shipped after it and never less than one year. Other tags
are ``BLOCKED`` — a nightly is not a checkpoint.

:func:`build` writes a manifest from a receipt the lane already records and the tag's own tree, and
nothing here creates a ref, writes a tag or authorizes a release: the verifier never writes at all,
and the release path ignores it until #1283's policy is approved. That tree is read either from a
local clone (:func:`git_tree`) or through the REST API (:func:`api_tree`) for the lanes whose
runners cannot reach github.com for git (#518); both answer the same digests.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from scripts.ci_cadence import DIGEST, SHA

SCHEMA = 1
MANIFEST_DIR = Path("docs") / "status" / "checkpoints"
WEEKLY = re.compile(r"weekly-(\d{4}-\d{2}-\d{2})\Z")
CANDIDATE = re.compile(r"biweekly-candidate-(\d{4}-\d{2}-\d{2})\Z")
STABLE = re.compile(r"ppma-v(\d+)\.(\d+)\.0\Z")
# The three inputs a checkpoint freezes; their digests are recomputed from the tag's own tree.
CASE_TREE = "tests/scenarios"
DEPENDENCIES = "uv.lock"
FIXTURES = "tests/scenarios/**/fixtures"
TIERS = ("weekly", "biweekly")
MAX_TEXT = 200


def _flat(value: Any) -> str:
    """Bound and flatten caller-visible text so no reason can inject Markdown."""
    return " ".join(str(value).split())[:MAX_TEXT]


def _required(value: Any, name: str) -> str:
    """A receipt field a manifest cannot be built without; ``None`` is not the string ``'None'``."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"receipt has no {name}")
    return _flat(value)


class TreeUnreadable(ValueError):
    """The tree at a ref cannot be read: a missing object, a shallow clone, no repository.

    Not the same as a tree that differs: a digest nobody could compute must never be mistaken
    for a digest of nothing, so this is an error and verification answers ``BLOCKED``, never
    ``STALE``.
    """


def _moment(value: Any) -> datetime | None:
    """A UTC instant from ISO text, or ``None`` when the text is not one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.utcoffset() != UTC.utcoffset(None):
        return None
    return parsed


def _utc(value: Any) -> datetime | None:
    """The UTC instant ISO text names, whatever offset it was written in.

    A git commit records the committer's own offset, and a release must count towards a retention
    window wherever its author's clock stood; :func:`_moment` keeps the strict UTC check the
    manifest's own fields need.
    """
    moment = _moment(value)
    if moment is not None:
        return moment
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def _one_year(created: datetime) -> datetime:
    """The same calendar day one year later; 29 February lands on 28 February."""
    try:
        return created.replace(year=created.year + 1)
    except ValueError:
        return created.replace(year=created.year + 1, day=28)


def tier_of(tag: str) -> str | None:
    """The retention tier a checkpoint tag belongs to, or ``None`` for any other ref name."""
    if isinstance(tag, str) and WEEKLY.fullmatch(tag):
        return "weekly"
    if isinstance(tag, str) and CANDIDATE.fullmatch(tag):
        return "biweekly"
    return None


class Tree(Protocol):
    """What verification reads from a repository: no checkout, no network, no writes.

    Tests substitute a plain in-memory object with the same four answers.
    """

    def sha(self, tag: str) -> str | None:
        """The commit the tag names, or ``None`` when no such tag exists."""

    def digest(self, ref: str, paths: Sequence[str]) -> str:
        """A digest of the tracked entries under ``paths`` at ``ref``."""

    def annotation(self, tag: str) -> str | None:
        """An annotated tag's message, or ``None`` for a lightweight tag."""

    def stable_releases(self) -> tuple[tuple[str, datetime], ...]:
        """Every stable ``ppma-vX.Y.0`` tag with the date of the commit it names."""


def _git(root: Path, *args: str) -> str | None:
    """One read-only git invocation; a missing ref or object is ``None``, not an error."""
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def _selected(path: str, spec: str) -> bool:
    """Whether ``path`` is the pathspec, or lies under it, as a checkpoint reads it.

    Only the two shapes a checkpoint uses are understood: a plain path, and ``<head>/**/<tail>``
    where ``**`` stands for zero or more components. Anything else raises: a pathspec this reader
    does not understand must never hash a listing smaller than the one it names.
    """
    if "**" not in spec:
        if any(char in spec for char in "*?["):
            raise TreeUnreadable(f"unsupported pathspec {_flat(spec)}")
        return path == spec or path.startswith(spec + "/")
    head, sep, tail = spec.partition("/**/")
    if not sep or not head or not tail or any(char in head + tail for char in "*?["):
        raise TreeUnreadable(f"unsupported pathspec {_flat(spec)}")
    if not path.startswith(head + "/"):
        return False
    parts = path[len(head) + 1 :].split("/")
    tail_parts = tail.split("/")
    size = len(tail_parts)
    return any(parts[index : index + size] == tail_parts for index in range(len(parts)))


def _digest(records: Sequence[str], paths: Sequence[str]) -> str:
    """The digest of the listing records one of ``paths`` selects, in listing order.

    A record is one ``ls-tree`` line — mode, type, object ID, a tab and the path — so the digest
    covers content and layout without depending on a checkout, file times or line endings.
    """
    specs = [str(spec) for spec in paths]
    kept = [
        record
        for record in records
        if "\t" in record and any(_selected(record.partition("\t")[2], spec) for spec in specs)
    ]
    return hashlib.sha256("".join(f"{record}\0" for record in kept).encode("utf-8")).hexdigest()


def tree_digest(root: Path, ref: str, paths: Sequence[str]) -> str:
    """A stable digest of the tracked entries under ``paths`` at ``ref``.

    The whole tree is listed and the checkpoint's pathspecs are applied to that listing here, not
    by ``ls-tree``: ``ls-tree`` does not expand wildcards (``tests/scenarios/**/fixtures`` selects
    nothing there), and the fixture pin must cover the fixtures. A ref git cannot read raises
    :class:`TreeUnreadable`: hashing an empty listing would be a digest of nothing, which looks
    exactly like a sound one.
    """
    listing = _git(root, "ls-tree", "-r", "-z", ref)
    if listing is None:
        raise TreeUnreadable(f"cannot read the tree at {_flat(ref)}")
    return _digest([record for record in listing.split("\0") if record], paths)


class GitTree:
    """:class:`Tree` backed by the repository at ``root``, read through git only."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def sha(self, tag: str) -> str | None:
        found = _git(self.root, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
        stripped = found.strip() if found else ""
        return stripped if SHA.fullmatch(stripped) else None

    def digest(self, ref: str, paths: Sequence[str]) -> str:
        return tree_digest(self.root, ref, paths)

    def annotation(self, tag: str) -> str | None:
        kind = _git(self.root, "cat-file", "-t", f"refs/tags/{tag}")
        if kind is None or kind.strip() != "tag":
            return None
        return _git(self.root, "cat-file", "tag", f"refs/tags/{tag}")

    def stable_releases(self) -> tuple[tuple[str, datetime], ...]:
        listed = _git(self.root, "for-each-ref", "--format=%(refname:short)", "refs/tags/ppma-v*")
        found: list[tuple[str, datetime]] = []
        for name in (listed or "").split():
            if not STABLE.fullmatch(name):
                continue
            shown = _git(self.root, "log", "-1", "--format=%cI", name)
            moment = _utc((shown or "").strip())
            if moment is not None:
                found.append((name, moment))
        return tuple(sorted(found, key=lambda pair: pair[1]))


def git_tree(root: Path) -> Tree:
    """The repository at ``root`` as a :class:`Tree`."""
    return GitTree(root)


class Api(Protocol):
    """The one REST read a tree needs; ``scripts.ci_gate.GitHub`` satisfies it."""

    def call(self, method: str, path: str, body: Any = None) -> Any:
        """One REST call, returning parsed JSON."""


_MODE = re.compile(r"[0-7]{6}\Z")


class ApiTree:
    """:class:`Tree` read through the GitHub REST API, for lanes that cannot run git (#518).

    ``GET /git/trees/<sha>?recursive=1`` answers with the entries ``git ls-tree -r`` prints — mode,
    type, object ID and path — so the digests are the ones :func:`tree_digest` computes from a
    clone, without the clone and without a checkout. Entries are hashed in the order git prints
    them (the raw bytes of the path) and a recursive listing the API truncated is refused: an
    incomplete listing would hash to a confident digest of less than the tree.
    """

    def __init__(self, api: Api) -> None:
        self.api = api
        self._objects: dict[str, tuple[tuple[str, str, str, str], ...]] = {}
        self._peeled: dict[str, tuple[str, str] | None] = {}

    def _read(self, path: str) -> Any:
        """One read; a 404 is an absent object, not a failure."""
        try:
            return self.api.call("GET", path)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def _peel(self, tag: str) -> tuple[str, str] | None:
        """What a tag names, following annotated tags: ``(type, object ID)``."""
        if tag in self._peeled:
            return self._peeled[tag]
        found: tuple[str, str] | None = None
        ref = self._read(f"/git/ref/tags/{urllib.parse.quote(tag, safe='')}")
        target = ref.get("object") if isinstance(ref, Mapping) else None
        for _ in range(4):  # a tag of a tag of a tag is not a thing; a bound is still owed
            if not isinstance(target, Mapping):
                break
            kind, ident = target.get("type"), target.get("sha")
            if isinstance(ident, str) and SHA.fullmatch(ident) and kind in ("commit", "tree"):
                found = (kind, ident)
                break
            if kind != "tag" or not isinstance(ident, str) or not SHA.fullmatch(ident):
                break
            peeled = self._read(f"/git/tags/{ident}")
            target = peeled.get("object") if isinstance(peeled, Mapping) else None
        self._peeled[tag] = found
        return found

    def _commit(self, ref: str) -> Mapping[str, Any] | None:
        """The commit ``ref`` names — a full SHA or a tag name — or ``None``."""
        if not isinstance(ref, str) or not ref:
            return None
        ident = ref
        if not SHA.fullmatch(ref):
            named = self._peel(ref)
            if named is None or named[0] != "commit":
                return None
            ident = named[1]
        found = self._read(f"/git/commits/{ident}")
        return found if isinstance(found, Mapping) else None

    def _entries(self, tree_sha: str) -> tuple[tuple[str, str, str, str], ...]:
        """Every blob and submodule under ``tree_sha``, sorted as git lists them."""
        cached = self._objects.get(tree_sha)
        if cached is not None:
            return cached
        data = self._read(f"/git/trees/{tree_sha}?recursive=1")
        listed = data.get("tree") if isinstance(data, Mapping) else None
        if not isinstance(data, Mapping) or data.get("truncated") is not False:
            raise TreeUnreadable("the API tree listing is incomplete")
        if not isinstance(listed, list):
            raise TreeUnreadable("the API tree listing is unreadable")
        entries: list[tuple[str, str, str, str]] = []
        for item in listed:
            if not isinstance(item, Mapping):
                raise TreeUnreadable("the API tree listing is unreadable")
            mode, kind, path, ident = (
                item.get("mode"),
                item.get("type"),
                item.get("path"),
                item.get("sha"),
            )
            if kind == "tree":  # recursive listings flatten through them
                continue
            if (
                not isinstance(mode, str)
                or not _MODE.fullmatch(mode)
                or kind not in ("blob", "commit")
                or not isinstance(path, str)
                or not path
                or "\0" in path
                or not isinstance(ident, str)
                or not SHA.fullmatch(ident)
            ):
                raise TreeUnreadable("the API tree listing is unreadable")
            entries.append((path, mode, kind, ident))
        entries.sort(key=lambda entry: entry[0].encode("utf-8"))
        found = tuple(entries)
        self._objects[tree_sha] = found
        return found

    def _tree_sha(self, ref: str) -> str | None:
        commit = self._commit(ref)
        tree = commit.get("tree") if commit is not None else None
        found = tree.get("sha") if isinstance(tree, Mapping) else None
        return found if isinstance(found, str) and SHA.fullmatch(found) else None

    def sha(self, tag: str) -> str | None:
        commit = self._commit(tag)
        found = commit.get("sha") if commit is not None else None
        return found if isinstance(found, str) and SHA.fullmatch(found) else None

    def digest(self, ref: str, paths: Sequence[str]) -> str:
        tree_sha = self._tree_sha(ref)
        if tree_sha is None:
            raise TreeUnreadable(f"cannot read the tree at {_flat(ref)}")
        records = [
            f"{mode} {kind} {ident}\t{path}" for path, mode, kind, ident in self._entries(tree_sha)
        ]
        return _digest(records, paths)

    def annotation(self, tag: str) -> str | None:
        if not isinstance(tag, str) or SHA.fullmatch(tag):
            return None
        ref = self._read(f"/git/ref/tags/{urllib.parse.quote(tag, safe='')}")
        target = ref.get("object") if isinstance(ref, Mapping) else None
        if not isinstance(target, Mapping) or target.get("type") != "tag":
            return None
        ident = target.get("sha")
        found = self._read(f"/git/tags/{ident}") if isinstance(ident, str) else None
        message = found.get("message") if isinstance(found, Mapping) else None
        return message if isinstance(message, str) else None

    def stable_releases(self) -> tuple[tuple[str, datetime], ...]:
        listed = self._read("/git/matching-refs/tags/ppma-v")
        found: list[tuple[str, datetime]] = []
        for item in listed if isinstance(listed, list) else []:
            name = item.get("ref") if isinstance(item, Mapping) else None
            short = name.removeprefix("refs/tags/") if isinstance(name, str) else ""
            if not STABLE.fullmatch(short):
                continue
            commit = self._commit(short)
            committer = commit.get("committer") if commit is not None else None
            shown = committer.get("date") if isinstance(committer, Mapping) else None
            moment = _utc(shown)
            if moment is not None:
                found.append((short, moment))
        return tuple(sorted(found, key=lambda pair: pair[1]))


def api_tree(api: Api) -> Tree:
    """The repository behind ``api`` as a :class:`Tree`, read without git."""
    return ApiTree(api)


def canonical(manifest: Mapping[str, Any]) -> str:
    """The exact bytes the manifest digest covers: everything except the digest itself."""
    body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest_of(manifest: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical(manifest).encode("utf-8")).hexdigest()


def window(
    tier: str, created: datetime, releases: Sequence[tuple[str, datetime]]
) -> datetime | None:
    """The last instant a checkpoint's evidence is inside its tier's retention window.

    A Weekly checkpoint is kept for one year. A biweekly candidate is kept until two stable
    releases have shipped after it *and* at least one year has passed; while fewer than two have
    shipped the window has no end — the evidence is still needed for the rollback it names.
    """
    floor = _one_year(created)
    if tier == "weekly":
        return floor
    later = [moment for _, moment in releases if moment > created]
    if len(later) < 2:
        return None
    return max(floor, later[1])


@dataclass(frozen=True)
class Verdict:
    """One verification answer; only ``VERIFIED`` says the checkpoint still stands."""

    state: str
    reason: str
    tag: str
    tier: str | None = None
    sha: str | None = None
    digest: str | None = None
    expires_at: datetime | None = None
    pinned: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "reason": self.reason,
            "tag": self.tag,
            "tier": self.tier,
            "sha": self.sha,
            "manifest_sha256": self.digest,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "pinned": self.pinned,
        }


def _pinned_digest(annotation: str | None) -> str | None:
    """The digest a tag annotation records, if the tag is annotated and records one."""
    if not isinstance(annotation, str):
        return None
    found = re.search(r"manifest-sha256:\s*([0-9a-f]{64})", annotation)
    return found.group(1) if found else None


def _structure(manifest: Mapping[str, Any], tier: str, tag: str) -> str | None:
    """Why the manifest cannot be read at all, or ``None`` when its shape is sound."""
    if manifest.get("schema") != SCHEMA:
        return "unsupported manifest schema"
    if manifest.get("tag") != tag:
        return "manifest names another tag"
    if not isinstance(manifest.get("sha"), str) or not SHA.fullmatch(manifest["sha"]):
        return "manifest has no full commit SHA"
    if not isinstance(manifest.get("version"), str) or not manifest["version"].strip():
        return "manifest has no version"
    if _moment(manifest.get("created_at")) is None:
        return "manifest has no UTC creation time"
    if tier == "weekly":
        found = WEEKLY.fullmatch(tag)
        if not found or manifest.get("checkpoint_date") != found.group(1):
            return "manifest date differs from the tag"
    if manifest.get("verdict") != "PASS":
        return "checkpoint verdict is not PASS"
    pins = manifest.get("pins")
    if not isinstance(pins, Mapping):
        return "manifest has no pins"
    for key in ("case_tree", "dependencies", "fixtures", "runner_environment"):
        if not isinstance(pins.get(key), str) or not DIGEST.fullmatch(pins[key]):
            return f"manifest pin {key} is not a digest"
    for key in ("backend", "model", "judge"):
        if not isinstance(pins.get(key), str) or not pins[key].strip():
            return f"manifest pin {key} is missing"
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, Mapping) or not artifacts:
        return "manifest has no artifact digests"
    if any(
        not isinstance(name, str) or not DIGEST.fullmatch(str(value))
        for name, value in artifacts.items()
    ):
        return "manifest artifact digest is malformed"
    provenance = manifest.get("provenance")
    if not isinstance(provenance, Mapping):
        return "manifest has no provenance"
    if provenance.get("authenticated") is not True:
        return "artifact provenance is not authenticated"
    if not _positive_int(provenance.get("run_id")) or not _positive_int(
        provenance.get("run_attempt")
    ):
        return "manifest provenance has no run identity"
    return None


def verify(
    tag: str,
    *,
    tree: Tree,
    manifest: Any,
    today: datetime | None = None,
) -> Verdict:
    """Whether a checkpoint still stands, from the tag's tree and the manifest alone.

    ``manifest`` is the parsed JSON document (or ``None`` when it is missing); ``today`` exists
    for tests and defaults to now. Nothing is written and nothing is fetched.
    """
    known = today if today is not None else datetime.now(UTC)
    tier = tier_of(tag)
    sha = tree.sha(tag)
    if sha is None:
        return Verdict("BLOCKED", "missing tag", tag)
    if tier not in TIERS:
        return Verdict("BLOCKED", "not a checkpoint tag", tag, sha=sha)
    if manifest is None:
        return Verdict("BLOCKED", "missing manifest", tag, tier, sha)
    if not isinstance(manifest, Mapping):
        return Verdict("BLOCKED", "manifest is not an object", tag, tier, sha)
    reason = _structure(manifest, tier, tag)
    if reason is not None:
        return Verdict("BLOCKED", reason, tag, tier, sha)
    declared = manifest.get("manifest_sha256")
    computed = digest_of(manifest)
    if declared != computed:
        return Verdict("STALE", "manifest body does not match its digest", tag, tier, sha, computed)
    annotation = tree.annotation(tag)
    pinned = _pinned_digest(annotation)
    if pinned is not None and pinned != computed:
        return Verdict(
            "STALE", "tag annotation pins another manifest digest", tag, tier, sha, computed
        )
    if manifest["sha"] != sha:
        return Verdict("STALE", "tag names another SHA", tag, tier, sha, computed)
    pins = manifest["pins"]
    try:
        expected = {
            "case_tree": tree.digest(tag, [CASE_TREE]),
            "dependencies": tree.digest(tag, [DEPENDENCIES]),
            "fixtures": tree.digest(tag, [FIXTURES]),
        }
    except TreeUnreadable as err:
        # The manifest's own shape and digest held, but the tag's tree cannot be read here
        # (a shallow clone, a missing object). That is not proof the checkpoint changed.
        return Verdict("BLOCKED", _flat(err), tag, tier, sha, computed)
    for key, actual in expected.items():
        if pins[key] != actual:
            return Verdict(
                "STALE",
                f"{key.replace('_', ' ')} changed since the checkpoint",
                tag,
                tier,
                sha,
                computed,
            )
    created = _moment(manifest.get("created_at"))
    assert created is not None  # _structure() rejected anything else
    releases = tree.stable_releases()
    ends = window(tier, created, releases)
    if ends is not None and known >= ends:
        return Verdict(
            "BLOCKED",
            f"checkpoint evidence expired ({tier}, window ended {ends.date().isoformat()})",
            tag,
            tier,
            sha,
            computed,
            ends,
            pinned is not None,
        )
    return Verdict(
        "VERIFIED",
        "manifest, tree digests and retention window all hold",
        tag,
        tier,
        sha,
        computed,
        ends,
        pinned is not None,
    )


def build(
    tag: str,
    *,
    tree: Tree,
    receipt: Mapping[str, Any],
    sha: str,
) -> dict[str, Any]:
    """The manifest a checkpoint publishes, digests computed from the tag's own tree.

    ``receipt`` carries what only the run knows: version, creation time, verdict, pins that are
    not digests, artifact digests and the provenance identity the Actions API authenticated.
    Raises ``ValueError`` when the tag, the receipt or the commit cannot carry a checkpoint.
    """
    tier = tier_of(tag)
    if tier is None:
        raise ValueError("not a checkpoint tag")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError("invalid commit SHA")
    if not isinstance(receipt, Mapping):
        raise ValueError("receipt is not an object")
    # A tag that already names another commit would make the digests describe a tree the tag does
    # not name, so the published manifest could never verify (#2100 review F8). A tag the release
    # path creates after the build is still absent here and is accepted.
    pinned = tree.sha(tag)
    if pinned is not None and pinned != sha:
        raise ValueError("tag names another SHA")
    created = _moment(receipt.get("created_at"))
    if created is None:
        raise ValueError("receipt has no UTC creation time")
    pins = receipt.get("pins")
    if not isinstance(pins, Mapping):
        raise ValueError("receipt has no pins")
    # A receipt field that is absent or blank stops the build here: flattening it would write the
    # string "None" (or "") into the manifest, which _structure() accepts as a pin, so a checkpoint
    # that never recorded its environment would verify as one that did (#2100 review F1).
    manifest: dict[str, Any] = {
        "schema": SCHEMA,
        "tag": tag,
        "sha": sha,
        "version": _required(receipt.get("version"), "version"),
        "created_at": created.isoformat(),
        "pins": {
            "case_tree": tree.digest(sha, [CASE_TREE]),
            "dependencies": tree.digest(sha, [DEPENDENCIES]),
            "fixtures": tree.digest(sha, [FIXTURES]),
            "runner_environment": _required(pins.get("runner_environment"), "runner environment"),
            "backend": _required(pins.get("backend"), "backend pin"),
            "model": _required(pins.get("model"), "model pin"),
            "judge": _required(pins.get("judge"), "judge pin"),
        },
        "artifacts": {
            _flat(name): _required(value, f"artifact digest for {_flat(name)}")
            for name, value in dict(receipt.get("artifacts") or {}).items()
        },
        "verdict": _required(receipt.get("verdict"), "verdict"),
        "provenance": dict(receipt["provenance"])
        if isinstance(receipt.get("provenance"), Mapping)
        else {},
    }
    if tier == "weekly":
        found = WEEKLY.fullmatch(tag)
        manifest["checkpoint_date"] = found.group(1) if found else ""
    # The manifest is checked against the same structure the verifier applies, before it is
    # written and hashed: a build either publishes a manifest that can verify or publishes none.
    unsound = _structure(manifest, tier, tag)
    if unsound is not None:
        raise ValueError(f"receipt cannot make a manifest: {unsound}")
    manifest["manifest_sha256"] = digest_of(manifest)
    return manifest


def read_manifest(path: Path) -> Any:
    """The parsed manifest at ``path``; a missing or unreadable file is ``None``."""
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        # A truncated or re-encoded manifest is unreadable, not a missing one: verify answers
        # BLOCKED and the exit-code contract holds (#2100 review F9).
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


_EXIT = {"VERIFIED": 0, "STALE": 2, "BLOCKED": 3}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("verify", help="verify one checkpoint tag, offline and read-only")
    check.add_argument("tag")
    check.add_argument("--root", type=Path, default=Path("."))
    check.add_argument("--manifest", type=Path)
    check.add_argument("--today")
    check.add_argument("--json", action="store_true")

    make = commands.add_parser("build", help="write one manifest from a lane's receipt")
    make.add_argument("tag")
    make.add_argument("--sha", required=True)
    make.add_argument("--receipt", required=True, type=Path)
    make.add_argument("--out", required=True, type=Path)
    make.add_argument("--root", type=Path, default=Path("."))

    args = parser.parse_args(argv)
    if args.command == "build":
        try:
            receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
            manifest = build(args.tag, tree=git_tree(args.root), receipt=receipt, sha=args.sha)
        except (OSError, ValueError, TypeError) as err:
            print(f"BLOCKED: {_flat(err)}")
            return _EXIT["BLOCKED"]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {args.out} manifest-sha256={manifest['manifest_sha256']}")
        return 0

    today = _moment(args.today) if args.today else None
    if args.today and today is None:
        print("BLOCKED: --today must carry a UTC offset")
        return _EXIT["BLOCKED"]
    path = args.manifest if args.manifest else args.root / MANIFEST_DIR / f"{args.tag}.json"
    verdict = verify(args.tag, tree=git_tree(args.root), manifest=read_manifest(path), today=today)
    report = verdict.as_dict()
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(f"{verdict.state}: {verdict.reason}")
        if verdict.sha:
            print(f"  tag: {verdict.tag} -> {verdict.sha}")
        if verdict.digest:
            print(f"  manifest-sha256: {verdict.digest}")
        if verdict.expires_at:
            print(f"  window ends: {verdict.expires_at.date().isoformat()}")
    return _EXIT[verdict.state]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
