"""The connector's durable local state: chats it may read, messages it saw, sends it owes.

Everything here commits in the SDK's own SQLite file inside the caller's transaction, so a fact,
its dedupe row and the cursor that follows it become durable together. The sends table is the
idempotency record: a row is written *before* the message leaves (``attempting``), named when the
provider answers (``sent``), and only reconciliation may decide a row left ``attempting`` after a
crash — never a retry that could send twice (#1524, #1001).
"""

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from ppma_bridge.sync import read_value, write_value

ATTEMPTING = "attempting"
SENT = "sent"

TENANT_KEY = "feishu/tenant"
"""The workspace this connector's token belongs to: the first one seen, never replaced."""


def digest(text: str) -> str:
    """The text's hash: reconciliation matches a bot message without storing its words twice."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Send:
    """One outbound attempt: what was asked, in which chat, and how far it got."""

    command_id: str
    chat_id: str
    digest: str
    state: str
    started_at: int
    message_id: str | None = None


def prepare(conn: sqlite3.Connection) -> None:
    """Create the tables once; an older install keeps its rows."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS feishu_chats "
        "(chat_id TEXT PRIMARY KEY, name TEXT NOT NULL, tenant_key TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS feishu_seen "
        "(message_id TEXT, revision TEXT, PRIMARY KEY(message_id, revision))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS feishu_current "
        "(message_id TEXT PRIMARY KEY, fact TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS feishu_sends "
        "(command_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, digest TEXT NOT NULL, "
        "state TEXT NOT NULL, message_id TEXT, started_at INTEGER NOT NULL)"
    )


def remember_chats(conn: sqlite3.Connection, chats: list[dict[str, Any]]) -> None:
    """Record the chats the app is a member of, and forget those the provider no longer lists.

    The provider's membership list is authoritative: a chat the app was removed from must not
    stay in ``feishu_chats``, or every later poll would read it and be refused forever.
    """
    listed: set[str] = set()
    for chat in chats:
        chat_id = chat.get("chat_id")
        if not isinstance(chat_id, str) or not chat_id:
            continue
        listed.add(chat_id)
        name = chat.get("name")
        tenant = chat.get("tenant_key")
        conn.execute(
            "INSERT INTO feishu_chats (chat_id, name, tenant_key) VALUES (?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET name=excluded.name, "
            "tenant_key=CASE WHEN excluded.tenant_key='' THEN feishu_chats.tenant_key "
            "ELSE excluded.tenant_key END",
            (
                chat_id,
                name if isinstance(name, str) else "",
                tenant if isinstance(tenant, str) else "",
            ),
        )
    stale = [
        row[0]
        for row in conn.execute("SELECT chat_id FROM feishu_chats").fetchall()
        if row[0] not in listed
    ]
    conn.executemany("DELETE FROM feishu_chats WHERE chat_id=?", [(chat_id,) for chat_id in stale])


def forget_chat(conn: sqlite3.Connection, chat_id: str) -> None:
    """Stop reading one chat after the provider refused it; its cursor stays for a re-add."""
    conn.execute("DELETE FROM feishu_chats WHERE chat_id=?", (chat_id,))


def chat(conn: sqlite3.Connection, chat_id: str) -> dict[str, Any] | None:
    """One known chat, or ``None``: a chat this connector never observed is never written to."""
    row = conn.execute(
        "SELECT chat_id, name, tenant_key FROM feishu_chats WHERE chat_id=?", (chat_id,)
    ).fetchone()
    if row is None:
        return None
    return {"chat_id": row[0], "name": row[1], "tenant_key": row[2]}


