import io
from pathlib import Path

import pytest
from conftest import box

from diffkitsune import cli, mcp_server, storage
from diffkitsune.diff import diff_session

EVENTS = [{"seq": seq, "step": f"s{seq}", "source_file": "f.py", "payload": {"n": seq // 2, "seq": seq}}
          for seq in range(10)]


def test_range_limits_the_transitions_compared() -> None:
    result = diff_session("s", EVENTS, from_seq=4, to_seq=7)

    assert result["seq_range"] == [4, 7]
    assert {(d["from_seq"], d["to_seq"]) for d in result["differences"]} == {(4, 5), (5, 6), (6, 7)}
    assert (result["from_seq"], result["to_seq"]) == (4, 5)


def test_open_ended_ranges() -> None:
    assert min(d["from_seq"] for d in diff_session("s", EVENTS, from_seq=8)["differences"]) == 8
    assert max(d["to_seq"] for d in diff_session("s", EVENTS, to_seq=2)["differences"]) == 2


def test_a_range_with_fewer_than_two_events_is_insufficient_data() -> None:
    result = diff_session("s", EVENTS, from_seq=9)

    assert result == {"status": "insufficient_data", "session_id": "s", "seq_range": [9, None]}


def test_unknown_session_stays_not_found_with_a_range() -> None:
    assert diff_session("s", [], from_seq=1)["status"] == "not_found"


@pytest.mark.parametrize(("kwargs", "message"), [
    ({"from_seq": -1}, "from_seq must be 0 or more"),
    ({"to_seq": -2}, "to_seq must be 0 or more"),
    ({"from_seq": 5, "to_seq": 4}, "from_seq must not be after to_seq"),
])
def test_bad_ranges(kwargs, message) -> None:
    with pytest.raises(ValueError, match=message):
        diff_session("s", EVENTS, **kwargs)


def test_storage_reads_only_the_range(tmp_path: Path) -> None:
    db = tmp_path / "d.db"
    storage.init_db(db)
    for event in EVENTS:
        storage.insert_event(db, {**event, "session_id": "sess_r", "session_name": "r"})

    assert [e["seq"] for e in storage.read_session_events(db, "sess_r", from_seq=3, to_seq=5)] == [3, 4, 5]
    assert [e["seq"] for e in storage.read_session_events(db, "sess_r", from_seq=8)] == [8, 9]


# CLI and MCP


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    for event in EVENTS:
        storage.insert_event(path, {**event, "session_id": "sess_r", "session_name": "r"})
    return path


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


def test_cli_diff_range(db: Path) -> None:
    code, output = run("--db", str(db), "diff", "sess_r", "--from-seq", "6", "--to-seq", "8")

    assert code == 0
    assert box(output, "DIFFKITSUNE REPORT")[1].endswith("seq 6–8")
    assert "seq 6 → 7" in output and "2 → 3" not in output


def test_cli_rejects_a_reversed_range(db: Path, capsys) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run("--db", str(db), "diff", "sess_r", "--from-seq", "6", "--to-seq", "2")

    assert exit_info.value.code == 2
    assert "from_seq must not be after to_seq" in capsys.readouterr().err


def test_view_range(db: Path, tmp_path: Path) -> None:
    out = tmp_path / "p.html"

    code, _ = run("--db", str(db), "view", "sess_r", "--from-seq", "6", "--out", str(out))

    assert code == 0 and "seq 6–" in out.read_text(encoding="utf-8")


def test_mcp_range_reads_past_the_row_limit(db: Path, monkeypatch) -> None:
    monkeypatch.setattr(mcp_server, "MAX_SESSION_EVENTS", 4)

    result = mcp_server.diff_session_tool(db, "sess_r", from_seq=7, to_seq=9)

    assert result["seq_range"] == [7, 9] and "omitted_events" not in result
    assert {(d["from_seq"], d["to_seq"]) for d in result["differences"]} == {(7, 8), (8, 9)}
    assert mcp_server.diff_session_tool(db, "sess_r", from_seq=3, to_seq=1)["error"] == "invalid_seq_range"
    assert mcp_server.diff_session_tool(db, "sess_nope", from_seq=1)["status"] == "not_found"
