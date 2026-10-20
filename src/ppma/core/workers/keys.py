"""Worker keys and their state layout (ADR-0041 points 1 and 3).

A Worker's key is the exact ID of one piece of work: the work URI an app reports (ADR-0039,
``code://github/<owner>/<repo>/issues/<n>``), else ``entry:<id>`` for a goal or commitment entry
a dispatch is bound to. PPMA never guesses one. Live records sit at ``workers/live/<key>`` with
the key percent-encoded (it holds ``/``); the space's delta track at ``workers/track/<n>``, with
the sequence zero-padded so keys sort in track order.
"""

from urllib.parse import quote, unquote

from ppma.core.decisions import Delta
from ppma.core.workers.model import WorkerRecord

WORKERS_PREFIX = "workers/"
LIVE_PREFIX = f"{WORKERS_PREFIX}live/"
TRACK_PREFIX = f"{WORKERS_PREFIX}track/"
ENTRY_SCHEME = "entry:"
_TRACK_DIGITS = 12


def work_key(uri: str) -> str:
    """The key for an app's work URI: an absolute URI (``scheme://…``).

    Printable characters only and no space: no whitespace, control or zero-width character can
    make one piece of work two keys (#921 F6)."""
    scheme, sep, rest = uri.partition("://")
    if not sep or not scheme or not rest or not uri.isprintable() or " " in uri:
        raise ValueError(f"not a work URI: {uri!r}")
    return uri


def entry_key(entry_id: str) -> str:
    """The key for a goal or commitment entry a dispatch is bound to."""
    if not entry_id or not entry_id.isprintable() or " " in entry_id:
        raise ValueError(f"not an entry id: {entry_id!r}")
    return f"{ENTRY_SCHEME}{entry_id}"


def is_work_key(key: str) -> bool:
    """Whether ``key`` is a Worker key of either form."""
    try:
        if key.startswith(ENTRY_SCHEME):
            entry_key(key.removeprefix(ENTRY_SCHEME))
        else:
            work_key(key)
    except ValueError:
        return False
    return True


def worker_record_key(key: str) -> str:
    """``workers/live/<key>``, the key percent-encoded so it is one path segment."""
    if not is_work_key(key):
        raise ValueError(f"not a Worker key: {key!r}")
    return f"{LIVE_PREFIX}{quote(key, safe='')}"


def worker_of(record_key: str) -> str | None:
    """The Worker key a ``workers/live/…`` state key holds, or ``None`` for any other key."""
    if not record_key.startswith(LIVE_PREFIX):
        return None
    key = unquote(record_key.removeprefix(LIVE_PREFIX))
    return key if is_work_key(key) else None


def track_key(sequence: int) -> str:
    """``workers/track/<sequence>``, zero-padded so keys sort in track order."""
    if sequence < 0 or sequence >= 10**_TRACK_DIGITS:
        raise ValueError(f"track sequence out of range: {sequence}")
    return f"{TRACK_PREFIX}{sequence:0{_TRACK_DIGITS}d}"


def track_sequence(record_key: str) -> int | None:
    """The sequence a ``workers/track/…`` state key holds, or ``None`` for any other key."""
    if not record_key.startswith(TRACK_PREFIX):
        return None
    digits = record_key.removeprefix(TRACK_PREFIX)
    if len(digits) != _TRACK_DIGITS or not digits.isascii() or not digits.isdigit():
        return None
    return int(digits)


def worker_delta(record: WorkerRecord) -> Delta:
    """Write a live Worker's record."""
    return Delta(key=worker_record_key(record.key), value=record.model_dump(mode="json"))


def parse_worker(value: object) -> WorkerRecord:
    """A stored Worker record back as its model."""
    return WorkerRecord.model_validate(value)
