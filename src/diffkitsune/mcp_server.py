"""Read-only MCP server over stdio with exactly four tools.

list_sessions and diff_session call the same storage and diff functions as
the CLI. The database is opened with SQLite's mode=ro, every query has a row
limit, and every response is kept under 256 KiB. Nothing is ever written to
stdout except the MCP protocol itself.
"""

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from diffkitsune import storage
from diffkitsune.diff import (
    DEFAULT_MAX_DIFFERENCES,
    diff_session,
    resolve_pointer,
    validate_ignore,
    validate_path_filter,
    validate_seq_range,
)

MAX_RESPONSE_BYTES = 262_144
MAX_SESSION_EVENTS = 10_000


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _check_filters(path: str | None, ignore: list[str] | None) -> dict[str, Any] | None:
    """A rejection for an invalid path filter or ignore pattern, else None."""
    try:
        if path is not None:
            validate_path_filter(path)
        validate_ignore(ignore or [])
    except ValueError as error:
        return {"status": "rejected", "error": "invalid_path", "message": str(error)}
    return None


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


def _longest_fit(count: int, cut: Callable[[int], dict[str, Any]]) -> dict[str, Any]:
    """cut(n) for the largest n up to count that fits in 256 KiB, or cut(0) when none does."""
    low, high = 0, count
    while low < high:
        middle = (low + high + 1) // 2
        if _size(cut(middle)) <= MAX_RESPONSE_BYTES:
            low = middle
        else:
            high = middle - 1
    return cut(low)


def _fit(result: dict[str, Any]) -> dict[str, Any]:
    """Drop differences from the end until the response fits in 256 KiB."""
    if _size(result) <= MAX_RESPONSE_BYTES:
        return result
    differences = result["differences"]

    def cut(keep: int) -> dict[str, Any]:
        return {**result, "differences": differences[:keep], "truncated": True,
                "omitted": result["omitted"] + len(differences) - keep}

    # Measured with the truncation fields it will carry.
    result = _longest_fit(len(differences), cut)
    if _size(result) > MAX_RESPONSE_BYTES:
        # Even the first mutation's own values are too large to return.
        result = {**result, "before": None, "after": None, "values_omitted": True}
    return result


def _fit_compare(result: dict[str, Any]) -> dict[str, Any]:
    """_fit for a compare result: drop what matters least until it fits in 256 KiB.

    Differences go first, from the last pairs, and are counted as omitted. Then
    the first divergence loses its values but still names the step and path.
    Only then are entries of the pair and unpaired-step lists dropped.
    """
    if _size(result) <= MAX_RESPONSE_BYTES:
        return result
    pairs, omitted = result["pairs"], result["omitted"]
    total = sum(len(pair["differences"]) for pair in pairs)

    def cut(keep: int) -> dict[str, Any]:
        left, kept = keep, []
        for pair in pairs:
            kept.append({**pair, "differences": pair["differences"][:left]})
            left -= len(kept[-1]["differences"])
        return {**result, "pairs": kept, "truncated": True, "omitted": omitted + total - keep}

    result = _longest_fit(total, cut)
    first = result.get("first_divergence")
    if _size(result) > MAX_RESPONSE_BYTES and first is not None:
        result["first_divergence"] = {**first, "a_value": None, "b_value": None, "values_omitted": True}
    for key in ("pairs", "only_in_b", "only_in_a"):
        if _size(result) > MAX_RESPONSE_BYTES:
            full = result
            result = _longest_fit(len(full[key]), lambda keep, full=full, key=key: {**full, key: full[key][:keep]})
    return result


