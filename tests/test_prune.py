import io
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from diffkitsune import cli, storage


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def add(db: Path, session_id: str, events: int = 2, at: str | None = None) -> None:
    for seq in range(events):
        storage.insert_event(db, {"session_id": session_id, "session_name": f"run {session_id}", "seq": seq,
                                  "step": "s", "source_file": "a.py", "payload": {"n": seq}})
    if at is not None:
        with closing(storage.connect(db)) as connection:
            connection.execute("UPDATE events SET created_at_utc = ? WHERE session_id = ?", (at, session_id))


def ids(db: Path) -> list[str]:
    return [row["session_id"] for row in storage.list_sessions(db, 100)]


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    add(path, "old", 3, at="2020-01-01T00:00:00.000Z")
    add(path, "older", 1, at="2019-01-01T00:00:00.000Z")
    add(path, "new", 2)
    return path


def test_older_than_deletes_only_old_sessions(db: Path) -> None:
    code, output = run("--db", str(db), "prune", "--older-than", "30d")
    assert code == 0
    assert ids(db) == ["new"]
    assert "old" in output and "older" in output
    assert output.rstrip().endswith("Deleted 2 sessions (4 events).")


def test_keep_saves_the_newest_sessions(db: Path) -> None:
    code, output = run("--db", str(db), "prune", "--keep", "2")
    assert code == 0
    assert ids(db) == ["new", "old"]
    assert output.rstrip().endswith("Deleted 1 session (1 event).")


def test_rules_combine(db: Path) -> None:
    run("--db", str(db), "prune", "--older-than", "1d", "--keep", "2")
    assert ids(db) == ["new", "old"]


def test_keep_zero_deletes_everything(db: Path) -> None:
    run("--db", str(db), "prune", "--keep", "0")
    assert ids(db) == []


def test_session_ids(db: Path) -> None:
    code, output = run("--db", str(db), "prune", "new", "older", "new")
    assert code == 0
    assert ids(db) == ["old"]
    assert "Deleted 2 sessions (3 events)." in output


def test_unknown_session_deletes_nothing(db: Path) -> None:
    code, output = run("--db", str(db), "prune", "old", "nope")
    assert code == 1
    assert output == "not_found: no session with id nope; nothing deleted\n"
    assert ids(db) == ["new", "old", "older"]


def test_dry_run_deletes_nothing(db: Path) -> None:
    code, output = run("--db", str(db), "prune", "--older-than", "4w", "--dry-run")
    assert code == 0
    assert output.rstrip().endswith("Would delete 2 sessions (4 events); nothing deleted.")
    assert ids(db) == ["new", "old", "older"]


def test_nothing_to_delete(db: Path) -> None:
    assert run("--db", str(db), "prune", "--keep", "10") == (0, "No sessions to delete.\n")


def test_missing_database(tmp_path: Path) -> None:
    missing = str(tmp_path / "none.db")
    assert run("--db", missing, "prune", "--older-than", "1h") == (0, "No sessions to delete.\n")
    assert run("--db", missing, "prune", "s1")[0] == 1
    assert not Path(missing).exists()


@pytest.mark.parametrize(
    "argv",
    [[], ["--older-than", "7"], ["--older-than", "0d"], ["--older-than", "3y"], ["--keep", "-1"],
     ["s1", "--keep", "1"], ["s1", "--older-than", "1d"]],
)
def test_bad_arguments(tmp_path: Path, argv: list[str], capsys) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["--db", str(tmp_path / "d.db"), "prune", *argv])
    assert raised.value.code == 2


def size(db: Path) -> int:
    wal = Path(str(db) + "-wal")
    return db.stat().st_size + (wal.stat().st_size if wal.exists() else 0)


def test_space_is_given_back(tmp_path: Path) -> None:
    db = tmp_path / "big.db"
    storage.init_db(db)
    for seq in range(200):
        storage.insert_event(db, {"session_id": "big", "session_name": "b", "seq": seq, "step": "s",
                                  "payload": {"blob": "x" * 4000}})
    before = size(db)
    run("--db", str(db), "prune", "big")
    after = size(db)
    assert after < before / 10
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone() == (0,)


def test_storage_needs_a_rule(db: Path) -> None:
    with pytest.raises(ValueError):
        storage.prune_sessions(db)
    with pytest.raises(ValueError):
        storage.prune_sessions(db, keep=-1)


def test_corrupt_database(tmp_path: Path, capsys) -> None:
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)
    assert run("--db", str(bad), "prune", "--keep", "1")[0] == 1
    assert "could not read the database" in capsys.readouterr().err


def test_failure_rolls_back(db: Path, monkeypatch) -> None:
    real_connect = storage.connect

    class Failing:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args):
            return self.connection.execute(sql, *args)

        def executemany(self, *args):
            raise sqlite3.OperationalError("disk I/O error")

        def close(self):
            self.connection.close()

    monkeypatch.setattr(storage, "connect", lambda *a, **k: Failing(real_connect(*a, **k)))
    with pytest.raises(sqlite3.OperationalError):
        storage.prune_sessions(db, keep=0)
    monkeypatch.undo()
    assert ids(db) == ["new", "old", "older"]
