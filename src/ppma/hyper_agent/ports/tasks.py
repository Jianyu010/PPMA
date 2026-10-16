"""The one registry of the task names the Core and Missions put on an ``AskRequest`` (#333).

Every ``AskRequest.task`` and every routing-table key comes from here, so a name is spelled once
and a misspelt key fails at startup (:func:`check_route_key`) instead of routing silently to the
default agent. This is a port: it imports nothing from ``ppma.core`` or from an adapter, so the
media classes ``agents._media`` can name are restated here and a test pins the two together.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["MEDIA_CLASSES", "Task", "check_route_key"]

MEDIA_CLASSES: frozenset[str] = frozenset({"image", "pdf", "text"})
"""The media classes ``_media.media_class`` can name; a route key may end ``@<class>``."""

DEFAULT_KEY = "default"
"""The routing key a table may use for its fallback agent."""


class Task(StrEnum):
    """Every ask task name: the Ingestor's, the Commander's, converse and a mission."""

    INGEST_GATE = "ingest.gate"  # is an event worth digesting, and which categories it touches
    INGEST_EXTRACT = "ingest.extract"  # what records of the offered categories an event holds
    INGEST_JURISDICTION = "ingest.jurisdiction"  # which verbs the extracted records call for
    INGEST_BATCH_EXTRACT = "ingest.batch_extract"  # extract over a chunk of an imported history
    INGEST_BATCH_JURISDICTION = "ingest.batch_jurisdiction"  # jurisdiction over an import chunk
    INGEST_TRIM = "ingest.trim"  # shrink an oversize surface without losing what matters
    COMMAND_DECIDE = "command.decide"  # what PPMA does next on a wake
    COMMAND_EXIT_CHECK = "command.exit_check"  # does an entry whose ``until`` passed still matter
    CONVERSE_REPLY = "converse.reply"  # answer the user's converse turn
    CONVERSE_TURN = "converse.turn"  # the recorded message a converse turn is; not an ask
    MISSION_RUN = "mission.run"  # one dispatch, run as a single ask with tools and a budget


_TASK_VALUES: frozenset[str] = frozenset(task.value for task in Task)


def check_route_key(key: str) -> None:
    """Raise ``ValueError`` naming ``key`` unless it is a routable ``<task>[@<media>]`` key.

    The task is a known :class:`Task` value, a dotted prefix of one (``"ingest"`` and ``"ingest."``
    both name the ``ingest.*`` tasks) or ``"default"``; the media, when present, must be a class
    ``_media.media_class`` can return.
    """
    task, media_sep, media = key.partition("@")
    if not _is_task_key(task):
        known = ", ".join(sorted(_TASK_VALUES))
        raise ValueError(
            f"unknown ask task or prefix {task!r} in routing key {key!r}; known tasks: {known}"
        )
    if media_sep and media not in MEDIA_CLASSES:
        known = ", ".join(sorted(MEDIA_CLASSES))
        raise ValueError(
            f"unknown media class {media!r} in routing key {key!r}; known media: {known}"
        )


def _is_task_key(task: str) -> bool:
    """Whether ``task`` is a known task, ``"default"`` or a dotted prefix of a known task."""
    if task == DEFAULT_KEY or task in _TASK_VALUES:
        return True
    prefix = task[:-1] if task.endswith(".") else task
    return bool(prefix) and any(value.startswith(f"{prefix}.") for value in _TASK_VALUES)
