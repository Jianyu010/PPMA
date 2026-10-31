"""The upgrade test of a stable release (ADR-0021 Amendment 4 point 3, #527).

A release candidate must take over a data directory the previous stable version made:

1. the previous stable tag ``ppma-vX.Y.0`` and the candidate are fetched as API tarballs (not
   git: git to github.com stalls on hp-laptop, #518) and installed, each in its own venv (``uv sync
   --frozen --no-dev``); the candidate carries the version its release PR will set;
2. the old version is started on a fresh data directory on the default path with the fake agent
   (no model calls), and seeded through its HTTP API: events in two spaces, an import of a file,
   and an automatic backup; then it is stopped;
3. the candidate is started on the same data and backup directories;
4. checks: every seeded space is recovered (each event, entry and imported file of the old
   version's export is still there) and takes a new event; the candidate makes a backup and keeps
   the old version's copy beside it; ``ppma restore`` of the old version's copy into an empty
   directory works, and the candidate started there holds the seeded spaces again;
5. the operational rollback drill (#2049): the old version's checkpoint copy is refused before
   any restore when it is corrupt, names a backup format or storage schema newer than the
   rollback binary, or was made by a different PPMA version; otherwise it is restored by the
   *old* binary into an isolated rollback environment (its own home and data directory), the old
   server started there must hold every seeded space and record new work, and an immutable
   receipt names the checkpoint, the recovery point, the rows the rollback is supported on and
   the recovery instructions. Old-stable-only confidence cannot substitute: the candidate's
   installer and migration must have run first.

``python3 -m scripts.ci_upgrade --old SRC --new SRC [--new-version X.Y.Z]`` runs it on two source
trees (a local check); ``scripts.ci_release prepare`` runs it on the tags through ``run``.
Standard library only; the checks are pure functions over the exports, tested offline.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SPACES = ("me", "upgrade")
"""The seeded spaces: the PPMA app's own (with the import) and a second one."""
APP = "upgradecheck"
TOKEN = "upgrade-test"
"""Any bearer is the owner and every app under ``--auth dev``."""
START_S = 60.0
SETTLE_S = 120.0
BACKUP_S = 60.0
LOG_TAIL = 40
BACKUP_FORMAT = 1
"""The backup copy layout this build reads (the copy's ``format``, _backup_copy.FORMAT)."""
IMPORT_FILE = (
    "history.json",
    "application/json",
    json.dumps(
        [{"date": "2026-10-01", "note": "Ran 5 km before work."}, {"date": "2026-10-02"}]
    ).encode(),
)
MONEY_PROBE = r"""
import asyncio
import json
import sys
from datetime import UTC, datetime
from ppma.storage.adapters.monetary_budget import SqliteMonetaryBudget

AT = datetime(2026, 10, 21, 0, 0, tzinfo=UTC)

async def main():
    async with SqliteMonetaryBudget(sys.argv[1], busy_timeout=float(sys.argv[3])) as ledger:
        if sys.argv[2] == "seed":
            for attempt, amount in (("sent-unknown", 60), ("crash-pending", 20),
                                    ("verified-cost", 10), ("never-sent", 10)):
                await ledger.reserve("owner-space", "dispatch-1", attempt, at=AT,
                                     daily_ceiling=100, dispatch_ceiling=100, amount=amount)
            await ledger.mark_unknown("sent-unknown")
            await ledger.settle("verified-cost", actual=10)
            await ledger.release_unsent("never-sent")
        balances = []
        for balance in (await ledger.daily("owner-space", at=AT),
                        await ledger.dispatch("dispatch-1")):
            balances.append([balance.unknown, balance.pending, balance.settled, balance.available])
        statuses = {}
        for attempt in ("sent-unknown", "crash-pending", "verified-cost", "never-sent"):
            row = await ledger.get(attempt)
            statuses[attempt] = row.status if row is not None else None
        print(json.dumps({"balances": balances, "statuses": statuses}, sort_keys=True))

asyncio.run(main())
"""


class UpgradeError(RuntimeError):
    """A step of the upgrade test failed; the message says which and why."""


@dataclass(frozen=True)
class SpaceSnapshot:
    """What an export of one space holds, by identity."""

    events: frozenset[str]
    entries: frozenset[str]
    files: int
    commands: frozenset[str] = frozenset()
    open_work: frozenset[str] = frozenset()
    credentials: int = 0


