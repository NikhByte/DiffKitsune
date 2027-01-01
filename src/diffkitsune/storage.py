"""SQLite storage for captured events.

Every operation opens its own connection and closes it before returning,
so no connection is ever shared between threads.
"""

import atexit
import hashlib
import json
import os
import sqlite3
import stat
import threading
import time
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
LINE_MIGRATION = "002_add_source_line.sql"
# Stored in SQLite's user_version. 0 means a database from before 1.0, which
# has the same schema as version 1. Version 2 (1.1) added source_line.
SCHEMA_VERSION = 2
LINE_SCHEMA_VERSION = 2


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


def custom_db_path(path: str | Path) -> str | None:
    """The absolute path when it is not the default database, else None.

    Commands printed for the user add it as --db, so they work in any shell.
    """
    path = os.path.abspath(path)
    return None if path == os.path.abspath(os.path.expanduser(DEFAULT_DB_PATH)) else path


def _create_private(path: str | Path) -> None:
    """Create a missing database file that only its owner can read or write.

    SQLite gives the -wal and -shm files the same permissions as the database.
    """
    if os.path.exists(path):
        return
    try:
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    except OSError:
        pass  # SQLite reports the problem when it opens the file


def _make_private(path: str | Path) -> None:
    """Take other users' access away from a database an older version created."""
    for name in (f"{path}", f"{path}-wal", f"{path}-shm"):
        try:
            mode = stat.S_IMODE(os.stat(name).st_mode)
            if mode & 0o077:
                os.chmod(name, mode & 0o700)
        except OSError:
            pass  # not there, or another user's file


def _relax(connection: sqlite3.Connection) -> None:
    """Stop waiting for the disk on every commit, for saves made inside a host program.

    With the defaults each save waits for the disk five times, because closing
    the last connection also empties the WAL into the database. Here a commit
    is safe once the operating system has it: it survives the program being
    killed, but a power cut can lose the latest ones. It never corrupts the file.
    """
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)


def connect(
    path: str | Path, read_only: bool = False, busy_ms: int | None = None, relaxed: bool = False,
    check_same_thread: bool = True,
) -> sqlite3.Connection:
    """Open a new connection with the contract busy timeout.

    A writable connection switches the database to WAL mode; a read-only one
    uses SQLite's mode=ro and fails if the file does not exist. A database
    that does not exist yet is created readable by its owner only. Connections
    are in autocommit mode; callers that write start their own transaction.
    busy_ms replaces the busy timeout, and relaxed applies _relax().
    """
    if busy_ms is None:
        busy_ms = BUSY_TIMEOUT_MS
    if read_only:
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(
            uri, uri=True, timeout=busy_ms / 1000, isolation_level=None
        )
    else:
        _create_private(path)
        connection = sqlite3.connect(
            path, timeout=busy_ms / 1000, isolation_level=None,
            check_same_thread=check_same_thread,
        )
    try:
        connection.execute(f"PRAGMA busy_timeout = {busy_ms}")
        if relaxed:
            _relax(connection)
        if not read_only:
            connection.execute("PRAGMA journal_mode = WAL")
    except BaseException:
        # A locked or corrupt database fails here; never leave the connection open.
        connection.close()
        raise
    return connection


def migration_sql(name: str = MIGRATION) -> str:
    """Return one migration's SQL, shipped inside the package."""
    return (
        resources.files("diffkitsune")
        .joinpath("migrations", name)
        .read_text(encoding="utf-8")
    )


def schema_version(connection: sqlite3.Connection) -> int:
    """The schema version recorded in the database (0 if never recorded)."""
    return connection.execute("PRAGMA user_version").fetchone()[0]


def _upgrade(connection: sqlite3.Connection) -> None:
    """Bring an older schema up to date in one transaction, all or nothing.

    The version is read again under the write lock, because another program
    may have upgraded the database while this one waited.
    """
    connection.execute("BEGIN IMMEDIATE")
    try:
        found = schema_version(connection)
        if found > SCHEMA_VERSION:
            raise SchemaTooNew(found)
        if found < LINE_SCHEMA_VERSION:
            connection.execute(migration_sql(LINE_MIGRATION))
        if found < SCHEMA_VERSION:
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:  # SQLite ends it itself when the disk is full
            connection.execute("ROLLBACK")
        raise


def init_db(path: str | Path, busy_ms: int | None = None, relaxed: bool = False) -> None:
    """Create or upgrade the schema and record its version. Safe to run more than once.

    A database that other users can read is made private to its owner.

    Raises SchemaTooNew, before changing anything, when a newer DiffKitsune
    wrote the database.
    """
    with closing(connect(path, busy_ms=busy_ms, relaxed=relaxed)) as connection:
        found = schema_version(connection)
        if found > SCHEMA_VERSION:
            raise SchemaTooNew(found)
        _make_private(path)
        connection.executescript(migration_sql())
        if busy_ms is not None:  # the script sets the default again
            connection.execute(f"PRAGMA busy_timeout = {busy_ms}")
        if found < SCHEMA_VERSION:
            _upgrade(connection)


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
    """SHA-256 of the fields that decide duplicate versus conflict.

    source_line is left out: lines move with every edit, so a different line
    alone is not different content.
    """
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


def is_busy(error: BaseException) -> bool:
    """True when another program holds the database, so trying again can work."""
    code = getattr(error, "sqlite_errorcode", None)
    return code is not None and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


