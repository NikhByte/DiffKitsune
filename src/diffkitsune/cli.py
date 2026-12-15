"""Command-line interface: diffkitsune up | sessions | diff SESSION_ID | mcp."""

import argparse
import json
import sqlite3
import sys
from typing import Any, TextIO

from diffkitsune import storage
from diffkitsune.diff import DEFAULT_MAX_DIFFERENCES, diff_session

EXIT_OK = 0
EXIT_NOT_FOUND = 1
EXIT_ERROR = 1
EXIT_USAGE = 2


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diffkitsune",
        description="Find the first step where your data changed.",
    )
    parser.add_argument(
        "--db",
        help="database file (default: $DIFFKITSUNE_DB, then ~/.diffkitsune/diffkitsune.db)",
    )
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

    diff = commands.add_parser("diff", help="show adjacent-step differences for a session")
    diff.add_argument("session_id")
    diff.add_argument(
        "--max",
        type=_bounded(1, 100_000),
        default=DEFAULT_MAX_DIFFERENCES,
        dest="max_differences",
        help="most differences to list (default: 1000)",
    )
    commands.add_parser(
        "mcp", help="serve the two read-only MCP tools over stdio (no HTTP server)"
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


def _print_diff(result: dict[str, Any], session_name: str | None, out: TextIO) -> None:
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
    if status == "no_changes":
        print("no_changes: every step has the same payload", file=out)
    else:
        print("", file=out)
        print("First mutation", file=out)
        print(f"  step:    {result['step']}", file=out)
        print(f"  file:    {result['source_file'] or '(unknown)'}", file=out)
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
                    f"({difference['source_file'] or 'unknown file'})",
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


def main(argv: list[str] | None = None, out: TextIO | None = None) -> int:
    out = sys.stdout if out is None else out
    args = build_parser().parse_args(argv)
    db_path = storage.resolve_db_path(args.db)

    if args.command == "up":
        from diffkitsune.server import run

        run(db_path, port=args.port)
        return EXIT_OK

    if args.command == "mcp":
        from diffkitsune.mcp_server import run as run_mcp

        run_mcp(db_path)
        return EXIT_OK

    try:
        if args.command == "sessions":
            rows = storage.list_sessions(db_path, args.limit) if db_path.exists() else []
            _print_sessions(rows, out)
            return EXIT_OK

        events = storage.read_session_events(db_path, args.session_id) if db_path.exists() else []
        result = diff_session(args.session_id, events, args.max_differences)
        session_name = events[0]["session_name"] if events else None
        _print_diff(result, session_name, out)
        return EXIT_NOT_FOUND if result["status"] == "not_found" else EXIT_OK
    except sqlite3.Error as error:
        print(f"error: could not read the database: {type(error).__name__}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
