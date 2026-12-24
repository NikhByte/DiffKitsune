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
MAX_SEQ = 2**63 - 1  # the largest integer SQLite can store
MIGRATION = "001_create_events.sql"
# Stored in SQLite's user_version. 0 means a database from before 1.0, which
# has the same schema as version 1 and is marked as 1 the first time it opens.
SCHEMA_VERSION = 1


class SchemaTooNew(sqlite3.DatabaseError):
    """The database was written by a newer DiffKitsune with a newer schema."""

    def __init__(self, found: int) -> None:
        super().__init__(
            f"the database has schema version {found}, but this DiffKitsune "
            f"understands up to {SCHEMA_VERSION}; upgrade DiffKitsune"
        )
        self.found = found


STORED = "stored"
DUPLICATE = "duplicate"
CONFLICT = "conflict"


def resolve_db_path(
    cli_db: str | None = None, env: Mapping[str, str] | None = None, create_parent: bool = True
) -> Path:
    """Pick the database path: --db, then DIFFKITSUNE_DB, then the default.

    With create_parent, the parent folder is created if it does not exist;
    commands that only read pass False, so they never write anything.
    """
    if env is None:
        env = os.environ
    raw = cli_db or env.get(DB_ENV_VAR) or DEFAULT_DB_PATH
    path = Path(raw).expanduser()
    if create_parent:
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
    else:
        connection = sqlite3.connect(
            path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None
        )
    try:
        connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        if not read_only:
            connection.execute("PRAGMA journal_mode = WAL")
    except BaseException:
        # A locked or corrupt database fails here; never leave the connection open.
        connection.close()
        raise
    return connection


def migration_sql() -> str:
    """Return the schema SQL shipped inside the package."""
    return (
        resources.files("diffkitsune")
        .joinpath("migrations", MIGRATION)
        .read_text(encoding="utf-8")
    )


def schema_version(connection: sqlite3.Connection) -> int:
    """The schema version recorded in the database (0 if never recorded)."""
    return connection.execute("PRAGMA user_version").fetchone()[0]


def init_db(path: str | Path) -> None:
    """Apply the migration and record the schema version. Safe to run more than once.

    Raises SchemaTooNew, before changing anything, when a newer DiffKitsune
    wrote the database.
    """
    with closing(connect(path)) as connection:
        found = schema_version(connection)
        if found > SCHEMA_VERSION:
            raise SchemaTooNew(found)
        connection.executescript(migration_sql())
        if found < SCHEMA_VERSION:
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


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
    return insert_events(path, [event], extra_keys)[0]


def insert_events(
    path: str | Path,
    events: list[Mapping[str, Any]],
    extra_keys: frozenset[str] = frozenset(),
    keep_created_at: bool = False,
    stop_on_conflict: bool = False,
) -> list[dict[str, Any]]:
    """Scrub, hash and store events in one transaction; one result per event.

    With keep_created_at, an event's own "created_at_utc" is stored instead
    of the current time. With stop_on_conflict, the first conflict rolls the
    whole transaction back and is the last result returned (used by import).
    """
    rows = []
    for event in events:
        payload = scrub(event["payload"], extra_keys)
        source_file = event.get("source_file")
        rows.append((
            event["session_id"],
            event["session_name"],
            event["seq"],
            event["step"],
            source_file,
            canonical_json(payload),
            content_hash(event["session_name"], event["step"], source_file, payload),
            event["created_at_utc"] if keep_created_at else None,
        ))

    results = []
    with closing(connect(path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            for row in rows:
                cursor = connection.execute(
                    """
                    INSERT INTO events (
                        session_id, session_name, seq, step, source_file,
                        payload_json, content_hash, created_at_utc
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?,
                            COALESCE(?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')))
                    ON CONFLICT (session_id, seq) DO NOTHING
                    """,
                    row,
                )
                if cursor.rowcount == 1:
                    status = STORED
                else:
                    (stored_digest,) = connection.execute(
                        "SELECT content_hash FROM events WHERE session_id = ? AND seq = ?",
                        (row[0], row[2]),
                    ).fetchone()
                    status = DUPLICATE if stored_digest == row[6] else CONFLICT
                results.append({"status": status, "session_id": row[0], "seq": row[2]})
                if status == CONFLICT and stop_on_conflict:
                    connection.execute("ROLLBACK")
                    return results
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    return results


def read_session_events(
    path: str | Path,
    session_id: str,
    limit: int | None = None,
    read_only: bool = False,
    from_seq: int | None = None,
    to_seq: int | None = None,
) -> list[dict[str, Any]]:
    """Return a session's events in ascending seq order; [] if it is unknown.

    With a limit, only the first `limit` events by seq are returned. from_seq
    and to_seq keep only events in that inclusive seq range.
    """
    low = 0 if from_seq is None else from_seq
    high = MAX_SEQ if to_seq is None else min(to_seq, MAX_SEQ)
    if low > high:
        return []
    with closing(connect(path, read_only)) as connection:
        rows = connection.execute(
            """
            SELECT session_id, session_name, seq, step, source_file,
                   payload_json, created_at_utc
            FROM events
            WHERE session_id = ? AND seq >= ? AND seq <= ?
            ORDER BY seq ASC
            LIMIT ?
            """,
            (session_id, low, high, -1 if limit is None else limit),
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


_SESSIONS_SQL = """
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
"""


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
            _SESSIONS_SQL + " LIMIT ?",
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


def prune_sessions(
    path: str | Path,
    *,
    before: str | None = None,
    keep: int | None = None,
    session_ids: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Delete whole sessions and return {"status", "sessions", "events"}.

    With session_ids, exactly those sessions are deleted; if any is unknown,
    nothing is deleted and status is "not_found" with the "missing" IDs.
    Otherwise a session is deleted when it meets every rule given: its
    latest event is older than `before` (a UTC timestamp in the stored
    format), and it is not one of the `keep` most recent sessions.
    Selection and deletion run in one transaction, so a session that gains
    an event meanwhile is judged on it. dry_run selects without deleting.
    """
    if session_ids is None and before is None and keep is None:
        raise ValueError("give session IDs, before or keep")
    if keep is not None and keep < 0:
        raise ValueError("keep must not be negative")

    with closing(connect(path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            rows = [
                {"session_id": r[0], "session_name": r[1], "event_count": r[2], "latest_event_at_utc": r[3]}
                for r in connection.execute(_SESSIONS_SQL).fetchall()
            ]
            if session_ids is not None:
                wanted = list(dict.fromkeys(session_ids))
                known = {row["session_id"] for row in rows}
                missing = [sid for sid in wanted if sid not in known]
                if missing:
                    connection.execute("ROLLBACK")
                    return {"status": "not_found", "missing": missing, "sessions": [], "events": 0}
                chosen = [row for row in rows if row["session_id"] in set(wanted)]
            else:
                chosen = rows[keep:] if keep is not None else rows
                if before is not None:
                    chosen = [row for row in chosen if row["latest_event_at_utc"] < before]
            if not dry_run and chosen:
                connection.executemany(
                    "DELETE FROM events WHERE session_id = ?",
                    [(row["session_id"],) for row in chosen],
                )
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        if not dry_run and chosen:
            # Give the space back and leave no deleted pages in the WAL.
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            connection.execute("VACUUM")

    return {
        "status": "dry_run" if dry_run else "pruned",
        "sessions": chosen,
        "events": sum(row["event_count"] for row in chosen),
    }
