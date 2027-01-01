import io
from pathlib import Path

import pytest
from conftest import box

from diffkitsune import cli, mcp_server, storage
from diffkitsune.diff import diff_session, path_matches


def events(*payloads, steps=None) -> list[dict]:
    return [{"seq": seq, "step": (steps or [f"s{seq}" for seq in range(len(payloads))])[seq],
             "source_file": f"f{seq}.py", "payload": payload} for seq, payload in enumerate(payloads)]


ETL = events(
    {"rows": [{"amount": "1,200.50", "customer": " Ada "}, {"amount": "75.00", "customer": "Grace"}]},
    {"rows": [{"amount": 200.5, "customer": "Ada"}, {"amount": 75.0, "customer": "Grace"}]},
    {"rows": [{"amount": 200.5, "customer": "Ada"}, {"amount": 75.0, "customer": "Grace"}], "total": 275.5},
    steps=["read", "normalised", "totalled"],
)


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("/rows/0/amount", "/rows/*/amount", True),
        ("/rows/0/customer", "/rows/*/amount", False),
        ("/rows", "/rows/*/amount", True),          # a change to the whole array contains it
        ("/rows/0/amount/x", "/rows/*/amount", True),  # and so does anything below it
        ("/total", "/rows", False),
        ("/a~1b", "/a~1b", True),
        ("/user", "", True),
        ("/rowsx", "/rows", False),
    ],
)
def test_path_matches(path, pattern, expected) -> None:
    assert path_matches(path, pattern) is expected


def test_filter_reaches_inside_arrays_and_picks_the_first_matching_change() -> None:
    result = diff_session("s", ETL, path="/rows/*/amount")

    assert result["path_filter"] == "/rows/*/amount"
    assert [(d["to_seq"], d["path"], d["kind"]) for d in result["differences"]] == [
        (1, "/rows/0/amount", "type_changed"),
        (1, "/rows/1/amount", "type_changed"),
    ]
    assert (result["step"], result["path"], result["before"], result["after"]) == (
        "normalised", "/rows/0/amount", "1,200.50", 200.5)
    assert result["before_present"] and result["after_present"]
    assert result["truncated"] is False and result["omitted"] == 0


def test_filter_with_no_matching_change_is_no_changes() -> None:
    result = diff_session("s", ETL, path="/missing")

    assert result == {"status": "no_changes", "session_id": "s", "gaps": [], "path_filter": "/missing"}


def test_no_filter_keeps_arrays_whole() -> None:
    result = diff_session("s", ETL)

    assert "path_filter" not in result
    assert result["path"] == "/rows"


def test_removed_and_added_array_items_keep_presence_flags() -> None:
    result = diff_session("s", events({"xs": [1, 2]}, {"xs": [1]}, {"xs": [1, 3]}), path="/xs")

    flags = [(d["path"], d["kind"], d["before_present"], d["after_present"]) for d in result["differences"]]
    assert flags == [
        ("/xs/1", "removed", True, False),
        ("/xs/1", "added", False, True),
    ]


@pytest.mark.parametrize("bad", ["rows", "rows/0", " /rows"])
def test_filter_must_be_a_json_pointer(bad) -> None:
    with pytest.raises(ValueError, match="must start with /"):
        diff_session("s", ETL, path=bad)


# CLI, view and MCP


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    for event in ETL:
        storage.insert_event(path, {**event, "session_id": "sess_etl", "session_name": "etl"})
    return path


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


def test_cli_diff_path_shows_only_matching_changes(db: Path) -> None:
    code, output = run("--db", str(db), "diff", "sess_etl", "--path", "/rows/*/amount")

    assert code == 0
    assert "only /rows/*/amount" in box(output, "DIFFKITSUNE REPORT")[1]
    assert "/rows/0/amount" in output and "/rows/1/amount" in output
    assert "customer" not in output and "/total" not in output


def test_cli_diff_path_without_matches(db: Path) -> None:
    code, output = run("--db", str(db), "diff", "sess_etl", "--path", "/nope")

    assert code == 0
    assert "no_changes: nothing changed under /nope" in output


def test_cli_verbose_path(db: Path) -> None:
    _, output = run("--db", str(db), "diff", "sess_etl", "--verbose", "--path", "/total")

    assert "path:    /total" in output and "customer" not in output


def test_cli_rejects_a_bad_path(db: Path, capsys) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run("--db", str(db), "diff", "sess_etl", "--path", "rows")

    assert exit_info.value.code == 2
    assert "must start with /" in capsys.readouterr().err


def test_view_path(db: Path, tmp_path: Path) -> None:
    out = tmp_path / "p.html"

    code, _ = run("--db", str(db), "view", "sess_etl", "--path", "/rows/*/amount", "--out", str(out))

    page = out.read_text(encoding="utf-8")
    assert code == 0
    assert "only /rows/*/amount" in page and "customer" not in page.split("<details>")[0]


def test_mcp_path(db: Path) -> None:
    result = mcp_server.diff_session_tool(db, "sess_etl", path="/rows/*/amount")

    assert result["path"] == "/rows/0/amount" and result["path_filter"] == "/rows/*/amount"
    assert mcp_server.diff_session_tool(db, "sess_etl", path="rows") == {
        "status": "rejected", "error": "invalid_path",
        "message": "path filter must start with / (a JSON Pointer such as /user/role)"}
