import io
import json
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

import pytest

from diffkitsune import cli, storage

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "diffkitsune.db"
    storage.init_db(path)
    for event in load_cases()["acceptance_session"]["events"]:
        storage.insert_event(path, event)
    return path


# diff


def test_diff_compact_layout(db: Path) -> None:
    code, output = run("--db", str(db), "diff", "sess_acceptance_001")

    assert code == 0
    assert "DIFFKITSUNE REPORT" in output
    assert "checkout  sess_acceptance_001" in output
    assert "3 events \u00b7 1 step changed \u00b7 3 changes \u00b7 no gaps" in output
    assert "Run health:" in output
    first = output.index("First mutation")
    assert "seq 1 \u2192 2  billing_failed  file_c.py" in output[first:]
    assert '~ /user/role  "admin" \u2192 null (type changed)' in output[first:]
    assert "THINGS TO WORRY ABOUT" in output
    assert "SHARE WITH CODING AGENT" in output
    assert "1 \u2192 2  billing_failed  file_c.py" in output
    assert '~ /user/role      "admin" \u2192 null (type)' in output
    assert '\u2212 /user/plan      "pro"' in output
    assert "+ /user/discount  0" in output
    assert "\033[" not in output
    flat = " ".join(line.strip("\u2502 ") for line in output.splitlines())
    assert f"diffkitsune --db {db} diff sess_acceptance_001 --json" in flat
    assert "sess_acceptance_001 --verbose" in flat


