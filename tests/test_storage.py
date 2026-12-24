import gc
import json
import os
import sqlite3
import stat
import threading
import warnings
from contextlib import closing
from pathlib import Path

import pytest

from diffkitsune import storage
from diffkitsune.scrub import REDACTED
from diffkitsune.storage import (
    DEFAULT_SESSION_LIMIT,
    connect,
    init_db,
    insert_event,
    list_sessions,
    read_session_events,
    resolve_db_path,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"
FAKE_SECRETS = [
    "fake-secret-for-tests",
    "fake-api-key",
    "fake-password",
    "fake-token",
]


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def request_case(name: str) -> dict:
    return next(case for case in load_cases()["request_cases"] if case["name"] == name)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "diffkitsune.db"
    init_db(path)
    return path


def row_count(path: Path) -> int:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]


def make_event(session_id: str, seq: int, **overrides) -> dict:
    event = {
        "session_id": session_id,
        "session_name": "demo",
        "seq": seq,
        "step": f"step_{seq}",
        "source_file": "demo.py",
        "payload": {"value": seq},
    }
    event.update(overrides)
    return event


# Database path


def test_cli_path_wins_over_env_and_default(tmp_path: Path) -> None:
    env = {"DIFFKITSUNE_DB": str(tmp_path / "env" / "env.db")}

    path = resolve_db_path(str(tmp_path / "cli" / "cli.db"), env)

    assert path == tmp_path / "cli" / "cli.db"
    assert path.parent.is_dir()


def test_env_path_wins_over_default(tmp_path: Path) -> None:
    env = {"DIFFKITSUNE_DB": str(tmp_path / "env" / "env.db")}

    assert resolve_db_path(None, env) == tmp_path / "env" / "env.db"


def test_default_path_expands_home_and_creates_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    path = resolve_db_path(None, {})

    assert path == tmp_path / ".diffkitsune" / "diffkitsune.db"
    assert path.parent.is_dir()


def test_tilde_in_cli_path_expands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    assert resolve_db_path("~/x/y.db", {}) == tmp_path / "x" / "y.db"


# Initialisation and connections


def test_init_db_can_run_twice(db: Path) -> None:
    init_db(db)

    assert row_count(db) == 0


def test_database_is_in_wal_mode(db: Path) -> None:
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_every_new_connection_has_busy_timeout(db: Path) -> None:
    for _ in range(2):
        with closing(connect(db)) as connection:
            assert connection.execute("PRAGMA busy_timeout").fetchone() == (5000,)



def test_connection_is_closed_when_setup_fails(tmp_path: Path) -> None:
    # A file that is not a database fails on PRAGMA journal_mode; the
    # connection must be closed, not left open for the garbage collector.
    bad = tmp_path / "not-a.db"
    bad.write_bytes(b"this is not a SQLite database" * 10)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        with pytest.raises(sqlite3.DatabaseError):
            connect(bad)
        gc.collect()
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

# Insert outcomes


def test_new_event_is_stored(db: Path) -> None:
    event = load_cases()["acceptance_session"]["events"][0]

    result = insert_event(db, event)

    assert result == {"status": "stored", "session_id": "sess_acceptance_001", "seq": 0}
    assert row_count(db) == 1


def test_identical_retry_is_duplicate_with_no_new_row(db: Path) -> None:
    case = request_case("identical_retry_is_duplicate")
    event = load_cases()["acceptance_session"]["events"][0]
    insert_event(db, event)

    result = insert_event(db, event)

    assert result["status"] == case["expected_status"]
    assert row_count(db) == 1 + case["expected_new_rows"]


def test_same_seq_with_different_content_is_conflict_and_keeps_original(
    db: Path,
) -> None:
    case = request_case("same_sequence_with_different_content_is_conflict")
    original = load_cases()["acceptance_session"]["events"][0]
    insert_event(db, original)
    with closing(sqlite3.connect(db)) as connection:
        before = connection.execute("SELECT payload_json, content_hash FROM events").fetchone()

    result = insert_event(db, case["request"])

    with closing(sqlite3.connect(db)) as connection:
        after = connection.execute("SELECT payload_json, content_hash FROM events").fetchone()
    assert result["status"] == case["expected_status"]
    assert row_count(db) == 1 + case["expected_new_rows"]
    assert after == before


@pytest.mark.parametrize(
    "field, value",
    [("session_name", "other"), ("step", "other"), ("source_file", None)],
)
def test_changing_any_hashed_field_is_conflict(db: Path, field: str, value) -> None:
    insert_event(db, make_event("sess", 0))

    result = insert_event(db, make_event("sess", 0, **{field: value}))

    assert result["status"] == "conflict"


def test_events_differing_only_in_a_secret_are_duplicates(db: Path) -> None:
    insert_event(db, make_event("sess", 0, payload={"password": "one"}))

    result = insert_event(db, make_event("sess", 0, payload={"password": "two"}))

    assert result["status"] == "duplicate"


def test_payload_key_order_does_not_matter(db: Path) -> None:
    insert_event(db, make_event("sess", 0, payload={"a": 1, "b": 2}))

    result = insert_event(db, make_event("sess", 0, payload={"b": 2, "a": 1}))

    assert result["status"] == "duplicate"


def test_nan_payload_is_rejected_and_not_stored(db: Path) -> None:
    with pytest.raises(ValueError):
        insert_event(db, make_event("sess", 0, payload={"x": float("nan")}))

    assert row_count(db) == 0


