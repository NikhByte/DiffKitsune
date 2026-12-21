import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from diffkitsune import cli, mcp_server, storage
from diffkitsune.diff import diff_session

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "telemetry_cases.json"
SESSION = "sess_acceptance_001"


def load_cases() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "diffkitsune.db"
    storage.init_db(path)
    for event in load_cases()["acceptance_session"]["events"]:
        storage.insert_event(path, event)
    return path


def call_over_stdio(db: Path, calls: list[tuple[str, dict]]) -> tuple[list[str], list[dict]]:
    """Start `diffkitsune mcp` as a real subprocess and call tools over stdio."""

    async def session() -> tuple[list[str], list[dict]]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "diffkitsune.cli", "--db", str(db), "mcp"],
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = [tool.name for tool in (await client.list_tools()).tools]
                results = []
                for name, arguments in calls:
                    reply = await client.call_tool(name, arguments)
                    assert not reply.isError
                    results.append(json.loads(reply.content[0].text))
                return tools, results

    return anyio.run(session)


# Over the real stdio protocol


def test_exactly_four_tools_and_cli_agreement(db: Path) -> None:
    tools, (sessions, diff) = call_over_stdio(
        db, [("list_sessions", {}), ("diff_session", {"session_id": SESSION})]
    )

    assert sorted(tools) == ["compare_sessions", "diff_session", "list_sessions", "show_session"]
    assert [s["session_id"] for s in sessions["sessions"]] == [SESSION]
    assert diff == diff_session(SESSION, storage.read_session_events(db, SESSION))
    assert (diff["step"], diff["source_file"], diff["path"]) == ("billing_failed", "file_c.py", "/user/role")



def test_every_tool_is_marked_read_only(db: Path) -> None:
    from diffkitsune.mcp_server import build_server

    tools = anyio.run(build_server(db).list_tools)

    assert len(tools) == 4
    for tool in tools:
        hints = tool.annotations
        assert (hints.readOnlyHint, hints.destructiveHint, hints.idempotentHint, hints.openWorldHint) == (
            True, False, True, False), tool.name

def test_unknown_and_short_sessions_over_stdio(db: Path) -> None:
    storage.insert_event(db, {"session_id": "one", "session_name": "solo", "seq": 0,
                              "step": "s", "source_file": None, "payload": {}})

    _, (missing, single) = call_over_stdio(
        db, [("diff_session", {"session_id": "nope"}), ("diff_session", {"session_id": "one"})]
    )

    assert missing["status"] == "not_found"
    assert single["status"] == "insufficient_data"


def test_tools_never_change_database_or_wal_bytes(db: Path) -> None:
    # Keep a writer connection open so the WAL file stays in place.
    with closing(sqlite3.connect(db)) as keep_open:
        keep_open.execute("SELECT COUNT(*) FROM events").fetchone()
        storage.insert_event(db, {"session_id": "w", "session_name": "w", "seq": 0,
                                  "step": "s", "source_file": None, "payload": {"a": 1}})
        wal = db.with_name(db.name + "-wal")
        assert wal.exists()
        before = (db.read_bytes(), wal.read_bytes())

        _, results = call_over_stdio(
            db, [("list_sessions", {"limit": 100}), ("diff_session", {"session_id": SESSION}),
                 ("diff_session", {"session_id": "w"})]
        )

        assert (db.read_bytes(), wal.read_bytes()) == before
    assert results[2]["status"] == "insufficient_data"  # read the uncheckpointed WAL row


def test_stdout_carries_only_the_protocol(db: Path) -> None:
    # Any stray print would break the client handshake in call_over_stdio.
    tools, _ = call_over_stdio(db, [])

    assert len(tools) == 4


# Bounds and read-only behaviour (tool functions directly)


def test_missing_database_is_not_created(tmp_path: Path) -> None:
    path = tmp_path / "absent.db"

    assert mcp_server.list_sessions_tool(path)["sessions"] == []
    assert mcp_server.diff_session_tool(path, "x")["status"] == "not_found"
    assert not path.exists()


@pytest.mark.parametrize("limit", [0, 101, -1, True, "5"])
def test_list_limit_is_bounded(db: Path, limit) -> None:
    assert mcp_server.list_sessions_tool(db, limit)["error"] == "invalid_limit"


def test_list_limit_default_and_maximum(db: Path) -> None:
    for index in range(120):
        storage.insert_event(db, {"session_id": f"s{index:03d}", "session_name": "n", "seq": 0,
                                 "step": "s", "source_file": None, "payload": {}})

    assert len(mcp_server.list_sessions_tool(db)["sessions"]) == 20
    assert len(mcp_server.list_sessions_tool(db, 100)["sessions"]) == 100


def test_large_diff_is_cut_to_256_kib_with_omitted_count(db: Path) -> None:
    big = "x" * 4_000
    storage.insert_event(db, {"session_id": "big", "session_name": "b", "seq": 0, "step": "a",
                              "source_file": None, "payload": {f"k{i:03d}": big for i in range(60)}})
    storage.insert_event(db, {"session_id": "big", "session_name": "b", "seq": 1, "step": "b",
                              "source_file": None, "payload": {f"k{i:03d}": big + "y" for i in range(60)}})

    result = mcp_server.diff_session_tool(db, "big")

    assert len(json.dumps(result).encode()) <= mcp_server.MAX_RESPONSE_BYTES
    assert result["truncated"] is True
    assert result["omitted"] == 60 - len(result["differences"])
    assert 0 < len(result["differences"]) < 60
    assert result["path"] == "/k000"


def test_oversized_first_mutation_values_are_omitted(db: Path) -> None:
    huge = "x" * 200_000
    storage.insert_event(db, {"session_id": "huge", "session_name": "h", "seq": 0, "step": "a",
                              "source_file": None, "payload": {"blob": huge}})
    storage.insert_event(db, {"session_id": "huge", "session_name": "h", "seq": 1, "step": "b",
                              "source_file": None, "payload": {"blob": huge + "!"}})

    result = mcp_server.diff_session_tool(db, "huge")

    assert len(json.dumps(result).encode()) <= mcp_server.MAX_RESPONSE_BYTES
    assert result["values_omitted"] is True
    assert (result["path"], result["kind"], result["step"]) == ("/blob", "changed", "b")


def test_event_row_limit_reports_omitted_events(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_server, "MAX_SESSION_EVENTS", 2)

    result = mcp_server.diff_session_tool(db, SESSION)

    assert result["truncated"] is True
    assert result["omitted_events"] == 1
    assert result["status"] == "no_changes"


def test_mcp_command_does_not_start_the_http_server(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = []
    monkeypatch.setattr("diffkitsune.server.run", lambda *a, **k: started.append("http"))
    monkeypatch.setattr("diffkitsune.mcp_server.run", lambda path: started.append(("mcp", path)))

    assert cli.main(["--db", str(db), "mcp"]) == 0
    assert started == [("mcp", db)]
