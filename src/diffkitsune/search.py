"""Find sessions by name, or by what changed in them and at which step."""

from pathlib import Path
from typing import Any

from diffkitsune import storage
from diffkitsune.diff import CHANGES_FOUND, diff_session, validate_path_filter

DEFAULT_SCAN = 1000
MAX_SCAN = 10_000


def find_sessions(
    db_path: str | Path,
    changed: str | None = None,
    step: str | None = None,
    name: str | None = None,
    limit: int = storage.DEFAULT_SESSION_LIMIT,
    scan: int = DEFAULT_SCAN,
    read_only: bool = False,
) -> dict[str, Any]:
    """Search the `scan` most recent sessions, newest first, for up to `limit` matches.

    `name` keeps sessions whose name contains it (any case). `changed` keeps
    sessions with a difference at or under that path filter, and `step` keeps
    sessions with a difference at that step; together, both must hold for the
    same difference. Each kept row then carries `match`: its first such
    difference.
    """
    if changed is not None:
        validate_path_filter(changed)
    if not 1 <= limit <= storage.MAX_SESSION_LIMIT:
        raise ValueError(f"limit must be between 1 and {storage.MAX_SESSION_LIMIT}")
    if not 1 <= scan <= MAX_SCAN:
        raise ValueError(f"scan must be between 1 and {MAX_SCAN}")

    candidates = storage.list_sessions(db_path, scan + 1, read_only, max_limit=MAX_SCAN + 1)
    more_to_scan = len(candidates) > scan
    candidates = candidates[:scan]
    needle = name.casefold() if name else None
    by_change = changed is not None or step is not None

    found: list[dict[str, Any]] = []
    for row in candidates:
        if len(found) == limit:
            break
        if needle is not None and needle not in row["session_name"].casefold():
            continue
        if not by_change:
            found.append(row)
            continue
        events = storage.read_session_events(db_path, row["session_id"], read_only=read_only)
        result = diff_session(row["session_id"], events, max_differences=100_000, path=changed or "")
        if result["status"] != CHANGES_FOUND:
            continue
        match = next((d for d in result["differences"] if step is None or d["step"] == step), None)
        if match is not None:
            found.append({**row, "match": {key: match[key] for key in (
                "from_seq", "to_seq", "step", "source_file", "source_line", "path", "kind",
                "before", "after")}})
    return {"sessions": found, "scanned": len(candidates), "more_to_scan": more_to_scan}
