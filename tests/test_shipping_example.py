import sys
from pathlib import Path

import pytest
from test_server import LiveServer

from diffkitsune import storage
from diffkitsune.diff import diff_session

pytest_plugins = ["pytester"]

SHIPPING = Path(__file__).parents[1] / "examples" / "shipping"


@pytest.fixture
def server(tmp_path: Path):
    with LiveServer(tmp_path / "d.db") as live:
        live.db = tmp_path / "d.db"
        yield live


@pytest.fixture
def quote(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SHIPPING))
    monkeypatch.chdir(SHIPPING.parents[1])
    for name in ("quote", "shipping"):
        sys.modules.pop(name, None)
    import quote

    return quote


def test_step_decorator_example_points_at_the_metric_stage(quote, server, capsys) -> None:
    sessions = quote.main(f"http://127.0.0.1:{server.port}")
    assert "10 oz to US: $5.50" in capsys.readouterr().out
    events = storage.read_session_events(server.db, sessions[2])
    assert [e["step"] for e in events] == ["parsed", "metric", "zoned", "priced"]
    assert {e["source_file"] for e in events} == {"examples/shipping/shipping.py"}
    first = diff_session(sessions[2], events)
    assert (first["step"], first["path"], first["after"]) == ("metric", "/weight_kg", 0.625)


def test_pytest_plugin_example_reports_the_failing_test(pytester: pytest.Pytester, server) -> None:
    result = pytester.runpytest_subprocess(str(SHIPPING), f"--diffkitsune-url=http://127.0.0.1:{server.port}")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*test_ounces_quote*", "4 snapshots recorded. See what changed:"])
    [line] = [line for line in result.stdout.lines if line.strip().startswith("diffkitsune diff ")]
    session_id = line.split()[-1]
    events = storage.read_session_events(server.db, session_id)
    assert events[0]["session_name"].endswith("test_shipping.py::test_ounces_quote")
    assert diff_session(session_id, events)["path"] == "/weight_kg"
