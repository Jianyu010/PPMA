"""Install the connectors the owner adds from the GUI (#543).

Code still comes only from distributions the installer put in place: ``install.sh`` copies each
connector's wheel into a fixed offer directory inside the tool environment, and a request names a
connector, never a path. An added connector is unpacked into its own directory under the Bridge's
data directory, outside the tool environment, so ``uv tool install --force`` (an upgrade) never
removes it; on the next start the Bridge reinstalls it from the new version's offer.

A connector this install does not ship may come from its own release instead
(``connector_download``): a wheel whose signed index and sha256 verify, built for exactly this
PPMA version. It is installed the same way, and a copy downloaded for another version is not
activated until this version's release replaces it.

Only pure-Python wheels with no dependencies beyond what PPMA's own environment already has are
installed: nothing is resolved here.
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
from typing import TYPE_CHECKING, Literal

from filelock import FileLock
from packaging.requirements import InvalidRequirement, Requirement
from pydantic import BaseModel, TypeAdapter

from ppma_bridge.local import BridgeError
from ppma_bridge.models import ConnectorOffer
from ppma_bridge.sdk.files import write_private

if TYPE_CHECKING:
    from ppma_bridge.connector_download import Downloads, Listed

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
    source: Literal["shipped", "download"] = "shipped"


class Installed(BaseModel):
    """What the owner added: kept across upgrades, so the new version's wheel replaces it."""

    distribution: str
    version: str
    sha256: str
    ppma: str | None = None
    """The PPMA version a downloaded copy was built for; None for a shipped wheel's."""


_STATE = TypeAdapter(dict[str, Installed])


