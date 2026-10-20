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


class Task(StrEnum):
    """Every ask task name: the Ingestor's, the Commander's, converse and a mission."""

    INGEST_GATE = "ingest.gate"  # is an event worth digesting, and which categories it touches
    INGEST_EXTRACT = "ingest.extract"  # what records of the offered categories an event holds
    INGEST_JURISDICTION = "ingest.jurisdiction"  # which verbs the extracted records call for
    # extract and jurisdiction in one ask, for a user's own event (#858)
    INGEST_INTAKE = "ingest.intake"
    INGEST_BATCH_EXTRACT = "ingest.batch_extract"  # extract over a chunk of an imported history
    INGEST_BATCH_JURISDICTION = "ingest.batch_jurisdiction"  # jurisdiction over an import chunk
    # one jurisdiction over a burst of app events that arrived together (#859)
    INGEST_BURST_JURISDICTION = "ingest.burst_jurisdiction"
    INGEST_TRIM = "ingest.trim"  # shrink an oversize surface without losing what matters
    COMMAND_DECIDE = "command.decide"  # what PPMA does next on a wake
    COMMAND_EXIT_CHECK = "command.exit_check"  # does an entry whose ``until`` passed still matter
    CONVERSE_REPLY = "converse.reply"  # answer the user's converse turn
    MISSION_RUN = "mission.run"  # one dispatch, run as a single ask with tools and a budget


_TASK_VALUES: frozenset[str] = frozenset(task.value for task in Task)


def check_route_key(key: str) -> None:
    """Raise ``ValueError`` naming ``key`` unless it is a routable ``<task>[@<media>]`` key.

    The task is a known :class:`Task` value or a dotted prefix of one (``"ingest"`` and
    ``"ingest."`` both name the ``ingest.*`` tasks); a media suffix is allowed only on a full task
    name (the router looks up ``<task>@<media>`` for the exact task), and must be a class
    ``_media.media_class`` can return. The router's fallback agent is its own argument, never a
    table key.
    """
    task, media_sep, media = key.partition("@")
    if not _is_task_key(task):
        known = ", ".join(sorted(_TASK_VALUES))
        raise ValueError(
            f"unknown ask task or prefix {task!r} in routing key {key!r}; known tasks: {known}"
        )
    if media_sep and task not in _TASK_VALUES:
        raise ValueError(
            f"routing key {key!r} scopes a media class to a prefix; the router matches"
            f" '<task>@<media>' only for a full task name"
        )
    if media_sep and media not in MEDIA_CLASSES:
        known = ", ".join(sorted(MEDIA_CLASSES))
        raise ValueError(
            f"unknown media class {media!r} in routing key {key!r}; known media: {known}"
        )


def _is_task_key(task: str) -> bool:
    """Whether ``task`` is a known task or a dotted prefix of a known task."""
    if task in _TASK_VALUES:
        return True
    prefix = task[:-1] if task.endswith(".") else task
    return bool(prefix) and any(value.startswith(f"{prefix}.") for value in _TASK_VALUES)