@dataclass
class Result:
    """The upgrade test's outcome: ``ran`` false means skipped (no earlier tag)."""

    ran: bool
    ok: bool
    summary: str
    lines: list[str] = field(default_factory=list)
    detail: str = ""
    """The failure's full text with the server log's tail (empty when it passed)."""
    rollback: dict[str, Any] | None = None
    """The rollback drill's immutable receipt (#2049); ``None`` when the drill did not run."""

    def evidence(self) -> str:
        """Markdown for the release PR's evidence (or the "release owed" issue)."""
        head = f"Upgrade test: **{'passed' if self.ok else 'failed'}**. {self.summary}"
        if not self.ran:
            head = f"Upgrade test: skipped. {self.summary}"
        text = head + "".join(f"\n- {line}" for line in self.lines)
        if self.rollback is not None:
            text += (
                "\n\nRollback receipt:\n\n```json\n"
                + json.dumps(self.rollback, indent=2, sort_keys=True)
                + "\n```"
            )
        if self.detail:
            text += f"\n\n<details><summary>Log</summary>\n\n```\n{self.detail}\n```\n</details>"
        return text


# ---------------------------------------------------------------- pure checks


def ulid() -> str:
    """A ULID (48-bit milliseconds, 80 random bits, Crockford base32)."""
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    return "".join(alphabet[(value >> (5 * i)) & 31] for i in reversed(range(26)))


def event(space: str, kind: str, n: int) -> dict[str, Any]:
    """One app event for ``space``."""
    return {
        "id": ulid(),
        "kind": "event",
        "type": f"{APP}.{kind}",
        "space": space,
        "source": {"app": APP, "app_version": "1.0.0"},
        "occurred_at": datetime.now(UTC).isoformat(),
        "payload": {"n": n, "note": f"upgrade test {kind} {n} in {space}"},
    }


def snapshot(zipped: bytes) -> SpaceSnapshot:
    """The identities in an export zip (``docs/specs/export-format.md``)."""
    with zipfile.ZipFile(io.BytesIO(zipped)) as archive:
        names = set(archive.namelist())

        def rows(member: str) -> list[dict[str, Any]]:
            if member not in names:
                return []
            text = archive.read(member).decode("utf-8")
            return [json.loads(line) for line in text.splitlines() if line.strip()]

        manifest = json.loads(archive.read("manifest.json"))
        return SpaceSnapshot(
            events=frozenset(str(row["message"]["id"]) for row in rows("ledger/events.jsonl")),
            entries=frozenset(str(row["key"]) for row in rows("memory/entries.jsonl")),
            files=int((manifest.get("counts") or {}).get("files", 0)),
            commands=frozenset(str(row["key"]) for row in rows("commands.jsonl")),
            open_work=frozenset(
                str(row["key"])
                for row in rows("state/other.jsonl")
                if (
                    str(row.get("key", "")).startswith(("surface/work/", "imports/"))
                    and isinstance(row.get("value"), dict)
                    and row["value"].get("status") == "open"
                )
            ),
            credentials=int((manifest.get("left_out") or {}).get("credentials", 0)),
        )


def missing(before: SpaceSnapshot, after: SpaceSnapshot) -> list[str]:
    """What ``after`` lost of ``before`` (empty: nothing)."""
    lost = []
    if gone := before.events - after.events:
        lost.append(f"{len(gone)} of {len(before.events)} events")
    if gone := before.entries - after.entries:
        lost.append(f"{len(gone)} of {len(before.entries)} entries")
    if after.files < before.files:
        lost.append(f"{before.files - after.files} of {before.files} imported files")
    if gone := before.commands - after.commands:
        lost.append(f"{len(gone)} of {len(before.commands)} commands")
    if gone := before.open_work - after.open_work:
        lost.append(f"{len(gone)} of {len(before.open_work)} open work items")
    if after.credentials < before.credentials:
        lost.append(f"{before.credentials - after.credentials} of {before.credentials} credentials")
    return lost


