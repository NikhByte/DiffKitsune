"""Command-line interface: up | sessions | diff | view | compare | export | import | prune | mcp."""

import argparse
import datetime
import json
import os
import re
import sqlite3
import sys
from typing import Any, TextIO

from diffkitsune import __version__, storage
from diffkitsune.diff import (
    ADDED,
    CHANGED,
    DEFAULT_MAX_DIFFERENCES,
    FIRST_MUTATION_RANK,
    REMOVED,
    TYPE_CHANGED,
    diff_session,
    expand_arrays,
    resolve_pointer,
    validate_ignore,
    validate_path_filter,
)
from diffkitsune.validation import ValidationError, parse_body

EXIT_OK = 0
EXIT_NOT_FOUND = 1
EXIT_ERROR = 1
WRITING_COMMANDS = frozenset({"up", "import", "prune"})


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("port must be a number") from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return value


def _bounded(low: int, high: int):
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError("must be a number") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return value

    return parse


PATH_HELP = "show only changes at or under this JSON Pointer; * matches any one segment"


IGNORE_HELP = ("leave this JSON Pointer out of every payload before comparing; repeat for more; "
               "* matches any one segment")


def _ignore(text: str) -> str:
    try:
        return validate_ignore([text])[0]
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _add_seq_range(command: argparse.ArgumentParser) -> None:
    command.add_argument("--from-seq", type=_bounded(0, 2**63 - 1), metavar="SEQ",
                         help="compare only events from this seq on")
    command.add_argument("--to-seq", type=_bounded(0, 2**63 - 1), metavar="SEQ",
                         help="compare only events up to this seq")


def _range_text(result: dict[str, Any]) -> str:
    if "seq_range" not in result:
        return ""
    low, high = result["seq_range"]
    return f"seq {0 if low is None else low}\u2013{'' if high is None else high}"


def _add_ignore(command: argparse.ArgumentParser) -> None:
    command.add_argument("--ignore", type=_ignore, action="append", default=[], metavar="POINTER",
                         help=IGNORE_HELP)


def _ignored(result: dict[str, Any]) -> str:
    return f"ignoring {', '.join(result['ignored'])}" if result.get("ignored") else ""


def _exact_pointer(text: str) -> str:
    if text and not text.startswith("/"):
        raise argparse.ArgumentTypeError("must be a JSON Pointer such as /user/role")
    return text


