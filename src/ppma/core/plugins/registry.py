"""The plug-in registry: built-ins plus the plug-ins in state, read fresh on every call.

No cache: a plug-in registered through ``core.commit`` is in force on the next call that reads
it (spec §12). A stored record or body that no longer parses is skipped with a WARNING and never
raised: a bad plug-in must not stop the Core. A plug-in can never shadow a built-in or another
plug-in's name on read either, whatever is in state.
"""

import logging
from collections.abc import Sequence

from pydantic import BaseModel, ValidationError

from ppma.core import records
from ppma.core.plugins.records import (
    PLUGINS_PREFIX,
    PluginKind,
    PluginRecord,
    plugin_prefix,
)
from ppma.core.plugins.validate import Text
from ppma.core.surface.categories import BUILTIN_CATEGORIES, Category, by_name
from ppma.core.surface.verb_types import Verb
from ppma.core.surface.verbs import BUILTIN_VERBS
from ppma.storage.ports.read import StateReader, StateRecord

logger = logging.getLogger(__name__)


class PluginRegistry:
    """What the Core reads plug-ins through: categories, verbs, usage, the guide, the versions."""

    def __init__(self, state: StateReader) -> None:
        self._state = state

    async def categories(self) -> dict[str, Category]:
        """The ten built-ins first, then every plug-in category, by name."""
        found = by_name(BUILTIN_CATEGORIES)
        for record, body in await self._bodies(PluginKind.CATEGORY, Category):
            if body.name in found:
                logger.warning("Plug-in category %r shadows an existing name; skipped", record.key)
                continue
            found[body.name] = body
        return found

    async def verbs(self) -> dict[str, Verb]:
        """The nine built-ins first, then every plug-in verb, by name."""
        found = {verb.name: verb for verb in BUILTIN_VERBS}
        for record, body in await self._bodies(PluginKind.VERB, Verb):
            if body.name in found:
                logger.warning("Plug-in verb %r shadows an existing name; skipped", record.key)
                continue
            found[body.name] = body
        return found

    async def usage(self) -> dict[str, str]:
        """Each app's usage instructions, by app."""
        return {
            record.name: body.text for record, body in await self._bodies(PluginKind.USAGE, Text)
        }

    async def guide(self) -> str:
        """The suite guide's text, or ``""`` when none is registered."""
        bodies = await self._bodies(PluginKind.GUIDE, Text)
        return bodies[0][1].text if bodies else ""

    async def versions(self) -> tuple[str, ...]:
        """The version ref of every plug-in record, sorted (cited in decision bases)."""
        stored = await self._state.list(records.SYSTEM_SPACE, prefix=PLUGINS_PREFIX)
        return tuple(sorted(record.ref for record in self._records(stored)))

    async def thresholds(self) -> dict[str, float]:
        """Per-category surface threshold overrides (``Category.threshold``), by name."""
        return {
            name: category.threshold
            for name, category in (await self.categories()).items()
            if category.threshold is not None
        }

    async def _bodies[M: BaseModel](
        self, kind: PluginKind, model: type[M]
    ) -> list[tuple[PluginRecord, M]]:
        stored = await self._state.list(records.SYSTEM_SPACE, prefix=plugin_prefix(kind))
        parsed: list[tuple[PluginRecord, M]] = []
        for record in self._records(stored):
            if record.kind is not kind:
                logger.warning("Plug-in %r is not a %s; skipped", record.key, kind.value)
                continue
            try:
                parsed.append((record, model.model_validate(record.body)))
            except ValidationError as exc:
                logger.warning("Plug-in %r body does not parse; skipped: %s", record.key, exc)
        return parsed

    @staticmethod
    def _records(stored: Sequence[StateRecord]) -> list[PluginRecord]:
        found: list[PluginRecord] = []
        for item in stored:
            try:
                found.append(PluginRecord.model_validate(item.value))
            except ValidationError as exc:
                logger.warning("Plug-in record %r does not parse; skipped: %s", item.key, exc)
        return found