def seeded_enough(snap: SpaceSnapshot, *, imported: bool, full: bool = False) -> list[str]:
    """Why a seeded space is too thin to prove anything (empty: it is not)."""
    problems = []
    if not snap.events:
        problems.append("no events recorded")
    if imported and snap.files < 1:
        problems.append("the imported file is not held")
    if full and not snap.open_work:
        problems.append("no open work is held")
    return problems


def kept_previous(state: dict[str, Any], old_version: str, new_version: str) -> list[str]:
    """Problems with the backup directory's ``state.json`` after the candidate's backup."""
    if not isinstance(state.get("current"), str):
        return ["the backup directory has no current copy"]
    if old_version == new_version:
        return []
    previous = state.get("previous")
    if not isinstance(previous, dict) or previous.get("ppma_version") != old_version:
        return [f"the {old_version} copy was not kept beside the {new_version} one: {previous!r}"]
    return []


# ---------------------------------------------------------------- the rollback drill (#2049)


def version_key(version: str) -> tuple[int, ...]:
    """A comparable key: release numbers, then a dev build below its own release.

    ``0.5.0.dev1`` sorts below ``0.5.0`` (it is a build towards that release) but above
    ``0.4.anything``; the dev counter keeps dev builds ordered among themselves.
    """
    lowered = version.lower()
    if "dev" not in lowered:
        return (*[int(part) for part in re.findall(r"\d+", lowered)], 0)
    head, _, tail = lowered.partition("dev")
    base = [int(part) for part in re.findall(r"\d+", head)]
    counter = [int(part) for part in re.findall(r"\d+", tail)]
    return (*base, -1, *(counter or [0]))


def supersedes(candidate: str, stable: str) -> bool:
    """Whether ``candidate`` is a strictly newer build than ``stable``.

    A candidate that does not strictly supersede the previous stable cannot substitute for it
    in the upgrade drill: an old stable installing successfully proves nothing about the
    candidate (#2049).
    """
    left, right = version_key(candidate), version_key(stable)
    width = max(len(left), len(right))
    lpad = left + (0,) * (width - len(left))
    rpad = right + (0,) * (width - len(right))
    return lpad > rpad


