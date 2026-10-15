"""Keys, refs, the bumped record and the skeleton node of ``ppma.core.plugins.records``."""

from datetime import timedelta

import pytest

from ppma.core.plugins.records import (
    PluginKind,
    PluginRecord,
    bumped,
    namespace_of,
    node_value,
    plugin_key,
    plugin_node_key,
    plugin_prefix,
    plugin_trigger,
    plugin_version_ref,
)
from tests.core.plugins.helpers import APP, MEAL_BODY, NOW, USAGE_BODY


@pytest.mark.parametrize(
    ("kind", "name", "key"),
    [
        (PluginKind.CATEGORY, "health.meal", "plugins/categories/health.meal"),
        (PluginKind.VERB, "health.log_meal", "plugins/verbs/health.log_meal"),
        (PluginKind.USAGE, "health", "plugins/usage/health"),
        (PluginKind.GUIDE, "guide", "plugins/guide"),
    ],
)
def test_keys_follow_the_plan_layout(kind: PluginKind, name: str, key: str) -> None:
    assert plugin_key(kind, name) == key
    assert key.startswith(plugin_prefix(kind))


def test_refs_and_node_keys() -> None:
    ref = plugin_version_ref(PluginKind.VERB, "health.log_meal", 3)
    assert ref == "plugin:verb/health.log_meal@3"
    assert plugin_node_key(ref) == "skeleton/nodes/plugin:verb/health.log_meal@3"
    assert plugin_trigger(PluginKind.CATEGORY, "health.meal") == "plugin:category/health.meal"


def test_namespace_is_the_app_except_for_the_guide() -> None:
    assert namespace_of(PluginKind.CATEGORY, "health.meal", APP) == APP
    assert namespace_of(PluginKind.VERB, "health.log_meal", APP) == APP
    assert namespace_of(PluginKind.USAGE, APP, APP) == APP
    assert namespace_of(PluginKind.GUIDE, "guide", "config") is None


def test_bumped_starts_at_one_and_appends_history() -> None:
    first = bumped(
        None,
        kind=PluginKind.CATEGORY,
        name="health.meal",
        body=MEAL_BODY,
        registered_by=APP,
        at=NOW,
    )
    assert (first.version, first.namespace, first.registered_by) == (1, APP, APP)
    assert [(h.version, h.at) for h in first.history] == [(1, NOW)]
    assert first.key == "plugins/categories/health.meal"
    assert first.ref == "plugin:category/health.meal@1"

    later = NOW + timedelta(days=1)
    second = bumped(
        first,
        kind=PluginKind.CATEGORY,
        name="health.meal",
        body=MEAL_BODY,
        registered_by=APP,
        at=later,
    )
    assert second.version == 2
    assert [(h.version, h.at) for h in second.history] == [(1, NOW), (2, later)]
    assert second.ref == "plugin:category/health.meal@2"


def test_record_round_trips_as_json() -> None:
    record = bumped(
        None, kind=PluginKind.USAGE, name=APP, body=USAGE_BODY, registered_by=APP, at=NOW
    )
    assert PluginRecord.model_validate(record.model_dump(mode="json")) == record


def test_node_value_has_the_shape_m4_stores() -> None:
    record = bumped(
        None,
        kind=PluginKind.CATEGORY,
        name="health.meal",
        body=MEAL_BODY,
        registered_by=APP,
        at=NOW,
    )
    assert node_value(record, at=NOW) == {
        "node_id": "plugin:category/health.meal@1",
        "kind": "plugin_version",
        "summary": "category health.meal v1 registered by health",
        "at": NOW.isoformat(),
        "links": [],
        "refs": {
            "kind": "category",
            "name": "health.meal",
            "version": "1",
            "registered_by": "health",
        },
    }
