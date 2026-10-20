"""Surface size: the estimate behind the trim trigger and the resistance levels (spec §10, #953).

Every gate, jurisdiction and Commander call carries the whole surface, so its size bounds the
cost of every call. Size never meets a wall (owner, #953): the surface may grow as far as the
model judges it needs. It meets two soft forces instead.

- **Trim trigger.** The Core measures the rendered surfaces after each commit and records
  ``ppma.surface_oversize`` above the *trigger*: the base threshold, or, once a trim has run, the
  size that trim left plus ``TRIM_HEADROOM``, whichever is larger. A trim compresses as much as it
  can and names no target; the trigger then moves, so a surface made mostly of lasting entries is
  not trimmed again on every commit, only after it has grown by the headroom again.
- **Resistance.** Jurisdiction is told, more firmly at each of ``RESISTANCE_STICKS`` (shares of
  the base threshold), to update what PPMA holds rather than add to it. Above the last stick the
  wording stays the same however large the surface grows; adding is never refused.
"""

import math

from ppma.core.surface.render import estimate_tokens

DEFAULT_TRIM_THRESHOLD = 64_000
"""The base threshold, in tokens of rendered surface (owner decision, spec §10): the first size
at which a trimming pass runs, and the unit of the resistance sticks."""

TRIM_HEADROOM = 0.25
"""How much a surface must grow past what the last trim left before the next one runs."""

RESISTANCE_STICKS = (0.5, 1.0)
"""The shares of the base threshold at which jurisdiction's resistance to new entries steps up."""

SIZE_KEY = "surface/size"
"""The state key holding the last trim's result: ``{"after": tokens, "trigger": tokens}``."""


def measure(rendered_external: str, rendered_internal: str) -> int:
    """The size of both rendered surfaces, in estimated tokens."""
    return estimate_tokens(rendered_external) + estimate_tokens(rendered_internal)


def next_trigger(after: int, base: int) -> int:
    """The size above which the next trim runs, once a trim left the surface at ``after``."""
    return max(base, math.ceil(after * (1 + TRIM_HEADROOM)))


def resistance_level(size: int, base: int) -> int:
    """How many resistance sticks ``size`` has passed: 0 (adding is free) up to the last."""
    return sum(1 for stick in RESISTANCE_STICKS if size >= stick * base)