def test_diff_shows_only_changed_array_items(db: Path) -> None:
    payloads = [{"board": [" ", " ", " "]}, {"board": [" ", "X", " ", {"k": 1}]},
                {"board": [" ", "X", " ", {"k": 2}]}]
    for seq, payload in enumerate(payloads):
        storage.insert_event(db, {"session_id": "arr", "session_name": "arr", "seq": seq,
                                  "step": f"s{seq}", "source_file": None, "payload": payload})

    _, output = run("--db", str(db), "diff", "arr")

    assert '~ /board/1    " " \u2192 "X"' in output
    assert '+ /board/3    {"k": 1}' in output
    assert "~ /board/3/k  1 \u2192 2" in output
    assert '[" "' not in output


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_diff_uses_colour_only_on_a_terminal(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    out = _Terminal()
    cli.main(["--db", str(db), "diff", "sess_acceptance_001"], out=out)
    assert "\033[32;1m+\033[0m" in out.getvalue()

    monkeypatch.setenv("NO_COLOR", "1")
    out = _Terminal()
    cli.main(["--db", str(db), "diff", "sess_acceptance_001"], out=out)
    assert "\033[" not in out.getvalue()


def test_verbose_diff_shows_first_mutation_before_all_differences(db: Path) -> None:
    code, output = run("--db", str(db), "diff", "sess_acceptance_001", "--verbose")

    assert code == 0
    first = output.index("First mutation")
    listing = output.index("All differences")
    assert first < listing
    head = output[first:listing]
    assert "step:    billing_failed" in head
    assert "file:    file_c.py" in head
    assert "seq:     1 -> 2" in head
    assert "path:    /user/role" in head
    assert "before:  \"admin\"" in head
    tail = output[listing:]
    assert tail.index("/user/discount") < tail.index("/user/plan") < tail.index("/user/role")
    assert 'type_changed  /user/role  "admin" -> null' in tail
    assert 'removed       /user/plan  "pro" -> (missing)' in tail


def test_diff_output_is_identical_on_repeat_runs(db: Path) -> None:
    assert run("--db", str(db), "diff", "sess_acceptance_001") == run(
        "--db", str(db), "diff", "sess_acceptance_001"
    )


def test_diff_never_shows_scrubbed_secrets(db: Path) -> None:
    _, output = run("--db", str(db), "diff", "sess_acceptance_001")

    assert "fake-" not in output


def test_unknown_session_is_not_found_with_nonzero_exit(db: Path) -> None:
    code, output = run("--db", str(db), "diff", "missing")

    assert code == 1
    assert "not_found" in output


def test_single_event_session_is_insufficient_data(db: Path) -> None:
    storage.insert_event(db, {"session_id": "one", "session_name": "solo", "seq": 0,
                              "step": "only", "source_file": None, "payload": {}})

    code, output = run("--db", str(db), "diff", "one")

    assert code == 0
    assert "insufficient_data" in output


def test_identical_events_are_no_changes(db: Path) -> None:
    for seq in range(2):
        storage.insert_event(db, {"session_id": "same", "session_name": "same", "seq": seq,
                                  "step": f"s{seq}", "source_file": None, "payload": {"a": 1}})

    code, output = run("--db", str(db), "diff", "same")

    assert code == 0
    assert "no_changes" in output


def test_diff_reports_gaps_and_truncation(db: Path) -> None:
    for seq in (0, 3):
        storage.insert_event(db, {"session_id": "gappy", "session_name": "g", "seq": seq,
                                  "step": f"s{seq}", "source_file": None,
                                  "payload": {"a": seq, "b": seq}})

    for extra in ([], ["--verbose"]):
        _, output = run("--db", str(db), "diff", "gappy", "--max", "1", *extra)

        assert "gap: no events between seq 0 and 3" in output
        assert "truncated: 1 more differences not shown" in output


# sessions


def test_sessions_lists_recorded_sessions(db: Path) -> None:
    code, output = run("--db", str(db), "sessions")

    assert code == 0
    assert "sess_acceptance_001" in output
    assert "checkout" in output
    assert output.splitlines()[0].startswith("SESSION")


def test_sessions_respects_limit(db: Path) -> None:
    storage.insert_event(db, {"session_id": "other", "session_name": "o", "seq": 0,
                              "step": "s", "source_file": None, "payload": {}})

    _, output = run("--db", str(db), "sessions", "--limit", "1")

    assert len(output.splitlines()) == 2


# Database path


def test_missing_database_is_not_created_by_read_commands(tmp_path: Path) -> None:
    path = tmp_path / "nothing.db"

    assert run("--db", str(path), "sessions") == (0, "No sessions recorded yet.\n")
    assert run("--db", str(path), "diff", "x")[0] == 1
    assert not path.exists()


def test_db_flag_wins_over_environment(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DIFFKITSUNE_DB", str(tmp_path / "env.db"))

    _, output = run("--db", str(db), "sessions")

    assert "sess_acceptance_001" in output


def test_environment_is_used_without_db_flag(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DIFFKITSUNE_DB", str(db))

    _, output = run("sessions")

    assert "sess_acceptance_001" in output


# up


def test_up_starts_the_server_on_localhost_with_resolved_db(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    monkeypatch.setattr("diffkitsune.server.run", lambda path, port: calls.append((path, port)))

    assert run("--db", str(db), "up", "--port", "9000")[0] == 0
    assert run("--db", str(db), "up")[0] == 0
    assert calls == [(db, 9000), (db, 8420)]



def test_up_on_a_taken_port_is_one_clear_error(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        code = cli.main(["--db", str(db), "up", "--port", str(port)])

    err = capsys.readouterr().err
    assert code == 1
    assert err.splitlines() == [
        f"error: port {port} is already in use. Is DiffKitsune already running? "
        f"Check with: diffkitsune doctor --port {port}, or pick another port with --port"
    ]


def test_ctrl_c_stops_the_server_without_a_traceback(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [sys.executable, "-c", "import sys; from diffkitsune.cli import main; sys.exit(main())",
               "--db", str(tmp_path / "stop.db"), "up", "--port", str(port)]
    server = subprocess.Popen(command, stderr=subprocess.PIPE, text=True)
    try:
        # Older uvicorn skips its clean shutdown if stopped before it is serving.
        deadline = time.monotonic() + 10
        while True:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/openapi.json", timeout=5).close()
                break
            except urllib.error.HTTPError:
                break  # any answer means it is serving
            except OSError:
                assert server.poll() is None and time.monotonic() < deadline, "server did not start"
                time.sleep(0.05)
        server.send_signal(signal.SIGINT)
        _, log = server.communicate(timeout=10)
    finally:
        server.kill()

    assert server.returncode == 0, log
    assert "Finished server process" in log
    assert "Traceback" not in log


def test_bind_returns_a_bound_socket_on_a_free_port() -> None:
    from diffkitsune.server import bind

    with bind("127.0.0.1", 0) as sock:
        assert sock.getsockname()[0] == "127.0.0.1"
        assert sock.getsockname()[1] > 0

# Invalid arguments


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["unknown"],
        ["diff"],
        ["up", "--port", "0"],
        ["up", "--port", "70000"],
        ["sessions", "--limit", "0"],
        ["sessions", "--limit", "101"],
        ["diff", "x", "--max", "abc"],
    ],
)
def test_invalid_arguments_exit_nonzero(argv: list[str], tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--db", str(tmp_path / "x.db"), *argv])

    assert caught.value.code == 2


def test_module_entry_point_exit_code(db: Path) -> None:
    found = subprocess.run(
        [sys.executable, "-m", "diffkitsune.cli", "--db", str(db), "diff", "sess_acceptance_001"],
        capture_output=True, text=True,
    )
    missing = subprocess.run(
        [sys.executable, "-m", "diffkitsune.cli", "--db", str(db), "diff", "nope"],
        capture_output=True, text=True,
    )

    assert found.returncode == 0
    assert "First mutation" in found.stdout
    assert missing.returncode == 1


# Read-only commands never write


@pytest.mark.parametrize(
    "argv",
    [
        ["sessions"],
        ["sessions", "--name", "x"],
        ["diff", "sess_x"],
        ["show", "sess_x"],
        ["compare", "sess_a", "sess_b"],
        ["export", "sess_x"],
        ["doctor", "--port", "1"],
    ],
)
def test_read_only_commands_create_no_database_folder(
    argv: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("DIFFKITSUNE_DB", raising=False)
    monkeypatch.chdir(tmp_path)

    cli.main(argv, out=io.StringIO())

    assert not (tmp_path / ".diffkitsune").exists()


def test_read_only_commands_leave_a_rollback_journal_database_alone(tmp_path: Path) -> None:
    # A database that is not in WAL mode stays that way when it is only read.
    db = tmp_path / "plain.db"
    storage.init_db(db)
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")
    for argv in (["sessions"], ["diff", "sess_x"]):
        cli.main(["--db", str(db), *argv], out=io.StringIO())
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)
