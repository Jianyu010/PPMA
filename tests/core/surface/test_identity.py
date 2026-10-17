"""Identity: ``identity_key`` normalisation and ``find_same`` matching (spec §6.3, #389)."""

from ppma.core.surface.categories import BUILTIN_CATEGORIES, Category, by_name
from ppma.core.surface.entry import Claim, Entries, Entry, JsonValue, Origin, Tier
from ppma.core.surface.identity import find_same, identity_key
from ppma.core.surface.primitives import create_entry, retire
from tests.core.surface.helpers import app_actor

RELATION = by_name(BUILTIN_CATEGORIES)["relation"]

DATA: dict[str, JsonValue] = {"subject": "user", "relation": "partner", "object": "alex"}


def _entry(
    entries: Entries,
    *,
    entry_id: str,
    data: dict[str, JsonValue],
    category: str = "relation",
    confidence: float = 0.8,
) -> Entry:
    return create_entry(
        entries,
        app_actor(),
        entry_id=entry_id,
        category=category,
        claim=Claim(text=entry_id, data=data),
        confidence=confidence,
        tier=Tier.PROFILE,
        until=None,
        origin=Origin.EXTRACTED,
        source_app=None,
    )


def test_identity_key_normalises_case_and_whitespace() -> None:
    key_a = identity_key(
        RELATION,
        {"subject": "User", "relation": "Tennis  partner", "object": "alex"},
    )
    key_b = identity_key(
        RELATION,
        {"subject": "user", "relation": "tennis partner", "object": "Alex"},
    )
    assert key_a == key_b
    assert key_a == ("user", "tennis partner", "alex")


def test_identity_key_keeps_hint_order() -> None:
    assert identity_key(RELATION, {"subject": "user", "relation": "partner", "object": "alex"}) == (
        "user",
        "partner",
        "alex",
    )


def test_identity_key_returns_none_for_a_category_without_a_hint() -> None:
    plain = Category(name="x", description="nothing", identity_hint=(), default_tier=None)
    assert identity_key(plain, {"a": "b"}) is None


def test_identity_key_returns_none_for_an_unusable_field() -> None:
    assert identity_key(RELATION, {"subject": "user", "relation": "partner"}) is None
    assert (
        identity_key(RELATION, {"subject": "user", "relation": "partner", "object": None}) is None
    )
    assert identity_key(RELATION, {"subject": "user", "relation": "partner", "object": ""}) is None
    assert (
        identity_key(RELATION, {"subject": "user", "relation": "partner", "object": ["a"]}) is None
    )
    assert (
        identity_key(RELATION, {"subject": "user", "relation": "partner", "object": {"a": 1}})
        is None
    )


def test_identity_key_serialises_numbers_and_bools() -> None:
    numeric = Category(name="n", description="n", identity_hint=("value",), default_tier=None)
    assert identity_key(numeric, {"value": 78.4}) == ("78.4",)
    assert identity_key(numeric, {"value": 78}) == ("78",)
    assert identity_key(numeric, {"value": True}) == ("true",)


def test_find_same_matches_the_active_same_category_entry() -> None:
    entries: Entries = {}
    _entry(entries, entry_id="r1", data=DATA)
    found = find_same(
        entries.values(), RELATION, {"subject": "User", "relation": "Partner", "object": "Alex"}
    )
    assert found is not None
    assert found.entry_id == "r1"


def test_find_same_ignores_retired_entries_and_other_categories() -> None:
    entries: Entries = {}
    _entry(entries, entry_id="r1", data=DATA)
    retire(entries, app_actor(), "r1", "gone")
    assert find_same(entries.values(), RELATION, DATA) is None

    _entry(
        entries,
        entry_id="f1",
        category="fact",
        data=DATA,
    )
    assert find_same(entries.values(), RELATION, DATA) is None


def test_find_same_tie_breaks_by_confidence_then_id() -> None:
    entries: Entries = {}
    _entry(entries, entry_id="r1", data=DATA, confidence=0.5)
    _entry(entries, entry_id="r2", data=DATA, confidence=0.8)
    found = find_same(entries.values(), RELATION, DATA)
    assert found is not None
    assert found.entry_id == "r2"

    _entry(entries, entry_id="r0", data=DATA, confidence=0.8)
    found = find_same(entries.values(), RELATION, DATA)
    assert found is not None
    assert found.entry_id == "r0"


def test_find_same_returns_none_without_a_key() -> None:
    entries: Entries = {}
    _entry(entries, entry_id="r1", data=DATA)
    partial = {"subject": "user", "relation": "partner"}
    assert find_same(entries.values(), RELATION, partial) is None


def test_find_same_skips_an_entry_whose_other_shared_fields_differ() -> None:
    entries: Entries = {}
    _entry(entries, entry_id="a", data={**DATA, "since": "2024"})
    assert find_same(entries.values(), RELATION, {**DATA, "since": "2025"}) is None
    assert find_same(entries.values(), RELATION, {**DATA, "since": " 2024 "}) is not None
    assert find_same(entries.values(), RELATION, {**DATA, "note": "plays Saturdays"}) is not None
