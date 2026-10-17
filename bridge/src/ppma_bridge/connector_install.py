"""Install the connectors the owner adds from the GUI, from the wheels this install ships (#543).

Code still comes only from distributions the installer put in place: ``install.sh`` copies each
connector's wheel into a fixed offer directory inside the tool environment, and a request names a
connector, never a path. An added connector is unpacked into its own directory under the Bridge's
data directory, outside the tool environment, so ``uv tool install --force`` (an upgrade) never
removes it; on the next start the Bridge reinstalls it from the new version's offer.

Only pure-Python wheels with no dependencies beyond what PPMA's own environment already has are
installed: nothing is resolved or downloaded here.
"""

import configparser
import hashlib
import importlib
import logging
import shutil
import sys
import zipfile
from dataclasses import dataclass
from email.parser import HeaderParser
from importlib.metadata import PackageNotFoundError, entry_points, version
from pathlib import Path, PurePosixPath

from filelock import FileLock
from packaging.requirements import InvalidRequirement, Requirement
from pydantic import BaseModel, TypeAdapter

from ppma_bridge.local import BridgeError
from ppma_bridge.models import ConnectorOffer
from ppma_bridge.sdk.files import write_private

logger = logging.getLogger(__name__)

GROUP = "ppma.connectors"
"""The entry-point group a connector registers under (``connector_registry``)."""

OFFER = Path(sys.prefix) / "share" / "ppma" / "connectors"
"""Where ``install.sh`` puts the connector wheels of this install (inside the tool environment)."""


@dataclass(frozen=True)
class Offered:
    """One shipped connector wheel, read from the wheel itself."""

    app: str
    path: Path
    sha256: str
    distribution: str
    version: str
    description: str
    requires: tuple[str, ...]


class Installed(BaseModel):
    """What the owner added: kept across upgrades, so the new version's wheel replaces it."""

    distribution: str
    version: str
    sha256: str


_STATE = TypeAdapter(dict[str, Installed])


