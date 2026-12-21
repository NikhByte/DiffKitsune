import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

MIGRATION_PATH = (
    Path(__file__).parents[1] / "src" / "diffkitsune" / "migrations" / "001_create_events.sql"
)


@pytest.fixture
def connection(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(tmp_path / "diffkitsune.db")) as connection:
        connection.executescript(MIGRATION_PATH.read_text(encoding="utf-8"))
        yield connection


def test_migration_creates_exactly_one_table(connection: sqlite3.Connection) -> None:
    tables = connection.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name"
    ).fetchall()

    assert tables == [("events",)]


def test_events_schema_matches_the_day_zero_contract(connection: sqlite3.Connection) -> None:
    columns = {
        row[1]: {"type": row[2], "not_null": bool(row[3]), "pk_order": row[5]}
        for row in connection.execute("PRAGMA table_info(events)")
    }

    assert columns == {
        "session_id": {"type": "TEXT", "not_null": True, "pk_order": 1},
        "session_name": {"type": "TEXT", "not_null": True, "pk_order": 0},
        "seq": {"type": "INTEGER", "not_null": True, "pk_order": 2},
        "step": {"type": "TEXT", "not_null": True, "pk_order": 0},
        "source_file": {"type": "TEXT", "not_null": False, "pk_order": 0},
        "payload_json": {"type": "TEXT", "not_null": True, "pk_order": 0},
        "content_hash": {"type": "TEXT", "not_null": True, "pk_order": 0},
        "created_at_utc": {"type": "TEXT", "not_null": True, "pk_order": 0},
    }


def test_migration_enables_wal_and_enforces_sequence_uniqueness(
    connection: sqlite3.Connection,
) -> None:
    event = (
        "sess_1",
        "checkout",
        0,
        "received",
        "file_a.py",
        "{}",
        "a" * 64,
    )
    connection.execute(
        """
        INSERT INTO events (
            session_id, session_name, seq, step, source_file,
            payload_json, content_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        event,
    )

    assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)

    try:
        connection.execute(
            """
            INSERT INTO events (
                session_id, session_name, seq, step, source_file,
                payload_json, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            event,
        )
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("duplicate (session_id, seq) must be rejected")


def test_packaged_migration_is_the_contract_file() -> None:
    from diffkitsune.storage import migration_sql

    assert migration_sql() == MIGRATION_PATH.read_text(encoding="utf-8")
