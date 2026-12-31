"""Deterministic differences between adjacent stored events of one session.

Pure functions only: this module never touches the database.
"""

import difflib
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


MAX_ALIGNED_ITEMS = 2_000
MAX_ARRAY_DEPTH = 100


def first_mutation_key(difference: dict[str, Any]) -> tuple[int, str]:
    """Sort key that picks the first mutation among one transition's differences.

    A changed value comes before a removal, and a removal before an addition;
    ties go to the lowest path. A changed array is ranked by the items that
    changed in it, so an array that only lost an item counts as a removal and
    does not outrank a value that changed elsewhere in the payload.
    """
    return min((FIRST_MUTATION_RANK[item["kind"]], item["path"]) for item in expand_arrays(difference))


def expand_arrays(difference: dict[str, Any]) -> list[dict[str, Any]]:
    """Split a changed array into the items that changed.

    Items are compared index by index, or aligned by content when that needs
    fewer changes, so an inserted or removed item shows as one addition or
    removal instead of shifting every later index. Items that take each
    other's place are compared, and nested objects and arrays inside them are
    split further. An added item is reported at its new index, a
    removed item at its old one. Arrays longer than MAX_ALIGNED_ITEMS are
    compared index by index, and arrays nested more than MAX_ARRAY_DEPTH deep
    are kept whole. Any other difference is returned unchanged.
    Seq, step and source file metadata is copied onto every item.
    """
    return _expand_arrays(difference, MAX_ARRAY_DEPTH)


def _expand_arrays(difference: dict[str, Any], levels: int) -> list[dict[str, Any]]:
    """expand_arrays, splitting at most `levels` arrays inside each other."""
    before, after = difference["before"], difference["after"]
    if (levels == 0 or difference["kind"] != CHANGED
            or not (isinstance(before, list) and isinstance(after, list))):
        return [difference]
    meta = {key: difference[key] for key in ("from_seq", "to_seq", "step", "source_file", "source_line")
            if key in difference}
    path = difference["path"]
    parts: list[dict[str, Any]] = []
    # Both walks below often compare the same two items. Remembering the result
    # keeps the work from doubling at every level of nested arrays.
    seen: dict[tuple[int, int], list[dict[str, Any]]] = {}

    def removed(index: int) -> None:
        parts.append({**_difference(f"{path}/{index}", REMOVED, before[index], None, True, False), **meta})

    def added(index: int) -> None:
        parts.append({**_difference(f"{path}/{index}", ADDED, None, after[index], False, True), **meta})

    def compared(old: int, new: int) -> None:
        if (old, new) not in seen:
            items = seen[old, new] = []
            for inner in diff_payloads(before[old], after[new]):
                inner.update(path=f"{path}/{new}" + inner["path"], **meta)
                items.extend(_expand_arrays(inner, levels - 1))
        parts.extend(seen[old, new])

    def walk(opcodes) -> list[dict[str, Any]]:
        parts.clear()
        for tag, i1, i2, j1, j2 in opcodes:
            if tag == "equal":
                continue
            paired = min(i2 - i1, j2 - j1)
            for offset in range(paired):
                compared(i1 + offset, j1 + offset)
            for index in range(i1 + paired, i2):
                removed(index)
            for index in range(j1 + paired, j2):
                added(index)
        return list(parts)

    by_index = walk([("replace", 0, len(before), 0, len(after))])
    by_content = walk(_array_opcodes(before, after))
    # Content alignment only wins when it explains the change in fewer steps,
    # so fixed-shape arrays (boards, coordinates) keep their index view.
    return by_content if len(by_content) < len(by_index) else by_index


def _array_opcodes(before: list[Any], after: list[Any]) -> list[tuple[str, int, int, int, int]]:
    if max(len(before), len(after)) > MAX_ALIGNED_ITEMS:
        return [("replace", 0, len(before), 0, len(after))]
    canonical = [[json.dumps(item, sort_keys=True) for item in items] for items in (before, after)]
    matcher = difflib.SequenceMatcher(None, canonical[0], canonical[1], autojunk=False)
    return matcher.get_opcodes()


def _pointer_tokens(pointer: str) -> list[str]:
    return pointer.split("/")[1:] if pointer else []


