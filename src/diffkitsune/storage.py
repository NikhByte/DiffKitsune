"""SQLite storage for captured events.

Every operation opens its own connection and closes it before returning,
so no connection is ever shared between threads.
"""

import hashlib
import json
import os
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from importlib import resources
from pathlib import Path
from typing import Any

from diffkitsune.scrub import scrub

DB_ENV_VAR = "DIFFKITSUNE_DB"
DEFAULT_DB_PATH = "~/.diffkitsune/diffkitsune.db"
BUSY_TIMEOUT_MS = 5000
DEFAULT_SESSION_LIMIT = 20
MAX_SESSION_LIMIT = 100
MIGRATION = "001_create_events.sql"

STORED = "stored"
DUPLICATE = "duplicate"
CONFLICT = "conflict"


def resolve_db_path(
    cli_db: str | None = None, env: Mapping[str, str] | None = None
) -> Path:
    """Pick the database path: --db, then DIFFKITSUNE_DB, then the default.

    The parent folder is created if it does not exist.
    """
    if env is None:
        env = os.environ
    raw = cli_db or env.get(DB_ENV_VAR) or DEFAULT_DB_PATH
    path = Path(raw).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def connect(path: str | Path, read_only: bool = False) -> sqlite3.Connection:
    """Open a new connection with the contract busy timeout.

    A writable connection switches the database to WAL mode; a read-only one
    uses SQLite's mode=ro and fails if the file does not exist. Connections
    are in autocommit mode; callers that write start their own transaction.
    """
    if read_only:
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(
            uri, uri=True, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None
        )
        connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        return connection
    connection = sqlite3.connect(
        path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None
    )
    connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def migration_sql() -> str:
    """Return the schema SQL shipped inside the package."""
    return (
        resources.files("diffkitsune")
        .joinpath("migrations", MIGRATION)
        .read_text(encoding="utf-8")
    )


def init_db(path: str | Path) -> None:
    """Apply the migration. Safe to run more than once."""
    with closing(connect(path)) as connection:
        connection.executescript(migration_sql())


def canonical_json(value: Any) -> str:
    """Serialize with sorted keys and no spaces; NaN and Infinity are rejected."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def content_hash(
    session_name: str, step: str, source_file: str | None, scrubbed_payload: Any
) -> str:
    """SHA-256 of the fields that decide duplicate versus conflict."""
    material = canonical_json(
        {
            "payload": scrubbed_payload,
            "session_name": session_name,
            "source_file": source_file,
            "step": step,
        }
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def insert_event(
    path: str | Path, event: Mapping[str, Any], extra_keys: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """Scrub, hash and store one event.

    extra_keys are key names redacted on top of the built-in list.

    Returns {"status", "session_id", "seq"} where status is "stored",
    "duplicate" (same key and content, no new row) or "conflict" (same key,
    different content, original row kept).
    """
    payload = scrub(event["payload"], extra_keys)
    payload_json = canonical_json(payload)
    source_file = event.get("source_file")
    digest = content_hash(event["session_name"], event["step"], source_file, payload)
    key = (event["session_id"], event["seq"])

    with closing(connect(path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            cursor = connection.execute(
                """
                INSERT INTO events (
                    session_id, session_name, seq, step, source_file,
                    payload_json, content_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (session_id, seq) DO NOTHING
                """,
                (
                    event["session_id"],
                    event["session_name"],
                    event["seq"],
                    event["step"],
                    source_file,
                    payload_json,
                    digest,
                ),
            )
            if cursor.rowcount == 1:
                status = STORED
            else:
                (stored_digest,) = connection.execute(
                    "SELECT content_hash FROM events WHERE session_id = ? AND seq = ?",
                    key,
                ).fetchone()
                status = DUPLICATE if stored_digest == digest else CONFLICT
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    return {"status": status, "session_id": key[0], "seq": key[1]}


def read_session_events(
    path: str | Path,
    session_id: str,
    limit: int | None = None,
    read_only: bool = False,
) -> list[dict[str, Any]]:
    """Return a session's events in ascending seq order; [] if it is unknown.

    With a limit, only the first `limit` events by seq are returned.
    """
    with closing(connect(path, read_only)) as connection:
        rows = connection.execute(
            """
            SELECT session_id, session_name, seq, step, source_file,
                   payload_json, created_at_utc
            FROM events
            WHERE session_id = ?
            ORDER BY seq ASC
            LIMIT ?
            """,
            (session_id, -1 if limit is None else limit),
        ).fetchall()

    return [
        {
            "session_id": row[0],
            "session_name": row[1],
            "seq": row[2],
            "step": row[3],
            "source_file": row[4],
            "payload": json.loads(row[5]),
            "created_at_utc": row[6],
        }
        for row in rows
    ]


def count_session_events(path: str | Path, session_id: str, read_only: bool = False) -> int:
    """Return how many events a session has."""
    with closing(connect(path, read_only)) as connection:
        return connection.execute(
            "SELECT COUNT(*) FROM events WHERE session_id = ?", (session_id,)
        ).fetchone()[0]


def list_sessions(
    path: str | Path,
    limit: int = DEFAULT_SESSION_LIMIT,
    read_only: bool = False,
    max_limit: int = MAX_SESSION_LIMIT,
) -> list[dict[str, Any]]:
    """Return recent sessions, newest event first, then by session_id.

    A session's name is the one on its lowest seq. max_limit lets a search
    look further back than the listing limit allows.
    """
    if not 1 <= limit <= max_limit:
        raise ValueError(f"limit must be between 1 and {max_limit}")

    with closing(connect(path, read_only)) as connection:
        rows = connection.execute(
            """
            SELECT
                e.session_id,
                (
                    SELECT f.session_name
                    FROM events AS f
                    WHERE f.session_id = e.session_id
                    ORDER BY f.seq ASC
                    LIMIT 1
                ) AS session_name,
                COUNT(*) AS event_count,
                MAX(e.created_at_utc) AS latest_event_at_utc
            FROM events AS e
            GROUP BY e.session_id
            ORDER BY latest_event_at_utc DESC, e.session_id ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return [
        {
            "session_id": row[0],
            "session_name": row[1],
            "event_count": row[2],
            "latest_event_at_utc": row[3],
        }
        for row in rows
    ]