def _path_filter(text: str) -> str:
    try:
        return validate_path_filter(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _session_id(text: str) -> str:
    if not 1 <= len(text) <= 128:
        raise argparse.ArgumentTypeError("must be 1 to 128 characters")
    return text


_DURATION_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def _duration(text: str) -> datetime.timedelta:
    match = re.fullmatch(r"([0-9]{1,6})([mhdw])", text)
    if not match or int(match.group(1)) == 0:
        raise argparse.ArgumentTypeError("must be a positive number with m, h, d or w, such as 7d")
    return datetime.timedelta(**{_DURATION_UNITS[match.group(2)]: int(match.group(1))})


def _utc_cutoff(age: datetime.timedelta) -> str:
    """The UTC time `age` ago, in the stored created_at_utc format."""
    moment = datetime.datetime.now(datetime.UTC) - age
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diffkitsune",
        description="Find the first step where your data changed.",
    )
    parser.add_argument(
        "--db",
        help="database file (default: $DIFFKITSUNE_DB, then ~/.diffkitsune/diffkitsune.db)",
    )
    parser.add_argument("--version", action="version", version=f"diffkitsune {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    up = commands.add_parser("up", help="start the local ingestion server on 127.0.0.1")
    up.add_argument("--port", type=_port, default=8420, help="TCP port (default: 8420)")

    sessions = commands.add_parser("sessions", help="list recent sessions")
    sessions.add_argument(
        "--limit",
        type=_bounded(1, storage.MAX_SESSION_LIMIT),
        default=storage.DEFAULT_SESSION_LIMIT,
        help="how many sessions to show (1-100, default: 20)",
    )
    sessions.add_argument("--changed", type=_path_filter, metavar="POINTER",
                          help="only sessions with a change at or under this JSON Pointer")
    sessions.add_argument("--step", help="only sessions with a change at this step")
    sessions.add_argument("--name", help="only sessions whose name contains this text")
    sessions.add_argument(
        "--scan",
        type=_bounded(1, 10_000),
        default=1000,
        help="how many recent sessions to search when filtering (default: 1000)",
    )

    diff = commands.add_parser("diff", help="show adjacent-step differences for a session")
    diff.add_argument("--json", action="store_true", help="print the result as JSON")
    diff.add_argument("session_id")
    diff.add_argument(
        "--max",
        type=_bounded(1, 100_000),
        default=DEFAULT_MAX_DIFFERENCES,
        dest="max_differences",
        help="most differences to list (default: 1000)",
    )
    diff.add_argument("--path", type=_path_filter, help=PATH_HELP)
    _add_ignore(diff)
    _add_seq_range(diff)
    diff.add_argument(
        "--verbose",
        action="store_true",
        help="list every difference with complete before and after values",
    )
    view = commands.add_parser("view", help="write a read-only HTML page of a session's diff")
    view.add_argument("session_id")
    view.add_argument("--out", help="page path (default: diffkitsune-SESSION_ID.html)")
    view.add_argument("--force", action="store_true", help="overwrite an existing file")
    view.add_argument("--path", type=_path_filter, help=PATH_HELP)
    _add_ignore(view)
    _add_seq_range(view)
    view.add_argument("--against", metavar="SESSION_B",
                      help="write the compare page of SESSION_ID (A) against SESSION_B instead")
    view.add_argument(
        "--max",
        type=_bounded(1, 100_000),
        default=DEFAULT_MAX_DIFFERENCES,
        dest="max_differences",
        help="most differences to list (default: 1000)",
    )
    compare = commands.add_parser("compare", help="compare two runs step by step")
    compare.add_argument("--json", action="store_true", help="print the result as JSON")
    compare.add_argument("session_a", help="the run that behaved (A)")
    compare.add_argument("session_b", help="the run to check against it (B)")
    compare.add_argument("--path", type=_path_filter, help=PATH_HELP)
    _add_ignore(compare)
    compare.add_argument(
        "--max",
        type=_bounded(1, 100_000),
        default=DEFAULT_MAX_DIFFERENCES,
        dest="max_differences",
        help="most differences to list (default: 1000)",
    )
    show = commands.add_parser("show", help="list a session's steps, or print the payload stored at one")
    show.add_argument("session_id")
    show.add_argument("seq", nargs="?", type=_bounded(0, 2**63 - 1), help="the step's seq number")
    show.add_argument("--path", metavar="POINTER", type=_exact_pointer,
                      help="print only the value at this JSON Pointer (no *)")

    export = commands.add_parser("export", help="write one session to a JSON file")
    export.add_argument("session_id")
    export.add_argument(
        "--out", help="file path, or - for standard output (default: diffkitsune-SESSION_ID.json)"
    )
    export.add_argument("--force", action="store_true", help="overwrite an existing file")

    import_ = commands.add_parser("import", help="load a session from an exported JSON file")
    import_.add_argument("file", help="exported file, or - for standard input")
    import_.add_argument("--as", dest="as_id", metavar="SESSION_ID", type=_session_id,
                         help="store it under this session ID instead of the one in the file")

    prune = commands.add_parser(
        "prune", help="delete whole sessions, by ID, by age or beyond the newest N"
    )
    prune.add_argument("session_ids", nargs="*", metavar="SESSION_ID", help="sessions to delete")
    prune.add_argument(
        "--older-than", type=_duration, metavar="AGE",
        help="sessions whose latest event is older than AGE, such as 30m, 12h, 7d or 4w",
    )
    prune.add_argument(
        "--keep", type=_bounded(0, 1_000_000), metavar="N", help="never delete the N most recent sessions"
    )
    prune.add_argument("--dry-run", action="store_true", help="list what would be deleted, delete nothing")

    doctor = commands.add_parser("doctor", help="check the database, the server and the settings")
    doctor.add_argument("--port", type=_port, default=8420, help="server port to check (default: 8420)")
    commands.add_parser(
        "mcp", help="serve the read-only MCP tools over stdio (no HTTP server)"
    )
    return parser


def _value(value: Any, present: bool) -> str:
    if not present:
        return "(missing)"
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _print_sessions(rows: list[dict[str, Any]], out: TextIO) -> None:
    if not rows:
        print("No sessions recorded yet.", file=out)
        return
    id_width = max(len("SESSION"), *(len(row["session_id"]) for row in rows))
    name_width = max(len("NAME"), *(len(row["session_name"]) for row in rows))
    print(f"{'SESSION':<{id_width}}  {'NAME':<{name_width}}  {'EVENTS':>6}  LATEST (UTC)", file=out)
    for row in rows:
        print(
            f"{row['session_id']:<{id_width}}  {row['session_name']:<{name_width}}  "
            f"{row['event_count']:>6}  {row['latest_event_at_utc']}",
            file=out,
        )


def _short(value: Any, width: int = 24) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= width else text[: width - 1] + "\u2026"


def _print_found(found: dict[str, Any], scan: int, out: TextIO) -> None:
    rows = found["sessions"]
    if not rows:
        print("No sessions match.", file=out)
    elif "match" not in rows[0]:
        _print_sessions(rows, out)
    else:
        id_width = max(len("SESSION"), *(len(row["session_id"]) for row in rows))
        name_width = max(len("NAME"), *(len(row["session_name"]) for row in rows))
        print(f"{'SESSION':<{id_width}}  {'NAME':<{name_width}}  {'EVENTS':>6}  "
              f"{'LATEST (UTC)':<24}  MATCH", file=out)
        for row in rows:
            match = row["match"]
            if match["kind"] == "added":
                change = f"+ {_short(match['after'])}"
            elif match["kind"] == "removed":
                change = f"\u2212 {_short(match['before'])}"
            else:
                change = f"{_short(match['before'])} \u2192 {_short(match['after'])}"
            print(f"{row['session_id']:<{id_width}}  {row['session_name']:<{name_width}}  "
                  f"{row['event_count']:>6}  {row['latest_event_at_utc']:<24}  "
                  f"{match['step']}  {match['path']}  {change}", file=out)
    if found["more_to_scan"]:
        print(f"Searched the {scan} most recent sessions; use --scan to search more.", file=out)


# Compact diff layout


class _Style:
    """ANSI colours for a terminal; plain text everywhere else."""

    CODES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33",
             "magenta": "35", "cyan": "36"}

    def __init__(self, out: TextIO) -> None:
        isatty = getattr(out, "isatty", None)
        self.enabled = bool(isatty and isatty()) and "NO_COLOR" not in os.environ
        encoding = getattr(out, "encoding", None) or "utf-8"
        try:
            "\u2192\u00b7\u25b6\u2212".encode(encoding)
            self.arrow, self.dot, self.mark, self.minus = "\u2192", "\u00b7", "\u25b6", "\u2212"
        except (LookupError, UnicodeEncodeError):
            self.arrow, self.dot, self.mark, self.minus = "->", "|", ">", "-"

    def __call__(self, text: str, *names: str) -> str:
        if not self.enabled or not names:
            return text
        codes = ";".join(self.CODES[name] for name in names)
        return f"\033[{codes}m{text}\033[0m"


