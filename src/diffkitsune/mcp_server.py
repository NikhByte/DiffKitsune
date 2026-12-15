"""Read-only MCP server over stdio with exactly two tools.

list_sessions and diff_session call the same storage and diff functions as
the CLI. The database is opened with SQLite's mode=ro, every query has a row
limit, and every response is kept under 256 KiB. Nothing is ever written to
stdout except the MCP protocol itself.
"""

import json
import sqlite3
from pathlib import Path
from typing import Any

from diffkitsune import storage
from diffkitsune.diff import DEFAULT_MAX_DIFFERENCES, diff_session, validate_path_filter

MAX_RESPONSE_BYTES = 262_144
MAX_SESSION_EVENTS = 10_000


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _unavailable() -> dict[str, Any]:
    return {"status": "unavailable", "error": "storage_unavailable",
            "message": "the database could not be read"}


def list_sessions_tool(
    db_path: Path,
    limit: int = storage.DEFAULT_SESSION_LIMIT,
    changed: str | None = None,
    step: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Recent sessions with ID, name, event count and latest event time, optionally filtered."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= storage.MAX_SESSION_LIMIT:
        return {"status": "rejected", "error": "invalid_limit",
                "message": f"limit must be between 1 and {storage.MAX_SESSION_LIMIT}"}
    if changed is not None:
        try:
            validate_path_filter(changed)
        except ValueError as error:
            return {"status": "rejected", "error": "invalid_path", "message": str(error)}
    if not db_path.exists():
        return {"status": "ok", "sessions": [], "truncated": False}
    try:
        if changed is None and step is None and name is None:
            sessions = storage.list_sessions(db_path, limit, read_only=True)
        else:
            from diffkitsune.search import find_sessions

            sessions = find_sessions(db_path, changed, step, name, limit, read_only=True)["sessions"]
    except sqlite3.Error:
        return _unavailable()

    response: dict[str, Any] = {"status": "ok", "sessions": sessions, "truncated": False}
    while _size(response) > MAX_RESPONSE_BYTES and response["sessions"]:
        # The cap covers the whole response, the omitted count included.
        response["sessions"].pop()
        response.update(truncated=True, omitted=response.get("omitted", 0) + 1)
    return response


def _fit(result: dict[str, Any]) -> dict[str, Any]:
    """Drop differences from the end until the response fits in 256 KiB."""
    if _size(result) <= MAX_RESPONSE_BYTES:
        return result
    differences = result["differences"]

    def cut(keep: int) -> dict[str, Any]:
        return {**result, "differences": differences[:keep], "truncated": True,
                "omitted": result["omitted"] + len(differences) - keep}

    # Largest prefix of differences that still fits, measured with the
    # truncation fields it will carry.
    low, high = 0, len(differences)
    while low < high:
        middle = (low + high + 1) // 2
        if _size(cut(middle)) <= MAX_RESPONSE_BYTES:
            low = middle
        else:
            high = middle - 1
    result = cut(low)
    if _size(result) > MAX_RESPONSE_BYTES:
        # Even the first mutation's own values are too large to return.
        result = {**result, "before": None, "after": None, "values_omitted": True}
    return result


def diff_session_tool(
    db_path: Path,
    session_id: str,
    max_differences: int = DEFAULT_MAX_DIFFERENCES,
    path: str | None = None,
) -> dict[str, Any]:
    """The same adjacent-step diff as `diffkitsune diff`, bounded."""
    if path is not None:
        try:
            validate_path_filter(path)
        except ValueError as error:
            return {"status": "rejected", "error": "invalid_path", "message": str(error)}
    if not db_path.exists():
        return diff_session(session_id, [], path=path)
    try:
        events = storage.read_session_events(
            db_path, session_id, limit=MAX_SESSION_EVENTS + 1, read_only=True
        )
        omitted_events = 0
        if len(events) > MAX_SESSION_EVENTS:
            total = storage.count_session_events(db_path, session_id, read_only=True)
            events = events[:MAX_SESSION_EVENTS]
            omitted_events = total - MAX_SESSION_EVENTS
    except sqlite3.Error:
        return _unavailable()

    result = diff_session(session_id, events, max_differences, path)
    if omitted_events:
        result = {**result, "truncated": True, "omitted_events": omitted_events}
    if result["status"] == "changed":
        result = _fit(result)
    return result


def build_server(db_path: str | Path):
    """Create the FastMCP server exposing exactly list_sessions and diff_session."""
    from mcp.server.fastmcp import FastMCP

    db_path = Path(db_path)
    server = FastMCP("diffkitsune", log_level="WARNING")

    @server.tool()
    def list_sessions(
        limit: int = storage.DEFAULT_SESSION_LIMIT,
        changed: str | None = None,
        step: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """List recent DiffKitsune sessions: ID, name, event count and latest event time (limit 1-100, default 20). Optional filters: changed (a JSON Pointer such as /total, * matches any one segment) keeps sessions with a change there, step keeps sessions with a change at that step, name keeps sessions whose name contains the text. Filtered rows include the first matching change."""
        return list_sessions_tool(db_path, limit, changed, step, name)

    @server.tool()
    def diff_session(session_id: str, path: str | None = None) -> dict[str, Any]:
        """Show where a session's payload first changed (step, source file, path, before/after) and every later difference, ordered by seq. Optional path: a JSON Pointer such as /rows/*/amount to keep only changes at or under it (* matches any one segment)."""
        return diff_session_tool(db_path, session_id, path=path)

    return server


def run(db_path: str | Path) -> None:
    """Serve the two tools over stdio until the client disconnects."""
    build_server(db_path).run("stdio")
