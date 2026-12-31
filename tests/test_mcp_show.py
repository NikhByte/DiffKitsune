from pathlib import Path

import pytest

from diffkitsune import mcp_server, storage


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    payloads = [{"user": {"role": "admin", "a/b": 1}, "items": [10, 20]},
                {"user": {"role": None, "a/b": 1}, "items": [10, 20, 30]}]
    for seq, payload in enumerate(payloads):
        storage.insert_event(path, {"session_id": "sess_s", "session_name": "shop", "seq": seq,
                                    "step": ["start", "billing"][seq], "source_file": "app.py",
                                    "payload": payload})
    return path


def test_without_seq_lists_the_steps(db: Path) -> None:
    result = mcp_server.show_session_tool(db, "sess_s")

    assert result["status"] == "ok" and result["session_name"] == "shop"
    assert [(s["seq"], s["step"], s["source_file"]) for s in result["steps"]] == [
        (0, "start", "app.py"), (1, "billing", "app.py")]
    assert all("created_at_utc" in s for s in result["steps"])
    assert result["truncated"] is False


def test_with_seq_returns_the_stored_payload(db: Path) -> None:
    result = mcp_server.show_session_tool(db, "sess_s", seq=1)

    assert result == {"status": "ok", "session_id": "sess_s", "seq": 1, "step": "billing",
                      "source_file": "app.py", "source_line": None, "path": "",
                      "value": {"user": {"role": None, "a/b": 1}, "items": [10, 20, 30]}}


@pytest.mark.parametrize(("path", "value"), [("/user/role", None), ("/user/a~1b", 1), ("/items/2", 30)])
def test_with_a_path_returns_one_value(db: Path, path, value) -> None:
    result = mcp_server.show_session_tool(db, "sess_s", seq=1, path=path)

    assert (result["status"], result["path"], result["value"]) == ("ok", path, value)


@pytest.mark.parametrize(("kwargs", "error"), [
    ({"session_id": "sess_nope"}, "not_found"),
    ({"session_id": "sess_s", "seq": 7}, "seq_not_found"),
    ({"session_id": "sess_s", "seq": 0, "path": "/items/9"}, "path_not_found"),
    ({"session_id": "sess_s", "seq": 0, "path": "/items/01"}, "path_not_found"),
])
def test_missing_things_are_not_found(db: Path, kwargs, error) -> None:
    result = mcp_server.show_session_tool(db, **kwargs)

    assert result["status"] == "not_found" and result.get("error", "not_found") == error


@pytest.mark.parametrize(("kwargs", "error"), [
    ({"path": "/user"}, "path_needs_seq"),
    ({"seq": 0, "path": "user"}, "invalid_path"),
    ({"seq": -1}, "invalid_seq"),
    ({"seq": True}, "invalid_seq"),
])
def test_bad_arguments_are_rejected(db: Path, kwargs, error) -> None:
    result = mcp_server.show_session_tool(db, "sess_s", **kwargs)

    assert (result["status"], result["error"]) == ("rejected", error)


def test_a_value_too_large_is_omitted_with_a_hint(db: Path, monkeypatch) -> None:
    monkeypatch.setattr(mcp_server, "MAX_RESPONSE_BYTES", 150)

    result = mcp_server.show_session_tool(db, "sess_s", seq=1)

    assert result["value"] is None and result["value_omitted"] is True
    assert "path" in result["message"]
    assert mcp_server._size(result) <= 300


def test_long_step_lists_are_cut_to_the_byte_cap(db: Path, monkeypatch) -> None:
    monkeypatch.setattr(mcp_server, "MAX_RESPONSE_BYTES", 260)

    result = mcp_server.show_session_tool(db, "sess_s")

    assert mcp_server._size(result) <= 260
    assert result["truncated"] is True and result["omitted"] == 2 - len(result["steps"])


def test_missing_database_and_corrupt_database(tmp_path: Path) -> None:
    assert mcp_server.show_session_tool(tmp_path / "none.db", "s")["status"] == "not_found"
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database " * 50)
    assert mcp_server.show_session_tool(bad, "s")["status"] == "unavailable"


def test_steps_past_the_row_limit_can_be_read(db: Path, monkeypatch) -> None:
    monkeypatch.setattr(mcp_server, "MAX_SESSION_EVENTS", 1)

    listing = mcp_server.show_session_tool(db, "sess_s")
    assert (len(listing["steps"]), listing["truncated"], listing["omitted"]) == (1, True, 1)
    assert mcp_server.show_session_tool(db, "sess_s", seq=1)["step"] == "billing"


def test_a_session_of_exactly_the_row_limit_is_not_truncated(db: Path, monkeypatch) -> None:
    monkeypatch.setattr(mcp_server, "MAX_SESSION_EVENTS", 2)

    listing = mcp_server.show_session_tool(db, "sess_s")
    assert listing["truncated"] is False and "omitted" not in listing


def test_unknown_session_with_a_seq_is_not_a_missing_seq(db: Path) -> None:
    assert "error" not in mcp_server.show_session_tool(db, "sess_nope", seq=0)


def test_a_seq_too_large_for_sqlite_is_not_found(db: Path) -> None:
    assert mcp_server.show_session_tool(db, "sess_s", seq=2**63)["error"] == "seq_not_found"
