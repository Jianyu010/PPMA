"""Committed-state observations for the Missions in-suite cadence adapter."""

import json
import os
from pathlib import Path
from typing import Any


def observe(**facts: Any) -> None:
    """Export actual assertions' inputs only when the cadence runner requests evidence."""
    destination = os.environ.get("PPMA_MISSIONS_OBSERVATION")
    if destination:
        Path(destination).write_text(json.dumps(facts, sort_keys=True) + "\n", encoding="utf-8")
