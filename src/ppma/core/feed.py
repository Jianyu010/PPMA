"""The PPMA app's home feed: issued ``ui.*`` commands as ``FeedItem``s (ppma-app.md §3.3).

Pure: ``Views.feed_items`` reads the command records, their outcome labels and the answers of
answered questions, and this turns them into items. Anything PPMA tells the user is in the feed,
whichever app it went to (#738, owner: "anything ... should be displayed in the PPMA panel"): a
notification or brief to any app with a user (not ``records.NO_USER_APPS``) is listed once issued,
whatever its app answers, since the feed is PPMA's own record of what it told the user. Each item
names its ``app``. A ``ui.ask`` is listed only when it went to the PPMA app's own ``inbox``
(#599), the one place the GUI can answer it, and in the owner's space every ``ui.ask`` goes there
(#738): ``pending`` until its outcome, then ``answered``, ``dismissed`` or ``expired`` (any other
outcome, app silence, or no answer by ``expires_at``).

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
    *,
    limit: int | None = FEED_LIMIT,
) -> list[dict[str, Any]]:
    """The feed, oldest first: ``commands`` are ``(record value, updated_at)`` pairs, ``labels``
    the outcome labels by command id and ``answers`` the ``UiAskResult`` of answered questions."""
    items: list[dict[str, Any]] = []
    for value, updated_at in commands:
        item = _item(value, updated_at, labels, answers, now)
        if item is not None:
            items.append(item)
    items.sort(key=lambda item: (item["created_at"], item["id"]))
    if limit is None:
        return items
    kept = {id(item) for item in items[-limit:]}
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
        "app": records.INBOX_APP,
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


def confirmation_item(
    *,
    app: str,
    command_id: str,
    tool: str,
    heading: str,
    prompt: str,
    choices: list[dict[str, str]],
    decision_id: str | None,
    occurred_at: datetime | None,
    expires_at: datetime | None,
    digest: str,
    now: datetime,
) -> dict[str, Any]:
    """One app's own confirmation (#1650): a command it waits on the owner for before running.

    The app's execution policy asked, so the app holds the decision; the feed shows its words and
    carries the owner's Allow, Don't allow or dismissal back to it, tied to ``digest``.
    """
    return {
        "id": command_id,
        "kind": "confirmation",
        "app": app,
        "tool": tool,
        "decision_id": decision_id,
        "created_at": (occurred_at or now).isoformat(),
        "title": heading,
        "body": prompt,
        "status": "pending",
        "severity": "info",
        "options": [choice["label"] for choice in choices],
        "choices": choices,
        "allow_free_text": False,
        "link": None,
        "answer": None,
        "expires_at": expires_at.isoformat() if expires_at is not None else None,
        "digest": digest,
    }


def answer_item(
    request_id: str, text: str, created_at: datetime, *, decision_id: str | None
) -> dict[str, Any]:
    """PPMA's answer to an owner request from what it holds (ADR-0040): the converse decision
    that wrote it explains it; ``None`` only when the turn itself could not run."""
    return {
        "id": f"{request_id}.answer",
        "kind": "answer",
        "app": records.INBOX_APP,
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
    target = value.get("target")
    if not isinstance(target, str) or target in records.NO_USER_APPS:
        return None
    status = labels.get(command_id, {}).get("status")
    created = value.get("issued_at")
    decision = value.get("decision_id")
    base: dict[str, Any] = {
        "id": command_id,
        "app": target,
        "decision_id": decision if isinstance(decision, str) else None,
        "created_at": created if isinstance(created, str) else updated_at.isoformat(),
        "options": None,
        "allow_free_text": False,
        "link": None,
        "answer": None,
    }
    if kind == UI_ASK:
        return _question(base, value, args, status, answers.get(command_id), now)
    if kind not in (UI_NOTIFY, UI_DELIVER_BRIEF):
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
    expires = instant(value.get("expires_at"))
    if status is None:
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
        # #1043: the desktop question window closes at the expiry without reading the feed.
        "expires_at": expires.isoformat() if expires is not None else None,
        "answer": dict(answer) if state == "answered" and answer is not None else None,
    }


def instant(raw: Any) -> datetime | None:
    """An ISO instant (naive reads as UTC, as the Core writes them), or ``None``."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