def read_copy_manifest(copy: Path) -> dict[str, Any] | None:
    """The copy's ``manifest.json`` (``None`` when missing, unreadable or not an object)."""
    try:
        value: Any = json.loads((copy / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def sha256_file(path: Path) -> str | None:
    """``path``'s digest (``None`` when it cannot be read)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()


def database_sha256(copy: Path, manifest: dict[str, Any] | None) -> str | None:
    """Digest the database at the manifest's declared safe relative path."""
    database = manifest.get("database") if manifest is not None else None
    name = database.get("path", "ppma.sqlite") if isinstance(database, dict) else "ppma.sqlite"
    if not isinstance(name, str) or not name or "\\" in name or "\0" in name:
        return None
    relative = Path(name)
    if relative.is_absolute() or any(part in {".", ".."} for part in relative.parts):
        return None
    path = (copy / relative).resolve()
    if not path.is_relative_to(copy.resolve()):
        return None
    return sha256_file(path)


def rollback_refusals(
    manifest: dict[str, Any] | None,
    *,
    database_sha256: str | None,
    rollback_version: str,
    max_schema: int,
) -> list[str]:
    """Why the checkpoint copy must not seed a rollback environment (empty: it may).

    A rollback never opens a newer incompatible database in an old binary, never restores a
    copy whose bytes do not match its manifest, and never claims recovery from a checkpoint a
    different PPMA version made: any of these refuses the drill before any restore (#2049).
    ``manifest`` is the parsed ``manifest.json`` (``None`` when corrupt); ``database_sha256``
    is the on-disk digest of the copy's database file; ``rollback_version`` and ``max_schema``
    describe the rollback binary itself.
    """
    if manifest is None:
        return ["the checkpoint copy has no readable manifest.json"]
    problems: list[str] = []
    try:
        layout = int(manifest["format"])
    except (KeyError, TypeError, ValueError):
        return ["the checkpoint manifest names no backup format"]
    if layout > BACKUP_FORMAT:
        problems.append(f"backup format {layout} is newer than this PPMA reads ({BACKUP_FORMAT})")
    try:
        schema = int(manifest["schema"])
    except (KeyError, TypeError, ValueError):
        return [*problems, "the checkpoint manifest names no storage schema"]
    if schema > max_schema:
        problems.append(
            f"storage schema {schema} is newer than the rollback binary reads ({max_schema})"
        )
    if manifest.get("ppma_version") != rollback_version:
        problems.append(
            f"the checkpoint was made by PPMA {manifest.get('ppma_version')!r}, "
            f"not the rollback binary's {rollback_version}"
        )
    if not isinstance(manifest.get("created_at"), str):
        problems.append("the checkpoint manifest names no recovery point (created_at)")
    declared = manifest.get("database")
    declared = declared.get("sha256") if isinstance(declared, dict) else None
    if database_sha256 is None:
        problems.append("the checkpoint copy has no database file")
    elif declared != database_sha256:
        problems.append("the checkpoint database does not match its manifest's digest")
    return problems


def rollback_receipt(
    *,
    rollback_version: str,
    checkpoint: str,
    manifest: dict[str, Any],
    platform: str,
    backend: str,
    agent: str,
    model: str,
) -> dict[str, Any]:
    """The rollback drill's immutable receipt: what was restored, where it is supported, how.

    The receipt names only what the drill proved: the checkpoint and its digests, the recovery
    point, and the exact row (platform, backend, agent, model) the rollback ran on. Post-backup
    data changes and untested platforms stay outside the recovery promise (#2049).
    """
    database = manifest.get("database")
    return {
        "rollback_version": rollback_version,
        "checkpoint": checkpoint,
        "recovery_point": manifest["created_at"],
        "schema": manifest["schema"],
        "fingerprint": manifest.get("fingerprint"),
        "database_sha256": database.get("sha256") if isinstance(database, dict) else None,
        "supported_rows": [
            {"platform": platform, "backend": backend, "agent": agent, "model": model}
        ],
        "not_promised": ["post-backup data changes", "untested platforms"],
        "recovery_instructions": [
            f"install PPMA {rollback_version} into a clean environment",
            f"ppma restore <backup-dir>/{checkpoint} --data-dir <fresh-data-dir>",
            "start the restored server and confirm every seeded space answers",
        ],
    }


# ---------------------------------------------------------------- fetching and installing


def fetch(repo: str, token: str, ref: str, dest: Path, api: str = "https://api.github.com") -> Path:
    """``ref`` of ``repo`` as its API tarball, extracted under ``dest``; returns the tree."""
    request = urllib.request.Request(
        f"{api}/repos/{repo}/tarball/{ref}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                data = response.read()
            break
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt == 4:
                raise UpgradeError(f"could not fetch {ref}: {exc}") from exc
            time.sleep(2 * (attempt + 1))
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        archive.extractall(dest, filter="data")
    trees = [p for p in dest.iterdir() if p.is_dir()]
    if len(trees) != 1:
        raise UpgradeError(f"the {ref} tarball holds {len(trees)} top directories, not one")
    return trees[0]


def set_version(src: Path, version: str) -> None:
    """Give the tree's ``[project] version`` the release's version, as its release PR will."""
    from scripts.ci_release import set_version as edit

    path = src / "pyproject.toml"
    path.write_text(edit(path.read_text(encoding="utf-8"), version), encoding="utf-8")


def install(src: Path, venv: Path) -> Path:
    """Install ``src`` (PPMA and its workspace dependencies) into ``venv``; returns ``ppma``."""
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(venv)}
    command = ["uv", "sync", "--frozen", "--no-dev", "--no-editable", "--project", str(src)]
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=900)
    if done.returncode != 0:
        tail = "\n".join((done.stderr or done.stdout).splitlines()[-LOG_TAIL:])
        raise UpgradeError(f"installing {src.name} failed:\n{tail}")
    return venv / "bin" / "ppma"


# ---------------------------------------------------------------- one server


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def installed_python(ppma: Path) -> Path:
    """The interpreter inside an installed venv or uv-tool environment."""
    sibling = ppma.parent / "python"
    if sibling.is_file():
        return sibling
    try:
        shebang = ppma.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, UnicodeError, IndexError):
        shebang = ""
    if shebang.startswith("#!"):
        named = Path(shebang[2:].strip())
        if named.is_file():
            return named
    raise UpgradeError(f"no Python interpreter found for {ppma}")


