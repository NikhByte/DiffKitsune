"""Saving without a server: Trace(name) writes to the database itself."""

import asyncio
import json
import multiprocessing
import os
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from test_scrub_patterns import NEGATIVE, POSITIVE
from test_server import LiveServer, load_cases

from diffkitsune import Trace, sdk, storage
from diffkitsune.ingest import ingest
from diffkitsune.validation import MAX_REQUEST_BYTES, ValidationError


@pytest.fixture
def db(private_database: Path) -> Path:
    return private_database


def events(db: Path, trace: Trace) -> list[dict]:
    return storage.read_session_events(db, trace.session_id, read_only=True)


def script(code: str, db: Path, **options) -> subprocess.CompletedProcess:
    """Run a program of its own that has DiffKitsune installed and no server."""
    return subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True,
                          timeout=30, env={**os.environ, "DIFFKITSUNE_DB": str(db)}, **options)


# Where and when it saves


def test_a_trace_saves_without_a_server(db: Path, capsys) -> None:
    trace = Trace("checkout", timeout=5)
    assert not db.parent.exists()  # creating a Trace writes nothing

    results = [trace.capture("start", {"a": 1}), trace.capture("end", {"a": 2, "password": "hunter2"})]

    assert results == [{"status": "stored", "session_id": trace.session_id, "seq": n} for n in (0, 1)]
    stored = events(db, trace)
    assert [(e["seq"], e["step"], e["session_name"]) for e in stored] == [
        (0, "start", "checkout"), (1, "end", "checkout")]
    assert stored[1]["payload"] == {"a": 2, "password": "[REDACTED]"}
    assert Path(stored[0]["source_file"]).name == "test_direct_save.py" and stored[0]["source_line"]
    assert capsys.readouterr().err == ""
    assert os.stat(db).st_mode & 0o077 == 0


