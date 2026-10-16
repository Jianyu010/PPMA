"""Plug-in records: keys, the stored shape, version refs and the builders the Committer uses.

Every plug-in lives in ``records.SYSTEM_SPACE`` under ``plugins/categories/<name>``,
``plugins/verbs/<name>``, ``plugins/usage/<app>`` or ``plugins/guide``. Each registration bumps
``version`` and appends to ``history``; the version is cited in decision bases as
``plugin:<kind>/<name>@<version>`` and recorded as a ``plugin_version`` skeleton node under
``skeleton/nodes/<ref>`` in the same commit (spec §12, plan §5 and §6).
"""

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from ppma.core.surface.entry import AwareUtc, JsonValue

PLUGINS_PREFIX = "plugins/"
"""Prefix, in ``SYSTEM_SPACE``, of every plug-in record."""

GUIDE_NAME = "guide"
"""The one guide record's name (its key is ``plugins/guide``)."""

SKELETON_NODES_PREFIX = "skeleton/nodes/"
"""Prefix of the skeleton nodes (M4 owns the ``Node`` model; the key layout is shared)."""

PLUGIN_NODE_KIND = "plugin_version"
"""The skeleton node kind of one registered plug-in version."""


class PluginKind(StrEnum):
    """What a plug-in record holds (spec §12)."""

    CATEGORY = "category"
    VERB = "verb"
    USAGE = "usage"
    GUIDE = "guide"


_SEGMENT: dict[PluginKind, str] = {
    PluginKind.CATEGORY: "categories",
    PluginKind.VERB: "verbs",
    PluginKind.USAGE: "usage",
}


def plugin_prefix(kind: PluginKind) -> str:
    """The key prefix of every record of ``kind`` (``plugins/guide`` for the guide)."""
    if kind is PluginKind.GUIDE:
        return f"{PLUGINS_PREFIX}{GUIDE_NAME}"
    return f"{PLUGINS_PREFIX}{_SEGMENT[kind]}/"


def plugin_key(kind: PluginKind, name: str) -> str:
    """``plugins/categories/<name>``, ``plugins/verbs/<name>``, ``plugins/usage/<app>``,
    ``plugins/guide``.
    """
    if kind is PluginKind.GUIDE:
        return plugin_prefix(kind)
    return f"{plugin_prefix(kind)}{name}"


def plugin_version_ref(kind: PluginKind, name: str, version: int) -> str:
    """``plugin:<kind>/<name>@<version>``: how a decision basis and the skeleton cite a plug-in."""
    return f"plugin:{kind.value}/{name}@{version}"


def plugin_trigger(kind: PluginKind, name: str) -> str:
    """``plugin:<kind>/<name>``: the provenance trigger of a registration commit."""
    return f"plugin:{kind.value}/{name}"


def plugin_node_key(ref: str) -> str:
    """``skeleton/nodes/<ref>``: the skeleton node of one plug-in version."""
    return f"{SKELETON_NODES_PREFIX}{ref}"


class PluginVersion(BaseModel):
    """One entry of a record's history: the version and when it was registered."""

    model_config = ConfigDict(frozen=True)

    version: int = Field(ge=1)
    at: AwareUtc


class PluginRecord(BaseModel):
    """The stored shape of one plug-in (plan §5)."""

    model_config = ConfigDict(frozen=True)

    kind: PluginKind
    name: str
    namespace: str | None = None
    version: int = Field(ge=1)
    body: dict[str, JsonValue]
    registered_by: str
    history: tuple[PluginVersion, ...] = ()

    @property
    def key(self) -> str:
        """The record's state key."""
        return plugin_key(self.kind, self.name)

    @property
    def ref(self) -> str:
        """The record's current version ref."""
        return plugin_version_ref(self.kind, self.name, self.version)


def namespace_of(kind: PluginKind, name: str, registered_by: str) -> str | None:
    """The namespace a record carries: the app for anything but the guide."""
    if kind is PluginKind.GUIDE:
        return None
    if kind is PluginKind.USAGE:
        return registered_by
    app, _, _ = name.partition(".")
    return app


def bumped(
    existing: PluginRecord | None,
    *,
    kind: PluginKind,
    name: str,
    body: Mapping[str, JsonValue],
    registered_by: str,
    at: datetime,
) -> PluginRecord:
    """The record a registration writes: version 1, or the existing version plus one."""
    version = 1 if existing is None else existing.version + 1
    history = () if existing is None else existing.history
    return PluginRecord(
        kind=kind,
        name=name,
        namespace=namespace_of(kind, name, registered_by),
        version=version,
        body=dict(body),
        registered_by=registered_by,
        history=(*history, PluginVersion(version=version, at=at)),
    )


def node_value(record: PluginRecord, *, at: datetime) -> dict[str, JsonValue]:
    """The ``plugin_version`` skeleton node of ``record``, as M4's ``Node`` stores it."""
    return {
        "node_id": record.ref,
        "kind": PLUGIN_NODE_KIND,
        "summary": (
            f"{record.kind.value} {record.name} v{record.version} "
            f"registered by {record.registered_by}"
        ),
        "at": at.isoformat(),
        "links": [],
        "refs": {
            "kind": record.kind.value,
            "name": record.name,
            "version": str(record.version),
            "registered_by": record.registered_by,
        },
    }
