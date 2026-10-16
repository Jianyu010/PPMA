"""Surface size: the estimate behind the trim threshold (spec §10)."""

from ppma.core.surface.render import estimate_tokens
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD, measure


def test_measure_sums_both_surfaces_in_estimated_tokens() -> None:
    external, internal = "e" * 401, "i" * 7
    assert measure(external, internal) == estimate_tokens(external) + estimate_tokens(internal)
    assert measure(external, internal) == 101 + 2
    assert measure("", "") == 0


def test_the_default_threshold_is_the_owners_64k_tokens() -> None:
    assert DEFAULT_TRIM_THRESHOLD == 64_000
    assert measure("x" * 4 * 64_000, "") == DEFAULT_TRIM_THRESHOLD
    assert measure("x" * 4 * 64_000 + "x", "") > DEFAULT_TRIM_THRESHOLD
