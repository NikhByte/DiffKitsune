"""Less common paths: odd server replies, odd terminals, and failure branches."""

import http.server
import io
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_server import LiveServer

from diffkitsune import cli, mcp_server, sdk, storage
from diffkitsune.sdk import Trace


def run(*argv: str, out: io.TextIOBase | None = None) -> tuple[int, str]:
    out = out or io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "diffkitsune.db"
    storage.init_db(path)
    return path


def add(db: Path, session_id: str, payloads: list) -> None:
    for seq, payload in enumerate(payloads):
        storage.insert_event(db, {"session_id": session_id, "session_name": "edge", "seq": seq,
                                  "step": f"s{seq}", "source_file": "e.py", "payload": payload})


@contextmanager
def fake_server(status: int, body: bytes):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        httpd.server_close()


# SDK: replies a real server never sends


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, b"not json", ("unavailable", "server_unavailable")),
        (201, b'{"status": "surprise"}', ("unavailable", "unexpected_response")),
        (201, b"[1, 2]", ("unavailable", "unexpected_response")),
        (400, b"not json", ("rejected", "http_400")),
        (500, b"{}", ("unavailable", "server_error")),
    ],
)
def test_unexpected_replies_become_statuses(status, body, expected, capsys, monkeypatch) -> None:
    monkeypatch.delenv("DIFFKITSUNE_QUIET", raising=False)
    with fake_server(status, body) as url:
        result = Trace("edge", url=url, timeout=5).capture("s", {"a": 1})

    assert (result["status"], result["error"]) == expected
    assert result["seq"] == 0
    assert capsys.readouterr().err == ""


def test_any_internal_error_becomes_unavailable(monkeypatch) -> None:
    trace = Trace("edge", url="http://127.0.0.1:9")

    def boom(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(trace, "_send", boom)

    assert trace.capture("s", {"a": 1}) == {"status": "unavailable", "session_id": trace.session_id,
                                            "seq": None, "error": "client_error"}


def test_very_long_source_path_falls_back_to_the_file_name(monkeypatch) -> None:
    long_dir = "/" + "d" * 600
    monkeypatch.setattr(sdk.os.path, "abspath", lambda _: f"{long_dir}/caller.py")
    monkeypatch.setattr(sdk.os.path, "relpath", lambda path: path)

    assert sdk._caller_source_file(0) == "caller.py"


def test_path_on_another_drive_stays_absolute(monkeypatch) -> None:
    def no_relpath(_):
        raise ValueError("different drive")

    monkeypatch.setattr(sdk.os.path, "abspath", lambda _: "/elsewhere/caller.py")
    monkeypatch.setattr(sdk.os.path, "relpath", no_relpath)

    assert sdk._caller_source_file(0) == "/elsewhere/caller.py"


# Server: a storage error that is not "busy"


def test_unexpected_storage_error_is_500_and_nothing_leaks(tmp_path: Path, monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise sqlite3.IntegrityError("constraint failed: secret-value")

    monkeypatch.setattr(storage, "insert_event", broken)
    with LiveServer(tmp_path / "d.db") as server:
        status, reply, raw = server.post({"session_id": "s", "session_name": "n", "seq": 0, "step": "a",
                                          "payload": {"x": "secret-value"}})

    assert status == 500
    assert reply == {"status": "error", "error": "internal_error",
                     "message": "the event could not be stored"}
    assert b"secret-value" not in raw


# CLI


def test_port_must_be_a_number(capsys) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.build_parser().parse_args(["up", "--port", "eighty"])

    assert exit_info.value.code == 2
    assert "port must be a number" in capsys.readouterr().err


def test_ascii_terminal_gets_plain_symbols(db: Path) -> None:
    add(db, "sess_a", [{"a": 1, "b": 1}, {"a": 2}])
    out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")

    code = cli.main(["--db", str(db), "diff", "sess_a"], out=out)
    out.flush()
    text = out.buffer.getvalue().decode("ascii")

    assert code == 0
    assert "> First mutation  seq 0 -> 1" in text
    assert "1 event" not in text and "2 events | 1 step changed" in text
    assert "    - /b  1" in text and "+- > First mutation" in text


def test_shrinking_array_lists_the_removed_items(db: Path) -> None:
    add(db, "sess_arr", [{"xs": [1, 2, 3]}, {"xs": [1]}])

    _, output = run("--db", str(db), "diff", "sess_arr")

    assert "− /xs/1  2" in output and "− /xs/2  3" in output


@pytest.mark.parametrize(
    ("payloads", "expected"),
    [([], "not_found: no session with id sess_v"),
     ([{"a": 1}], "insufficient_data: a diff needs at least two stored events"),
     ([{"a": 1}, {"a": 1}], "no_changes: every step has the same payload")],
)
def test_verbose_reports_every_status(db: Path, payloads, expected) -> None:
    add(db, "sess_v", payloads)

    code, output = run("--db", str(db), "diff", "sess_v", "--verbose")

    assert expected in output
    assert code == (1 if not payloads else 0)


def test_view_into_a_missing_folder_is_a_clear_error(db: Path, tmp_path: Path, capsys) -> None:
    add(db, "sess_w", [{"a": 1}, {"a": 2}])
    target = tmp_path / "no-such-folder" / "p.html"

    code, _ = run("--db", str(db), "view", "sess_w", "--out", str(target))

    assert code == 1
    assert capsys.readouterr().err.startswith(f"error: could not write {target}:")


# MCP: broken database and byte caps


@pytest.fixture
def corrupt(tmp_path: Path) -> Path:
    path = tmp_path / "corrupt.db"
    path.write_bytes(b"not a database " * 50)
    return path


def test_mcp_tools_report_unavailable_for_a_corrupt_database(corrupt: Path) -> None:
    expected = {"status": "unavailable", "error": "storage_unavailable",
                "message": "the database could not be read"}

    assert mcp_server.list_sessions_tool(corrupt) == expected
    assert mcp_server.diff_session_tool(corrupt, "sess_x") == expected


def test_list_sessions_is_cut_to_the_byte_cap(db: Path, monkeypatch) -> None:
    for index in range(5):
        add(db, f"sess_{index}", [{"a": index}])
    monkeypatch.setattr(mcp_server, "MAX_RESPONSE_BYTES", 400)

    response = mcp_server.list_sessions_tool(db, 5)

    assert response["truncated"] is True
    assert response["omitted"] == 5 - len(response["sessions"])
    assert 0 < len(response["sessions"]) < 5
    assert mcp_server._size(response) <= 400


def test_diff_cut_counts_its_own_truncation_fields(db: Path, monkeypatch) -> None:
    add(db, "sess_big", [{f"k{i:03}": 0 for i in range(200)}, {f"k{i:03}": 1 for i in range(200)}])
    full = mcp_server.diff_session_tool(db, "sess_big")
    monkeypatch.setattr(mcp_server, "MAX_RESPONSE_BYTES", mcp_server._size(full) - 1)

    cut = mcp_server.diff_session_tool(db, "sess_big")

    assert mcp_server._size(cut) <= mcp_server.MAX_RESPONSE_BYTES
    assert cut["truncated"] is True and cut["omitted"] == 200 - len(cut["differences"])
    assert cut["before"] == 0 and cut["after"] == 1 and "values_omitted" not in cut
