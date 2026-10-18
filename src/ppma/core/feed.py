"""The PPMA app's home feed: issued ``ui.*`` commands as ``FeedItem``s (ppma-app.md §3.3).

Pure: ``Views.feed_items`` reads the command records, their outcome labels and the answers of
answered questions, and this turns them into items. A notification or brief to one of the
``records.FEED_APPS`` is listed once its app reported it ``executed`` (issued is not delivered),
except that one to the PPMA app's own ``inbox`` is listed once issued: the inbox is the feed and
shows every notice it gets, and its report waits on the space's ingest lock, behind whatever
intake holds it (#688). It is hidden again if another outcome comes back.
A ``ui.ask`` is listed only when it went to the PPMA app's own ``inbox`` (#599), the one place
the GUI can answer it: ``pending`` until its outcome, then ``answered``, ``dismissed`` or
``expired`` (any other outcome, app silence, or no answer by ``expires_at``).

A ``request`` item is the owner's own request from the request box (#653), shown at once (#695):
``working`` until PPMA has decided on it, then ``done`` (``failed`` if no intake could take it in).
It is the runtime's echo of an accepted event, not a command: no model wrote it, so it has no
decision to explain. An ``answer`` item is PPMA's reply to it from what it holds, written by a
converse turn at the same time (ADR-0040); its decision explains it.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from ppma.core import records
from ppma_contracts.standard import UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY

FEED_LIMIT = 200
"""The newest items the feed keeps; an open question stays however old, so it can be answered."""

_ANSWERED = ("executed", "modified")


def feed_items(
    commands: list[tuple[Mapping[str, Any], datetime]],
    labels: Mapping[str, Mapping[str, Any]],
    answers: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """The feed, oldest first: ``commands`` are ``(record value, updated_at)`` pairs, ``labels``
    the outcome labels by command id and ``answers`` the ``UiAskResult`` of answered questions."""
    items: list[dict[str, Any]] = []
    for value, updated_at in commands:
        item = _item(value, updated_at, labels, answers, now)
        if item is not None:
            items.append(item)
    items.sort(key=lambda item: (item["created_at"], item["id"]))
    kept = {id(item) for item in items[-FEED_LIMIT:]}
    return [item for item in items if id(item) in kept or _open(item)]


REQUEST_STATES = ("working", "done", "failed")
"""A ``request`` item's states: PPMA is on it, has decided on it, or could not take it in."""


def request_item(
    request_id: str, text: str, created_at: datetime, *, status: str
) -> dict[str, Any]:
    """The feed item of one owner request: the request as sent, and how far PPMA is with it."""
    return {
        "id": request_id,
        "kind": "request",
        "decision_id": None,
        "created_at": created_at.isoformat(),
        "title": "Received",
        "body": text,
        "status": status if status in REQUEST_STATES else "working",
        "severity": "info",
        "options": None,
        "allow_free_text": False,
        "link": None,
        "answer": None,
    }


def answer_item(
    request_id: str, text: str, created_at: datetime, *, decision_id: str | None
) -> dict[str, Any]:
    """PPMA's answer to an owner request from what it holds (ADR-0040): the converse decision
    that wrote it explains it; ``None`` only when the turn itself could not run."""
    return {
        "id": f"{request_id}.answer",
        "kind": "answer",
        "decision_id": decision_id,
        "created_at": created_at.isoformat(),
        "title": "PPMA",
        "body": text,
        "status": "delivered",
        "severity": "info",
        "options": None,
        "allow_free_text": False,
        "link": None,
        "answer": None,
        "request_id": request_id,
    }


def _open(item: Mapping[str, Any]) -> bool:
    return bool(item["kind"] == "question" and item["status"] == "pending")


def _item(
    value: Mapping[str, Any],
    updated_at: datetime,
    labels: Mapping[str, Mapping[str, Any]],
    answers: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> dict[str, Any] | None:
    kind = value.get("type")
    command_id = value.get("command_id")
    args = value.get("args")
    if not isinstance(command_id, str) or not isinstance(args, Mapping):
        return None
    if value.get("target") not in records.FEED_APPS:
        return None
    status = labels.get(command_id, {}).get("status")
    created = value.get("issued_at")
    decision = value.get("decision_id")
    base: dict[str, Any] = {
        "id": command_id,
        "decision_id": decision if isinstance(decision, str) else None,
        "created_at": created if isinstance(created, str) else updated_at.isoformat(),
        "options": None,
        "allow_free_text": False,
        "link": None,
        "answer": None,
    }
    if kind == UI_ASK:
        return _question(base, value, args, status, answers.get(command_id), now)
    if kind not in (UI_NOTIFY, UI_DELIVER_BRIEF) or not _shown(value, status):
        return None
    title = args.get("title")
    body = args.get("body") if kind == UI_NOTIFY else args.get("body_markdown")
    if not isinstance(title, str) or not isinstance(body, str):
        return None
    severity = args.get("severity", "info") if kind == UI_NOTIFY else "info"
    link = args.get("link")
    return base | {
        "kind": "notification" if kind == UI_NOTIFY else "brief",
        "title": title,
        "body": body,
        "status": "delivered",
        "severity": severity if severity in ("info", "warning", "critical") else "info",
        "link": link if isinstance(link, str) else None,
    }


def _shown(value: Mapping[str, Any], status: Any) -> bool:
    """Whether a notice or brief reached its feed: its app reported it ``executed``, or it went
    to the inbox, which shows every one it gets, and no other outcome came back (#688)."""
    return status == "executed" or (status is None and value.get("target") == records.INBOX_APP)


def _question(
    base: dict[str, Any],
    value: Mapping[str, Any],
    args: Mapping[str, Any],
    status: Any,
    answer: Mapping[str, Any] | None,
    now: datetime,
) -> dict[str, Any] | None:
    question = args.get("question")
    if value.get("target") != records.INBOX_APP or not isinstance(question, str):
        return None
    options = args.get("options")
    if status is None:
        expires = _instant(value.get("expires_at"))
        state = "expired" if expires is not None and expires <= now else "pending"
    elif status in _ANSWERED:
        state = "answered"
    elif status == "dismissed":
        state = "dismissed"
    else:
        state = "expired"
    return base | {
        "kind": "question",
        "title": question,
        "body": "",
        "status": state,
        "severity": "info",
        "options": [str(o) for o in options] if isinstance(options, list) else None,
        "allow_free_text": args.get("allow_free_text", True) is not False,
        "answer": dict(answer) if state == "answered" and answer is not None else None,
    }


def _instant(raw: Any) -> datetime | None:
    """An ISO instant (naive reads as UTC, as the Core writes them), or ``None``."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
