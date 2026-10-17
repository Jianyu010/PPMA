"""Discover installed connectors; Bridge imports no per-App implementation."""

from importlib.metadata import entry_points

from ppma_bridge.connector_specs import ConnectorDefinition


def definitions() -> dict[str, ConnectorDefinition]:
    """Only installed distributions supply code; no paths from HTTP or configuration."""
    found: dict[str, ConnectorDefinition] = {}
    for entry in entry_points(group="ppma.connectors"):
        if entry.name in found:
            raise ValueError("duplicate installed connector")
        definition = entry.load()()
        if not isinstance(definition, ConnectorDefinition):
            raise ValueError("invalid connector definition")
        if definition.manifest().app != entry.name:
            raise ValueError("connector entry point does not match its manifest")
        found[entry.name] = definition
    return found
