"""Deterministic ULIDs for the simulated suite.

The contract's :func:`ppma_contracts.ids.new_ulid` fills a ULID's 80-bit tail with
``secrets.randbits(80)``. In this suite every app is part of a simulated world, and the demo's §9
check plays one take twice and diffs PPMA's ledger: two takes must mint the same ids, so a random
tail cannot be used. :class:`IdSource` replaces it with a deterministic one.

A ULID is a 48-bit millisecond timestamp followed by 80 tail bits. ``IdSource`` keeps the
timestamp (so ids still sort by sim time) and derives the tail from ``(app, counter)``::

    [ 48-bit clock ms ][ 32-bit app fingerprint ][ 48-bit counter ]

The app fingerprint is the first 32 bits of ``SHA-256(app)``, so two apps can never mint the same
id even if their counters happen to align. The counter is a per-process monotonic integer, so ids
minted in the same millisecond still differ and sort by mint order.

Improving determinism means accepting a trade-off, documented here so the next reader does not
rediscover it:

- **The counter is per-process.** An app restarted mid-take would restart its counter and could
  mint a duplicate id (same sim timestamp, same counter). The suite guards against this by
  persisting the counter in the runtime store and seeding a new process from it (see
  :meth:`ppma_bridge.sdk.store.Store.id_counter`); a fresh store seeds at zero, so two fresh
  runtimes fed the same world action at the same clock still mint identical ids. A hard crash that
  never commits its counter is the one hole left: the demo clock only moves forward (ARCHITECTURE.md
  §6), so a later mint's timestamp still differs, and a mid-take crash is recovered with
  ``make demo-reset`` / ``make demo-fresh`` anyway.
- **Ids are only spatially unique here.** The counter makes ids unique and sortable *within one app
  on one timeline*; it does not provide the collision resistance the contract's random tail would.
  That is fine everywhere in this suite because it is a simulated world, not a set of
  internet-facing producers (this is the "harmless everywhere" note the task asks for).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
"""Crockford base32 (no I, L, O, U); identical to ``ppma_contracts.ids``."""

_APP_BITS = 32
_COUNTER_BITS = 48
_COUNTER_MASK = (1 << _COUNTER_BITS) - 1
"""A ULID carries 80 tail bits: 32 for the app fingerprint, 48 for the counter."""


def _encode(value: int, length: int) -> str:
    encoded: list[str] = []
    for _ in range(length):
        encoded.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    encoded.reverse()
    return "".join(encoded)


def _fingerprint(app: str) -> int:
    """The first ``_APP_BITS`` of ``SHA-256(app)``, stable across processes and runs."""
    digest = hashlib.sha256(app.encode("utf-8")).digest()
    return int.from_bytes(digest[: _APP_BITS // 8], "big")


def _timestamp_ms(now: datetime) -> int:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime (UTC)")
    return int(now.timestamp() * 1000)


class IdSource:
    """A deterministic, per-app ULID source: clock-ms timestamp plus an ``(app, counter)`` tail.

    ``app`` names the minting app (it only feeds the tail fingerprint; it is not validated against
    any registry — the runtime passes its manifest's app id). ``start`` seeds the counter, normally
    from the store's persisted value so a restarted app continues above the ids it already minted.
    """

    def __init__(self, app: str, *, start: int = 0) -> None:
        self._app = app
        self._fingerprint = _fingerprint(app)
        self._counter = start

    @property
    def counter(self) -> int:
        """The counter value the next mint will use (0-based from ``start``)."""
        return self._counter

    def new_id(self, now: datetime | None = None) -> str:
        """Mint the next ULID and advance the counter.

        ``now`` defaults to the current time; callers that run on the app clock (the demo) pass
        their clock's ``now`` so the timestamp follows the sim timeline rather than the wall clock.
        Raises ``ValueError`` for a naive ``now`` and ``RuntimeError`` once the 48-bit counter is
        exhausted (never in practice).
        """
        if now is None:
            now = datetime.now(UTC)
        timestamp_ms = _timestamp_ms(now)
        counter = self._counter
        if counter > _COUNTER_MASK:
            raise RuntimeError(f"{self._app!r} exhausted its 48-bit id counter")
        tail = (self._fingerprint << _COUNTER_BITS) | counter
        self._counter += 1
        return _encode((timestamp_ms << 80) | tail, 26)