# One idle connection per database this program saves to directly. While it is
# open, SQLite keeps its index of the WAL. Without it every save would be the
# first connection, read the whole WAL again, and never let it start over.
# Ordered from least to most recently used, and never more than MAX_HELD, so a
# program that saves to many databases does not run out of file descriptors.
MAX_HELD = 8
_held: dict[str, tuple[tuple[int, int], sqlite3.Connection]] = {}
_held_lock = threading.Lock()
_exiting = False
WAL_LIMIT_BYTES = 4_194_304  # about where SQLite empties the WAL by itself


def _hold_open(path: str | Path) -> None:
    """Keep one unused connection to the database open until the program ends,
    or until MAX_HELD other databases have been used since.

    Only saves after this one get faster from it, so failing is no problem.
    """
    key = str(path)
    try:
        info = os.stat(path)
    except OSError:
        return  # deleted or out of reach; the save itself reports what matters
    identity = (info.st_dev, info.st_ino)
    with _held_lock:
        if _exiting:
            return
        if key in _held and _held[key][0] == identity:
            _held[key] = _held.pop(key)  # now the most recently used
            return
        if key in _held:  # the file was deleted or replaced
            _held.pop(key)[1].close()
        try:
            connection = connect(path, busy_ms=1, relaxed=True, check_same_thread=False)
        except sqlite3.OperationalError:
            return  # busy this moment; the next save tries again
        try:
            if os.path.exists(f"{path}-wal") and os.path.getsize(f"{path}-wal") > WAL_LIMIT_BYTES:
                # Left by programs that ended before SQLite could empty it.
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        except sqlite3.OperationalError:
            pass  # in use by another program, which will empty it
        while len(_held) >= MAX_HELD:
            _held.pop(next(iter(_held)))[1].close()
        _held[key] = (identity, connection)


def _let_go() -> None:
    """Close the idle connections, unless a stalled save is holding the lock."""
    if _held_lock.acquire(blocking=False):
        try:
            while _held:
                _held.popitem()[1][1].close()
        finally:
            _held_lock.release()


def _let_go_at_exit() -> None:
    global _exiting
    _exiting = True
    _let_go()


def _reset_after_fork() -> None:
    global _held, _held_lock
    _held, _held_lock = {}, threading.Lock()


# SQLite connections must not be carried into a forked process.
if hasattr(os, "register_at_fork"):  # not on systems that cannot fork
    os.register_at_fork(before=_let_go, after_in_child=_reset_after_fork)
atexit.register(_let_go_at_exit)


def insert_event_direct(
    path: str | Path, event: Mapping[str, Any], extra_keys: frozenset[str], wait: float
) -> dict[str, Any]:
    """insert_event for a program that saves without a server.

    Nothing has prepared the database, so it is created or upgraded here when
    needed. SQLite does not wait its busy timeout while several programs
    switch a new database to WAL mode; those attempts are repeated until
    `wait` seconds have passed.
    """
    deadline = time.monotonic() + wait
    row = _row(event, extra_keys)
    while True:
        busy_ms = max(1, int((deadline - time.monotonic()) * 1000))
        try:
            with closing(connect(path, busy_ms=busy_ms, relaxed=True)) as connection:
                ready = schema_version(connection) == SCHEMA_VERSION
                if ready:
                    _hold_open(path)
                    return _write_rows(connection, [row])[0]
            init_db(path, busy_ms, relaxed=True)
        except sqlite3.OperationalError as error:
            if not is_busy(error) or time.monotonic() >= deadline:
                raise
            time.sleep(0.005)


def _row(event: Mapping[str, Any], extra_keys: frozenset[str], keep_created_at: bool = False) -> tuple:
    """Scrub and hash one event into the values _write_rows stores."""
    payload = scrub(event["payload"], extra_keys)
    source_file = event.get("source_file")
    return (
        event["session_id"],
        event["session_name"],
        event["seq"],
        event["step"],
        source_file,
        canonical_json(payload),
        content_hash(event["session_name"], event["step"], source_file, payload),
        event["created_at_utc"] if keep_created_at else None,
        event.get("source_line"),
    )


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
    rows = [_row(event, extra_keys, keep_created_at) for event in events]
    with closing(connect(path)) as connection:
        return _write_rows(connection, rows, stop_on_conflict)


def _write_rows(
    connection: sqlite3.Connection, rows: list[tuple], stop_on_conflict: bool = False
) -> list[dict[str, Any]]:
    """Insert prepared rows in one transaction; one result per row."""
    results = []
    connection.execute("BEGIN IMMEDIATE")
    try:
        for row in rows:
            cursor = connection.execute(
                """
                INSERT INTO events (
                    session_id, session_name, seq, step, source_file,
                    payload_json, content_hash, created_at_utc, source_line
                )
                VALUES (?, ?, ?, ?, ?, ?, ?,
                        COALESCE(?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')), ?)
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
        if connection.in_transaction:  # SQLite ends it itself when the disk is full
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
    and to_seq keep only events in that inclusive seq range. source_line is
    None for events stored without one, as in a database not yet upgraded.
    """
    low = 0 if from_seq is None else from_seq
    high = MAX_SEQ if to_seq is None else min(to_seq, MAX_SEQ)
    if low > high:
        return []
    with closing(connect(path, read_only)) as connection:
        # Reading never upgrades, so an older database has no such column yet.
        line = "source_line" if schema_version(connection) >= LINE_SCHEMA_VERSION else "NULL"
        rows = connection.execute(
            f"""
            SELECT session_id, session_name, seq, step, source_file,
                   payload_json, created_at_utc, {line}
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
            "source_line": row[7],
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
