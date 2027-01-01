import io
from pathlib import Path

import pytest

from diffkitsune import cli, mcp_server, storage
from diffkitsune.compare import compare_sessions


def ev(seq: int, step: str, payload: dict, source_file: str = "app.py") -> dict:
    return {"seq": seq, "step": step, "source_file": source_file, "payload": payload,
            "session_name": "checkout"}


GOOD = [ev(0, "received", {"role": "admin", "plan": "pro"}),
        ev(1, "auth", {"role": "admin", "plan": "pro"}),
        ev(2, "billing", {"role": "admin", "plan": "pro", "paid": True}, "billing.py")]
BAD = [ev(0, "received", {"role": "admin", "plan": "pro"}),
       ev(1, "auth", {"role": "admin", "plan": "pro"}),
       ev(2, "billing", {"role": None, "plan": "pro", "paid": False}, "billing.py"),
       ev(3, "refund", {"role": None})]


def test_first_divergence_names_the_step_and_both_values() -> None:
    result = compare_sessions("good", GOOD, "bad", BAD)

    assert result["status"] == "diverged"
    assert result["first_divergence"] == {
        "step": "billing", "a_seq": 2, "b_seq": 2, "a_source_file": "billing.py",
        "b_source_file": "billing.py", "a_source_line": None, "b_source_line": None,
        "path": "/paid", "kind": "changed",
        "a_value": True, "b_value": False, "a_present": True, "b_present": True,
    }
    assert [p["step"] for p in result["pairs"]] == ["received", "auth", "billing"]
    assert [len(p["differences"]) for p in result["pairs"]] == [0, 0, 2]
    assert result["only_in_a"] == [] and result["only_in_b"] == [{"seq": 3, "step": "refund"}]


def test_identical_runs_are_the_same() -> None:
    result = compare_sessions("a", GOOD, "b", GOOD)

    assert result["status"] == "same" and "first_divergence" not in result


def test_steps_pair_by_name_and_occurrence() -> None:
    a = [ev(0, "item", {"n": 1}), ev(1, "item", {"n": 2}), ev(2, "done", {"n": 2})]
    b = [ev(0, "item", {"n": 1}), ev(1, "extra", {}), ev(2, "item", {"n": 3}), ev(3, "done", {"n": 3})]

    result = compare_sessions("a", a, "b", b)

    assert [(p["step"], p["a_seq"], p["b_seq"]) for p in result["pairs"]] == [
        ("item", 0, 0), ("item", 1, 2), ("done", 2, 3)]
    assert result["first_divergence"]["step"] == "item" and result["first_divergence"]["a_seq"] == 1
    assert result["only_in_b"] == [{"seq": 1, "step": "extra"}]


def test_path_filter_limits_the_comparison() -> None:
    result = compare_sessions("good", GOOD, "bad", BAD, path="/role")

    assert result["first_divergence"]["path"] == "/role"
    assert result["path_filter"] == "/role"
    assert compare_sessions("good", GOOD, "bad", BAD, path="/plan")["status"] == "same"


def test_unknown_sessions_are_not_found() -> None:
    assert compare_sessions("a", [], "b", BAD) == {"status": "not_found", "missing": ["a"]}
    assert compare_sessions("a", [], "b", [])["missing"] == ["a", "b"]


def test_difference_cap_truncates() -> None:
    a = [ev(0, "s", {f"k{i}": 0 for i in range(10)})]
    b = [ev(0, "s", {f"k{i}": 1 for i in range(10)})]

    result = compare_sessions("a", a, "b", b, max_differences=4)

    assert sum(len(p["differences"]) for p in result["pairs"]) == 4
    assert result["truncated"] is True and result["omitted"] == 6


# CLI and MCP


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    for session_id, events in (("sess_good", GOOD), ("sess_bad", BAD)):
        for event in events:
            storage.insert_event(path, {**event, "session_id": session_id})
    return path


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


def test_cli_compare(db: Path) -> None:
    code, output = run("--db", str(db), "compare", "sess_good", "sess_bad")

    assert code == 0
    lines = output.splitlines()
    assert lines[0] == "checkout  sess_good  vs  checkout  sess_bad"
    assert lines[1] == "3 steps paired · 1 differs · 1 only in B"
    assert "▶ First divergence  billing  A seq 2 · B seq 2  billing.py" in output
    assert "    ~ /paid  true → false" in output
    assert "    ~ /role  \"admin\" → null  (type changed)" in output
    assert "only in B: seq 3 refund" in output