def diff_session_tool(
    db_path: Path,
    session_id: str,
    max_differences: int = DEFAULT_MAX_DIFFERENCES,
    path: str | None = None,
    ignore: list[str] | None = None,
    from_seq: int | None = None,
    to_seq: int | None = None,
) -> dict[str, Any]:
    """The same adjacent-step diff as `diffkitsune diff`, bounded.

    With a seq range, only that range is read, so a range can reach past the
    row limit of a very long session.
    """
    rejected = _check_filters(path, ignore)
    if rejected:
        return rejected
    try:
        validate_seq_range(from_seq, to_seq)
    except ValueError as error:
        return {"status": "rejected", "error": "invalid_seq_range", "message": str(error)}
    ignore = ignore or []
    if not db_path.exists():
        return diff_session(session_id, [], path=path)
    try:
        events = storage.read_session_events(
            db_path, session_id, limit=MAX_SESSION_EVENTS + 1, read_only=True,
            from_seq=from_seq, to_seq=to_seq,
        )
        omitted_events = 0
        if len(events) > MAX_SESSION_EVENTS:
            total = storage.count_session_events(db_path, session_id, read_only=True)
            events = events[:MAX_SESSION_EVENTS]
            omitted_events = total - MAX_SESSION_EVENTS
        if not events and (from_seq is not None or to_seq is not None):
            if storage.count_session_events(db_path, session_id, read_only=True):
                return {"status": "insufficient_data", "session_id": session_id,
                        "seq_range": [from_seq, to_seq]}
    except sqlite3.Error:
        return _unavailable()

    result = diff_session(session_id, events, max_differences, path, ignore, from_seq, to_seq)
    if omitted_events:
        result = {**result, "truncated": True, "omitted_events": omitted_events}
    if result["status"] == "changed":
        result = _fit(result)
    return result


def _first_events(db_path: Path, session_id: str) -> tuple[list[dict[str, Any]], int]:
    """A session's events up to the row limit, and how many lie beyond it."""
    events = storage.read_session_events(db_path, session_id, limit=MAX_SESSION_EVENTS + 1, read_only=True)
    if len(events) <= MAX_SESSION_EVENTS:
        return events, 0
    total = storage.count_session_events(db_path, session_id, read_only=True)
    return events[:MAX_SESSION_EVENTS], total - MAX_SESSION_EVENTS


def compare_sessions_tool(
    db_path: Path, session_a: str, session_b: str, path: str | None = None,
    max_differences: int = DEFAULT_MAX_DIFFERENCES, ignore: list[str] | None = None,
) -> dict[str, Any]:
    """Step-by-step comparison of two runs, bounded like diff_session.

    When a run is longer than the row limit, only its first events are compared
    and the result says how many were not read.
    """
    from diffkitsune.compare import compare_sessions

    rejected = _check_filters(path, ignore)
    if rejected:
        return rejected
    ignore = ignore or []
    if not db_path.exists():
        return compare_sessions(session_a, [], session_b, [])
    try:
        a_events, a_unread = _first_events(db_path, session_a)
        b_events, b_unread = _first_events(db_path, session_b)
    except sqlite3.Error:
        return _unavailable()
    result = compare_sessions(session_a, a_events, session_b, b_events, path, max_differences, ignore)
    if (a_unread or b_unread) and result["status"] != "not_found":
        result.update(truncated=True, a_omitted_events=a_unread, b_omitted_events=b_unread)
        # A step's partner may be among the other run's unread events, so it
        # cannot be called missing there.
        if a_unread:
            result["only_in_b"] = []
        if b_unread:
            result["only_in_a"] = []
    return _fit_compare(result)


