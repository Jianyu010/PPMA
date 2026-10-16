"""The suite guide: Markdown read before building the runtime graph and seeded as a plug-in."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class SuiteGuide:
    """The original UTF-8 guide and its provenance path; content is never executable."""

    path: Path
    content: str


def load_guide(path: Path | None = None) -> SuiteGuide | None:
    """Load an explicit Markdown file, falling back to PPMA_SUITE_GUIDE."""
    configured = os.environ.get("PPMA_SUITE_GUIDE") if path is None else str(path)
    if not configured:
        return None
    resolved = Path(configured).expanduser().resolve(strict=True)
    text = resolved.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"suite guide is empty: {resolved}")
    return SuiteGuide(resolved, text)
