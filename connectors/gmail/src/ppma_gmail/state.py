"""The Gmail connector's durable thread state: each message's labels and the last holder report.

A thread's open/closed state is derived from its messages' labels (ADR-0041 point 8): INBOX on
any message that is not in the trash or spam means open. This module stores those labels,
applies history label changes and deletions, and remembers the ``app.holder`` payload last
reported per thread so a steady mailbox stays silent. All functions take the caller's open
transaction.
"""

import json
from typing import Any

from ppma_gmail import holders, threads
from ppma_gmail.history import History
from ppma_gmail.models import Mail

INBOX = "INBOX"
GONE = frozenset({"TRASH", "SPAM"})
"""A message under these labels is out of the inbox whatever else it carries."""


def remember(conn: Any, mail: Mail) -> None:
    """Store a read message's thread, labels and subject; a later read refreshes labels only."""
    conn.execute(
        "INSERT INTO gmail_messages (id, thread_id, labels, title) VALUES (?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET thread_id=excluded.thread_id, labels=excluded.labels",
        (mail.id, mail.threadId, json.dumps(mail.labelIds), mail.subject()),
    )


def apply(conn: Any, history: History) -> None:
    """Apply a page's label changes and deletions to the stored message labels."""
    for change in history.changed:
        row = conn.execute(
            "SELECT labels FROM gmail_messages WHERE id=?", (change.message_id,)
        ).fetchone()
        if row is None:
            # A change on a message never read tells us nothing; an addition on a known thread
            # can seed it, since the thread id travels with the change.
            if not change.added or not change.thread_id:
                continue
            conn.execute(
                "INSERT INTO gmail_messages (id, thread_id, labels, title) VALUES (?,?,?,?)",
                (change.message_id, change.thread_id, json.dumps(sorted(change.labels)), ""),
            )
            continue
        current = set(labels(row[0]))
        if change.added:
            current |= set(change.labels)
        else:
            current -= set(change.labels)
        conn.execute(
            "UPDATE gmail_messages SET labels=? WHERE id=?",
            (json.dumps(sorted(current)), change.message_id),
        )
    for message_id in history.deleted:
        conn.execute("DELETE FROM gmail_messages WHERE id=?", (message_id,))


def current(conn: Any, previous: dict[str, dict[str, Any]]) -> dict[str, holders.Thread]:
    """Every thread the connector has seen, open when any message is still in the inbox.

    A thread that was reported before and whose messages are all gone is closed, not silently
    forgotten, so deleting a trashed thread's mail still retires its Worker.
    """
    found: dict[str, holders.Thread] = {}
    for thread_id, labels_text, title in conn.execute(
        "SELECT thread_id, labels, title FROM gmail_messages"
    ).fetchall():
        known = found.get(thread_id)
        present = set(labels(labels_text))
        found[thread_id] = holders.Thread(
            open=(INBOX in present and not GONE & present) or bool(known and known.open),
            title=(known.title if known and known.title else title) or "",
        )
    for thread_id in previous:
        found.setdefault(
            thread_id,
            holders.Thread(open=False, title=str(previous[thread_id].get("title") or "")),
        )
    return found


def open_messages(conn: Any) -> list[str]:
    """The stored messages of every thread last reported open, to read again after history
    expired: the snapshot lists message ids, never the label changes made in the gap."""
    open_threads = {
        thread_id for thread_id, body in reported(conn).items() if not body.get("closed")
    }
    return [
        message_id
        for message_id, thread_id in conn.execute(
            "SELECT id, thread_id FROM gmail_messages ORDER BY id"
        ).fetchall()
        if thread_id in open_threads
    ]


def replace_thread(conn: Any, thread_id: str, messages: list[threads.Message]) -> None:
    """Make the stored thread exactly what Gmail just reported: every message's labels, a
    subject where the store has none yet, and no message Gmail no longer lists."""
    keep = {message.id for message in messages}
    for (message_id,) in conn.execute(
        "SELECT id FROM gmail_messages WHERE thread_id=?", (thread_id,)
    ).fetchall():
        if message_id not in keep:
            conn.execute("DELETE FROM gmail_messages WHERE id=?", (message_id,))
    for message in messages:
        conn.execute(
            "INSERT INTO gmail_messages (id, thread_id, labels, title) VALUES (?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET thread_id=excluded.thread_id, labels=excluded.labels, "
            "title=CASE WHEN gmail_messages.title='' THEN excluded.title "
            "ELSE gmail_messages.title END",
            (message.id, thread_id, json.dumps(sorted(message.labels)), message.title),
        )


def forget(conn: Any, message_ids: list[str]) -> None:
    """Drop messages Gmail no longer has."""
    conn.executemany("DELETE FROM gmail_messages WHERE id=?", ((id_,) for id_ in message_ids))


def reported(conn: Any) -> dict[str, dict[str, Any]]:
    """The ``app.holder`` payload last reported per thread (skipping unreadable rows)."""
    out: dict[str, dict[str, Any]] = {}
    for thread_id, payload in conn.execute(
        "SELECT thread_id, payload FROM gmail_holder_state"
    ).fetchall():
        parsed = _json(payload)
        if isinstance(parsed, dict):
            out[thread_id] = parsed
    return out


def save(conn: Any, reported_state: dict[str, dict[str, Any]]) -> None:
    """Replace the remembered payloads with ``reported_state``, dropping threads not in it."""
    conn.execute("DELETE FROM gmail_holder_state")
    conn.executemany(
        "INSERT INTO gmail_holder_state (thread_id, payload) VALUES (?,?)",
        ((thread_id, json.dumps(body)) for thread_id, body in reported_state.items()),
    )


def labels(value: Any) -> list[str]:
    """A stored label list back from JSON, ignoring anything unreadable."""
    parsed = _json(value)
    return [label for label in parsed if isinstance(label, str)] if isinstance(parsed, list) else []


def _json(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return None


__all__ = [
    "apply",
    "current",
    "forget",
    "labels",
    "open_messages",
    "remember",
    "replace_thread",
    "reported",
    "save",
]
