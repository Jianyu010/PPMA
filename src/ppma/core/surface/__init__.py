"""The surface: entries, the primitives that change them, verbs, categories, rendering (spec §4-7).

A pure package inside the Epistemic Core: no I/O, no clock, no model, and no import from any
other ``ppma.core`` module or component (enforced by import-linter). It holds what a model ever
sees of memory and the few rules that hold whatever a model answers:

- ``entry``: the stored shape of an entry (frozen Pydantic models).
- ``primitives``: the nine primitives and the memory rules (origin, authority, lifecycle).
- ``verbs``: verbs as data over the primitives, the built-in nine, and ``apply_verb``.
- ``categories``: the ten built-in categories and their rendering for the model.
- ``render``: the external/internal split and the surface blocks (never the evidence).
- ``layout``: the stable, append-only layout of a full surface (base plus changes, #677).
- ``chunking``: packing a batch of events into chunks for batch intake.
- ``size``: the surface size estimate behind the trim threshold.
"""

from ppma.core.surface.categories import BUILTIN_CATEGORIES, Category, by_name, render_categories
from ppma.core.surface.chunking import chunk, render_event
from ppma.core.surface.entry import (
    Claim,
    Entries,
    Entry,
    EventSource,
    Evidence,
    JsonValue,
    Lifecycle,
    Link,
    LinkKind,
    Origin,
    Tier,
    Times,
)
from ppma.core.surface.layout import (
    IDLE_REBASE,
    PRICE_RATIO,
    SEPARATOR,
    SURFACE_EXTERNAL,
    SURFACE_INTERNAL,
    StableSurface,
    SurfaceLayouts,
)
from ppma.core.surface.primitives import (
    Actor,
    InvalidValue,
    NotAuthorized,
    RetiredEntry,
    SurfaceError,
    UnknownEntry,
    add_evidence,
    add_link,
    create_entry,
    derive_origin,
    remove_link,
    retire,
    set_claim,
    set_confidence,
    set_tier,
    set_until,
)
from ppma.core.surface.render import (
    DEFAULT_THRESHOLD,
    OpenWorkItem,
    entry_line,
    estimate_tokens,
    is_bare_hold,
    on_surface,
    render_entry,
    render_surface,
    split,
)
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD, measure
from ppma.core.surface.verbs import (
    BUILTIN_VERBS,
    Applied,
    ArgSpec,
    Dropped,
    Effect,
    ExtractRecord,
    Verb,
    VerbApplication,
    apply_verb,
    render_verbs,
)

__all__ = [
    "BUILTIN_CATEGORIES",
    "BUILTIN_VERBS",
    "DEFAULT_THRESHOLD",
    "DEFAULT_TRIM_THRESHOLD",
    "IDLE_REBASE",
    "PRICE_RATIO",
    "SEPARATOR",
    "SURFACE_EXTERNAL",
    "SURFACE_INTERNAL",
    "Actor",
    "Applied",
    "ArgSpec",
    "Category",
    "Claim",
    "Dropped",
    "Effect",
    "Entries",
    "Entry",
    "EventSource",
    "Evidence",
    "ExtractRecord",
    "InvalidValue",
    "JsonValue",
    "Lifecycle",
    "Link",
    "LinkKind",
    "NotAuthorized",
    "OpenWorkItem",
    "Origin",
    "RetiredEntry",
    "StableSurface",
    "SurfaceError",
    "SurfaceLayouts",
    "Tier",
    "Times",
    "UnknownEntry",
    "Verb",
    "VerbApplication",
    "add_evidence",
    "add_link",
    "apply_verb",
    "by_name",
    "chunk",
    "create_entry",
    "derive_origin",
    "entry_line",
    "estimate_tokens",
    "is_bare_hold",
    "measure",
    "on_surface",
    "remove_link",
    "render_categories",
    "render_entry",
    "render_event",
    "render_surface",
    "render_verbs",
    "retire",
    "set_claim",
    "set_confidence",
    "set_tier",
    "set_until",
    "split",
]