def _place(item: dict[str, Any], unknown: str = "(unknown file)", side: str = "") -> str:
    """Where a snapshot was taken, as file.py:42, or just the file when no line is stored."""
    source_file, line = item[f"{side}source_file"], item[f"{side}source_line"]
    if not source_file:
        return unknown
    return source_file if line is None else f"{source_file}:{line}"


def _pair_places(pair: dict[str, Any]) -> list[str]:
    """A's place, then B's when it is a different one."""
    return list(dict.fromkeys((_place(pair, side="a_"), _place(pair, side="b_"))))


def _expand(difference: dict[str, Any]) -> list[dict[str, Any]]:
    """Split a changed array into the items that changed, for display."""
    return expand_arrays(difference)


def _changes(differences: list[dict[str, Any]]) -> dict[tuple, list[dict[str, Any]]]:
    """Group differences by transition, value changes first, then removed, then added."""
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for difference in differences:
        key = (difference["from_seq"], difference["to_seq"], difference["step"],
               _place(difference))
        groups.setdefault(key, []).extend(_expand(difference))
    for changes in groups.values():
        changes.sort(key=lambda change: (FIRST_MUTATION_RANK[change["kind"]], change["path"]))
    return groups


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def _change_line(change: dict[str, Any], width: int, style: _Style) -> str:
    kind = change["kind"]
    path = style(change["path"].ljust(width), "cyan")
    if kind == ADDED:
        return f"{style('+', 'green', 'bold')} {path}  {style(_value(change['after'], True), 'green')}"
    if kind == REMOVED:
        return (f"{style(style.minus, 'red', 'bold')} {path}  "
                f"{style(_value(change['before'], True), 'red')}")
    colour = "magenta" if kind == TYPE_CHANGED else "green"
    line = (f"{style('~', 'yellow' if kind == CHANGED else 'magenta', 'bold')} {path}  "
            f"{style(_value(change['before'], True), 'dim')} {style(style.arrow, 'dim')} "
            f"{style(_value(change['after'], True), colour)}")
    if kind == TYPE_CHANGED:
        line += style("  (type changed)", "dim")
    return line


