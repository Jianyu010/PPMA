"""#773 D05: what a local model's worst case costs, priced instead of read off a file size.

Offline and pure: every number here comes from a shape the test writes or from the catalog's own
entries, so no machine's memory decides what these assert.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ppma.hyper_agent.adapters.local.catalog import CATALOG
from ppma.hyper_agent.adapters.local.peak import estimate_peak, memory_requirement
from ppma.hyper_agent.ports.local_install import Candidate
from ppma.hyper_agent.ports.local_peak import (
    PEAK_VERSION,
    SLOT_SCRATCH_BYTES,
    TRIAL_CONTEXT_TOKENS,
    TRIAL_SLOTS,
    KvShape,
)

GIB = 1024**3


def _candidate(catalog_id: str) -> Candidate:
    return next(candidate for candidate in CATALOG if candidate.catalog_id == catalog_id)


def test_one_token_of_context_costs_what_the_geometry_says() -> None:
    """28 layers of 8 heads over 128 keys and 128 values is 112 KiB; 36 layers is 144 KiB."""
    llama = _candidate("llama32-3b")
    qwen = _candidate("qwen3-4b")
    assert llama.kv is not None
    assert qwen.kv is not None
    assert llama.kv.bytes_per_token() == 114_688
    assert qwen.kv.bytes_per_token() == 147_456
    assert llama.kv.source
    assert qwen.kv.source


def test_the_four_parts_add_up_to_the_total_it_reports() -> None:
    """A total that is not the sum of its parts is a number nobody can check."""
    for candidate in CATALOG:
        estimate = estimate_peak(candidate)
        assert estimate is not None, candidate.catalog_id
        assert estimate.total_bytes == (
            estimate.weights_bytes
            + estimate.kv_bytes
            + estimate.runtime_bytes
            + estimate.slot_bytes
        ), candidate.catalog_id
        assert estimate.weights_bytes == candidate.download_bytes
        assert estimate.context_tokens == TRIAL_CONTEXT_TOKENS
        assert estimate.slots == TRIAL_SLOTS


def test_the_window_decides_the_cache_while_the_file_size_stays_put() -> None:
    """D05's case: the weights are 1.9 GB and the advertised window needs 14 GB of cache.

    ``llama3.2:3b`` is a 1.9 GB file that advertises 131072 tokens. At the window PPMA starts it
    with, the cache is under a gigabyte; at the window its card advertises, the cache alone is more
    than this class of machine has. The file size cannot tell those two apart.
    """
    llama = _candidate("llama32-3b")
    narrow = estimate_peak(llama, context_tokens=8192)
    wide = estimate_peak(llama, context_tokens=131_072)
    assert narrow is not None
    assert wide is not None
    assert narrow.weights_bytes == wide.weights_bytes == llama.download_bytes
    assert narrow.kv_bytes == 114_688 * 8192
    assert wide.kv_bytes == 114_688 * 131_072
    assert wide.kv_bytes == 14 * GIB, "the advertised window needs 14 GB of cache on its own"
    assert narrow.total_bytes < 4 * GIB < wide.total_bytes


def test_a_second_slot_pays_for_its_cache_and_its_buffers() -> None:
    """Concurrency is a term, not an assumption: two slots cost two caches and two buffers."""
    candidate = _candidate("qwen3-8b")
    one = estimate_peak(candidate, slots=1)
    two = estimate_peak(candidate, slots=2)
    assert one is not None
    assert two is not None
    assert two.kv_bytes == one.kv_bytes * 2
    assert two.slot_bytes == one.slot_bytes + SLOT_SCRATCH_BYTES
    assert two.total_bytes > one.total_bytes


def test_the_requirement_is_never_below_the_publishers_figure() -> None:
    """Arithmetic may raise what a model needs and never lower it: 3.5 GB does not beat 4 GB.

    The publisher's guidance is a claim at a window it does not name, so an estimate that comes out
    smaller is not evidence the publisher was cautious — it is evidence this build prices fewer
    things than the publisher did.
    """
    llama = _candidate("llama32-3b")
    estimate = estimate_peak(llama)
    assert estimate is not None
    assert estimate.total_bytes < llama.memory_bytes
    assert memory_requirement(llama) == llama.memory_bytes


def test_a_peak_larger_than_the_publisher_beats_it() -> None:
    """The other way round: 14 GiB of cache is the requirement, whatever a card says."""
    llama = _candidate("llama32-3b")
    estimate = estimate_peak(llama, context_tokens=131_072)
    assert estimate is not None
    assert estimate.total_bytes > llama.memory_bytes
    assert memory_requirement(llama, context_tokens=131_072) == estimate.total_bytes


def test_an_unknown_geometry_is_not_guessed_at() -> None:
    """No shape means no estimate, and the publisher's figure answers alone (the media rule)."""
    unknown = _candidate("qwen3-4b").model_copy(update={"kv": None})
    assert estimate_peak(unknown) is None
    assert memory_requirement(unknown) == unknown.memory_bytes


def test_the_estimate_names_the_formula_and_constants_that_produced_it() -> None:
    """A later build has to be able to tell which constants priced a number it reads back."""
    estimate = estimate_peak(_candidate("qwen3-4b"))
    assert estimate is not None
    assert estimate.version == PEAK_VERSION == "peak@1"
    assert estimate.runtime_bytes > 0
    assert estimate.slot_bytes > 0


def test_a_shape_with_no_layers_is_refused_rather_than_priced_at_zero() -> None:
    """A zero-layer model is a typo, not a free model: the model refuses to carry one."""
    with pytest.raises(ValidationError, match="layers"):
        KvShape(layers=0, kv_heads=8, key_length=128, value_length=128, source="nowhere")