def validate_seq_range(from_seq: int | None, to_seq: int | None) -> None:
    """Raise ValueError unless the bounds are whole numbers of 0 or more, in order."""
    for name, value in (("from_seq", from_seq), ("to_seq", to_seq)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ValueError(f"{name} must be 0 or more")
    if from_seq is not None and to_seq is not None and from_seq > to_seq:
        raise ValueError("from_seq must not be after to_seq")


def resolve_pointer(value: Any, pointer: str) -> tuple[bool, Any]:
    """Follow an exact JSON Pointer (no wildcards); (False, None) when it leads nowhere."""
    for raw in pointer.split("/")[1:] if pointer else []:
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif (isinstance(value, list) and token.isdigit() and (token == "0" or not token.startswith("0"))
              and int(token) < len(value)):
            value = value[int(token)]
        else:
            return False, None
    return True, value


def validate_path_filter(pattern: str) -> str:
    """Return a path filter unchanged, or raise ValueError if it is not a JSON Pointer."""
    if pattern and not pattern.startswith("/"):
        raise ValueError("path filter must start with / (a JSON Pointer such as /user/role)")
    return pattern


def validate_ignore(patterns: Iterable[str]) -> list[str]:
    """Return ignore patterns as a list, or raise ValueError. The root is not allowed."""
    patterns = list(patterns)
    for pattern in patterns:
        if not pattern.startswith("/"):
            raise ValueError("ignore pattern must be a JSON Pointer below the root, such as /created_at")
    return patterns


def strip_ignored(value: Any, patterns: Iterable[str]) -> Any:
    """A copy of `value` without the locations the ignore patterns name.

    `*` matches any one key or array index. An object member is removed; an
    array item named by a pattern's last segment is removed too, so later
    items move up. The original value is never modified.
    """
    token_lists = [_pointer_tokens(pattern) for pattern in patterns]
    return _strip(value, token_lists) if token_lists else value


def _strip(value: Any, token_lists: list[list[str]]) -> Any:
    if isinstance(value, dict):
        items = [(key, escape_pointer_token(key), item) for key, item in value.items()]
    elif isinstance(value, list):
        items = [(index, str(index), item) for index, item in enumerate(value)]
    else:
        return value
    kept = []
    for key, token, item in items:
        rests = [tokens[1:] for tokens in token_lists if tokens[0] in ("*", token)]
        if any(not rest for rest in rests):
            continue
        kept.append((key, _strip(item, rests) if rests else item))
    if isinstance(value, dict):
        return dict(kept)
    return [item for _, item in kept]


def path_matches(path: str, pattern: str) -> bool:
    """True when a difference at `path` touches the filter `pattern`.

    `*` in the pattern matches any one segment. A difference matches when its
    path lies under the pattern, or when it changes a parent that contains it.
    """
    for have, want in zip(_pointer_tokens(path), _pointer_tokens(pattern), strict=False):
        if want != "*" and have != want:
            return False
    return True


def diff_session(
    session_id: str,
    events: Iterable[Mapping[str, Any]],
    max_differences: int = DEFAULT_MAX_DIFFERENCES,
    path: str | None = None,
    ignore: Iterable[str] = (),
    from_seq: int | None = None,
    to_seq: int | None = None,
) -> dict[str, Any]:
    """Compare each event with the previous stored event of the session.

    from_seq and to_seq keep only the events in that inclusive seq range, so
    only transitions inside it are compared; the result then says so in
    "seq_range".

    Events may arrive in any order; they are sorted by seq. The result's
    status is "not_found" (no events), "insufficient_data" (one event),
    "no_changes", or "changed". A "changed" result carries the first
    mutation's fields at the top level, then every difference sorted by
    seq and path, cut to max_differences with truncated/omitted set.
    The first mutation comes from the earliest transition with differences;
    within it a changed value wins over a removed key, then an added key,
    and ties go to the lowest path.
    Missing seq numbers between stored events are listed in "gaps".
    With a path filter, changed arrays are split into items and only the
    differences that touch the filter are kept; the result says so in
    "path_filter". Locations matched by `ignore` patterns are removed from
    every payload before comparing (see strip_ignored); the result lists
    them in "ignored".
    """
    if max_differences < 1:
        raise ValueError("max_differences must be at least 1")
    if path is not None:
        validate_path_filter(path)
    ignore = validate_ignore(ignore)
    validate_seq_range(from_seq, to_seq)
    ranged = from_seq is not None or to_seq is not None
    in_range = {"seq_range": [from_seq, to_seq]} if ranged else {}

    ordered = sorted(events, key=lambda event: event["seq"])
    if not ordered:
        return {"status": NOT_FOUND, "session_id": session_id}
    if ranged:
        ordered = [event for event in ordered
                   if (from_seq is None or event["seq"] >= from_seq)
                   and (to_seq is None or event["seq"] <= to_seq)]
    if len(ordered) < 2:
        return {"status": INSUFFICIENT_DATA, "session_id": session_id, **in_range}

    differences: list[dict[str, Any]] = []
    gaps: list[dict[str, int]] = []
    for previous, current in zip(ordered, ordered[1:], strict=False):
        if current["seq"] == previous["seq"]:
            raise ValueError(f"seq {current['seq']} appears more than once")
        if current["seq"] != previous["seq"] + 1:
            gaps.append({"after_seq": previous["seq"], "before_seq": current["seq"]})
        before, after = (strip_ignored(event["payload"], ignore) for event in (previous, current))
        for difference in diff_payloads(before, after):
            difference.update(
                from_seq=previous["seq"],
                to_seq=current["seq"],
                step=current["step"],
                source_file=current.get("source_file"),
                source_line=current.get("source_line"),
            )
            differences.append(difference)

    if path is not None:
        differences = [
            item
            for difference in differences
            for item in expand_arrays(difference)
            if path_matches(item["path"], path)
        ]
        differences.sort(key=lambda difference: (difference["to_seq"], difference["path"]))
    extra: dict[str, Any] = {} if path is None else {"path_filter": path}
    if ignore:
        extra["ignored"] = ignore
    extra.update(in_range)

    if not differences:
        return {"status": NO_CHANGES, "session_id": session_id, "gaps": gaps, **extra}

    kept = differences[:max_differences]
    earliest = differences[0]["to_seq"]
    first = min(
        (difference for difference in differences if difference["to_seq"] == earliest),
        key=first_mutation_key,
    )
    return {
        "status": CHANGES_FOUND,
        "session_id": session_id,
        "from_seq": first["from_seq"],
        "to_seq": first["to_seq"],
        "step": first["step"],
        "source_file": first["source_file"],
        "source_line": first["source_line"],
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
        **extra,
    }