def _compare(args: argparse.Namespace, db_path, out: TextIO) -> int:
    from diffkitsune.compare import compare_sessions

    def load(session_id: str) -> list[dict[str, Any]]:
        if not db_path.exists():
            return []
        return storage.read_session_events(db_path, session_id, read_only=True)

    a_events, b_events = load(args.session_a), load(args.session_b)
    result = compare_sessions(args.session_a, a_events, args.session_b, b_events,
                              args.path, args.max_differences, args.ignore)
    if args.json:
        _print_json(result, out)
        return EXIT_NOT_FOUND if result["status"] == "not_found" else EXIT_OK
    if result["status"] == "not_found":
        print(f"not_found: no session with id {result['missing'][0]}", file=out)
        return EXIT_NOT_FOUND
    _print_compare(result, a_events[0]["session_name"], b_events[0]["session_name"], out)
    return EXIT_OK


def _print_json(result: dict[str, Any], out: TextIO) -> None:
    print(json.dumps(result, ensure_ascii=False, indent=2), file=out)


def _resolve(value: Any, pointer: str) -> tuple[bool, Any]:
    return resolve_pointer(value, pointer)


def _show(args: argparse.Namespace, db_path, out: TextIO) -> int:
    events = (storage.read_session_events(db_path, args.session_id, read_only=True)
              if db_path.exists() else [])
    if not events:
        print(f"not_found: no session with id {args.session_id}", file=out)
        return EXIT_NOT_FOUND
    if args.seq is None:
        if args.path is not None:
            print("error: --path needs a SEQ", file=out)
            return EXIT_ERROR
        style = _Style(out)
        print(f"{style(events[0]['session_name'], 'bold')}  {style(args.session_id, 'dim')}", file=out)
        step_width = max(len("STEP"), *(len(event["step"]) for event in events))
        seq_width = max(len("SEQ"), *(len(str(event["seq"])) for event in events))
        print(f"{'SEQ':>{seq_width}}  {'STEP':<{step_width}}  {'CREATED (UTC)':<24}  FILE", file=out)
        for event in events:
            print(f"{event['seq']:>{seq_width}}  {event['step']:<{step_width}}  "
                  f"{event['created_at_utc']:<24}  {_place(event)}", file=out)
        return EXIT_OK
    event = next((event for event in events if event["seq"] == args.seq), None)
    if event is None:
        print(f"not_found: session {args.session_id} has no seq {args.seq}", file=out)
        return EXIT_NOT_FOUND
    found, value = _resolve(event["payload"], args.path or "")
    if not found:
        print(f"not_found: seq {args.seq} has nothing at {args.path}", file=out)
        return EXIT_NOT_FOUND
    style = _Style(out)
    parts = [f"seq {event['seq']}", event["step"], _place(event)]
    if args.path:
        parts.append(args.path)
    print(style(f"{event['session_name']}  {args.session_id}  " + f" {style.dot} ".join(parts), "dim"),
          file=out)
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True), file=out)
    return EXIT_OK


