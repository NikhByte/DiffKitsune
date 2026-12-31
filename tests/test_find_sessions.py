import io
from pathlib import Path

import pytest

from diffkitsune import cli, mcp_server, storage
from diffkitsune.search import find_sessions


def add(db: Path, session_id: str, name: str, payloads: list, steps: list[str]) -> None:
    for seq, (payload, step) in enumerate(zip(payloads, steps, strict=True)):
        storage.insert_event(db, {"session_id": session_id, "session_name": name, "seq": seq,
                                  "step": step, "source_file": "pricing.py", "payload": payload})


STEPS = ["received", "priced", "discounted"]


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    for n in range(12):
        total = 10.0 * (n + 1)
        final = total - 50 if n == 2 else total
        add(path, f"sess_{n:02}", f"order ord_{n:03}",
            [{"id": n}, {"id": n, "total": total}, {"id": n, "total": final}], STEPS)
    add(path, "sess_other", "nightly report", [{"rows": [1]}, {"rows": [1, 2]}], ["load", "merge"])
    return path


def ids(found: dict) -> list[str]:
    return sorted(row["session_id"] for row in found["sessions"])


def test_changed_and_step_find_the_one_bad_order(db: Path) -> None:
    found = find_sessions(db, changed="/total", step="discounted")

    assert ids(found) == ["sess_02"]
    (row,) = found["sessions"]
    assert row["match"] == {"from_seq": 1, "to_seq": 2, "step": "discounted", "source_file": "pricing.py",
                            "source_line": None,
                            "path": "/total", "kind": "changed", "before": 30.0, "after": -20.0}
    assert found["scanned"] == 13 and found["more_to_scan"] is False


def test_changed_alone_matches_every_step(db: Path) -> None:
    assert len(find_sessions(db, changed="/total", limit=100)["sessions"]) == 12


def test_step_alone_matches_any_change_at_that_step(db: Path) -> None:
    assert ids(find_sessions(db, step="merge")) == ["sess_other"]


def test_wildcards_reach_into_arrays(db: Path) -> None:
    assert ids(find_sessions(db, changed="/rows/*")) == ["sess_other"]


def test_name_filter_is_a_case_insensitive_substring(db: Path) -> None:
    found = find_sessions(db, name="NIGHTLY")

    assert ids(found) == ["sess_other"]
    assert "match" not in found["sessions"][0]


def test_limit_and_scan_bounds(db: Path) -> None:
    found = find_sessions(db, changed="/total", limit=3)
    assert len(found["sessions"]) == 3

    scanned = find_sessions(db, changed="/total", scan=5)
    assert scanned["scanned"] == 5 and scanned["more_to_scan"] is True


@pytest.mark.parametrize(("kwargs", "message"), [
    ({"changed": "total"}, "must start with /"),
    ({"limit": 0}, "limit must be between 1 and 100"),
    ({"scan": 0}, "scan must be between 1 and 10000"),
])
def test_bad_arguments(db: Path, kwargs, message) -> None:
    with pytest.raises(ValueError, match=message):
        find_sessions(db, **kwargs)


# CLI


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


def test_cli_sessions_changed_shows_the_match(db: Path) -> None:
    code, output = run("--db", str(db), "sessions", "--changed", "/total", "--step", "discounted")

    assert code == 0
    lines = output.splitlines()
    assert lines[0].split() == ["SESSION", "NAME", "EVENTS", "LATEST", "(UTC)", "MATCH"]
    assert len(lines) == 2
    assert lines[1].startswith("sess_02  order ord_002")
    assert lines[1].endswith('discounted  /total  30.0 → -20.0')


def test_cli_sessions_without_matches(db: Path) -> None:
    code, output = run("--db", str(db), "sessions", "--changed", "/nothing")

    assert code == 0
    assert output.strip() == "No sessions match."


def test_cli_reports_a_partial_scan(db: Path) -> None:
    _, output = run("--db", str(db), "sessions", "--changed", "/total", "--scan", "4")

    assert output.rstrip().endswith("Searched the 4 most recent sessions; use --scan to search more.")


def test_plain_sessions_listing_is_unchanged(db: Path) -> None:
    _, output = run("--db", str(db), "sessions", "--limit", "2")

    assert output.splitlines()[0].split() == ["SESSION", "NAME", "EVENTS", "LATEST", "(UTC)"]


# MCP


def test_mcp_list_sessions_filters(db: Path) -> None:
    response = mcp_server.list_sessions_tool(db, 20, changed="/total", step="discounted")

    assert [row["session_id"] for row in response["sessions"]] == ["sess_02"]
    assert response["sessions"][0]["match"]["after"] == -20.0
    assert mcp_server.list_sessions_tool(db, 20, changed="total") == {
        "status": "rejected", "error": "invalid_path",
        "message": "path filter must start with / (a JSON Pointer such as /user/role)"}
