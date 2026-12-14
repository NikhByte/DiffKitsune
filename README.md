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

## Current Status

The project skeleton, MVP contracts, and acceptance fixtures are complete. Core
capture, storage, diff, CLI, and MCP behaviour has not been implemented yet.

## Rule for AI-Assisted Development

AI may generate implementation code, but a human must verify contract changes,
security behaviour, database contents, CLI/MCP agreement, and the complete
three-file acceptance scenario before the MVP is considered working.
