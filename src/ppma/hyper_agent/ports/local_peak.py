"""What a local model's worst case costs, in the terms the handoff asks for (#773 D05, D04).

The figure is built from four parts and never from a file size alone::

    peak = weights + KV(context, slots) + runtime/scratch + one slot's scratch

``weights`` is the model file itself and is the one place a download size is the right number:
those bytes are read into memory at the quant that was pinned. A file size is *not* a memory
requirement by itself, and the other three terms are what it cannot stand for: §8.3 says a model
file's size is not a memory requirement, and this is the module that keeps the two apart.

``KV`` is the cache every token of context costs, and it grows with the window *this build chose*
rather than with the window a publisher advertises: ``llama3.2:3b`` needs 112 KiB for one token,
which is 0.9 GiB at the 8192 PPMA starts a model with and 14 GiB at the 131072 its card advertises.
A small file with a large window is therefore not a small footprint, which is exactly the state D05
names and the reason a flat "the publisher suggests N GB" cannot answer it.

``runtime/scratch`` and one slot's scratch are engineering reserves: versionable constants, not
measurements, and ``version`` travels with every estimate so a later build can tell which constants
produced a number. A real peak still needs a pressure test on the machine; this module only refuses
to *understate* one, and it leaves the publisher's own guidance in place as a floor rather than
replacing it with arithmetic of its own.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

PEAK_VERSION = "peak@1"
"""The formula and constants that produced an estimate: bump it when either changes."""

TRIAL_CONTEXT_TOKENS = 8192
"""The window a trial is estimated at: the conservative one an install starts a runtime with."""

TRIAL_SLOTS = 1
"""The concurrency a trial is estimated at.

PPMA sets no parallel-slot variable and reads none, so one slot is what it may assume and no more.
A runtime the owner already runs may serve several requests at once, and each slot carries its own
cache: the estimate is then a floor for that daemon, not a measurement of it (§8.3, D05).
"""

RUNTIME_SCRATCH_BYTES = 512 * 1024**2
"""Half a gigabyte for the runtime's own graph, allocator and tokenizer overhead."""

SLOT_SCRATCH_BYTES = 256 * 1024**2
"""A quarter gigabyte of compute buffers per concurrent slot, on top of that slot's cache."""


class KvShape(BaseModel):
    """The attention geometry that decides what one token of context costs (D05).

    These are facts about the weights, not measurements of this machine: they come from the model's
    own metadata, and ``source`` says which metadata so a reader can re-check the arithmetic rather
    than trust it. A shape this build does not know is ``None`` on the catalog entry, which keeps
    the publisher's guidance in charge instead of inventing a geometry.
    """

    layers: int = Field(gt=0)
    """How many attention layers keep a cache, i.e. the model's block count."""
    kv_heads: int = Field(gt=0)
    """Key/value heads, which is fewer than the query heads on every model here (grouped-query)."""
    key_length: int = Field(gt=0)
    """Elements per key vector, per head."""
    value_length: int = Field(gt=0)
    """Elements per value vector, per head."""
    bytes_per_element: int = Field(default=2, gt=0)
    """Two bytes is f16, which is what these runtimes keep a KV cache in by default."""
    source: str = Field(min_length=1)
    """Where the geometry was read, e.g. a model's own GGUF metadata or a published config file."""

    def bytes_per_token(self) -> int:
        """What one token of context costs across every layer, keys and values together."""
        values = self.kv_heads * (self.key_length + self.value_length) * self.bytes_per_element
        return self.layers * values


class PeakEstimate(BaseModel):
    """One candidate's worst case at one window and one concurrency, part by part (D05).

    The parts are kept apart rather than summed away, because a refusal has to be able to say which
    term was the problem: "1.9 GB of weights at a window that needs 14 GB of cache" is an answer an
    owner can act on, and a single total is not. ``total_bytes`` is the sum and is carried for
    readers that only want the number (§8.3).
    """

    version: str = PEAK_VERSION
    context_tokens: int = Field(gt=0)
    slots: int = Field(gt=0)
    weights_bytes: int = Field(ge=0)
    """The pinned file: the weights at the quant that was reviewed."""
    kv_bytes: int = Field(ge=0)
    """Cache for ``context_tokens`` on every slot together."""
    runtime_bytes: int = Field(ge=0)
    """The one-off runtime and allocator overhead."""
    slot_bytes: int = Field(ge=0)
    """Compute buffers for ``slots`` slots, on top of their cache."""
    total_bytes: int = Field(ge=0)
    """What the four parts add up to; a test asserts the sum rather than trusting the field."""