def chats(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every chat observed so far, oldest id first: the sync's bounded work list."""
    rows = conn.execute(
        "SELECT chat_id, name, tenant_key FROM feishu_chats ORDER BY chat_id"
    ).fetchall()
    return [{"chat_id": row[0], "name": row[1], "tenant_key": row[2]} for row in rows]


def tenant(conn: sqlite3.Connection) -> str | None:
    """The workspace this connector is bound to, once a message named it."""
    return read_value(conn, TENANT_KEY)


def bind_tenant(conn: sqlite3.Connection, key: str) -> bool:
    """Bind to the first workspace seen; ``False`` when this one is a different tenant."""
    current = tenant(conn)
    if current is None:
        write_value(conn, TENANT_KEY, key)
        return True
    return current == key


def seen(conn: sqlite3.Connection, message_id: str, revision: str) -> bool:
    """Whether this exact revision of a message was already reported."""
    row = conn.execute(
        "SELECT 1 FROM feishu_seen WHERE message_id=? AND revision=?", (message_id, revision)
    ).fetchone()
    return row is not None


def remember(
    conn: sqlite3.Connection, message_id: str, revision: str, fact: dict[str, Any]
) -> None:
    """Mark one revision reported and keep its fact for the message resource."""
    conn.execute("INSERT OR IGNORE INTO feishu_seen VALUES (?,?)", (message_id, revision))
    conn.execute(
        "INSERT INTO feishu_current (message_id, fact) VALUES (?,?) "
        "ON CONFLICT(message_id) DO UPDATE SET fact=excluded.fact",
        (message_id, json.dumps(fact, sort_keys=True)),
    )


def current(conn: sqlite3.Connection, message_id: str) -> dict[str, Any] | None:
    """The last fact reported for a message, or ``None`` when it was never observed."""
    row = conn.execute(
        "SELECT fact FROM feishu_current WHERE message_id=?", (message_id,)
    ).fetchone()
    if row is None:
        return None
    value = json.loads(row[0])
    return value if isinstance(value, dict) else None


def cursor(conn: sqlite3.Connection, chat_id: str) -> int:
    """The newest message time (epoch ms) this chat was synced through; ``0`` when new."""
    value = read_value(conn, f"feishu/cursor/{chat_id}")
    try:
        return int(value) if value else 0
    except ValueError:
        return 0


def set_cursor(conn: sqlite3.Connection, chat_id: str, milliseconds: int) -> None:
    """Advance one chat's cursor; only called inside the transaction that queued its facts."""
    write_value(conn, f"feishu/cursor/{chat_id}", str(milliseconds))


def start_send(
    conn: sqlite3.Connection, command_id: str, chat_id: str, text: str, started_at: int
) -> None:
    """Record the attempt before the message can leave, so recovery always has its row."""
    conn.execute(
        "INSERT OR REPLACE INTO feishu_sends "
        "(command_id, chat_id, digest, state, message_id, started_at) VALUES (?,?,?,?,NULL,?)",
        (command_id, chat_id, digest(text), ATTEMPTING, started_at),
    )


def finish_send(conn: sqlite3.Connection, command_id: str, message_id: str) -> None:
    """Name the message the provider created for this command's one send."""
    conn.execute(
        "UPDATE feishu_sends SET state=?, message_id=? WHERE command_id=?",
        (SENT, message_id, command_id),
    )


def send(conn: sqlite3.Connection, command_id: str) -> Send | None:
    """The attempt recorded for one command, or ``None`` when the handler never started."""
    row = conn.execute(
        "SELECT command_id, chat_id, digest, state, started_at, message_id "
        "FROM feishu_sends WHERE command_id=?",
        (command_id,),
    ).fetchone()
    if row is None:
        return None
    return Send(
        command_id=row[0],
        chat_id=row[1],
        digest=row[2],
        state=row[3],
        started_at=int(row[4]),
        message_id=row[5],
    )


def sends_since(conn: sqlite3.Connection, chat_id: str, since_ms: int) -> list[Send]:
    """Attempts in one chat at or after ``since_ms``: what reconciliation may match."""
    rows = conn.execute(
        "SELECT command_id, chat_id, digest, state, started_at, message_id FROM feishu_sends "
        "WHERE chat_id=? AND started_at>=? ORDER BY started_at",
        (chat_id, since_ms),
    ).fetchall()
    return [
        Send(
            command_id=row[0],
            chat_id=row[1],
            digest=row[2],
            state=row[3],
            started_at=int(row[4]),
            message_id=row[5],
        )
        for row in rows
    ]


def forget(conn: sqlite3.Connection, command_id: str) -> None:
    """Drop an attempt once its outcome is committed; recovery no longer needs it."""
    conn.execute("DELETE FROM feishu_sends WHERE command_id=?", (command_id,))


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Counts-only report for ``--check``: nothing sensitive leaves the store."""
    return {
        "chats": _count(conn, "feishu_chats"),
        "messages": _count(conn, "feishu_current"),
        "sends": _count(conn, "feishu_sends"),
    }


def _count(conn: sqlite3.Connection, table: str) -> int:
    row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    return int(row[0]) if row else 0
