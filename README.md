# DiffKitsune

DiffKitsune is a local Python snapshot debugger for following structured data across
multiple files. It records ordered payload snapshots and reports the first step,
field, and source file where the data changed.

The MVP answers one question:

> At which step did my data change, what changed, and which file produced that
> step?

## MVP Boundary

The first version contains:

- a synchronous Python `Trace` SDK;
- a localhost ingestion API;
- secret scrubbing before persistence;
- durable SQLite storage with deterministic ordering;
- adjacent-step JSON diffs;
- a small CLI; and
- two bounded, read-only MCP tools.

The MVP deliberately excludes a web UI, internal AI analysis, remote telemetry,
JavaScript support, fallback replay, alerts, authentication, Postgres, Redis,
and production deployment.

The exact behaviour and acceptance criteria are defined in
[`docs/CONTRACTS.md`](docs/CONTRACTS.md). Test inputs and expected outcomes are
stored in [`tests/fixtures/telemetry_cases.json`](tests/fixtures/telemetry_cases.json).

## Development Setup

This project uses Python 3.12 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
```

## Quick Start

Start the local server in one terminal:

```bash
diffkitsune up
```

Capture snapshots from your program:

```python
from diffkitsune import Trace

trace = Trace("checkout")
trace.capture("gateway_received", order)
trace.capture("auth_checked", order)
```

`capture()` never raises into your program. It returns a result whose
`status` is `stored`, `duplicate`, `conflict`, `rejected` or `unavailable`.
If the server is not running, it returns `unavailable` within 0.25 seconds.

Find the first change:

```bash
diffkitsune sessions
diffkitsune diff SESSION_ID
```

`diff` prints a summary line, the first mutation, and each step that changed
with only the fields that changed (`~` changed, `+` added, `-` removed). Arrays
show just the items that changed, such as `/board/4 " " → "X"`. Add `--verbose`
for every difference with full before and after values. Colour is used in a
terminal unless `NO_COLOR` is set.

A three-file example lives in [`examples/checkout`](examples/checkout):

```bash
python examples/checkout/gateway.py
```

The database path is `--db`, then `$DIFFKITSUNE_DB`, then
`~/.diffkitsune/diffkitsune.db`.

## MCP Tools

`diffkitsune mcp` serves two read-only tools over stdio, `list_sessions` and
`diff_session`, for an AI coding agent. It opens the database read-only, never
starts the HTTP server, and keeps every response under 256 KiB. Register it in
your MCP client with the command `diffkitsune mcp` (add `--db PATH` if you use a
non-default database).

## Current Status

Done: secret scrubbing, SQLite storage, the diff engine, the HTTP ingestion
server, the Python SDK, the `up`, `sessions`, `diff` and `mcp` commands, and
the three-file example. Not done yet: the full manual acceptance run.

## Rule for AI-Assisted Development

AI may generate implementation code, but a human must verify contract changes,
security behaviour, database contents, CLI/MCP agreement, and the complete
three-file acceptance scenario before the MVP is considered working.
