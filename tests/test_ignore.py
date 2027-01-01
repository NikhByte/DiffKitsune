import copy
import io
from pathlib import Path

import pytest
from conftest import box
from test_mcp import call_over_stdio

from diffkitsune import cli, mcp_server, storage
from diffkitsune.compare import compare_sessions
from diffkitsune.diff import diff_session, strip_ignored, validate_ignore


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


@pytest.mark.parametrize(
    ("patterns", "expected"),
    [
        (
            ["/ts"],
            {
                "user": {"role": "admin", "seen": 5},
                "items": [{"id": 1, "at": 1}, {"id": 2, "at": 2}],
                "a/b": 1,
            },
        ),
        (
            ["/user/seen"],
            {"ts": 9, "user": {"role": "admin"}, "items": [{"id": 1, "at": 1}, {"id": 2, "at": 2}], "a/b": 1},
        ),
        (
            ["/items/*/at", "/ts"],
            {"user": {"role": "admin", "seen": 5}, "items": [{"id": 1}, {"id": 2}], "a/b": 1},
        ),
        (
            ["/items/0"],
            {"ts": 9, "user": {"role": "admin", "seen": 5}, "items": [{"id": 2, "at": 2}], "a/b": 1},
        ),
        (["/*"], {}),
        (
            ["/a~1b", "/nothing/here"],
            {
                "ts": 9,
                "user": {"role": "admin", "seen": 5},
                "items": [{"id": 1, "at": 1}, {"id": 2, "at": 2}],
            },
        ),
    ],
    ids=["key", "nested", "wildcard", "array-item", "everything", "escaped-and-missing"],
)
def test_strip_ignored(patterns, expected) -> None:
    value = {
        "ts": 9,
        "user": {"role": "admin", "seen": 5},
        "items": [{"id": 1, "at": 1}, {"id": 2, "at": 2}],
        "a/b": 1,
    }
    original = copy.deepcopy(value)
    assert strip_ignored(value, patterns) == expected
    assert value == original


@pytest.mark.parametrize("bad", ["", "ts", "user/role"])
def test_ignore_must_be_a_pointer_below_the_root(bad: str) -> None:
    with pytest.raises(ValueError):
        validate_ignore([bad])


def ev(seq: int, step: str, payload: dict) -> dict:
    return {"seq": seq, "step": step, "source_file": "app.py", "payload": payload, "session_name": "run"}


RUN_A = [
    ev(0, "received", {"request_id": "r-1", "at": "10:00", "total": 100}),
    ev(1, "priced", {"request_id": "r-1", "at": "10:01", "total": 90}),
]
RUN_B = [
    ev(0, "received", {"request_id": "r-2", "at": "11:00", "total": 100}),
    ev(1, "priced", {"request_id": "r-2", "at": "11:01", "total": 140}),
]


def test_diff_ignores_volatile_fields() -> None:
    noisy = diff_session("a", RUN_A)
    assert noisy["path"] == "/at"
    quiet = diff_session("a", RUN_A, ignore=["/at"])
    assert (quiet["path"], quiet["ignored"]) == ("/total", ["/at"])
    assert diff_session("a", RUN_A, ignore=["/at", "/total"])["status"] == "no_changes"


def test_compare_ignores_per_run_values() -> None:
    noisy = compare_sessions("a", RUN_A, "b", RUN_B)
    assert noisy["first_divergence"]["step"] == "received"
    quiet = compare_sessions("a", RUN_A, "b", RUN_B, ignore=["/request_id", "/at"])
    first = quiet["first_divergence"]
    assert (first["step"], first["path"], first["a_value"], first["b_value"]) == ("priced", "/total", 90, 140)
    assert quiet["ignored"] == ["/request_id", "/at"]


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "d.db"
    storage.init_db(path)
    for session_id, events in (("run_a", RUN_A), ("run_b", RUN_B)):
        storage.insert_events(path, [{**event, "session_id": session_id} for event in events])
    return path


def test_cli_diff_and_compare(db: Path, monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    code, output = run("--db", str(db), "diff", "run_a", "--ignore", "/at")
    assert code == 0
    assert box(output, "DIFFKITSUNE REPORT")[1].endswith("ignoring /at")
    for title in ("First mutation", "THINGS TO WORRY ABOUT", "CHANGES BY STEP"):
        assert "/at" not in "\n".join(box(output, title))
    assert "--ignore /at --json" in " ".join(box(output, "SHARE WITH CODING AGENT"))
    code, output = run("--db", str(db), "diff", "run_a", "--verbose", "--ignore", "/at", "--ignore", "/total")
    assert output.splitlines()[1] == "ignoring /at, /total"
    assert "no_changes" in output
    code, output = run(
        "--db", str(db), "compare", "run_a", "run_b", "--ignore", "/request_id", "--ignore", "/at"
    )
    assert code == 0
    assert "ignoring /request_id, /at" in output
    assert [line for line in output.splitlines() if "First divergence" in line][0].split()[3] == "priced"


def test_cli_rejects_bad_patterns(db: Path) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["--db", str(db), "diff", "run_a", "--ignore", "at"])
    assert raised.value.code == 2


def test_view_pages_show_what_was_ignored(db: Path, tmp_path: Path) -> None:
    page = tmp_path / "p.html"
    assert run("--db", str(db), "view", "run_a", "--ignore", "/at", "--out", str(page))[0] == 0
    html = page.read_text(encoding="utf-8")
    assert "ignoring /at" in html and 'data-path="/total"' in html
    assert (
        run(
            "--db",
            str(db),
            "view",
            "run_a",
            "--ignore",
            "/at",
            "--ignore",
            "/total",
            "--ignore",
            "/request_id",
            "--out",
            str(page),
            "--force",
        )[0]
        == 0
    )
    assert "ignoring /at, /total, /request_id" in page.read_text(encoding="utf-8")
    assert (
        run(
            "--db",
            str(db),
            "view",
            "run_a",
            "--against",
            "run_b",
            "--ignore",
            "/at",
            "--ignore",
            "/request_id",
            "--out",
            str(page),
            "--force",
        )[0]
        == 0
    )
    html = page.read_text(encoding="utf-8")
    assert "ignoring /at, /request_id" in html and 'data-step="priced"' in html


def test_mcp_tools(db: Path) -> None:
    result = mcp_server.diff_session_tool(db, "run_a", ignore=["/at"])
    assert result["path"] == "/total"
    result = mcp_server.compare_sessions_tool(db, "run_a", "run_b", ignore=["/at", "/request_id"])
    assert result["first_divergence"]["step"] == "priced"
    assert mcp_server.diff_session_tool(db, "run_a", ignore=["at"])["error"] == "invalid_path"
    assert mcp_server.compare_sessions_tool(db, "run_a", "run_b", ignore=[""])["error"] == "invalid_path"


def test_mcp_ignore_over_stdio(db: Path) -> None:
    _, (diff, compare) = call_over_stdio(
        db,
        [
            ("diff_session", {"session_id": "run_a", "ignore": ["/at"]}),
            (
                "compare_sessions",
                {"session_a": "run_a", "session_b": "run_b", "ignore": ["/at", "/request_id"]},
            ),
        ],
    )
    assert diff["path"] == "/total" and diff["ignored"] == ["/at"]
    assert compare["first_divergence"]["path"] == "/total"
