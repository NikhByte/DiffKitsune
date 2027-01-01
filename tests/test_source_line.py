"""The line recorded with each snapshot, and where it is shown."""

import functools
import io
import json
from pathlib import Path

import pytest
from conftest import box
from test_server import LiveServer

from diffkitsune import Trace, cli, mcp_server, storage, validation
from diffkitsune.compare import compare_sessions
from diffkitsune.diff import diff_session

LINES = Path(__file__).read_text(encoding="utf-8").splitlines()


def line_of(marker: str) -> int:
    """The number of the one line in this file that ends with `# <marker>`."""
    [number] = [n for n, text in enumerate(LINES, 1) if text.endswith(f"# {marker}")]
    return number


@pytest.fixture
def live(tmp_path: Path):
    db = tmp_path / "d.db"
    with LiveServer(db) as server:
        trace = Trace("lines", url=f"http://127.0.0.1:{server.port}", timeout=5)
        yield trace, (lambda: storage.read_session_events(db, trace.session_id))


def passthrough(func):
    return func


@passthrough  # decorated starts here
@passthrough
def decorated() -> dict:
    return {}


class Stage:  # a class has no line
    def method(self) -> dict:  # method is here
        return {}

    def __call__(self) -> dict:
        return {}


# Recording


def test_capture_records_the_line_of_the_call(live) -> None:
    trace, events = live
    trace.capture("one", {"a": 1})  # one-line call
    trace.capture(  # call over several lines
        "many",
        {"a": 1},
    )
    assert [event["source_line"] for event in events()] == [
        line_of("one-line call"), line_of("call over several lines")]


def test_step_records_the_first_decorator_of_the_function(live) -> None:
    trace, events = live

    @trace.step("priced")  # step decorator
    def price() -> int:
        return 1

    price()
    trace.step(decorated)()
    assert [event["source_line"] for event in events()] == [
        line_of("step decorator"), line_of("decorated starts here")]


@pytest.mark.parametrize(("source", "marker"), [
    (decorated, "decorated starts here"),
    (functools.partial(decorated), "decorated starts here"),
    (Stage.method, "method is here"),
    (Stage().method, "method is here"),
])
def test_a_function_as_source_file_records_its_line(live, source, marker: str) -> None:
    trace, events = live
    trace.capture("s", {}, source_file=source)
    [event] = events()
    assert event["source_file"].endswith("test_source_line.py")
    assert event["source_line"] == line_of(marker)


@pytest.mark.parametrize("source", ["billing.py", Stage, Stage(), json])
def test_other_sources_have_no_line(live, source) -> None:
    trace, events = live
    trace.capture("s", {}, source_file=source)
    [event] = events()
    assert event["source_file"] is not None and event["source_line"] is None


def test_a_source_without_a_file_falls_back_to_the_calling_line(live) -> None:
    trace, events = live
    trace.capture("s", {}, source_file=len)  # built-in source
    trace.step("n")(len)([])  # built-in step
    assert [event["source_line"] for event in events()] == [
        line_of("built-in source"), line_of("built-in step")]


def test_a_server_that_predates_lines_still_stores_every_snapshot(live, monkeypatch) -> None:
    trace, events = live
    monkeypatch.setattr(validation, "ALLOWED_FIELDS", validation.ALLOWED_FIELDS - {"source_line"})
    sent = []
    real = trace._send
    monkeypatch.setattr(trace, "_send", lambda body, seq: sent.append(body) or real(body, seq))

    results = [trace.capture(f"s{i}", {"a": i}) for i in range(3)]

    assert [(r["status"], r["seq"]) for r in results] == [("stored", 0), ("stored", 1), ("stored", 2)]
    assert [event["source_line"] for event in events()] == [None] * 3
    assert ["source_line" in json.loads(body) for body in sent] == [True, False, False, False]


# Comparing and showing


