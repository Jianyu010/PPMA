"""The Gmail connector's durable thread state: each message's labels and the last holder report.

A thread's open/closed state is derived from its messages' labels (ADR-0041 point 8): INBOX on
any message that is not in the trash or spam means open. This module stores those labels,
applies history label changes and deletions, and remembers the ``app.holder`` payload last
reported per thread so a steady mailbox stays silent. Every write marks its thread changed, and
the holder report reads only those threads, so a poll costs what changed, not the mailbox. All
functions take the caller's open transaction.
"""

import json
from typing import Any

from ppma_gmail import holders, threads
from ppma_gmail.history import History
from ppma_gmail.models import Mail

CHUNK = 500
"""Ids per ``IN (...)`` query, below SQLite's parameter limit."""
INBOX = "INBOX"
GONE = frozenset({"TRASH", "SPAM"})
"""A message under these labels is out of the inbox whatever else it carries."""


def remember(conn: Any, mail: Mail) -> None:
    """Store a read message's thread, labels and subject; a later read refreshes labels, and
    fills the subject of a message stored without one (seeded by a label change)."""
    conn.execute(
        "INSERT INTO gmail_messages (id, thread_id, labels, title) VALUES (?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET thread_id=excluded.thread_id, labels=excluded.labels, "
        "title=CASE WHEN gmail_messages.title='' THEN excluded.title "
        "ELSE gmail_messages.title END",
        (mail.id, mail.threadId, json.dumps(mail.labelIds), mail.subject()),
    )
    touch(conn, [mail.threadId])


def touch(conn: Any, thread_ids: Any) -> None:
    """Mark threads changed, for the next holder report to look at."""
    conn.executemany("INSERT OR IGNORE INTO gmail_dirty VALUES (?)", ((t,) for t in thread_ids))


def dirty(conn: Any) -> list[str]:
    """The threads changed since the last holder report."""
    return [row[0] for row in conn.execute("SELECT thread_id FROM gmail_dirty").fetchall()]


def clean(conn: Any, thread_ids: list[str]) -> None:
    """Threads the holder report has dealt with."""
    conn.executemany("DELETE FROM gmail_dirty WHERE thread_id=?", ((t,) for t in thread_ids))