def test_cli_compare_same_and_missing(db: Path) -> None:
    assert "same: every paired step has the same payload" in run(
        "--db", str(db), "compare", "sess_good", "sess_good")[1]
    code, output = run("--db", str(db), "compare", "sess_good", "sess_nope")
    assert code == 1 and output.startswith("not_found: no session with id sess_nope")


def test_mcp_compare_tool(db: Path) -> None:
    result = mcp_server.compare_sessions_tool(db, "sess_good", "sess_bad")

    assert result["first_divergence"]["path"] == "/paid"
    assert mcp_server.compare_sessions_tool(db, "sess_good", "sess_bad", path="x")["error"] == "invalid_path"


def test_mcp_compare_respects_the_byte_cap(db: Path, monkeypatch) -> None:
    monkeypatch.setattr(mcp_server, "MAX_RESPONSE_BYTES", 900)

    result = mcp_server.compare_sessions_tool(db, "sess_good", "sess_bad")

    assert mcp_server._size(result) <= 900
    assert result["truncated"] is True and result["first_divergence"]["path"] == "/paid"


def test_mcp_compare_omits_an_oversized_first_divergence(db: Path) -> None:
    for session_id, mark in (("huge_a", "a"), ("huge_b", "b")):
        storage.insert_events(db, [
            {**ev(0, "load", {"blob": mark * 200_000}), "session_id": session_id},
            {**ev(1, "save", {"n": mark}), "session_id": session_id},
        ])

    result = mcp_server.compare_sessions_tool(db, "huge_a", "huge_b")

    assert mcp_server._size(result) <= mcp_server.MAX_RESPONSE_BYTES
    first = result["first_divergence"]
    assert (first["step"], first["path"], first["kind"]) == ("load", "/blob", "changed")
    assert first["a_value"] is None and first["b_value"] is None and first["values_omitted"] is True
    assert first["a_present"] is True and first["b_present"] is True
    assert result["truncated"] is True and result["omitted"] == 2
    assert [pair["step"] for pair in result["pairs"]] == ["load", "save"]


def test_mcp_compare_keeps_the_cap_when_only_the_step_lists_are_large(db: Path) -> None:
    for session_id, prefix in (("long_a", "a"), ("long_b", "b")):
        storage.insert_events(db, [
            {**ev(seq, f"{prefix}{seq:099d}", {}), "session_id": session_id} for seq in range(2_000)
        ])

    result = mcp_server.compare_sessions_tool(db, "long_a", "long_b")

    assert mcp_server._size(result) <= mcp_server.MAX_RESPONSE_BYTES
    assert result["status"] == "same" and result["truncated"] is True
    assert len(result["only_in_a"]) > 1_000


def test_mcp_compare_says_how_many_events_it_did_not_read(db: Path, monkeypatch) -> None:
    for session_id, steps in (("run_a", ["x", "y", "late"]), ("run_b", ["late", "x", "y"])):
        storage.insert_events(db, [{**ev(seq, step, {"n": 1}), "session_id": session_id}
                                   for seq, step in enumerate(steps)])
    full = mcp_server.compare_sessions_tool(db, "run_a", "run_b")
    assert full["truncated"] is False and "a_omitted_events" not in full

    monkeypatch.setattr(mcp_server, "MAX_SESSION_EVENTS", 2)
    result = mcp_server.compare_sessions_tool(db, "run_a", "run_b")

    assert result["truncated"] is True
    assert (result["a_omitted_events"], result["b_omitted_events"]) == (1, 1)
    assert [pair["step"] for pair in result["pairs"]] == ["x"]
    # "late" and "y" do have partners, just past the limit, so neither is "only in" one run.
    assert result["only_in_a"] == [] and result["only_in_b"] == []


def test_mcp_compare_keeps_unpaired_steps_when_the_other_run_was_read_whole(db: Path, monkeypatch) -> None:
    for session_id, steps in (("run_a", ["x", "extra", "y"]), ("run_b", ["x", "gone"])):
        storage.insert_events(db, [{**ev(seq, step, {}), "session_id": session_id}
                                   for seq, step in enumerate(steps)])
    monkeypatch.setattr(mcp_server, "MAX_SESSION_EVENTS", 2)

    result = mcp_server.compare_sessions_tool(db, "run_a", "run_b")

    assert (result["a_omitted_events"], result["b_omitted_events"]) == (1, 0)
    assert result["only_in_a"] == [{"seq": 1, "step": "extra"}]
    assert result["only_in_b"] == []