def show_session_tool(
    db_path: Path, session_id: str, seq: int | None = None, path: str | None = None
) -> dict[str, Any]:
    """A session's steps, or the payload stored at one seq (optionally one path in it)."""
    if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int) or seq < 0):
        return {"status": "rejected", "error": "invalid_seq", "message": "seq must be a whole number of 0 or more"}
    if path is not None:
        if seq is None:
            return {"status": "rejected", "error": "path_needs_seq", "message": "path needs a seq"}
        if path and not path.startswith("/"):
            return {"status": "rejected", "error": "invalid_path",
                    "message": "path must be empty or an exact JSON Pointer such as /user/role"}
    not_found = {"status": "not_found", "session_id": session_id}
    if not db_path.exists():
        return not_found
    try:
        # With a seq, read only that event, so any step of a long session can be reached.
        events = storage.read_session_events(
            db_path, session_id, limit=MAX_SESSION_EVENTS if seq is None else 1, read_only=True,
            from_seq=seq, to_seq=seq,
        )
        total = len(events)
        if not events or total == MAX_SESSION_EVENTS:
            total = storage.count_session_events(db_path, session_id, read_only=True)
    except sqlite3.Error:
        return _unavailable()
    if not total:
        return not_found

    if seq is None:
        steps = [{key: event[key] for key in ("seq", "step", "source_file", "source_line", "created_at_utc")}
                 for event in events]
        response: dict[str, Any] = {"status": "ok", "session_id": session_id,
                                    "session_name": events[0]["session_name"], "steps": steps,
                                    "truncated": total > len(events)}
        if response["truncated"]:
            response["omitted"] = total - len(events)
        while _size(response) > MAX_RESPONSE_BYTES and response["steps"]:
            response["steps"].pop()
            response.update(truncated=True, omitted=response.get("omitted", 0) + 1)
        return response

    if not events:
        return {**not_found, "error": "seq_not_found", "message": f"the session has no seq {seq}"}
    event = events[0]
    found, value = resolve_pointer(event["payload"], path or "")
    if not found:
        return {**not_found, "error": "path_not_found", "message": f"seq {seq} has nothing at {path}"}
    response = {"status": "ok", "session_id": session_id, "seq": seq, "step": event["step"],
                "source_file": event["source_file"], "source_line": event["source_line"], "path": path or "", "value": value}
    if _size(response) > MAX_RESPONSE_BYTES:
        response.update(value=None, value_omitted=True,
                        message="the value is over 256 KiB; ask for a smaller part with path")
    return response


def build_server(db_path: str | Path):
    """Create the FastMCP server exposing exactly the four read-only tools."""
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    db_path = Path(db_path)
    server = FastMCP("diffkitsune", log_level="WARNING")
    # Tell clients every tool only reads local data, so they can treat them as safe.
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                                openWorldHint=False)

    @server.tool(annotations=read_only)
    def list_sessions(
        limit: int = storage.DEFAULT_SESSION_LIMIT,
        changed: str | None = None,
        step: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """List recent DiffKitsune sessions: ID, name, event count and latest event time (limit 1-100, default 20). Optional filters: changed (a JSON Pointer such as /total, * matches any one segment) keeps sessions with a change there, step keeps sessions with a change at that step, name keeps sessions whose name contains the text. Filtered rows include the first matching change."""
        return list_sessions_tool(db_path, limit, changed, step, name)

    @server.tool(annotations=read_only)
    def diff_session(
        session_id: str,
        path: str | None = None,
        ignore: list[str] | None = None,
        from_seq: int | None = None,
        to_seq: int | None = None,
    ) -> dict[str, Any]:
        """Show where a session's payload first changed (step, source file and line, path, before/after) and every later difference, ordered by seq. Optional path: a JSON Pointer such as /rows/*/amount to keep only changes at or under it (* matches any one segment). Optional ignore: JSON Pointers such as /created_at or /items/*/id to leave out of every payload before comparing. Optional from_seq and to_seq: compare only events in that inclusive seq range, useful for long sessions."""
        return diff_session_tool(db_path, session_id, path=path, ignore=ignore,
                                 from_seq=from_seq, to_seq=to_seq)

    @server.tool(annotations=read_only)
    def compare_sessions(
        session_a: str, session_b: str, path: str | None = None, ignore: list[str] | None = None
    ) -> dict[str, Any]:
        """Compare two runs of the same program step by step: steps are paired by name and occurrence, and the result names the first step where the payloads differ (a_value from session_a, b_value from session_b), every differing pair, and steps found in only one run. Optional path: a JSON Pointer filter such as /user/role (* matches any one segment). Optional ignore: JSON Pointers such as /request_id or /items/*/ts to leave out of both payloads, for values that differ on every run."""
        return compare_sessions_tool(db_path, session_a, session_b, path, ignore=ignore)

    @server.tool(annotations=read_only)
    def show_session(session_id: str, seq: int | None = None, path: str | None = None) -> dict[str, Any]:
        """Without seq: list a session's steps (seq, step, source file and line, time). With seq: return the payload stored at that step, already redacted; add path (an exact JSON Pointer such as /user/role) to return only that part."""
        return show_session_tool(db_path, session_id, seq, path)

    return server


def run(db_path: str | Path) -> None:
    """Serve the tools over stdio until the client disconnects."""
    build_server(db_path).run("stdio")