def _print_compare(result: dict[str, Any], name_a: str, name_b: str, out: TextIO) -> None:
    style = _Style(out)
    print(f"{style(name_a, 'bold')}  {style(result['session_a'], 'dim')}  vs  "
          f"{style(name_b, 'bold')}  {style(result['session_b'], 'dim')}", file=out)
    differing = [pair for pair in result["pairs"] if pair["differences"]]
    summary = [_count(len(result["pairs"]), "step") + " paired", f"{len(differing)} differ"
               + ("s" if len(differing) == 1 else "")]
    if result["only_in_a"]:
        summary.append(f"{len(result['only_in_a'])} only in A")
    if result["only_in_b"]:
        summary.append(f"{len(result['only_in_b'])} only in B")
    if "path_filter" in result:
        summary.append(f"only {result['path_filter']}")
    if result.get("ignored"):
        summary.append(_ignored(result))
    print(style(f" {style.dot} ".join(summary), "dim"), file=out)

    def where(pair: dict[str, Any]) -> str:
        return " / ".join(_pair_places(pair))

    if result["status"] == "same":
        print("same: every paired step has the same payload", file=out)
    else:
        groups = [(pair, sorted((change for d in pair["differences"] for change in _expand(d)),
                                key=lambda c: (FIRST_MUTATION_RANK[c["kind"]], c["path"])))
                  for pair in differing]
        width = min(40, max(len(change["path"]) for _, changes in groups for change in changes))
        first = result["first_divergence"]
        shown = _expand({"path": first["path"], "kind": first["kind"], "before": first["a_value"],
                         "after": first["b_value"]})
        shown.sort(key=lambda change: (FIRST_MUTATION_RANK[change["kind"]], change["path"]))
        seqs = f"A seq {first['a_seq']} {style.dot} B seq {first['b_seq']}"
        print("", file=out)
        print(f"{style(style.mark + ' First divergence', 'yellow', 'bold')}  "
              f"{style(first['step'], 'bold')}  {style(seqs, 'dim')}  {style(where(first), 'dim')}",
              file=out)
        print("    " + _change_line(shown[0], width, style), file=out)
        print("", file=out)
        for pair, changes in groups:
            seqs = f"A seq {pair['a_seq']} {style.dot} B seq {pair['b_seq']}"
            print(f"{style(pair['step'], 'bold')}  {style(seqs, 'dim')}  {style(where(pair), 'dim')}",
                  file=out)
            for change in changes:
                print("    " + _change_line(change, width, style), file=out)
        if result["truncated"]:
            print(style(f"... truncated: {result['omitted']} more differences not shown", "dim"),
                  file=out)
    for side in ("a", "b"):
        for event in result[f"only_in_{side}"]:
            print(style(f"only in {side.upper()}: seq {event['seq']} {event['step']}", "yellow"),
                  file=out)


def _print_diff(result: dict[str, Any], session_name: str | None, event_count: int,
                out: TextIO) -> None:
    style = _Style(out)
    session_id = result["session_id"]
    status = result["status"]
    if status == "not_found":
        print(f"not_found: no session with id {session_id}", file=out)
        return
    print(f"{style(session_name or '(unnamed)', 'bold')}  {style(session_id, 'dim')}", file=out)
    if status == "insufficient_data":
        print("insufficient_data: a diff needs at least two stored events", file=out)
        return
    gaps = result.get("gaps", [])
    gap_text = _count(len(gaps), "gap") if gaps else "no gaps"
    only = f" {style.dot} only {result['path_filter']}" if "path_filter" in result else ""
    ignoring = f" {style.dot} {_ignored(result)}" if result.get("ignored") else ""
    if "seq_range" in result:
        ignoring += f" {style.dot} {_range_text(result)}"
    if status == "no_changes":
        what = (f"nothing changed under {result['path_filter']}" if only
                else "every step has the same payload")
        print(style(f"{_count(event_count, 'event')} {style.dot} no_changes: {what} "
                    f"{style.dot} {gap_text}{ignoring}", "dim"), file=out)
    else:
        groups = _changes(result["differences"])
        total = sum(len(changes) for changes in groups.values())
        print(style(f"{_count(event_count, 'event')} {style.dot} "
                    f"{_count(len(groups), 'step')} changed {style.dot} "
                    f"{_count(total, 'change')} {style.dot} {gap_text}{only}{ignoring}", "dim"), file=out)
        width = max(len(change["path"]) for changes in groups.values() for change in changes)
        width = min(width, 40)
        first = _expand(result)
        first.sort(key=lambda change: (FIRST_MUTATION_RANK[change["kind"]], change["path"]))
        print("", file=out)
        seqs = f"seq {result['from_seq']} {style.arrow} {result['to_seq']}"
        print(f"{style(style.mark + ' First mutation', 'yellow', 'bold')}  "
              f"{style(seqs, 'dim')}  "
              f"{style(result['step'], 'bold')}  "
              f"{style(_place(result), 'dim')}", file=out)
        print("    " + _change_line(first[0], width, style), file=out)
        print("", file=out)
        seq_width = max(len(f"{key[0]} {style.arrow} {key[1]}") for key in groups)
        step_width = max(len(key[2]) for key in groups)
        for (from_seq, to_seq, step, place), changes in groups.items():
            seqs = f"{from_seq} {style.arrow} {to_seq}".rjust(seq_width)
            print(f"{style(seqs, 'dim')}  {style(step.ljust(step_width), 'bold')}  "
                  f"{style(place, 'dim')}", file=out)
            for change in changes:
                print("    " + _change_line(change, width, style), file=out)
        if result["truncated"]:
            print(style(f"... truncated: {result['omitted']} more differences not shown", "dim"),
                  file=out)
    for gap in gaps:
        print(style(f"gap: no events between seq {gap['after_seq']} and {gap['before_seq']}",
                    "yellow"), file=out)
    if status != "no_changes":
        print("", file=out)
        print(style(f"full before/after values: diffkitsune diff {session_id} --verbose", "dim"),
              file=out)


