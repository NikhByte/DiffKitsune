"""Deterministic differences between adjacent stored events of one session.

Pure functions only: this module never touches the database.
"""

import json
from collections.abc import Iterable, Mapping
from typing import Any

ADDED = "added"
REMOVED = "removed"
CHANGED = "changed"
TYPE_CHANGED = "type_changed"

NOT_FOUND = "not_found"
INSUFFICIENT_DATA = "insufficient_data"
NO_CHANGES = "no_changes"
CHANGES_FOUND = "changed"

DEFAULT_MAX_DIFFERENCES = 1000

# Which difference in the earliest changed transition is the first mutation:
# a value that changed beats a key that disappeared, which beats a new key.
FIRST_MUTATION_RANK = {CHANGED: 0, TYPE_CHANGED: 0, REMOVED: 1, ADDED: 2}


def json_type(value: Any) -> str:
    """Name the JSON type of a value. int and float are both "number"."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    raise TypeError(f"not a JSON value: {type(value).__name__}")


def escape_pointer_token(key: str) -> str:
    """Escape one JSON Pointer segment (RFC 6901): ~ becomes ~0, / becomes ~1."""
    return key.replace("~", "~0").replace("/", "~1")


def _same_json(before: Any, after: Any) -> bool:
    # Compare as serialized JSON so 1 and 1.0, or [1] and [1.0], differ.
    return json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True)


def _difference(
    path: str, kind: str, before: Any, after: Any, before_present: bool, after_present: bool
) -> dict[str, Any]:
    return {
        "path": path,
        "kind": kind,
        "before": before,
        "after": after,
        "before_present": before_present,
        "after_present": after_present,
    }


def _compare(path: str, before: Any, after: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in before.keys() | after.keys():
            child = f"{path}/{escape_pointer_token(key)}"
            if key not in after:
                out.append(_difference(child, REMOVED, before[key], None, True, False))
            elif key not in before:
                out.append(_difference(child, ADDED, None, after[key], False, True))
            else:
                _compare(child, before[key], after[key], out)
    elif json_type(before) != json_type(after):
        out.append(_difference(path, TYPE_CHANGED, before, after, True, True))
    elif not _same_json(before, after):
        out.append(_difference(path, CHANGED, before, after, True, True))


def diff_payloads(before: Any, after: Any) -> list[dict[str, Any]]:
    """List the differences between two payloads, sorted by path.

    Objects are compared key by key; arrays and scalars are compared whole.
    An added or removed object is one difference holding the whole object.
    """
    differences: list[dict[str, Any]] = []
    _compare("", before, after, differences)
    differences.sort(key=lambda difference: difference["path"])
    return differences


def diff_session(
    session_id: str,
    events: Iterable[Mapping[str, Any]],
    max_differences: int = DEFAULT_MAX_DIFFERENCES,
) -> dict[str, Any]:
    """Compare each event with the previous stored event of the session.

    Events may arrive in any order; they are sorted by seq. The result's
    status is "not_found" (no events), "insufficient_data" (one event),
    "no_changes", or "changed". A "changed" result carries the first
    mutation's fields at the top level, then every difference sorted by
    seq and path, cut to max_differences with truncated/omitted set.
    The first mutation comes from the earliest transition with differences;
    within it a changed value wins over a removed key, then an added key,
    and ties go to the lowest path.
    Missing seq numbers between stored events are listed in "gaps".
    """
    if max_differences < 1:
        raise ValueError("max_differences must be at least 1")

    ordered = sorted(events, key=lambda event: event["seq"])
    if not ordered:
        return {"status": NOT_FOUND, "session_id": session_id}
    if len(ordered) < 2:
        return {"status": INSUFFICIENT_DATA, "session_id": session_id}

    differences: list[dict[str, Any]] = []
    gaps: list[dict[str, int]] = []
    for previous, current in zip(ordered, ordered[1:], strict=False):
        if current["seq"] == previous["seq"]:
            raise ValueError(f"seq {current['seq']} appears more than once")
        if current["seq"] != previous["seq"] + 1:
            gaps.append({"after_seq": previous["seq"], "before_seq": current["seq"]})
        for difference in diff_payloads(previous["payload"], current["payload"]):
            difference.update(
                from_seq=previous["seq"],
                to_seq=current["seq"],
                step=current["step"],
                source_file=current.get("source_file"),
            )
            differences.append(difference)

    if not differences:
        return {"status": NO_CHANGES, "session_id": session_id, "gaps": gaps}

    kept = differences[:max_differences]
    earliest = differences[0]["to_seq"]
    first = min(
        (difference for difference in differences if difference["to_seq"] == earliest),
        key=lambda difference: (FIRST_MUTATION_RANK[difference["kind"]], difference["path"]),
    )
    return {
        "status": CHANGES_FOUND,
        "session_id": session_id,
        "from_seq": first["from_seq"],
        "to_seq": first["to_seq"],
        "step": first["step"],
        "source_file": first["source_file"],
        "path": first["path"],
        "kind": first["kind"],
        "before": first["before"],
        "after": first["after"],
        "before_present": first["before_present"],
        "after_present": first["after_present"],
        "differences": kept,
        "gaps": gaps,
        "truncated": len(kept) < len(differences),
        "omitted": len(differences) - len(kept),
    }
