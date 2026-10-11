"""On-screen wording for the health-suite fixtures: human times and numbers, never raw data."""

from datetime import datetime

DASH = chr(0x2013)  # en dash
TIMES = chr(0xD7)  # multiplication sign


def slot(start: datetime, end: datetime) -> str:
    """``Sat 14:00`` to ``17:00`` joined by an en dash."""
    return f"{start:%a %H:%M}{DASH}{end:%H:%M}"
