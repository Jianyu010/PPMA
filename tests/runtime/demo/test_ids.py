"""Demo ids: deterministic per take, distinct across in-process takes (PPMA#54)."""

from datetime import UTC, datetime

from ppma.runtime.demo.ids import SequentialIds

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)


def _take(generation: int | None) -> list[str]:
    if generation is None:
        ids = SequentialIds(lambda: NOW)
    else:
        ids = SequentialIds(lambda: NOW, generation=generation)
    return [ids() for _ in range(5)]


def test_generation_zero_is_the_fresh_process_sequence() -> None:
    assert _take(0) == _take(None)
    # Pinned: generation 0 keeps the ids every earlier fresh-process take recorded.
    assert _take(0)[:2] == ["01M4SXHAR00000000000000001", "01M4SXHAR00000000000000002"]
    assert _take(0) == _take(0)


def test_later_generations_never_reuse_an_earlier_takes_ids() -> None:
    seen = [set(_take(generation)) for generation in range(3)]
    assert not seen[0] & seen[1]
    assert not seen[0] & seen[2]
    assert not seen[1] & seen[2]


def test_ids_stay_valid_increasing_ulids() -> None:
    for generation in (0, 1, 7):
        take = _take(generation)
        assert take == sorted(take)
        assert all(len(value) == 26 for value in take)
