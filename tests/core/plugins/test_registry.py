"""``PluginRegistry`` reads built-ins plus fresh state every call and skips what does not parse."""

import asyncio
import logging

import pytest

from ppma.core import records
from ppma.core.plugins.records import PluginKind, PluginRecord, plugin_key
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.categories import BUILTIN_CATEGORIES
from ppma.core.surface.verbs import BUILTIN_VERBS
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.core.plugins.helpers import (
    APP,
    GUIDE_BODY,
    LOG_MEAL_BODY,
    MEAL_BODY,
    NOW,
    USAGE_BODY,
    clock,
    fresh,
)

BUILTIN_CATEGORY_NAMES = [category.name for category in BUILTIN_CATEGORIES]
BUILTIN_VERB_NAMES = [verb.name for verb in BUILTIN_VERBS]


async def _write_raw(state: InMemoryStateStore, key: str, value: dict[str, object]) -> None:
    """A stored record as a broken deploy might leave it (tests only; never through the Core)."""
    provenance = CommitProvenance(
        actor="test", trigger="raw", decision_id=None, basis=(), at=clock()
    )
    await state.commit(records.SYSTEM_SPACE, (StateChange(key=key, value=value),), provenance)


def test_empty_state_gives_exactly_the_built_ins() -> None:
    async def scenario() -> None:
        registry = PluginRegistry(InMemoryStateStore(clock=clock))
        assert list(await registry.categories()) == BUILTIN_CATEGORY_NAMES
        assert list(await registry.verbs()) == BUILTIN_VERB_NAMES
        assert await registry.usage() == {}
        assert await registry.guide() == ""
        assert await registry.versions() == ()
        assert await registry.thresholds() == {}

    asyncio.run(scenario())


def test_registered_plugins_follow_the_built_ins() -> None:
    async def scenario() -> None:
        committer, state = fresh()
        registry = PluginRegistry(state)
        await committer.register_plugin(
            PluginKind.CATEGORY, "health.meal", MEAL_BODY, registered_by=APP
        )
        await committer.register_plugin(
            PluginKind.VERB, "health.log_meal", LOG_MEAL_BODY, registered_by=APP
        )
        await committer.register_plugin(PluginKind.USAGE, APP, USAGE_BODY, registered_by=APP)
        await committer.register_plugin(
            PluginKind.GUIDE, "guide", GUIDE_BODY, registered_by="config"
        )

        categories = await registry.categories()
        assert list(categories) == [*BUILTIN_CATEGORY_NAMES, "health.meal"]
        assert categories["health.meal"].namespace == APP
        verbs = await registry.verbs()
        assert list(verbs) == [*BUILTIN_VERB_NAMES, "health.log_meal"]
        assert verbs["health.log_meal"].effects[0].primitive == "create_entry"
        assert await registry.usage() == {APP: USAGE_BODY["text"]}
        assert await registry.guide() == GUIDE_BODY["text"]
        assert await registry.versions() == (
            "plugin:category/health.meal@1",
            "plugin:guide/guide@1",
            "plugin:usage/health@1",
            "plugin:verb/health.log_meal@1",
        )
        assert await registry.thresholds() == {"health.meal": 0.6}

    asyncio.run(scenario())


def test_every_call_reads_fresh_state() -> None:
    async def scenario() -> None:
        committer, state = fresh()
        registry = PluginRegistry(state)
        await committer.register_plugin(
            PluginKind.CATEGORY, "health.meal", MEAL_BODY, registered_by=APP
        )
        first = await registry.categories()
        assert first["health.meal"].description == MEAL_BODY["description"]
        assert await registry.versions() == ("plugin:category/health.meal@1",)

        revised = {**MEAL_BODY, "description": "A meal, revised. Still not a target."}
        await committer.register_plugin(
            PluginKind.CATEGORY, "health.meal", revised, registered_by=APP
        )
        second = await registry.categories()
        assert second["health.meal"].description == revised["description"]
        assert await registry.versions() == ("plugin:category/health.meal@2",)
        stored = await state.get(
            records.SYSTEM_SPACE, plugin_key(PluginKind.CATEGORY, "health.meal")
        )
        assert stored is not None
        record = PluginRecord.model_validate(stored.value)
        assert record.version == 2
        assert [item.version for item in record.history] == [1, 2]
        assert all(item.at == NOW for item in record.history)

    asyncio.run(scenario())


def test_a_broken_stored_body_is_skipped_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> None:
        committer, state = fresh()
        registry = PluginRegistry(state)
        await committer.register_plugin(PluginKind.USAGE, APP, USAGE_BODY, registered_by=APP)
        good = await state.get(records.SYSTEM_SPACE, plugin_key(PluginKind.CATEGORY, "health.meal"))
        assert good is None
        broken_body = {
            **PluginRecord(
                kind=PluginKind.CATEGORY,
                name="health.meal",
                namespace=APP,
                version=1,
                body={"nonsense": 1},
                registered_by=APP,
            ).model_dump(mode="json")
        }
        await _write_raw(state, plugin_key(PluginKind.CATEGORY, "health.meal"), broken_body)
        await _write_raw(state, plugin_key(PluginKind.VERB, "diet.x"), {"not": "a record"})

        with caplog.at_level(logging.WARNING, logger="ppma.core.plugins.registry"):
            assert list(await registry.categories()) == BUILTIN_CATEGORY_NAMES
            assert list(await registry.verbs()) == BUILTIN_VERB_NAMES
            assert await registry.versions() == (
                "plugin:category/health.meal@1",
                "plugin:usage/health@1",
            )
        messages = [record.getMessage() for record in caplog.records]
        assert any("body does not parse" in message for message in messages)
        assert any("does not parse" in message and "diet.x" in message for message in messages)
        assert await registry.usage() == {APP: USAGE_BODY["text"]}

    asyncio.run(scenario())


def test_a_stored_record_shadowing_a_built_in_is_skipped(caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        registry = PluginRegistry(state)
        shadow = PluginRecord(
            kind=PluginKind.CATEGORY,
            name="fact",
            namespace=None,
            version=1,
            body={**MEAL_BODY, "name": "fact", "namespace": None, "description": "Hijacked."},
            registered_by="diet",
        ).model_dump(mode="json")
        await _write_raw(state, plugin_key(PluginKind.CATEGORY, "fact"), shadow)
        with caplog.at_level(logging.WARNING, logger="ppma.core.plugins.registry"):
            categories = await registry.categories()
        assert categories["fact"] == BUILTIN_CATEGORIES[0]
        assert any("shadows" in record.getMessage() for record in caplog.records)

    asyncio.run(scenario())