def test_stored_payload_is_scrubbed(db: Path) -> None:
    for event in load_cases()["acceptance_session"]["events"]:
        insert_event(db, event)

    events = read_session_events(db, "sess_acceptance_001")

    assert events[0]["payload"]["authorization"] == REDACTED
    assert events[0]["payload"]["credentials"] == {
        "api_key": REDACTED,
        "password": REDACTED,
        "token": REDACTED,
    }


def test_fake_secrets_never_reach_database_or_wal_bytes(db: Path) -> None:
    # A connection that has read the database keeps it open, so closing the
    # writer's connection does not checkpoint and delete the WAL file.
    with closing(sqlite3.connect(db)) as keep_open:
        keep_open.execute("SELECT COUNT(*) FROM events").fetchone()
        for event in load_cases()["acceptance_session"]["events"]:
            insert_event(db, event)

        wal = db.with_name(db.name + "-wal")
        assert wal.exists()
        raw = db.read_bytes() + wal.read_bytes()

    for secret in FAKE_SECRETS:
        assert secret.encode("utf-8") not in raw


# Reads


def test_out_of_order_arrival_reads_back_in_seq_order(db: Path) -> None:
    case = load_cases()["out_of_order_case"]
    for event in case["arrival_order"]:
        insert_event(db, event)

    events = read_session_events(db, "sess_out_of_order")

    assert [event["seq"] for event in events] == case["expected_read_order"]
    assert [event["step"] for event in events] == ["first", "second", "third"]


def test_events_survive_reopening_the_database(db: Path) -> None:
    insert_event(db, make_event("sess", 0))

    init_db(db)
    events = read_session_events(db, "sess")

    assert [event["payload"] for event in events] == [{"value": 0}]


def test_unknown_session_reads_as_empty(db: Path) -> None:
    assert read_session_events(db, "missing") == []


# Concurrency


def test_racing_identical_inserts_give_one_stored_and_one_duplicate(db: Path) -> None:
    event = make_event("sess", 0)
    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker() -> None:
        barrier.wait()
        results.append(insert_event(db, event)["status"])

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(results) == ["duplicate", "stored"]
    assert row_count(db) == 1


# Session listing


def set_created_at(path: Path, session_id: str, value: str) -> None:
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "UPDATE events SET created_at_utc = ? WHERE session_id = ?",
            (value, session_id),
        )
        connection.commit()


def test_list_sessions_reports_counts_latest_time_and_order(db: Path) -> None:
    for seq in range(3):
        insert_event(db, make_event("sess_old", seq))
    insert_event(db, make_event("sess_new", 0))
    insert_event(db, make_event("sess_tie", 0))
    set_created_at(db, "sess_old", "2026-12-01T00:00:00.000Z")
    set_created_at(db, "sess_new", "2026-12-02T00:00:00.000Z")
    set_created_at(db, "sess_tie", "2026-12-02T00:00:00.000Z")

    sessions = list_sessions(db)

    assert sessions == [
        {"session_id": "sess_new", "session_name": "demo", "event_count": 1,
         "latest_event_at_utc": "2026-12-02T00:00:00.000Z"},
        {"session_id": "sess_tie", "session_name": "demo", "event_count": 1,
         "latest_event_at_utc": "2026-12-02T00:00:00.000Z"},
        {"session_id": "sess_old", "session_name": "demo", "event_count": 3,
         "latest_event_at_utc": "2026-12-01T00:00:00.000Z"},
    ]


def test_session_name_comes_from_lowest_seq(db: Path) -> None:
    insert_event(db, make_event("sess", 1, session_name="later"))
    insert_event(db, make_event("sess", 0, session_name="first"))

    assert list_sessions(db)[0]["session_name"] == "first"


def test_list_sessions_default_limit_is_20(db: Path) -> None:
    for index in range(DEFAULT_SESSION_LIMIT + 1):
        insert_event(db, make_event(f"sess_{index:02d}", 0))

    assert len(list_sessions(db)) == 20
    assert len(list_sessions(db, limit=21)) == 21


@pytest.mark.parametrize("limit", [0, 101])
def test_list_sessions_rejects_out_of_range_limit(db: Path, limit: int) -> None:
    with pytest.raises(ValueError):
        list_sessions(db, limit=limit)


# File permissions


def modes(path: Path) -> set[int]:
    files = [Path(f"{path}{suffix}") for suffix in ("", "-wal", "-shm")]
    return {stat.S_IMODE(file.stat().st_mode) for file in files if file.exists()}


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX file permissions")
def test_new_database_is_private_to_its_owner(tmp_path: Path) -> None:
    path = tmp_path / "new.db"
    storage.init_db(path)

    with closing(storage.connect(path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("ROLLBACK")
        assert Path(f"{path}-wal").exists()
        assert modes(path) == {0o600}


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX file permissions")
def test_existing_database_is_made_private(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    storage.init_db(path)
    path.chmod(0o644)

    with closing(storage.connect(path)) as connection:  # keeps the -wal and -shm files in place
        connection.execute("SELECT * FROM events").fetchall()
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").chmod(0o644)
        storage.init_db(path)
        assert modes(path) == {0o600}


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX file permissions")
def test_a_file_that_is_not_a_database_keeps_its_permissions(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("not a database, just some notes " * 10)
    path.chmod(0o644)

    with pytest.raises(sqlite3.DatabaseError):
        storage.init_db(path)
    assert modes(path) == {0o644}
