"""Scoped, task-local call observations; no global accounting state or reasoning text."""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Any

from ppma.hyper_agent.ports.types import Usage


@dataclass(frozen=True, slots=True)
class ModelCall:
    """One physical request, including failed attempts; replay may summarize recorded calls."""

    task: str
    usage: Usage
    model: str | None = None
    request_id: str | None = None
    status: str = "ok"
    replay: bool = False

    def render(self) -> dict[str, Any]:
        return asdict(self)


_observers: ContextVar[tuple[Callable[[ModelCall], None], ...]] = ContextVar(
    "model_call_observers", default=()
)


@contextmanager
def observe_calls(observer: Callable[[ModelCall], None]) -> Iterator[None]:
    """Observe this task and its children; nested observers preserve their parent's scope."""
    token = _observers.set((*_observers.get(), observer))
    try:
        yield
    finally:
        _observers.reset(token)


def report_call(call: ModelCall) -> None:
    """Diagnostics must never turn a successful provider answer into a failed trigger."""
    for observer in _observers.get():
        try:
            observer(call)
        except Exception:
            logging.getLogger(__name__).exception("model call observer failed")