# Full listing (--verbose)


def _print_diff_verbose(result: dict[str, Any], session_name: str | None, out: TextIO) -> None:
    session_id = result["session_id"]
    status = result["status"]
    if status == "not_found":
        print(f"not_found: no session with id {session_id}", file=out)
        return
    label = f"Session {session_id}" + (f" ({session_name})" if session_name else "")
    if status == "insufficient_data":
        print(f"{label}\ninsufficient_data: a diff needs at least two stored events", file=out)
        return

    print(label, file=out)
    if result.get("ignored"):
        print(_ignored(result), file=out)
    if status == "no_changes":
        if "path_filter" in result:
            print(f"no_changes: nothing changed under {result['path_filter']}", file=out)
        else:
            print("no_changes: every step has the same payload", file=out)
    else:
        print("", file=out)
        print("First mutation", file=out)
        print(f"  step:    {result['step']}", file=out)
        print(f"  file:    {_place(result, '(unknown)')}", file=out)
        print(f"  seq:     {result['from_seq']} -> {result['to_seq']}", file=out)
        print(f"  path:    {result['path']}", file=out)
        print(f"  kind:    {result['kind']}", file=out)
        print(f"  before:  {_value(result['before'], result['before_present'])}", file=out)
        print(f"  after:   {_value(result['after'], result['after_present'])}", file=out)
        print("", file=out)
        print("All differences", file=out)
        transition = None
        for difference in result["differences"]:
            key = (difference["from_seq"], difference["to_seq"])
            if key != transition:
                transition = key
                print(
                    f"  seq {key[0]} -> {key[1]}  {difference['step']}  "
                    f"({_place(difference, 'unknown file')})",
                    file=out,
                )
            print(
                f"    {difference['kind']:<12}  {difference['path']}  "
                f"{_value(difference['before'], difference['before_present'])} -> "
                f"{_value(difference['after'], difference['after_present'])}",
                file=out,
            )
        if result["truncated"]:
            print(f"  ... truncated: {result['omitted']} more differences not shown", file=out)

    for gap in result.get("gaps", []):
        print(
            f"gap: no events between seq {gap['after_seq']} and {gap['before_seq']}",
            file=out,
        )


def _write_view(args: argparse.Namespace, db_path, out: TextIO) -> int:
    from pathlib import Path

    from diffkitsune.view import render, render_compare

    def load(session_id: str) -> list[dict[str, Any]]:
        if not db_path.exists():
            return []
        return storage.read_session_events(db_path, session_id, read_only=True)

    events = load(args.session_id)
    if args.against is not None:
        from diffkitsune.compare import compare_sessions

        b_events = load(args.against)
        result = compare_sessions(args.session_id, events, args.against, b_events,
                                  args.path, args.max_differences, args.ignore)
        if result["status"] == "not_found":
            print(f"not_found: no session with id {result['missing'][0]}", file=out)
            return EXIT_NOT_FOUND
        target = Path(args.out or f"diffkitsune-{args.session_id}-vs-{args.against}.html")
        page = render_compare(result, events, b_events)
    else:
        result = diff_session(args.session_id, events, args.max_differences, args.path, args.ignore,
                              args.from_seq, args.to_seq)
        if result["status"] == "not_found":
            print(f"not_found: no session with id {args.session_id}", file=out)
            return EXIT_NOT_FOUND
        target = Path(args.out or f"diffkitsune-{args.session_id}.html")
        page = render(result, events)
    try:
        mode = "w" if args.force else "x"
        with open(target, mode, encoding="utf-8") as handle:
            handle.write(page)
    except FileExistsError:
        print(f"error: {target} exists; use --force to overwrite it", file=out)
        return EXIT_ERROR
    except OSError as error:
        print(f"error: could not write {target}: {error.strerror}", file=sys.stderr)
        return EXIT_ERROR
    print(target, file=out)
    return EXIT_OK