class Installer:
    """Add and remove connectors, one directory each under ``<bridge data>/site/<app>/``."""

    def __init__(self, directory: Path, offer: Path = OFFER) -> None:
        self.directory = directory
        self.offer = offer
        self.site = directory / "site"
        self.state_path = directory / "installed.json"
        self.lock = FileLock(directory / "installed.lock")

    # ------------------------------------------------------------ reading

    def offered(self) -> dict[str, Offered]:
        """Every readable connector wheel in the offer directory; an unreadable one is skipped."""
        found: dict[str, Offered] = {}
        for path in sorted(self.offer.glob("*.whl")) if self.offer.is_dir() else []:
            try:
                item = _read_wheel(path)
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                logger.warning("Skipping connector wheel %s (%s).", path.name, exc)
                continue
            if item.app in found:
                logger.warning(
                    "Skipping connector wheel %s: %s is offered twice.", path.name, item.app
                )
                continue
            found[item.app] = item
        return found

    def installed(self) -> dict[str, Installed]:
        try:
            return _STATE.validate_json(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("Invalid connector install record; treating it as empty.")
            return {}

    def bundled(self) -> set[str]:
        """Connectors installed with PPMA itself (a development environment), not added here."""
        names = set()
        for entry in entry_points(group=GROUP):
            dist = entry.dist
            where = Path(str(dist.locate_file(""))) if dist is not None else None
            if where is None or not where.resolve().is_relative_to(self.site.resolve()):
                names.add(entry.name)
        return names

    def listing(self) -> list[ConnectorOffer]:
        offered = self.offered()
        installed = self.installed()
        bundled = self.bundled() - set(installed)
        rows = []
        for app in sorted(set(offered) | set(installed)):
            offer = offered.get(app)
            held = installed.get(app)
            reason = None
            if app in bundled:
                reason = "Already installed with PPMA."
            elif offer is not None:
                reason = unmet(offer)
            source: Offered | Installed = offer if offer is not None else installed[app]
            rows.append(
                ConnectorOffer(
                    app=app,
                    distribution=source.distribution,
                    version=source.version,
                    description=offer.description if offer is not None else "",
                    installed=held is not None,
                    installed_version=held.version if held is not None else None,
                    compatible=reason is None,
                    reason=reason,
                )
            )
        return rows

    # ------------------------------------------------------------ changing

    def install(self, app: str) -> ConnectorOffer:
        with self.lock:
            offer = self.offered().get(app)
            if offer is None:
                raise BridgeError("This connector is not offered by this install.", 404)
            if app in self.bundled() - set(self.installed()):
                raise BridgeError("This connector is already installed with PPMA.", 409)
            reason = unmet(offer)
            if reason is not None:
                raise BridgeError(reason, 409)
            self._unpack(offer)
            state = self.installed()
            state[app] = Installed(
                distribution=offer.distribution, version=offer.version, sha256=offer.sha256
            )
            self._save(state)
        self.activate()
        return next(row for row in self.listing() if row.app == app)

    def remove(self, app: str) -> None:
        with self.lock:
            state = self.installed()
            if app not in state:
                raise BridgeError("This connector was not added here.", 404)
            del state[app]
            self._save(state)
            target = self.site / app
            _deactivate(target)
            shutil.rmtree(target, ignore_errors=True)
        importlib.invalidate_caches()

    def reconcile(self) -> None:
        """On start: bring every added connector to the wheel this version offers, then activate.

        A connector this version no longer offers keeps the copy it has; one whose unpacked copy
        went missing is unpacked again. Directories nothing added are removed.
        """
        with self.lock:
            state = self.installed()
            offered = self.offered()
            for app, held in list(state.items()):
                offer = offered.get(app)
                present = (self.site / app).is_dir()
                if offer is None:
                    if not present:
                        logger.warning("Connector %s is no longer offered and was removed.", app)
                        del state[app]
                    continue
                if present and offer.sha256 == held.sha256:
                    continue
                reason = unmet(offer)
                if reason is not None:
                    logger.warning("Connector %s cannot be updated: %s", app, reason)
                    continue
                self._unpack(offer)
                state[app] = Installed(
                    distribution=offer.distribution, version=offer.version, sha256=offer.sha256
                )
            self._save(state)
            if self.site.is_dir():
                for child in self.site.iterdir():
                    if child.name not in state:
                        shutil.rmtree(child, ignore_errors=True)
        self.activate()

    def activate(self) -> None:
        """Put every added connector's directory on ``sys.path`` so entry points find it."""
        for app in self.installed():
            path = str(self.site / app)
            if (self.site / app).is_dir() and path not in sys.path:
                sys.path.append(path)
        importlib.invalidate_caches()

    def _unpack(self, offer: Offered) -> None:
        self.site.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = self.site / offer.app
        staging = self.site / f".{offer.app}.new"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(mode=0o700)
        try:
            with zipfile.ZipFile(offer.path) as wheel:
                for member in wheel.infolist():
                    name = _safe_member(member.filename)
                    if member.is_dir():
                        continue
                    destination = staging.joinpath(*name.parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with wheel.open(member) as source, destination.open("wb") as sink:
                        shutil.copyfileobj(source, sink)
            _deactivate(target)
            shutil.rmtree(target, ignore_errors=True)
            staging.rename(target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _save(self, state: dict[str, Installed]) -> None:
        write_private(self.state_path, {app: item.model_dump() for app, item in state.items()})


def unmet(offer: Offered) -> str | None:
    """Why this environment cannot run the connector without installing more, or None."""
    for text in offer.requires:
        try:
            requirement = Requirement(text)
        except InvalidRequirement:
            return f"The connector declares a requirement PPMA cannot read ({text})."
        if requirement.marker is not None and not requirement.marker.evaluate({"extra": ""}):
            continue
        try:
            have = version(requirement.name)
        except PackageNotFoundError:
            return f"The connector needs {requirement.name}, which this PPMA does not have."
        if requirement.specifier and not requirement.specifier.contains(have, prereleases=True):
            return (
                f"The connector needs {requirement.name}{requirement.specifier}; "
                f"this PPMA has {have}."
            )
    return None


def _read_wheel(path: Path) -> Offered:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with zipfile.ZipFile(path) as wheel:
        names = wheel.namelist()
        infos = {
            PurePosixPath(name).parts[0] for name in names if name.endswith(".dist-info/METADATA")
        }
        if len(infos) != 1:
            raise ValueError("not a wheel with one .dist-info")
        info = infos.pop()
        if any(PurePosixPath(name).parts[0].endswith(".data") for name in names):
            raise ValueError("wheel installs files outside its packages")
        for name in names:
            _safe_member(name)
        meta = HeaderParser().parsestr(wheel.read(f"{info}/WHEEL").decode("utf-8"))
        if meta.get("Root-Is-Purelib", "").strip().lower() != "true":
            raise ValueError("not a pure-Python wheel")
        metadata = HeaderParser().parsestr(wheel.read(f"{info}/METADATA").decode("utf-8"))
        points = configparser.ConfigParser(delimiters=("=",), interpolation=None)
        points.optionxform = str  # type: ignore[assignment,method-assign]
        try:
            points.read_string(wheel.read(f"{info}/entry_points.txt").decode("utf-8"))
        except KeyError as exc:
            raise ValueError("no entry points") from exc
        apps = list(points[GROUP]) if points.has_section(GROUP) else []
        if len(apps) != 1:
            raise ValueError(f"declares {len(apps)} {GROUP} entry points, not one")
    return Offered(
        app=apps[0],
        path=path,
        sha256=digest,
        distribution=metadata["Name"],
        version=metadata["Version"],
        description=metadata.get("Summary", ""),
        requires=tuple(metadata.get_all("Requires-Dist") or ()),
    )


def _safe_member(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or not path.parts:
        raise ValueError(f"unsafe path in wheel: {name}")
    return path


def _deactivate(path: Path) -> None:
    text = str(path)
    while text in sys.path:
        sys.path.remove(text)
