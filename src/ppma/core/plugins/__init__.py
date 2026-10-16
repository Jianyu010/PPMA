"""Plug-ins as state records: categories, verbs, app usage and the suite guide (spec §12, plan §5).

A plug-in is a record in ``SYSTEM_SPACE`` (like a manifest), written only through
``core.commit`` with provenance and read from state on every call, so a new or changed plug-in
takes effect on the next call that reads it. Extension only: a suite adds namespaced plug-ins and
can change neither PPMA's built-ins nor another app's plug-ins.

- ``records``: the keys, ``PluginKind``, ``PluginRecord``, the version ref and the builders the
  Committer uses (the bumped record and its ``plugin_version`` skeleton node).
- ``validate``: ``problems(...)``: the extension-only rules and the body checks against the M2
  models and the binding language verbs are written in.
- ``registry``: ``PluginRegistry``: built-ins plus plug-ins, read fresh from state every time; a
  stored body that no longer parses is skipped with a warning, never raised.
"""

from ppma.core.plugins.records import (
    GUIDE_NAME,
    PLUGINS_PREFIX,
    PluginKind,
    PluginRecord,
    PluginVersion,
    plugin_key,
    plugin_node_key,
    plugin_version_ref,
)
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.plugins.validate import problems

__all__ = [
    "GUIDE_NAME",
    "PLUGINS_PREFIX",
    "PluginKind",
    "PluginRecord",
    "PluginRegistry",
    "PluginVersion",
    "plugin_key",
    "plugin_node_key",
    "plugin_version_ref",
    "problems",
]