def _export(args: argparse.Namespace, db_path, out: TextIO) -> int:
    from diffkitsune.transfer import export_session, export_text

    events = (storage.read_session_events(db_path, args.session_id, read_only=True)
              if db_path.exists() else [])
    if not events:
        print(f"not_found: no session with id {args.session_id}", file=out)
        return EXIT_NOT_FOUND
    text = export_text(export_session(events))
    if args.out == "-":
        out.write(text)
        return EXIT_OK
    target = args.out or f"diffkitsune-{args.session_id}.json"
    try:
        with open(target, "w" if args.force else "x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError:
        print(f"error: {target} exists; use --force to overwrite it", file=out)
        return EXIT_ERROR
    except OSError as error:
        print(f"error: could not write {target}: {error.strerror}", file=sys.stderr)
        return EXIT_ERROR
    print(f"{target}  ({_count(len(events), 'event')})", file=out)
    return EXIT_OK


def _import(args: argparse.Namespace, db_path, out: TextIO) -> int:
    from diffkitsune.scrub import parse_extra_keys
    from diffkitsune.transfer import TransferError, import_session

    try:
        if args.file == "-":
            raw = sys.stdin.buffer.read()
        else:
            with open(args.file, "rb") as handle:
                raw = handle.read()
    except OSError as error:
        print(f"error: could not read {args.file}: {error.strerror}", file=sys.stderr)
        return EXIT_ERROR
    try:
        document = parse_body(raw)
    except ValidationError as error:
        print(f"error: {args.file}: {error.message}", file=out)
        return EXIT_ERROR
    try:
        result = import_session(db_path, document, args.as_id,
                                parse_extra_keys(os.environ.get("DIFFKITSUNE_REDACT_KEYS")))
    except TransferError as error:
        print(f"error: {args.file}: {error}; nothing imported", file=out)
        return EXIT_ERROR
    except storage.SchemaTooNew as error:
        print(f"error: {error}; nothing imported", file=sys.stderr)
        return EXIT_ERROR
    session_id = result["session_id"]
    if result["status"] == "conflict":
        print(f"conflict: session {session_id} already has a different event at seq {result['seq']}; "
              "nothing imported. Use --as NEW_ID to import it under another ID.", file=out)
        return EXIT_ERROR
    if result["status"] == "already_present":
        print(f"Session {session_id} is already here; nothing new to import.", file=out)
        return EXIT_OK
    print(f"Imported {_count(result['stored'], 'event')} into {session_id}. "
          f"See it with: diffkitsune diff {session_id}", file=out)
    return EXIT_OK


def _prune(args: argparse.Namespace, db_path, out: TextIO) -> int:
    before = _utc_cutoff(args.older_than) if args.older_than else None
    if not db_path.exists():
        if args.session_ids:
            print(f"not_found: no session with id {', '.join(args.session_ids)}", file=out)
            return EXIT_NOT_FOUND
        print("No sessions to delete.", file=out)
        return EXIT_OK
    result = storage.prune_sessions(
        db_path, before=before, keep=args.keep, session_ids=args.session_ids or None, dry_run=args.dry_run
    )
    if result["status"] == "not_found":
        print(f"not_found: no session with id {', '.join(result['missing'])}; nothing deleted", file=out)
        return EXIT_NOT_FOUND
    if not result["sessions"]:
        print("No sessions to delete.", file=out)
        return EXIT_OK
    _print_sessions(result["sessions"], out)
    counted = f"{_count(len(result['sessions']), 'session')} ({_count(result['events'], 'event')})"
    summary = f"Would delete {counted}; nothing deleted." if args.dry_run else f"Deleted {counted}."
    print(f"\n{summary}", file=out)
    return EXIT_OK


def _doctor(args: argparse.Namespace, db_path, out: TextIO) -> int:
    from diffkitsune.doctor import FAIL, header, run_checks

    source = "--db" if args.db else ("DIFFKITSUNE_DB" if os.environ.get(storage.DB_ENV_VAR) else "default")
    checks = run_checks(db_path, source, args.port, os.environ)
    print(header(), file=out)
    for check in checks:
        print(f"{check['level']:<5} {check['name']:<10} {check['message']}", file=out)
        if check["fix"]:
            print(f"      {'':<10} \u2192 {check['fix']}", file=out)
    return EXIT_ERROR if any(check["level"] == FAIL for check in checks) else EXIT_OK


def main(argv: list[str] | None = None, out: TextIO | None = None) -> int:
    try:
        return _run(argv, out)
    except BrokenPipeError:
        # The reader went away, as with `diffkitsune diff ... | head`. Point
        # stdout at /dev/null so the interpreter's final flush stays quiet.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return EXIT_OK


def _run(argv: list[str] | None, out: TextIO | None) -> int:
    out = sys.stdout if out is None else out
    parser = build_parser()
    args = parser.parse_args(argv)
    if (getattr(args, "from_seq", None) is not None and getattr(args, "to_seq", None) is not None
            and args.from_seq > args.to_seq):
        parser.error("from_seq must not be after to_seq")
    if getattr(args, "against", None) is not None and (args.from_seq is not None or args.to_seq is not None):
        parser.error("--from-seq and --to-seq do not apply to --against")
    if args.command == "prune":
        if not (args.session_ids or args.older_than or args.keep is not None):
            parser.error("prune needs SESSION_ID, --older-than or --keep")
        if args.session_ids and (args.older_than or args.keep is not None):
            parser.error("prune takes SESSION_IDs or --older-than/--keep, not both")
    # Only the commands that write to the database may create its folder.
    db_path = storage.resolve_db_path(args.db, create_parent=args.command in WRITING_COMMANDS)

    if args.command == "doctor":
        return _doctor(args, db_path, out)

    if args.command == "up":
        from diffkitsune.server import PortInUse, run

        try:
            run(db_path, port=args.port)
        except PortInUse:
            print(f"error: port {args.port} is already in use. Is DiffKitsune already running? "
                  f"Check with: diffkitsune doctor --port {args.port}, or pick another port with --port",
                  file=sys.stderr)
            return EXIT_ERROR
        except storage.SchemaTooNew as error:
            print(f"error: {error}", file=sys.stderr)
            return EXIT_ERROR
        except sqlite3.Error as error:
            print(f"error: could not open the database: {type(error).__name__}", file=sys.stderr)
            return EXIT_ERROR
        return EXIT_OK

    if args.command == "mcp":
        from diffkitsune.mcp_server import run as run_mcp

        run_mcp(db_path)
        return EXIT_OK

    try:
        if args.command == "sessions":
            if args.changed is None and args.step is None and args.name is None:
                rows = storage.list_sessions(db_path, args.limit, read_only=True) if db_path.exists() else []
                _print_sessions(rows, out)
                return EXIT_OK
            from diffkitsune.search import find_sessions

            found = (find_sessions(db_path, args.changed, args.step, args.name, args.limit, args.scan,
                                   read_only=True)
                     if db_path.exists() else {"sessions": [], "more_to_scan": False})
            _print_found(found, args.scan, out)
            return EXIT_OK

        if args.command == "compare":
            return _compare(args, db_path, out)

        if args.command == "view":
            return _write_view(args, db_path, out)

        if args.command == "prune":
            return _prune(args, db_path, out)

        if args.command == "show":
            return _show(args, db_path, out)

        if args.command == "export":
            return _export(args, db_path, out)

        if args.command == "import":
            return _import(args, db_path, out)

        events = (storage.read_session_events(db_path, args.session_id, read_only=True)
                  if db_path.exists() else [])
        result = diff_session(args.session_id, events, args.max_differences, args.path, args.ignore,
                              args.from_seq, args.to_seq)
        session_name = events[0]["session_name"] if events else None
        if args.json:
            _print_json(result, out)
        elif args.verbose:
            _print_diff_verbose(result, session_name, out)
        else:
            _print_diff(result, session_name, len(events), out)
        return EXIT_NOT_FOUND if result["status"] == "not_found" else EXIT_OK
    except sqlite3.Error as error:
        print(f"error: could not read the database: {type(error).__name__}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