def apply(conn: Any, history: History) -> None:
    """Apply a page's label changes and deletions to the stored message labels."""
    for change in history.changed:
        row = conn.execute(
            "SELECT labels, thread_id FROM gmail_messages WHERE id=?", (change.message_id,)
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
            touch(conn, [change.thread_id])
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
        touch(conn, [row[1]])
    for message_id in history.deleted:
        row = conn.execute(
            "SELECT thread_id FROM gmail_messages WHERE id=?", (message_id,)
        ).fetchone()
        if row is not None:
            conn.execute("DELETE FROM gmail_messages WHERE id=?", (message_id,))
            touch(conn, [row[0]])


def current(
    conn: Any, thread_ids: list[str], previous: dict[str, dict[str, Any]]
) -> dict[str, holders.Thread]:
    """``thread_ids`` as stored, each open when any message is still in the inbox.

    A thread that was reported before and whose messages are all gone is closed, not silently
    forgotten, so deleting a trashed thread's mail still retires its Worker. A thread's title is
    stable: the one last reported, else the subject of its first stored message that has one.
    """
    found: dict[str, holders.Thread] = {}
    for thread_id, labels_text, title in _where(
        conn,
        "SELECT thread_id, labels, title FROM gmail_messages",
        "thread_id",
        thread_ids,
        order=" ORDER BY rowid",
    ):
        known = found.get(thread_id)
        present = set(labels(labels_text))
        named = str(previous.get(thread_id, {}).get("title") or "")
        found[thread_id] = holders.Thread(
            open=(INBOX in present and not GONE & present) or bool(known and known.open),
            title=named or (known.title if known and known.title else title) or "",
        )
    for thread_id in thread_ids:
        if thread_id not in previous:
            continue
        found.setdefault(
            thread_id,
            holders.Thread(open=False, title=str(previous[thread_id].get("title") or "")),
        )
    return found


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
    touch(conn, [thread_id])


def queue_refresh(conn: Any, thread_ids: Any) -> None:
    """Mark threads to read whole from Gmail again: their labels may have changed unseen."""
    conn.executemany(
        "INSERT OR IGNORE INTO gmail_refresh (thread_id) VALUES (?)",
        ((tid,) for tid in thread_ids),
    )


def known_threads(conn: Any) -> list[str]:
    """Every thread the connector stores a message of or has reported."""
    return [
        row[0]
        for row in conn.execute(
            "SELECT thread_id FROM gmail_messages UNION SELECT thread_id FROM gmail_holder_state"
        ).fetchall()
    ]


def due_refresh(conn: Any) -> list[str]:
    """The threads still to read again, oldest first."""
    return [row[0] for row in conn.execute("SELECT thread_id FROM gmail_refresh ORDER BY rowid")]


def failed_refresh(conn: Any, thread_ids: list[str], attempts: int) -> list[str]:
    """Count a failed read of each thread and move it behind the others; a thread that has
    failed ``attempts`` times is no longer due. Returns the threads given up."""
    given_up: list[str] = []
    for thread_id in thread_ids:
        row = conn.execute(
            "SELECT attempts FROM gmail_refresh WHERE thread_id=?", (thread_id,)
        ).fetchone()
        count = (row[0] if row else 0) + 1
        conn.execute("DELETE FROM gmail_refresh WHERE thread_id=?", (thread_id,))
        if count >= attempts:
            given_up.append(thread_id)
        else:
            conn.execute("INSERT INTO gmail_refresh VALUES (?,?)", (thread_id, count))
    return given_up


def refreshed(conn: Any, thread_ids: list[str]) -> None:
    """Threads read again (or gone): no longer due."""
    conn.executemany("DELETE FROM gmail_refresh WHERE thread_id=?", ((t,) for t in thread_ids))


def reported(conn: Any, thread_ids: list[str]) -> dict[str, dict[str, Any]]:
    """The ``app.holder`` payload last reported for each of ``thread_ids`` that has one
    (skipping unreadable rows)."""
    out: dict[str, dict[str, Any]] = {}
    for thread_id, payload in _where(
        conn, "SELECT thread_id, payload FROM gmail_holder_state", "thread_id", thread_ids
    ):
        parsed = _json(payload)
        if isinstance(parsed, dict):
            out[thread_id] = parsed
    return out


def save(conn: Any, changed: dict[str, dict[str, Any]]) -> None:
    """Remember the payloads just reported; every other thread's row is left as it is."""
    conn.executemany(
        "INSERT OR REPLACE INTO gmail_holder_state (thread_id, payload) VALUES (?,?)",
        ((thread_id, json.dumps(body)) for thread_id, body in changed.items()),
    )


def labels(value: Any) -> list[str]:
    """A stored label list back from JSON, ignoring anything unreadable."""
    parsed = _json(value)
    return [label for label in parsed if isinstance(label, str)] if isinstance(parsed, list) else []


def _where(conn: Any, select: str, column: str, values: list[str], *, order: str = "") -> list[Any]:
    """``select`` restricted to rows whose ``column`` is in ``values``, in bounded queries, each
    followed by ``order``."""
    rows: list[Any] = []
    for offset in range(0, len(values), CHUNK):
        batch = values[offset : offset + CHUNK]
        marks = ",".join("?" for _ in batch)
        rows.extend(conn.execute(f"{select} WHERE {column} IN ({marks}){order}", batch).fetchall())
    return rows


def _json(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return None


__all__ = [
    "apply",
    "clean",
    "current",
    "dirty",
    "due_refresh",
    "failed_refresh",
    "known_threads",
    "labels",
    "queue_refresh",
    "refreshed",
    "remember",
    "replace_thread",
    "reported",
    "save",
    "touch",
]
