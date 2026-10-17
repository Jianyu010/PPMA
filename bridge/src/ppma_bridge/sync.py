"""Stable event identities and local sync metadata shared by upstream adapters."""

import hashlib
import sqlite3
from datetime import datetime

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def stable_id(scope: str, upstream_id: str, revision: str, occurred_at: datetime) -> str:
    """A real ULID timestamp plus deterministic entropy for one upstream revision."""
    digest = hashlib.sha256(f"{scope}\0{upstream_id}\0{revision}".encode()).digest()
    value = (int(occurred_at.timestamp() * 1000) << 80) | int.from_bytes(digest[:10], "big")
    if value < 0 or value >= 2**128:
        raise ValueError("observation time is outside the ULID range")
    chars = []
    for _ in range(26):
        chars.append(ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def read_value(conn: sqlite3.Connection, key: str) -> str | None:
    """Adapter metadata shares the App SDK's transaction with its outgoing event."""
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row is not None else None


def write_value(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Replace one local cursor or adapter identity; never writes any PPMA store."""
    conn.execute(
        "INSERT INTO kv (key,value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