def test_the_default_database_is_in_the_home_folder(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DIFFKITSUNE_DB")
    monkeypatch.setenv("HOME", str(tmp_path))
    trace = Trace("home", timeout=5)
    assert trace.capture("s", {})["status"] == "stored"
    assert len(events(tmp_path / ".diffkitsune" / "diffkitsune.db", trace)) == 1


def test_a_relative_path_stays_put_when_the_program_changes_folder(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DIFFKITSUNE_DB", "runs.db")
    trace = Trace("relative", timeout=5)
    trace.capture("a", {})
    monkeypatch.chdir(tmp_path / "elsewhere")
    trace.capture("b", {})
    assert len(events(tmp_path / "runs.db", trace)) == 2


def test_extra_redacted_keys_are_read_when_the_trace_is_created(db: Path, monkeypatch) -> None:
    monkeypatch.setenv("DIFFKITSUNE_REDACT_KEYS", "ssn")
    trace = Trace("keys", timeout=5)
    monkeypatch.delenv("DIFFKITSUNE_REDACT_KEYS")
    trace.capture("s", {"SSN": "078-05-1120", "plan": "pro"})
    assert events(db, trace)[0]["payload"] == {"SSN": "[REDACTED]", "plan": "pro"}


def test_a_url_still_uses_the_server(tmp_path: Path, db: Path) -> None:
    served = tmp_path / "served.db"
    with LiveServer(served) as server:
        trace = Trace("url", url=f"http://127.0.0.1:{server.port}", timeout=5)
        assert trace.capture("s", {})["status"] == "stored"
    assert len(events(served, trace)) == 1 and not db.exists()


def test_the_first_save_upgrades_an_older_database(db: Path) -> None:
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as connection:
        connection.executescript(storage.migration_sql())
        connection.execute("PRAGMA user_version = 1")
    trace = Trace("upgrade", timeout=5)
    assert trace.capture("s", {})["status"] == "stored"
    with closing(sqlite3.connect(db)) as connection:
        assert storage.schema_version(connection) == storage.SCHEMA_VERSION


def test_a_snapshot_survives_the_program_being_killed(db: Path) -> None:
    done = script("""
        import os
        from diffkitsune import Trace
        trace = Trace("killed", timeout=5)
        assert all(trace.capture("s", {"n": n})["status"] == "stored" for n in range(5))
        print(trace.session_id, flush=True)
        os.kill(os.getpid(), 9)
    """, db)
    assert len(storage.read_session_events(db, done.stdout.strip(), read_only=True)) == 5


# The same answers as the server


def both(tmp_path: Path, bodies: list[bytes], extra: frozenset[str] = frozenset()) -> None:
    """Send the same bodies through a server and directly; results and rows must match."""
    served, direct = tmp_path / "served.db", tmp_path / "direct.db"
    with LiveServer(served, redact_keys=extra) as server:
        for body in bodies:
            _, reply, _ = server.request("POST", "/api/telemetry", body)
            try:
                result = ingest(body, direct, extra, wait=5)
            except ValidationError as error:
                result = {"status": "rejected", "error": error.code, "message": error.message}
            assert result == reply
    assert rows(served) == rows(direct)


def rows(db: Path) -> list[tuple]:
    if not db.exists():
        return []
    with closing(sqlite3.connect(db)) as connection:
        return connection.execute(
            "SELECT session_id, seq, session_name, step, source_file, source_line, payload_json, "
            "content_hash FROM events ORDER BY 1, 2").fetchall()


def event(seq: int = 0, **changes) -> bytes:
    body = {"session_id": "sess_p", "session_name": "n", "seq": seq, "step": "s", "payload": {}, **changes}
    return json.dumps(body).encode()


def test_contract_cases_match_the_server(tmp_path: Path) -> None:
    cases = load_cases()
    bodies = [json.dumps(e).encode() for e in cases["acceptance_session"]["events"]]
    bodies += [json.dumps(case["request"]).encode() for case in cases["request_cases"] if "request" in case]
    both(tmp_path, bodies + bodies[:1])


def test_refusals_match_the_server(tmp_path: Path) -> None:
    both(tmp_path, [
        event(), event(), event(step="other"), event(1, source_line=3), event(1, source_line=4),
        event(2, source_line=0), event(step=""), event(step="s" * 101), event(-1), event(unknown=1),
        event(payload=[1]), b"{", b"\xff", b'{"a": 1, "a": 2}', b'{"payload": NaN}', b"[" * 100_000,
        event(3, payload={"deep": json.loads("[" * 900 + "]" * 900)}), event(4, payload={"lone": "\ud800"}),
    ])


def test_redaction_matches_the_server(tmp_path: Path) -> None:
    samples = list({**POSITIVE, **NEGATIVE}.values())
    payloads = [{"note": value, "nested": [{"deep": value}], "Token": "t", "ssn": "s"} for value in samples]
    both(tmp_path, [event(seq, payload=payload) for seq, payload in enumerate(payloads)], frozenset({"ssn"}))


def test_no_secret_reaches_the_files_or_standard_error(db: Path, capsys) -> None:
    trace = Trace("secrets", timeout=5)
    for name, secret in POSITIVE.items():
        assert trace.capture(name, {"note": secret, "password": "hunter2-" + name})["status"] == "stored"
    err = capsys.readouterr().err.encode()
    written = [path.read_bytes() for path in db.parent.iterdir()]
    assert len(written) >= 2  # the database and its -wal file
    for secret in [*POSITIVE.values(), "hunter2"]:
        needle = secret.split("\n")[0].encode()
        assert not any(needle in data for data in [*written, err])


def test_an_oversized_payload_is_rejected(db: Path) -> None:
    trace = Trace("big", timeout=5)
    result = trace.capture("s", {"blob": "x" * MAX_REQUEST_BYTES})
    assert (result["status"], result["error"]) == ("rejected", "payload_too_large")
    assert trace.capture("s", {})["status"] == "stored"
    assert len(events(db, trace)) == 1


def test_a_scrubbing_failure_stores_nothing(db: Path, monkeypatch, capsys) -> None:
    def broken(*_):
        raise KeyError("hunter2")

    monkeypatch.setattr(storage, "scrub", broken)
    trace = Trace("scrub", timeout=5)
    result = trace.capture("s", {"password": "hunter2"})
    assert (result["status"], result["error"]) == ("rejected", "scrub_failed")
    assert "hunter2" not in json.dumps(result) + capsys.readouterr().err


# Never holding up the program


def failing(trace: Trace, capsys, error: str, limit: float = 2.0) -> str:
    """Capture twice; both must fail as `error`, in time, with one warning between them."""
    started = time.monotonic()
    results = [trace.capture("s", {"password": "hunter2"}) for _ in range(2)]
    assert time.monotonic() - started < limit
    assert [(r["status"], r["error"]) for r in results] == [("unavailable", error)] * 2
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith(f"diffkitsune: could not save a snapshot of session {trace.session_id} to ")
    assert "hunter2" not in line
    return line


def test_a_locked_database_times_out(db: Path, capsys) -> None:
    storage.resolve_db_path()
    storage.init_db(db)
    trace = Trace("locked")
    with closing(sqlite3.connect(db, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        failing(trace, capsys, "storage_timeout")
    time.sleep(0.3)
    assert trace.capture("after", {})["status"] == "stored"


def test_a_stalled_disk_never_holds_up_the_program(db: Path, capsys, monkeypatch) -> None:
    release, calls = threading.Event(), []
    real = storage.insert_event_direct

    def stalled(*args):
        calls.append(args)
        release.wait(20)
        return real(*args)

    monkeypatch.setattr(storage, "insert_event_direct", stalled)
    trace = Trace("stalled", timeout=0.1)
    started = time.monotonic()
    results = [trace.capture("s", {"n": n}) for n in range(50)]
    assert time.monotonic() - started < 2
    assert {(r["status"], r["error"]) for r in results} == {("unavailable", "storage_timeout")}
    assert len(calls) == 1  # one thread waits; the rest did not pile up behind it
    assert "no answer within 0.1 s, so it may or may not be recorded" in capsys.readouterr().err

    release.set()
    deadline = time.monotonic() + 10
    while trace._stuck and time.monotonic() < deadline:
        time.sleep(0.01)
    trace.timeout = 5
    assert trace.capture("s", {})["status"] == "stored"
    assert [e["seq"] for e in events(db, trace)] == [0, 50]


def test_a_file_that_is_not_a_database(db: Path, capsys) -> None:
    db.parent.mkdir()
    db.write_bytes(b"not a database" * 100)
    assert "file is not a database" in failing(Trace("damaged"), capsys, "storage_unavailable")
    assert db.read_bytes() == b"not a database" * 100


def test_a_folder_that_cannot_be_created(tmp_path: Path, monkeypatch, capsys) -> None:
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("DIFFKITSUNE_DB", str(tmp_path / "file" / "d.db"))
    failing(Trace("no folder"), capsys, "storage_unavailable")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_a_read_only_folder(tmp_path: Path, monkeypatch, capsys) -> None:
    folder = tmp_path / "ro"
    folder.mkdir(mode=0o500)
    monkeypatch.setenv("DIFFKITSUNE_DB", str(folder / "d.db"))
    assert "unable to open database file" in failing(Trace("read only"), capsys, "storage_unavailable")


def test_no_home_folder(monkeypatch, capsys) -> None:
    monkeypatch.delenv("DIFFKITSUNE_DB")
    monkeypatch.setattr(Path, "expanduser", lambda _: (_ for _ in ()).throw(RuntimeError("no home")))
    assert "set DIFFKITSUNE_DB" in failing(Trace("homeless"), capsys, "storage_unavailable")


def test_a_newer_database_is_left_alone(db: Path, capsys) -> None:
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("PRAGMA user_version = 9")
    assert "upgrade DiffKitsune" in failing(Trace("newer"), capsys, "schema_too_new")


def test_a_full_disk_is_reported_and_earlier_snapshots_stay(db: Path) -> None:
    # A limit on file size fails writes the way a full disk does.
    done = script("""
        import resource, signal
        from diffkitsune import Trace
        trace = Trace("full", timeout=5)
        assert trace.capture("first", {"n": 0})["status"] == "stored"
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (200_000, 200_000))
        results = [trace.capture("s", {"blob": "x" * 50_000}) for _ in range(8)]
        assert results[-1]["status"] == "unavailable", results
        assert results[-1]["error"] == "storage_unavailable", results
        print(trace.session_id, sum(r["status"] == "stored" for r in results) + 1)
    """, db)
    assert done.returncode == 0, done.stderr
    session_id, stored = done.stdout.split()
    assert done.stderr.count("could not save a snapshot") == 1
    assert "cannot rollback" not in done.stderr
    assert len(storage.read_session_events(db, session_id, read_only=True)) == int(stored)


def test_no_threads_left_to_start(monkeypatch, capsys) -> None:
    def refuse(_):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    assert "can't start new thread" in failing(Trace("threads"), capsys, "storage_unavailable")


def test_quiet_turns_the_warning_off(tmp_path: Path, monkeypatch, capsys) -> None:
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("DIFFKITSUNE_DB", str(tmp_path / "file" / "d.db"))
    monkeypatch.setenv("DIFFKITSUNE_QUIET", "1")
    assert Trace("quiet").capture("s", {})["status"] == "unavailable"
    assert capsys.readouterr().err == ""


def test_the_off_switch_writes_nothing(db: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DIFFKITSUNE_DISABLED", "1")
    trace = Trace("off")
    result = trace.capture("s", {"a": 1})
    assert (result["status"], result["seq"], result["error"]) == ("unavailable", None, "disabled")
    assert trace.step("n")(lambda: 5)() == 5
    assert Trace("off", url="http://127.0.0.1:9").capture("s", {})["error"] == "disabled"
    assert capsys.readouterr().err == "" and not db.parent.exists()

    monkeypatch.setenv("DIFFKITSUNE_DISABLED", "0")
    trace.timeout = 5
    assert trace.capture("s", {})["seq"] == 0


# Threads, processes, async code and exit


def test_threads_sharing_a_trace_lose_nothing(db: Path) -> None:
    shared = Trace("shared", timeout=10)
    results: list[dict] = []

    def work() -> None:
        results.extend(shared.capture("s", {"n": n}) for n in range(25))

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [r["status"] for r in results] == ["stored"] * 200
    assert [e["seq"] for e in events(db, shared)] == list(range(200))


def test_programs_creating_one_database_together_lose_nothing_silently(db: Path) -> None:
    code = """
        import sys
        from diffkitsune import Trace
        trace = Trace("together")
        sys.stdin.readline()  # every program starts on the same signal
        stored = [r["seq"] for r in (trace.capture("s", {"n": n}) for n in range(25))
                  if r["status"] == "stored"]
        print(trace.session_id, *stored)
    """
    running = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(code)], text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={**os.environ, "DIFFKITSUNE_DB": str(db)}) for _ in range(8)]
    time.sleep(0.5)
    for program in running:
        program.stdin.write("\n")
        program.stdin.flush()
    for program in running:
        out, err = program.communicate(timeout=30)
        assert program.returncode == 0, err
        session_id, *stored = out.split()
        found = {e["seq"] for e in storage.read_session_events(db, session_id, read_only=True)}
        assert set(map(int, stored)) <= found
        # A busy machine may run into the time limit, but never without saying so.
        assert len(stored) == 25 or "could not save a snapshot" in err


def test_a_forked_child_can_capture(db: Path) -> None:
    trace = Trace("fork", timeout=5)
    trace._stuck = 1  # as if a save were stalled in a thread the child will not have
    trace._lock.acquire()  # and another thread held the lock at that moment

    def child(queue) -> None:
        trace._next_seq = 10
        queue.put(trace.capture("child", {})["status"])

    context = multiprocessing.get_context("fork")
    queue = context.Queue()
    process = context.Process(target=child, args=(queue,))
    process.start()
    try:
        assert queue.get(timeout=10) == "stored"
    finally:
        process.join(10)
    assert [e["seq"] for e in events(db, trace)] == [10]


def test_async_code_can_capture(db: Path) -> None:
    trace = Trace("async", timeout=5)

    @trace.step("fetched")
    async def fetch(n: int) -> dict:
        await asyncio.sleep(0)
        return {"n": n}

    async def main() -> list[dict]:
        return await asyncio.gather(*(fetch(n) for n in range(5)))

    assert asyncio.run(main()) == [{"n": n} for n in range(5)]
    assert len(events(db, trace)) == 5


def test_capturing_while_the_program_exits(db: Path) -> None:
    done = script("""
        import atexit
        from diffkitsune import Trace
        trace = Trace("exit", timeout=5)
        atexit.register(lambda: print(trace.session_id, trace.capture("bye", {})["status"]))
    """, db)
    assert (done.returncode, done.stderr) == (0, "")
    session_id, status = done.stdout.split()
    assert status == "stored"
    assert len(storage.read_session_events(db, session_id, read_only=True)) == 1


# Cost


def test_importing_the_package_loads_no_database_code(db: Path) -> None:
    done = script("""
        import sys
        from diffkitsune import Trace
        Trace("url", url="http://127.0.0.1:8420")
        print("sqlite3" in sys.modules, "diffkitsune.storage" in sys.modules)
    """, db)
    assert done.stdout.split() == ["False", "False"]


def test_saves_do_not_wait_for_the_disk_every_time(db: Path) -> None:
    trace = Trace("wal", timeout=5)
    trace.capture("s", {})
    with closing(storage.connect(db, relaxed=True)) as connection:
        assert connection.execute("PRAGMA synchronous").fetchone() == (1,)
    assert db.with_name(db.name + "-wal").stat().st_size > 0  # not emptied on every close


def wal_size(db: Path) -> int:
    return db.with_name(db.name + "-wal").stat().st_size


def test_the_wal_starts_over_in_a_long_session(db: Path) -> None:
    trace = Trace("long", timeout=5)
    for n in range(150):  # about 15 MB
        assert trace.capture("s", {"n": n, "blob": "x" * 100_000})["status"] == "stored"
    assert wal_size(db) < 2 * storage.WAL_LIMIT_BYTES
    assert len(events(db, trace)) == 150


def test_a_large_wal_left_by_other_programs_is_emptied(db: Path) -> None:
    storage.resolve_db_path()
    storage.init_db(db)
    with closing(storage.connect(db, relaxed=True)) as connection:
        connection.execute("PRAGMA wal_autocheckpoint = 0")
        storage._write_rows(connection, [
            storage._row({"session_id": "left", "session_name": "n", "seq": n, "step": "s",
                          "payload": {"blob": "x" * 200_000}}, frozenset()) for n in range(25)])
    assert wal_size(db) > storage.WAL_LIMIT_BYTES
    trace = Trace("next", timeout=5)
    assert trace.capture("s", {})["status"] == "stored"
    assert wal_size(db) < 100_000
    assert len(storage.read_session_events(db, "left")) == 25


def test_a_replaced_database_file_is_noticed(db: Path) -> None:
    trace = Trace("replaced", timeout=5)
    trace.capture("before", {})
    for path in list(db.parent.iterdir()):
        path.unlink()
    assert trace.capture("after", {})["status"] == "stored"
    assert [e["step"] for e in events(db, trace)] == ["after"]
    assert storage._held[str(db)][0][1] == db.stat().st_ino


def test_no_connection_is_carried_into_a_forked_process(db: Path) -> None:
    Trace("fork", timeout=5).capture("s", {})
    assert storage._held
    os.waitpid(os.posix_spawn(sys.executable, [sys.executable, "-c", ""], os.environ), 0)
    assert storage._held  # starting another program is not a fork of this one
    child = os.fork()
    if child == 0:
        os._exit(1 if storage._held else 0)
    assert os.waitpid(child, 0)[1] == 0
    assert not storage._held


def test_idle_connections_are_bounded_and_the_oldest_is_closed(tmp_path: Path) -> None:
    storage._let_go()
    paths = [tmp_path / f"{number}.db" for number in range(storage.MAX_HELD + 4)]
    event = {"session_id": "s", "session_name": "n", "seq": 0, "step": "a", "payload": {}}

    def save(path: Path) -> None:
        assert storage.insert_event_direct(path, event, frozenset(), 5)["status"] in ("stored", "duplicate")

    for path in paths[:storage.MAX_HELD]:
        save(path)
    oldest, second = (storage._held[str(path)][1] for path in paths[:2])
    save(paths[0])  # used again, so the second is now the oldest
    assert storage._held[str(paths[0])][1] is oldest
    save(paths[storage.MAX_HELD])
    assert str(paths[1]) not in storage._held
    with pytest.raises(sqlite3.ProgrammingError):
        second.execute("SELECT 1")
    for path in paths:
        save(path)
    assert list(storage._held) == [str(path) for path in paths[-storage.MAX_HELD:]]
    open_files = {os.path.realpath(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd")}
    assert not any(name.startswith(str(path)) for path in paths[:4] for name in open_files)
    storage._let_go()


def test_a_database_that_cannot_be_examined_is_not_held(tmp_path: Path) -> None:
    storage._hold_open(tmp_path / "missing.db")
    assert str(tmp_path / "missing.db") not in storage._held
    assert not (tmp_path / "missing.db").exists()


def test_storage_loads_where_processes_cannot_fork() -> None:
    # The standard library is loaded first, because parts of it expect the function too.
    code = ("import os, diffkitsune.scrub, importlib.resources, logging, sqlite3, threading\n"
            "del os.register_at_fork\nimport diffkitsune.storage as s; print(s.MAX_HELD)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert (done.stdout, done.stderr) == ("8\n", "")


def test_unexpected_errors_name_only_their_type() -> None:
    assert sdk._describe(ValueError("hunter2"), 1) == ("client_error", "ValueError")
