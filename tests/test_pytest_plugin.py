import io
import shlex
from pathlib import Path

import pytest
from test_server import LiveServer

from diffkitsune import cli, storage

pytest_plugins = ["pytester"]

FAILING_TEST = """
def test_checkout(diffkitsune_trace):
    diffkitsune_trace.timeout = 5  # the 0.25 s default can expire on a slow CI runner
    diffkitsune_trace.capture("cart", {"total": 100})
    diffkitsune_trace.capture("discounted", {"total": 50})
    assert False, "total is wrong"
"""


@pytest.fixture
def server(tmp_path: Path):
    db = tmp_path / "d.db"
    with LiveServer(db) as live:
        live.db = db
        yield live


def _session_line(output: str) -> str:
    return _command(output)[-1]


def _command(output: str) -> list[str]:
    [line] = [line for line in output.splitlines()
              if line.startswith("  diffkitsune ") and " diff sess_" in line]
    return shlex.split(line)


def test_failing_test_prints_the_diff_command(pytester: pytest.Pytester, server) -> None:
    pytester.makepyfile(FAILING_TEST)
    result = pytester.runpytest_inprocess(f"--diffkitsune-url=http://127.0.0.1:{server.port}")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*diffkitsune*", "2 snapshots recorded. See what changed:"])
    session_id = _session_line(result.stdout.str())
    events = storage.read_session_events(server.db, session_id)
    assert [e["step"] for e in events] == ["cart", "discounted"]
    names = {e["session_name"] for e in events}
    assert _command(result.stdout.str())[1] == "diff"  # the server's database is not known here
    assert names == {"test_failing_test_prints_the_diff_command.py::test_checkout"}


def test_ini_option_sets_the_url(pytester: pytest.Pytester, server) -> None:
    pytester.makeini(f"[pytest]\ndiffkitsune_url = http://127.0.0.1:{server.port}\n")
    pytester.makepyfile(FAILING_TEST)
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    assert storage.read_session_events(server.db, _session_line(result.stdout.str()))


def test_passing_test_prints_nothing(pytester: pytest.Pytester, server) -> None:
    pytester.makepyfile(
        """
        def test_ok(diffkitsune_trace):
            diffkitsune_trace.timeout = 5
            diffkitsune_trace.capture("only", {"a": 1})
        """
    )
    result = pytester.runpytest_subprocess(f"--diffkitsune-url=http://127.0.0.1:{server.port}", "-rA")
    result.assert_outcomes(passed=1)
    assert "diffkitsune diff" not in result.stdout.str()


def test_no_command_when_nothing_was_recorded(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(FAILING_TEST)
    result = pytester.runpytest_subprocess("--diffkitsune-url=http://127.0.0.1:9")
    result.assert_outcomes(failed=1)
    assert "diffkitsune diff" not in result.stdout.str()
    result.stdout.fnmatch_lines(["*no server at http://127.0.0.1:9*"])


def test_tests_without_the_fixture_are_untouched(pytester: pytest.Pytester) -> None:
    pytester.makepyfile("def test_fails():\n    assert 1 == 2\n")
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    assert "diffkitsune diff" not in result.stdout.str()


def test_one_snapshot_is_singular(pytester: pytest.Pytester, server) -> None:
    pytester.makepyfile(
        """
        def test_one(diffkitsune_trace):
            diffkitsune_trace.timeout = 5
            diffkitsune_trace.capture("only", {"a": 1})
            assert False
        """
    )
    result = pytester.runpytest_subprocess(f"--diffkitsune-url=http://127.0.0.1:{server.port}")
    result.stdout.fnmatch_lines(["1 snapshot recorded. See what changed:"])


def test_long_test_ids_keep_their_end(pytester: pytest.Pytester, server) -> None:
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.parametrize("case", ["y" * 70])
        def test_long(diffkitsune_trace, case):
            diffkitsune_trace.timeout = 5
            diffkitsune_trace.capture("only", {"a": 1})
            assert False
        """
    )
    result = pytester.runpytest_inprocess(f"--diffkitsune-url=http://127.0.0.1:{server.port}")
    [event] = storage.read_session_events(server.db, _session_line(result.stdout.str()))
    assert len(event["session_name"]) == 100
    assert event["session_name"].startswith("…")
    assert event["session_name"].endswith("y]")


def test_without_a_url_the_fixture_saves_directly(pytester: pytest.Pytester, private_database: Path) -> None:
    pytester.makepyfile(FAILING_TEST)
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["2 snapshots recorded. See what changed:"])
    events = storage.read_session_events(private_database, _session_line(result.stdout.str()))
    assert [e["source_line"] for e in events] == [3, 4]


def test_the_command_names_a_custom_database(pytester: pytest.Pytester, monkeypatch) -> None:
    db = pytester.path / "my data" / "runs.db"
    monkeypatch.setenv("DIFFKITSUNE_DB", "my data/runs.db")  # relative, and it needs quoting
    pytester.makepyfile(FAILING_TEST)
    result = pytester.runpytest_subprocess()
    command = _command(result.stdout.str())
    assert command[:4] == ["diffkitsune", "--db", str(db), "diff"]
    monkeypatch.delenv("DIFFKITSUNE_DB")  # as in another shell
    out = io.StringIO()
    assert cli.main(command[1:], out=out) == 0
    assert "/total  100 → 50" in out.getvalue()


def test_the_command_is_short_for_the_default_database(pytester: pytest.Pytester, monkeypatch) -> None:
    monkeypatch.delenv("DIFFKITSUNE_DB")
    monkeypatch.setenv("HOME", str(pytester.path))
    pytester.makepyfile(FAILING_TEST)
    result = pytester.runpytest_subprocess()
    assert _command(result.stdout.str())[:2] == ["diffkitsune", "diff"]
    assert (pytester.path / ".diffkitsune" / "diffkitsune.db").exists()


def test_the_off_switch_records_nothing(
    pytester: pytest.Pytester, private_database: Path, monkeypatch
) -> None:
    monkeypatch.setenv("DIFFKITSUNE_DISABLED", "1")
    pytester.makepyfile(FAILING_TEST)
    result = pytester.runpytest_subprocess()
    result.assert_outcomes(failed=1)
    assert "diffkitsune diff" not in result.stdout.str()
    assert not private_database.parent.exists()


def test_package_attributes() -> None:
    import diffkitsune

    assert diffkitsune.Trace.__name__ == "Trace"
    with pytest.raises(AttributeError):
        diffkitsune.nothing  # noqa: B018
