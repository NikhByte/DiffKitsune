"""Compare two runs of the same program step by step.

Events are paired by step name and occurrence: the k-th event named "auth"
in run A is paired with the k-th event named "auth" in run B. Each pair's
payloads are diffed (A as before, B as after), and the first pair in run A's
seq order that differs is the first divergence.
"""

from collections.abc import Iterable, Mapping
from typing import Any

from diffkitsune.diff import (
    DEFAULT_MAX_DIFFERENCES,
    diff_payloads,
    expand_arrays,
    first_mutation_key,
    path_matches,
    strip_ignored,
    validate_ignore,
    validate_path_filter,
)

NOT_FOUND = "not_found"
SAME = "same"
DIVERGED = "diverged"


def _pair(a_events: list[Mapping[str, Any]], b_events: list[Mapping[str, Any]]):
    by_step: dict[str, list[Mapping[str, Any]]] = {}
    for event in b_events:
        by_step.setdefault(event["step"], []).append(event)
    taken: dict[str, int] = {}
    pairs, only_in_a, used_b = [], [], set()
    for event in a_events:
        index = taken.get(event["step"], 0)
        candidates = by_step.get(event["step"], [])
        if index < len(candidates):
            taken[event["step"]] = index + 1
            pairs.append((event, candidates[index]))
            used_b.add(candidates[index]["seq"])
        else:
            only_in_a.append({"seq": event["seq"], "step": event["step"]})
    only_in_b = [{"seq": e["seq"], "step": e["step"]} for e in b_events if e["seq"] not in used_b]
    return pairs, only_in_a, only_in_b


def compare_sessions(
    session_a: str,
    a_events: Iterable[Mapping[str, Any]],
    session_b: str,
    b_events: Iterable[Mapping[str, Any]],
    path: str | None = None,
    max_differences: int = DEFAULT_MAX_DIFFERENCES,
    ignore: Iterable[str] = (),
) -> dict[str, Any]:
    """Pair the two runs' steps and list how each pair's payloads differ.

    Locations matched by `ignore` patterns are removed from both payloads first.
    """
    if max_differences < 1:
        raise ValueError("max_differences must be at least 1")
    if path is not None:
        validate_path_filter(path)
    ignore = validate_ignore(ignore)
    a_list = sorted(a_events, key=lambda event: event["seq"])
    b_list = sorted(b_events, key=lambda event: event["seq"])
    missing = [sid for sid, events in ((session_a, a_list), (session_b, b_list)) if not events]
    if missing:
        return {"status": NOT_FOUND, "missing": missing}

    pairs, only_in_a, only_in_b = _pair(a_list, b_list)
    listed: list[dict[str, Any]] = []
    first: dict[str, Any] | None = None
    shown = omitted = 0
    for a, b in pairs:
        differences = diff_payloads(strip_ignored(a["payload"], ignore), strip_ignored(b["payload"], ignore))
        if path is not None:
            differences = [item for difference in differences for item in expand_arrays(difference)
                           if path_matches(item["path"], path)]
            differences.sort(key=lambda difference: difference["path"])
        if differences and first is None:
            pick = min(differences, key=first_mutation_key)
            first = {
                "step": a["step"], "a_seq": a["seq"], "b_seq": b["seq"],
                "a_source_file": a.get("source_file"), "b_source_file": b.get("source_file"),
                "a_source_line": a.get("source_line"), "b_source_line": b.get("source_line"),
                "path": pick["path"], "kind": pick["kind"],
                "a_value": pick["before"], "b_value": pick["after"],
                "a_present": pick["before_present"], "b_present": pick["after_present"],
            }
        room = max(0, max_differences - shown)
        kept = differences[:room]
        shown += len(kept)
        omitted += len(differences) - len(kept)
        listed.append({"step": a["step"], "a_seq": a["seq"], "b_seq": b["seq"],
                       "a_source_file": a.get("source_file"), "b_source_file": b.get("source_file"),
                       "a_source_line": a.get("source_line"), "b_source_line": b.get("source_line"),
                       "differences": kept})

    result: dict[str, Any] = {
        "status": DIVERGED if first is not None else SAME,
        "session_a": session_a,
        "session_b": session_b,
        "pairs": listed,
        "only_in_a": only_in_a,
        "only_in_b": only_in_b,
        "truncated": omitted > 0,
        "omitted": omitted,
    }
    if first is not None:
        result["first_divergence"] = first
    if path is not None:
        result["path_filter"] = path
    if ignore:
        result["ignored"] = ignore
    return result
