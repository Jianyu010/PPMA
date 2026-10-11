"""Kernel items are authoritative records, separate from north memory-view projections."""

from ppma.epistemic.records import view_of


def test_kernel_item_key_does_not_create_an_items_memory_view() -> None:
    assert view_of("memory/items/item1") is None
    assert view_of("memory/about_me/statements/item1") == "about_me"