class Installer:
    """Add and remove connectors, one directory each under ``<bridge data>/site/<app>/``."""

    def __init__(
        self, directory: Path, offer: Path = OFFER, *, downloads: "Downloads | None" = None
    ) -> None:
        self.directory = directory
        self.offer = offer
        self.downloads = downloads
        self.version = downloads.installed if downloads is not None else _ppma_version()
        """The installed PPMA version; a downloaded copy runs only on the one it was built for."""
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

    def downloadable(self) -> "dict[str, Listed]":
        """This version's release's signed connectors (none when downloads are unavailable)."""
        return self.downloads.offered() if self.downloads is not None else {}

    def stale(self, held: Installed) -> bool:
        """A downloaded copy built for another PPMA version: kept, never activated."""
        return held.ppma is not None and held.ppma != self.version

    def listing(self) -> list[ConnectorOffer]:
        offered = self.offered()
        installed = self.installed()
        bundled = self.bundled() - set(installed)
        remote = {app: row for app, row in self.downloadable().items() if app not in offered}
        rows = []
        for app in sorted(set(offered) | set(remote) | set(installed)):
            offer = offered.get(app)
            listed = remote.get(app)
            held = installed.get(app)
            reason = None
            if app in bundled:
                reason = "Already installed with PPMA."
            elif offer is not None:
                reason = unmet(offer.requires)
            elif listed is not None:
                reason = unmet(tuple(listed.requires))
            elif held is not None and self.stale(held):
                reason = f"Downloaded for PPMA {held.ppma}; this version has no copy of it yet."
            source: Offered | Installed | Listed
            source = offer or listed or installed[app]
            rows.append(
                ConnectorOffer(
                    app=app,
                    distribution=source.distribution or app,
                    version=source.version,
                    description=offer.description
                    if offer
                    else listed.description
                    if listed
                    else "",
                    installed=held is not None,
                    installed_version=held.version if held is not None else None,
                    compatible=reason is None,
                    reason=reason,
                    source="shipped" if offer is not None or listed is None else "download",
                )
            )
        return rows

    # ------------------------------------------------------------ changing

    def install(self, app: str) -> ConnectorOffer:
        with self.lock:
            if app in self.bundled() - set(self.installed()):
                raise BridgeError("This connector is already installed with PPMA.", 409)
            offer = self.offered().get(app)
            if offer is None and app in self.downloadable():
                offer = self._download(app)
            if offer is None:
                raise BridgeError("This connector is not offered by this install.", 404)
            try:
                self._put(offer, self.installed())
            finally:
                if offer.source == "download":
                    offer.path.unlink(missing_ok=True)
        self.activate()
        return next(row for row in self.listing() if row.app == app)

    def _put(self, offer: Offered, state: dict[str, Installed]) -> None:
        reason = unmet(offer.requires)
        if reason is not None:
            raise BridgeError(reason, 409)
        self._unpack(offer)
        state[offer.app] = Installed(
            distribution=offer.distribution,
            version=offer.version,
            sha256=offer.sha256,
            ppma=self.version if offer.source == "download" else None,
        )
        self._save(state)

    def _download(self, app: str) -> Offered:
        """The verified wheel of ``app`` from this version's release (``connector_download``)."""
        from ppma_bridge.connector_download import Unavailable

        assert self.downloads is not None
        try:
            listed, path = self.downloads.fetch(app)
        except Unavailable as exc:
            logger.warning("Connector %s was not downloaded: %s", app, exc)
            # 424, not 502: PPMA's proxy says 502 when the bridge itself is unreachable.
            raise BridgeError(str(exc), 424 if exc.state == "unverified" else 503) from exc
        try:
            offer = _read_wheel(path, source="download")
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            path.unlink(missing_ok=True)
            raise BridgeError(f"The downloaded wheel is not a connector ({exc}).", 424) from exc
        if (offer.app, offer.version) != (listed.app, listed.version):
            path.unlink(missing_ok=True)
            raise BridgeError("The downloaded wheel is not the connector its index names.", 424)
        return offer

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

    def reconcile(self, *, remote: bool = True) -> None:
        """On start: bring every added connector to the wheel this version offers, then activate.

        A connector this version no longer ships keeps the copy it has; one whose unpacked copy
        went missing is unpacked again. A downloaded copy built for another PPMA version is
        replaced from this version's release (or a shipped wheel); until that works it stays on
        disk, not activated. Directories nothing added are removed. ``remote=False`` asks
        GitHub nothing (the start, before the bridge is announced); a later pass downloads.
        """
        with self.lock:
            state = self.installed()
            offered = self.offered()
            for app, held in list(state.items()):
                offer = offered.get(app)
                present = (self.site / app).is_dir()
                if offer is None and (self.stale(held) or (not present and held.ppma)):
                    if not remote:
                        continue
                    try:
                        offer = self._download(app) if app in self.downloadable() else None
                    except BridgeError as exc:
                        logger.warning("Connector %s cannot be updated: %s", app, exc)
                if offer is None:
                    if not present:
                        logger.warning("Connector %s is no longer offered and was removed.", app)
                        del state[app]
                    continue
                if present and offer.sha256 == held.sha256 and not self.stale(held):
                    continue
                try:
                    self._put(offer, state)
                except BridgeError as exc:
                    logger.warning("Connector %s cannot be updated: %s", app, exc)
                finally:
                    if offer.source == "download":
                        offer.path.unlink(missing_ok=True)
            self._save(state)
            if self.site.is_dir():
                for child in self.site.iterdir():
                    if child.name not in state:
                        shutil.rmtree(child, ignore_errors=True)
        self.activate()

    def activate(self) -> None:
        """Put every added connector's directory on ``sys.path`` so entry points find it."""
        for app, held in self.installed().items():
            path = str(self.site / app)
            if self.stale(held):
                logger.warning(
                    "Connector %s was downloaded for PPMA %s; not activated.", app, held.ppma
                )
                _deactivate(self.site / app)
                continue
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


def unmet(requires: tuple[str, ...]) -> str | None:
    """Why this environment cannot run a connector requiring this without installing more."""
    for text in requires:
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


def _read_wheel(path: Path, source: Literal["shipped", "download"] = "shipped") -> Offered:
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
        source=source,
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


def _ppma_version() -> str | None:
    try:
        return version("ppma")
    except PackageNotFoundError:
        return None