def ev(session: str, seq: int, line: int | None, payload: dict) -> dict:
    return {"session_id": session, "session_name": "n", "seq": seq, "step": f"s{seq}",
            "source_file": "app.py", "source_line": line, "payload": payload}


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "shown.db"
    storage.init_db(path)
    storage.insert_events(path, [
        ev("a", 0, 10, {"n": 1}), ev("a", 1, 42, {"n": 2}),
        ev("b", 0, 11, {"n": 1}), ev("b", 1, 7, {"n": 3}),
        ev("old", 0, None, {"n": 1}), ev("old", 1, None, {"n": 2}),
    ])
    return path


def run(db: Path, *argv: str) -> str:
    out = io.StringIO()
    assert cli.main(["--db", str(db), *argv], out=out) == 0
    return out.getvalue()


def test_a_moved_line_is_not_a_change() -> None:
    same = {"n": 1}
    assert diff_session("a", [ev("a", 0, 1, same), ev("a", 1, 2, same)])["status"] == "no_changes"
    assert compare_sessions("a", [ev("a", 0, 1, same)], "b", [ev("b", 0, 2, same)])["status"] == "same"


def test_a_moved_line_is_a_duplicate_and_the_stored_line_stays(db: Path) -> None:
    assert storage.insert_event(db, ev("a", 0, 99, {"n": 1}))["status"] == "duplicate"
    assert storage.read_session_events(db, "a")[0]["source_line"] == 10


def test_the_cli_and_the_page_show_file_and_line(db: Path, tmp_path: Path) -> None:
    diff = run(db, "diff", "a")
    for title in ("CHANGES BY STEP", "SHARE WITH CODING AGENT"):
        assert "app.py:42" in "\n".join(box(diff, title))
    [title] = [line for line in diff.splitlines() if "First mutation" in line]
    assert "app.py:42" in title
    assert run(db, "diff", "a", "--verbose").count("app.py:42") == 2
    assert "app.py:10\n" in run(db, "show", "a")
    assert "app.py:42" in run(db, "show", "a", "1")
    assert "app.py:42 / app.py:7" in run(db, "compare", "a", "b")
    page = tmp_path / "p.html"
    run(db, "view", "a", "--out", str(page))
    assert page.read_text(encoding="utf-8").count("app.py:42") == 2
    run(db, "view", "a", "--against", "b", "--out", str(page), "--force")
    assert "app.py:42 / app.py:7" in page.read_text(encoding="utf-8")


def test_snapshots_without_a_line_show_the_file_alone(db: Path) -> None:
    for argv in (["diff", "old"], ["diff", "old", "--verbose"], ["show", "old"], ["compare", "old", "old"]):
        assert "app.py:" not in run(db, *argv)
    assert "app.py" in run(db, "diff", "old")


def test_json_and_mcp_results_carry_the_line(db: Path) -> None:
    result = json.loads(run(db, "diff", "a", "--json"))
    assert (result["source_file"], result["source_line"]) == ("app.py", 42)
    assert result["differences"][0]["source_line"] == 42
    assert mcp_server.diff_session_tool(db, "a") == result

    compared = json.loads(run(db, "compare", "a", "b", "--json"))
    for item in (compared["first_divergence"], compared["pairs"][1]):
        assert (item["a_source_line"], item["b_source_line"]) == (42, 7)

    steps = mcp_server.show_session_tool(db, "a")["steps"]
    assert [step["source_line"] for step in steps] == [10, 42]
    assert mcp_server.show_session_tool(db, "a", 1)["source_line"] == 42
    found = mcp_server.list_sessions_tool(db, changed="/n")["sessions"]
    assert {row["session_id"]: row["match"]["source_line"] for row in found} == {"a": 42, "b": 7, "old": None}


def test_the_line_survives_splitting_an_array_into_items(db: Path) -> None:
    storage.insert_events(db, [ev("arr", 0, 1, {"rows": [1, 2]}), ev("arr", 1, 5, {"rows": [1, 3]})])
    result = mcp_server.diff_session_tool(db, "arr", path="/rows/*")
    assert (result["path"], result["source_line"]) == ("/rows/1", 5)
