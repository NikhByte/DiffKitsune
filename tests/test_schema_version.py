import io
import json
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from diffkitsune import cli, storage
from diffkitsune.doctor import run_checks

EVENT = {"session_id": "sess_1", "session_name": "n", "seq": 0, "step": "s",
         "source_file": None, "payload": {"a": 1}}


def user_version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("PRAGMA user_version").fetchone()[0]


def set_user_version(path: Path, version: int) -> None:
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(f"PRAGMA user_version = {version}")


def tables(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def doctor_database(path: Path) -> dict:
    [check] = [c for c in run_checks(path, "--db", free_port(), env={}) if c["name"] == "database"]
    return check


def test_a_new_database_records_the_schema_version(tmp_path: Path) -> None:
    db = tmp_path / "d.db"
    storage.init_db(db)
    assert storage.SCHEMA_VERSION == 1
    assert user_version(db) == 1
    storage.init_db(db)
    assert user_version(db) == 1


def test_a_database_from_before_1_0_is_marked_and_keeps_its_events(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    with closing(sqlite3.connect(db)) as connection:
        connection.executescript(storage.migration_sql())
    storage.insert_event(db, EVENT)
    assert user_version(db) == 0

    storage.init_db(db)

    assert user_version(db) == 1
    assert [e["payload"] for e in storage.read_session_events(db, "sess_1")] == [{"a": 1}]


def test_a_newer_schema_is_refused_and_left_alone(tmp_path: Path) -> None:
    db = tmp_path / "new.db"
    sqlite3.connect(db).close()
    set_user_version(db, 2)

    with pytest.raises(storage.SchemaTooNew, match="schema version 2.*up to 1; upgrade DiffKitsune"):
        storage.init_db(db)

    assert user_version(db) == 2
    assert tables(db) == []


def test_up_on_a_newer_schema_exits_with_one_line(tmp_path: Path, capsys) -> None:
    db = tmp_path / "new.db"
    sqlite3.connect(db).close()
    set_user_version(db, 2)

    code = cli.main(["--db", str(db), "up", "--port", str(free_port())], out=io.StringIO())

    assert code == 1
    assert capsys.readouterr().err.strip() == (
        "error: the database has schema version 2, but this DiffKitsune understands up to 1; "
        "upgrade DiffKitsune"
    )


def test_import_into_a_newer_schema_imports_nothing(tmp_path: Path, capsys) -> None:
    source = tmp_path / "source.db"
    storage.init_db(source)
    storage.insert_event(source, EVENT)
    exported = tmp_path / "s.json"
    assert cli.main(["--db", str(source), "export", "sess_1", "--out", str(exported)],
                    out=io.StringIO()) == 0
    json.loads(exported.read_text())

    target = tmp_path / "new.db"
    sqlite3.connect(target).close()
    set_user_version(target, 2)

    code = cli.main(["--db", str(target), "import", str(exported)], out=io.StringIO())

    assert code == 1
    assert "schema version 2" in capsys.readouterr().err
    assert tables(target) == []


def test_doctor_reports_the_schema_version(tmp_path: Path) -> None:
    db = tmp_path / "d.db"
    storage.init_db(db)
    check = doctor_database(db)
    assert check["level"] == "ok" and check["message"].endswith("0 sessions, 0 events, schema 1")


def test_doctor_on_a_database_from_before_1_0(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    with closing(sqlite3.connect(db)) as connection:
        connection.executescript(storage.migration_sql())

    check = doctor_database(db)

    assert check["level"] == "ok"
    assert "schema not recorded yet (marked as 1 when the server next starts)" in check["message"]
    assert user_version(db) == 0


def test_doctor_fails_on_a_newer_schema(tmp_path: Path) -> None:
    db = tmp_path / "new.db"
    storage.init_db(db)
    set_user_version(db, 7)

    check = doctor_database(db)

    assert check["level"] == "fail"
    assert "schema version 7, newer than this DiffKitsune understands (1)" in check["message"]
    assert check["fix"] == "upgrade DiffKitsune: python -m pip install --upgrade diffkitsune"
    assert user_version(db) == 7
