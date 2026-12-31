import io
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_server import LiveServer

from diffkitsune import cli, storage
from diffkitsune.doctor import run_checks


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def by_name(checks: list[dict]) -> dict[str, dict]:
    return {check["name"]: check for check in checks}


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    for seq in range(3):
        storage.insert_event(path, {"session_id": "sess_1", "session_name": "n", "seq": seq,
                                    "step": "s", "source_file": None, "payload": {"n": seq}})
    return path


def test_healthy_setup(db: Path) -> None:
    with LiveServer(db) as server:
        checks = by_name(run_checks(db, "--db", server.port, env={}))

    assert checks["database"]["level"] == "ok"
    assert "1 session, 3 events" in checks["database"]["message"]
    assert checks["server"]["level"] == "ok"
    assert f"http://127.0.0.1:{server.port}" in checks["server"]["message"]
    assert checks["redaction"]["level"] == "info"
    assert "no extra keys" in checks["redaction"]["message"]
    assert checks["warning"]["message"].startswith("on")


def test_no_server_is_only_information(db: Path) -> None:
    server = by_name(run_checks(db, "default", free_port(), env={}))["server"]

    assert server["level"] == "info" and server["fix"] is None
    assert "only Trace(name, url=...) needs one" in server["message"]


def test_something_else_on_the_port(db: Path) -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    try:
        server = by_name(run_checks(db, "default", listener.getsockname()[1], env={}))["server"]
    finally:
        listener.close()

    assert server["level"] == "warn"
    assert "did not answer like DiffKitsune" in server["message"]


def test_missing_database_is_not_created(tmp_path: Path) -> None:
    path = tmp_path / "new.db"

    database = by_name(run_checks(path, "DIFFKITSUNE_DB", free_port(), env={}))["database"]

    assert database["level"] == "info"
    assert "not created yet" in database["message"] and "DIFFKITSUNE_DB" in database["message"]
    assert not path.exists()


def test_corrupt_database_fails(tmp_path: Path) -> None:
    path = tmp_path / "bad.db"
    path.write_bytes(b"not a database " * 50)

    database = by_name(run_checks(path, "--db", free_port(), env={}))["database"]

    assert database["level"] == "fail"
    assert "not a SQLite database" in database["message"] or "could not be read" in database["message"]


def test_environment_settings_are_reported(db: Path) -> None:
    env = {"DIFFKITSUNE_REDACT_KEYS": "ssn, pin", "DIFFKITSUNE_QUIET": "1"}

    checks = by_name(run_checks(db, "default", free_port(), env=env))

    assert "extra keys from DIFFKITSUNE_REDACT_KEYS: pin, ssn" in checks["redaction"]["message"]
    assert checks["warning"]["message"].startswith("off")
    assert checks["recording"]["message"] == "on"


def test_the_off_switch_is_reported(db: Path) -> None:
    checks = by_name(run_checks(db, "default", free_port(), env={"DIFFKITSUNE_DISABLED": "1"}))
    assert checks["recording"]["message"].startswith("off (DIFFKITSUNE_DISABLED is set)")


def test_doctor_never_changes_the_database(db: Path) -> None:
    before = db.read_bytes()

    run_checks(db, "default", free_port(), env={})

    assert db.read_bytes() == before
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 3


# CLI


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


def test_cli_doctor_output_and_exit_codes(db: Path, tmp_path: Path) -> None:
    port = free_port()
    code, output = run("--db", str(db), "doctor", "--port", str(port))

    lines = output.splitlines()
    assert code == 0
    assert lines[0].startswith("diffkitsune ") and "Python" in lines[0]
    assert any(line.startswith("ok    database") for line in lines)
    assert any(line.startswith("info  server") for line in lines)

    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database " * 50)
    code, output = run("--db", str(bad), "doctor", "--port", str(port))
    assert code == 1 and "fail  database" in output
