"""Surface size: the estimate behind the trim threshold (spec §10, plan §12 deviation 4).

Every gate, jurisdiction and Commander call carries the whole surface, so its size bounds the
cost of every call. The Core measures the rendered surfaces after each commit and records
``ppma.surface_oversize`` above the threshold; the trimming pass is the Ingestor's.
"""

from ppma.core.surface.render import estimate_tokens

DEFAULT_TRIM_THRESHOLD = 64_000
"""Tokens of rendered surface above which a trimming pass runs (owner decision, spec §10)."""


def measure(rendered_external: str, rendered_internal: str) -> int:
    """The size of both rendered surfaces, in estimated tokens."""
    return estimate_tokens(rendered_external) + estimate_tokens(rendered_internal)
