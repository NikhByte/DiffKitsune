import io
import json
import socket
import sqlite3
import subprocess
import sys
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
    assert storage.SCHEMA_VERSION == 2
    assert user_version(db) == 2
    storage.init_db(db)
    assert user_version(db) == 2


def old_database(path: Path, version: int, events: int = 1) -> None:
    """A database as DiffKitsune 1.0 (version 1) or earlier (version 0) wrote it."""
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(storage.migration_sql())
        connection.executemany(
            "INSERT INTO events (session_id, session_name, seq, step, source_file, payload_json, "
            "content_hash) VALUES ('sess_1', 'n', ?, 's', 'app.py', ?, ?)",
            [(seq, storage.canonical_json({"a": seq}),
              storage.content_hash("n", "s", "app.py", {"a": seq})) for seq in range(events)],
        )
        connection.execute(f"PRAGMA user_version = {version}")
        connection.commit()


@pytest.mark.parametrize("version", [0, 1])
def test_an_older_database_is_upgraded_and_keeps_its_events(tmp_path: Path, version: int) -> None:
    db = tmp_path / "old.db"
    old_database(db, version, events=3)
    before = storage.read_session_events(db, "sess_1", read_only=True)

    storage.init_db(db)

    assert user_version(db) == 2
    assert storage.read_session_events(db, "sess_1") == before
    assert [(e["payload"], e["source_file"], e["source_line"]) for e in before] == [
        ({"a": seq}, "app.py", None) for seq in range(3)]
    # An event stored by 1.0 is still recognised when it is sent again.
    again = {**EVENT, "source_file": "app.py", "source_line": 7, "payload": {"a": 0}}
    assert storage.insert_event(db, again)["status"] == "duplicate"
    assert storage.insert_event(db, {**again, "seq": 3})["status"] == "stored"
    assert storage.read_session_events(db, "sess_1")[3]["source_line"] == 7


@pytest.mark.parametrize("version", [0, 1])
def test_reading_an_older_database_leaves_it_alone(tmp_path: Path, version: int) -> None:
    db = tmp_path / "old.db"
    old_database(db, version, events=2)
    before = db.read_bytes()
    for command in (["sessions"], ["diff", "sess_1"], ["show", "sess_1"], ["compare", "sess_1", "sess_1"],
                    ["export", "sess_1", "--out", "-"], ["sessions", "--changed", "/a"]):
        out = io.StringIO()
        assert cli.main(["--db", str(db), *command], out=out) == 0
        assert "sess_1" in out.getvalue()
    assert user_version(db) == version
    assert db.read_bytes() == before


def test_a_failed_upgrade_changes_nothing(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "old.db"
    old_database(db, 1)
    real = storage.migration_sql
    monkeypatch.setattr(storage, "migration_sql", lambda name=storage.MIGRATION: (
        real(name) if name == storage.MIGRATION else "ALTER TABLE missing ADD COLUMN x"))

    with pytest.raises(sqlite3.OperationalError):
        storage.init_db(db)

    assert user_version(db) == 1
    assert len(storage.read_session_events(db, "sess_1", read_only=True)) == 1
    monkeypatch.undo()
    storage.init_db(db)
    assert user_version(db) == 2


def test_programs_upgrading_together_upgrade_once(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    old_database(db, 1, events=5)
    script = "import sys; from diffkitsune import storage; storage.init_db(sys.argv[1])"
    running = [subprocess.Popen([sys.executable, "-c", script, str(db)], stderr=subprocess.PIPE)
               for _ in range(6)]
    assert [(p.communicate(timeout=30)[1], p.returncode) for p in running] == [(b"", 0)] * 6
    assert user_version(db) == 2
    assert len(storage.read_session_events(db, "sess_1")) == 5


def test_a_newer_schema_is_refused_and_left_alone(tmp_path: Path) -> None:
    db = tmp_path / "new.db"
    sqlite3.connect(db).close()
    set_user_version(db, 3)

    with pytest.raises(storage.SchemaTooNew, match="schema version 3.*up to 2; upgrade DiffKitsune"):
        storage.init_db(db)

    assert user_version(db) == 3
    assert tables(db) == []


def test_up_on_a_newer_schema_exits_with_one_line(tmp_path: Path, capsys) -> None:
    db = tmp_path / "new.db"
    sqlite3.connect(db).close()
    set_user_version(db, 3)

    code = cli.main(["--db", str(db), "up", "--port", str(free_port())], out=io.StringIO())

    assert code == 1
    assert capsys.readouterr().err.strip() == (
        "error: the database has schema version 3, but this DiffKitsune understands up to 2; "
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
    set_user_version(target, 3)

    code = cli.main(["--db", str(target), "import", str(exported)], out=io.StringIO())

    assert code == 1
    assert "schema version 3" in capsys.readouterr().err
    assert tables(target) == []


def test_doctor_reports_the_schema_version(tmp_path: Path) -> None:
    db = tmp_path / "d.db"
    storage.init_db(db)
    check = doctor_database(db)
    assert check["level"] == "ok" and check["message"].endswith("0 sessions, 0 events, schema 2")


@pytest.mark.parametrize(("version", "says"), [(0, "schema not recorded"), (1, "schema 1")])
def test_doctor_on_an_older_database(tmp_path: Path, version: int, says: str) -> None:
    db = tmp_path / "old.db"
    old_database(db, version)

    check = doctor_database(db)

    assert check["level"] == "ok"
    assert f"{says} (upgraded to 2 the next time DiffKitsune writes to it)" in check["message"]
    assert user_version(db) == version


def test_doctor_fails_on_a_newer_schema(tmp_path: Path) -> None:
    db = tmp_path / "new.db"
    storage.init_db(db)
    set_user_version(db, 7)

    check = doctor_database(db)

    assert check["level"] == "fail"
    assert "schema version 7, newer than this DiffKitsune understands (2)" in check["message"]
    assert check["fix"] == "upgrade DiffKitsune: python -m pip install --upgrade diffkitsune"
    assert user_version(db) == 7