class Server:
    """One ``ppma serve`` on the default path, spoken to over loopback HTTP."""

    def __init__(self, ppma: Path, data: Path, backup: Path, home: Path, log: Path) -> None:
        self.ppma, self.data, self.backup, self.home, self.log = ppma, data, backup, home, log
        self.port = _free_port()
        self.process: subprocess.Popen[bytes] | None = None

    def version(self) -> str:
        done = subprocess.run(
            [str(self.ppma.parent / "python"), "-c", "import importlib.metadata as m;"
             "print(m.version('ppma'))"],
            capture_output=True, text=True, timeout=60, env=self._env(),
        )  # fmt: skip
        return done.stdout.strip()

    def schema(self) -> int:
        """The storage schema this server's build reads (its ``SCHEMA_VERSION``)."""
        command = [
            str(installed_python(self.ppma)),
            "-c",
            "from ppma.storage.adapters.sqlite import SCHEMA_VERSION; print(SCHEMA_VERSION)",
        ]
        done = subprocess.run(command, capture_output=True, text=True, timeout=60, env=self._env())
        if done.returncode != 0:
            raise UpgradeError(
                f"could not read the rollback binary's schema: {(done.stderr or '').strip()[:200]}"
            )
        try:
            return int(done.stdout.strip())
        except ValueError:
            raise UpgradeError(
                f"the rollback binary answered no schema: {done.stdout.strip()[:200]!r}"
            ) from None

    def _env(self) -> dict[str, str]:
        # The servers see none of the runner's PPMA_* settings (keys, engines) and their own HOME.
        env = {k: v for k, v in os.environ.items() if not k.startswith("PPMA_")}
        return {**env, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config")}

    def start(self) -> None:
        command = [
            str(self.ppma), "serve", "--data-dir", str(self.data), "--backup-dir",
            str(self.backup), "--backup-interval", "1", "--agent", "fake", "--auth",
            "dev", "--port", str(self.port),
        ]  # fmt: skip
        with self.log.open("ab") as out:
            self.process = subprocess.Popen(
                command, stdout=out, stderr=subprocess.STDOUT, env=self._env()
            )
        deadline = time.monotonic() + START_S
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise UpgradeError(f"{self.ppma} exited on start ({self.process.returncode})")
            try:
                self.get("/_local/status")
                return
            except (urllib.error.URLError, ConnectionError, TimeoutError, UpgradeError):
                time.sleep(0.5)
        raise UpgradeError(f"{self.ppma} did not answer within {START_S:g} s")

    def stop(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise UpgradeError("the server did not stop on SIGTERM within 30 s") from None

    def tail(self) -> str:
        try:
            lines = self.log.read_text(errors="replace").splitlines()
        except OSError:
            return ""
        return "\n".join(lines[-LOG_TAIL:])

    def call(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        ctype: str = "application/json",
        *,
        timeout: float = SETTLE_S + 30,
    ) -> tuple[int, bytes]:
        """One request; ``timeout`` is how long its answer may take.

        The default covers a settle poll against a server that is busy. A caller with less left of
        its own budget passes less, so a route that hangs costs that caller its deadline instead of
        the default one (#1908 F1).
        """
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=body,
            method=method,
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": ctype},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def get(self, path: str, *, timeout: float = SETTLE_S + 30) -> dict[str, Any]:
        """The object a read answered; ``timeout`` bounds the wait, as in :meth:`call`."""
        status, body = self.call("GET", path, timeout=timeout)
        if status != 200:
            raise UpgradeError(f"GET {path} answered {status}: {body[:200]!r}")
        try:
            value = json.loads(body)
        except ValueError:
            raise UpgradeError(f"GET {path} answered no JSON: {body[:200]!r}") from None
        if not isinstance(value, dict):
            # ``dict(...)`` on a JSON null or array either raised TypeError out of the caller or
            # built a mapping out of pairs: a read that answered no object is a refused read
            # (#1902 F1).
            raise UpgradeError(f"GET {path} answered no object: {body[:200]!r}")
        return value

    def expect(
        self, status: int, method: str, path: str, body: bytes, ctype: str = "application/json"
    ) -> None:
        got, answer = self.call(method, path, body, ctype)
        if got != status:
            raise UpgradeError(f"{method} {path} answered {got}: {answer[:300]!r}")

    def post_events(self, space: str, kind: str, count: int) -> None:
        batch = {"messages": [event(space, kind, n) for n in range(count)]}
        self.expect(202, "POST", f"/v0/spaces/{space}/messages", json.dumps(batch).encode())

    def import_file(self, space: str) -> None:
        boundary = secrets.token_hex(16)
        name, mime, data = IMPORT_FILE
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        )
        body = head.encode() + data + f"\r\n--{boundary}--\r\n".encode()
        ctype = f"multipart/form-data; boundary={boundary}"
        self.expect(202, "POST", f"/_local/imports?space={space}", body, ctype=ctype)

    def mint_credential(self) -> None:
        """Mint one synthetic app token; only its non-secret export count is compared."""
        self.expect(
            200,
            "PUT",
            f"/v0/apps/{APP}/manifest",
            json.dumps({"app": APP, "version": "1.0.0", "display_name": "Upgrade Check"}).encode(),
        )
        self.expect(200, "POST", f"/v0/apps/{APP}/token", b"{}")

    def post_pending(self, space: str) -> None:
        """Leave an unfinished import as pending work, with no owed command or open ask."""
        message = event(space, "pending_import", 0)
        message["type"] = "import.started"
        message["correlation_id"] = "weekly-drill-pending"
        message["payload"] = {
            "import_id": "weekly-drill-pending",
            "source": "weekly drill pending import",
            "expected": 1,
        }
        self.expect(
            202,
            "POST",
            f"/v0/spaces/{space}/messages",
            json.dumps({"messages": [message]}).encode(),
        )

    def money(self, *, seed: bool = False, until: float | None = None) -> dict[str, Any]:
        """Read synthetic monetary obligations through the installed build, without secrets."""
        timeout = (
            min(SETTLE_S + 30, max(1.0, until - time.monotonic()))
            if until is not None
            else SETTLE_S + 30
        )
        status, body = self.call("GET", f"/_local/money?seed={int(seed)}", timeout=timeout)
        if status == 200:
            value = json.loads(body)
            if not isinstance(value, dict):
                raise UpgradeError("the money probe answered no object")
            return value
        try:
            done = subprocess.run(
                [
                    str(installed_python(self.ppma)),
                    "-c",
                    MONEY_PROBE,
                    str(self.data / "ppma.sqlite"),
                    "seed" if seed else "read",
                    str(timeout),
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self._env(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise UpgradeError(f"the money probe failed: {exc}") from exc
        if done.returncode != 0:
            raise UpgradeError(f"the money probe failed: {done.stderr[:300]}")
        value = json.loads(done.stdout)
        if not isinstance(value, dict):
            raise UpgradeError("the money probe answered no object")
        return value

    def settle(self, space: str) -> None:
        body = json.dumps({"timeout": SETTLE_S}).encode()
        self.expect(200, "POST", f"/_local/settle?space={space}", body)

    def export(self, space: str) -> SpaceSnapshot:
        status, body = self.call("GET", f"/_local/export?space={space}")
        if status != 200:
            raise UpgradeError(f"GET /_local/export?space={space} answered {status}")
        return snapshot(body)

    def backed_up_after(self, since: datetime) -> dict[str, Any]:
        """Wait for an automatic backup that ran at or after ``since``; its report."""
        deadline = time.monotonic() + BACKUP_S
        last: Any = None
        while time.monotonic() < deadline:
            last = (self.get("/_local/status").get("backup") or {}).get("last")
            if isinstance(last, dict) and datetime.fromisoformat(str(last["at"])) >= since:
                if last.get("outcome") != "ok":
                    raise UpgradeError(f"the backup failed: {last.get('error')}")
                return last
            time.sleep(0.5)
        raise UpgradeError(f"no backup ran within {BACKUP_S:g} s (last: {last!r})")


@contextmanager
def serving(server: Server) -> Iterator[Server]:
    try:
        server.start()
        yield server
    except UpgradeError as exc:
        raise UpgradeError(f"{exc}\n--- server log ---\n{server.tail()}") from None
    finally:
        server.stop()


# ---------------------------------------------------------------- the test


def upgrade(old_ppma: Path, new_ppma: Path, work: Path) -> tuple[list[str], dict[str, Any]]:
    """Steps 2 to 5 on two installed ``ppma`` commands; returns what was checked and the receipt."""
    data, backup, restored, home = (work / n for n in ("data", "backup", "restored", "home"))
    home.mkdir(parents=True, exist_ok=True)
    checked: list[str] = []

    old = Server(old_ppma, data, backup, home, work / "old.log")
    old_version = old.version()
    with serving(old):
        old.mint_credential()
        for space in SPACES:
            old.post_events(space, "seeded", 3)
        old.post_pending(SPACES[0])
        old.import_file(SPACES[0])
        old.money(seed=True)
        for space in SPACES:
            old.settle(space)
        settled = datetime.now(UTC)
        before = {space: old.export(space) for space in SPACES}
        credentials_before = old.export("_ppma")
        money_before = old.money()
        for space, snap in before.items():
            if problems := seeded_enough(
                snap, imported=space == SPACES[0], full=space == SPACES[0]
            ):
                raise UpgradeError(f"seeding {space} on {old_version}: {', '.join(problems)}")
        if credentials_before.credentials < 1:
            raise UpgradeError("seeding credentials on the old version failed")
        old_copy = old.backed_up_after(settled)
        copy = backup / str(old_copy.get("copy"))
        rollback_copy = work / "stable-checkpoint"
        shutil.copytree(copy, rollback_copy)
    counts = ", ".join(f"{s}: {len(b.events)} events, {len(b.entries)} entries" for s, b in
                       before.items())  # fmt: skip
    checked.append(f"{old_version} seeded {counts}; an import; backup `{old_copy.get('copy')}`")

    new = Server(new_ppma, data, backup, home, work / "new.log")
    new_version = new.version()
    with serving(new):
        for space in SPACES:
            if lost := missing(before[space], new.export(space)):
                raise UpgradeError(f"{new_version} lost in {space}: {', '.join(lost)}")
        if lost := missing(credentials_before, new.export("_ppma")):
            raise UpgradeError(f"{new_version} lost credentials: {', '.join(lost)}")
        if new.money() != money_before:
            raise UpgradeError(f"{new_version} lost monetary liabilities")
        for space in SPACES:
            new.post_events(space, "after_upgrade", 1)
            new.settle(space)
        started = datetime.now(UTC)
        new.post_events(SPACES[0], "backup_due", 1)
        new.settle(SPACES[0])
        new_copy = new.backed_up_after(started)
    checked.append(f"{new_version} recovered {', '.join(SPACES)} and took a new event in each")
    if new_copy.get("ppma_version") != new_version:
        raise UpgradeError(f"the candidate's backup names PPMA {new_copy.get('ppma_version')}")
    state = json.loads((backup / "state.json").read_text(encoding="utf-8"))
    if problems := kept_previous(state, old_version, new_version):
        raise UpgradeError("; ".join(problems))
    checked.append(f"{new_version} backed up (`{new_copy.get('copy')}`), old copy kept")

    if not copy.is_dir():
        raise UpgradeError(f"the {old_version} copy {copy.name} is gone from the backup directory")
    done = subprocess.run(
        [str(new_ppma), "restore", str(copy), "--data-dir", str(restored)],
        capture_output=True, text=True, timeout=300, env=new._env(),
    )  # fmt: skip
    if done.returncode != 0:
        raise UpgradeError(f"`ppma restore` of the {old_version} copy failed: {done.stderr}")
    again = Server(new_ppma, restored, work / "restored-backup", home, work / "restored.log")
    with serving(again):
        for space in SPACES:
            if lost := missing(before[space], again.export(space)):
                raise UpgradeError(f"restored {old_version} copy lost in {space}: {lost}")
    checked.append(f"{new_version} `ppma restore` of the {old_version} copy holds every space")

    # The operational rollback drill (#2049): the checkpoint the old version made is restored
    # by the old binary into an isolated environment, which must then hold every seeded space
    # and record new work. Refusals are decided on the copy's manifest before any restore.
    manifest = read_copy_manifest(rollback_copy)
    digest = database_sha256(rollback_copy, manifest)
    if problems := rollback_refusals(
        manifest, database_sha256=digest, rollback_version=old_version, max_schema=old.schema()
    ):
        raise UpgradeError("rollback refused: " + "; ".join(problems))
    assert manifest is not None  # rollback_refusals refused a missing manifest
    rollback_home = work / "rollback-home"
    rollback_home.mkdir()
    rollback_data = work / "rollback-data"
    rollback = Server(
        old_ppma, rollback_data, work / "rollback-backup", rollback_home, work / "rollback.log"
    )
    done = subprocess.run(
        [str(old_ppma), "restore", str(rollback_copy), "--data-dir", str(rollback_data)],
        capture_output=True, text=True, timeout=300, env=rollback._env(),
    )  # fmt: skip
    if done.returncode != 0:
        raise UpgradeError(f"the {old_version} rollback restore failed: {done.stderr}")
    with serving(rollback):
        for space in SPACES:
            if lost := missing(before[space], rollback.export(space)):
                raise UpgradeError(f"rollback {old_version} lost in {space}: {', '.join(lost)}")
        if lost := missing(credentials_before, rollback.export("_ppma")):
            raise UpgradeError(f"rollback {old_version} lost credentials: {', '.join(lost)}")
        if rollback.money() != money_before:
            raise UpgradeError(f"rollback {old_version} lost monetary liabilities")
        marker = event(SPACES[0], "after_rollback", 1)
        rollback.expect(
            202,
            "POST",
            f"/v0/spaces/{SPACES[0]}/messages",
            json.dumps({"messages": [marker]}).encode(),
        )
        rollback.settle(SPACES[0])
        if str(marker["id"]) not in rollback.export(SPACES[0]).events:
            raise UpgradeError(f"the rollback did not record new work ({marker['id']})")
    checked.append(
        f"rollback {old_version} restored `{copy.name}`, held every space and recorded new work"
    )
    receipt = rollback_receipt(
        rollback_version=old_version,
        checkpoint=copy.name,
        manifest=manifest,
        platform=sys.platform,
        backend="fake",
        agent="fake",
        model="fake",
    )
    return checked, receipt


def run_trees(old_src: Path, new_src: Path, work: Path, new_version: str | None) -> Result:
    """The whole test on two source trees."""
    try:
        if new_version:
            set_version(new_src, new_version)
        old_ppma = install(old_src, work / "venv-old")
        new_ppma = install(new_src, work / "venv-new")
        lines, receipt = upgrade(old_ppma, new_ppma, work)
    except (UpgradeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        text = str(exc)
        first = text.splitlines()[0] if text else type(exc).__name__
        return Result(True, False, first, detail=text[-3000:])
    return Result(
        True,
        True,
        "Every space recovered; backup, restore and rollback worked.",
        lines,
        rollback=receipt,
    )


def run(
    repo: str, token: str, previous: str | None, candidate: str, version: str, *, api: str
) -> Result:
    """The upgrade test of ``candidate`` (released as ``version``) from tag ``previous``."""
    if previous is None:
        return Result(False, True, "No earlier `ppma-v*` tag: this is the first stable release.")
    work = Path(tempfile.mkdtemp(prefix="ppma-upgrade-"))
    try:
        try:
            old_src = fetch(repo, token, previous, work / "src-old", api)
            new_src = fetch(repo, token, candidate, work / "src-new", api)
        except UpgradeError as exc:
            return Result(True, False, str(exc))
        result = run_trees(old_src, new_src, work, version)
        result.summary = f"`{previous}` → `{candidate[:12]}` as {version}. {result.summary}"
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    """A local run on two source trees."""
    parser = argparse.ArgumentParser(prog="ci_upgrade", description="PPMA upgrade test")
    parser.add_argument("--old", type=Path, required=True, help="the previous version's tree")
    parser.add_argument("--new", type=Path, required=True, help="the candidate's tree")
    parser.add_argument("--new-version", help="set the candidate's version first (edits --new)")
    parser.add_argument("--work", type=Path, help="keep the run here (default: a temporary dir)")
    args = parser.parse_args(argv)
    work = args.work or Path(tempfile.mkdtemp(prefix="ppma-upgrade-"))
    result = run_trees(args.old.resolve(), args.new.resolve(), work.resolve(), args.new_version)
    print(result.evidence())
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
