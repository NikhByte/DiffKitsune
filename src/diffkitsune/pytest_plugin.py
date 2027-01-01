"""pytest plugin: a Trace per test, and the diff command when a test fails.

Installed with DiffKitsune and loaded by pytest automatically. It does
nothing until a test asks for the diffkitsune_trace fixture.
"""

import shlex
from typing import Any

import pytest

# The SDK is imported only when a test asks for the fixture: pytest loads this
# plugin in every run, and most runs never use it.
_TRACE_KEY = pytest.StashKey[Any]()
MAX_NAME_LENGTH = 100  # the contract limit for session_name


def _session_name(nodeid: str) -> str:
    """The test's node ID; a long one keeps its end, where the test name is."""
    if len(nodeid) <= MAX_NAME_LENGTH:
        return nodeid
    return "…" + nodeid[-(MAX_NAME_LENGTH - 1):]


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("diffkitsune")
    group.addoption(
        "--diffkitsune-url",
        default=None,
        help="DiffKitsune server for the diffkitsune_trace fixture (default: save without a server)",
    )
    parser.addini("diffkitsune_url", "DiffKitsune server URL (default: save without a server)", default="")


@pytest.fixture
def diffkitsune_trace(request: pytest.FixtureRequest) -> Any:
    """A Trace named after the test. When the test fails, pytest prints the
    command that shows what changed between its snapshots."""
    from diffkitsune.sdk import Trace

    url = request.config.getoption("diffkitsune_url") or request.config.getini("diffkitsune_url")
    trace = Trace(_session_name(request.node.nodeid), url=url or None)
    request.node.stash[_TRACE_KEY] = trace
    return trace


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo) -> pytest.TestReport:
    report = yield
    trace = item.stash.get(_TRACE_KEY, None)
    if trace is not None and report.failed and report.when == "call" and trace._recorded:
        from diffkitsune.storage import custom_db_path

        snapshots = "snapshot" if trace._recorded == 1 else "snapshots"
        # Where the Trace saved, whatever the test did to the environment since.
        # A server keeps its own database, whose path is not known here.
        db_path = custom_db_path(trace._db_path) if trace._db_path else None
        db_flag = f" --db {shlex.quote(db_path)}" if db_path else ""
        report.sections.append(
            (
                "diffkitsune",
                f"{trace._recorded} {snapshots} recorded. See what changed:\n"
                f"  diffkitsune{db_flag} diff {trace.session_id}\n",
            )
        )
    return report
