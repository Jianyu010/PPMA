"""Content-free native generation speed; one binding's measured counters (ADR-0048)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Any


class LocalPerformance:
    """Old callbacks cannot relabel a sample after the owner changes models."""

    def __init__(self, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._lock = RLock()
        self._generation = 0
        self._key: tuple[str, str, str] | None = None
        self._active = 0
        self._rate: float | None = None
        self._at: datetime | None = None

    def bind(self, key: tuple[str, str, str] | None) -> PerformanceObserver:
        with self._lock:
            self._generation += 1
            self._key, self._active, self._rate, self._at = key, 0, None, None
            return PerformanceObserver(self, self._generation)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            fresh = self._at is not None and self._clock() - self._at <= timedelta(minutes=10)
            rate = self._rate if fresh else None
            return {
                "tokens_per_second": rate,
                "speed_sampled_at": self._at.isoformat() if fresh and self._at else None,
                "speed_source": "ollama_eval" if rate is not None else None,
                "generating": self._active > 0,
            }


class PerformanceObserver:
    """A physical completion's observer, bound to one immutable adapter generation."""

    def __init__(self, owner: LocalPerformance, generation: int) -> None:
        self._owner, self._generation = owner, generation

    def start(self) -> None:
        with self._owner._lock:
            if self._generation == self._owner._generation:
                self._owner._active += 1

    def finish(self, payload: Mapping[str, Any] | None) -> None:
        owner = self._owner
        tokens = payload.get("eval_count") if payload is not None else None
        duration = payload.get("eval_duration") if payload is not None else None
        rate = None
        if (
            isinstance(tokens, int)
            and not isinstance(tokens, bool)
            and tokens > 0
            and isinstance(duration, int)
            and not isinstance(duration, bool)
            and duration > 0
        ):
            with suppress(OverflowError):
                rate = tokens * 1_000_000_000 / duration
        with owner._lock:
            if self._generation != owner._generation:
                return
            owner._active = max(0, owner._active - 1)
            owner._rate = round(rate, 2) if rate is not None and math.isfinite(rate) else None
            owner._at = owner._clock() if owner._rate is not None else None
