# Changelog

All notable changes to DiffKitsune are listed here. Versions follow
[Semantic Versioning](https://semver.org/).

## 1.1.0 - Unreleased

### Added

- `Trace(name)` saves straight to the database, so `diffkitsune up` is no
  longer needed. It hides secrets with the same code as the server and never
  waits longer than its timeout. Pass `url=` to keep using a server.
- Every snapshot records the line it was taken at, and `diff`, `compare`,
  `show` and the HTML pages print it as `billing.py:42`. JSON and MCP results
  gain `source_line` next to `source_file`. A moved line is never a change.
- `diffkitsune diff` draws its output in boxes that follow the terminal's width
  and adds a run-health score, concerns (gaps, values that turned `null`,
  changed types, removed fields) and a prompt to paste into a coding agent.
  Long values are cut; `--verbose` still prints them whole.
- `DIFFKITSUNE_DISABLED=1` turns recording off without changing your code, and
  `diffkitsune doctor` shows whether it is set.

### Changed

- The pytest fixture saves without a server too, unless `--diffkitsune-url` or
  `diffkitsune_url` names one.
- `diffkitsune doctor` no longer warns when no server is running.
- `Trace(name)` no longer looks for a server at `http://127.0.0.1:8420`. If
  you run `diffkitsune up` with `--db` or `DIFFKITSUNE_REDACT_KEYS`, set
  `DIFFKITSUNE_DB` and `DIFFKITSUNE_REDACT_KEYS` for your program too, or pass
  `url="http://127.0.0.1:8420"`.
- The database has a new schema version, 2, with a `source_line` column.
  The first save, `up` or `import` upgrades an older database once and keep its
  events. The upgrade is one way: 1.0 can still read the database, but its
  `up` and `import` refuse it.
- `diffkitsune export` writes format version 2, which carries `source_line`.
  `import` reads versions 1 and 2; 1.0 refuses version 2 with a clear error.

### Fixed

- The MCP `compare_sessions` response stays under 256 KiB when the first
  divergence alone is larger: its values are left out with `values_omitted`.
- The MCP `compare_sessions` tool says when a session has more than the 10,000
  events it reads (`truncated`, `a_omitted_events`, `b_omitted_events`), and no
  longer reports steps as missing when their partner was not read.
- A failing pytest test prints a command with `--db` when its snapshots are not
  in the default database.
- `diffkitsune diff` no longer fails on a stream that cannot encode a stored
  value, and short output into a closed pipe exits quietly.

## 1.0.0 - 2026-12-31

### Added

- The project is released under the MIT licence (`LICENSE`).
- Pushing a `v*` tag runs the full test workflow and, once it passes, builds
  the package and publishes it to PyPI.
- The database records its schema version (SQLite `user_version`, now 1),
  and `diffkitsune doctor` shows it. A database written by a newer
  DiffKitsune is refused with a clear error instead of being changed.
- `--from-seq` and `--to-seq` on `diff` and `view`, and `from_seq` / `to_seq`
  on the MCP `diff_session` tool, compare only one stretch of a long session.
  The MCP tool reads just that range, so it can reach past its 10,000-event
  row limit.
- `diffkitsune doctor` checks the database, whether a server answers on the
  port, and the redaction and warning settings, and suggests a fix for each
  problem. It never writes anything.
- A fourth read-only MCP tool, `show_session`, lists a session's steps or
  returns the stored payload at one step (optionally one path inside it), so an
  agent can read the evidence behind a diff.
- `diffkitsune show SESSION_ID [SEQ] [--path POINTER]` lists a session's steps
  or prints the payload stored at one.
- `--json` on `diff` and `compare` prints the result as JSON for scripts.
- `--ignore POINTER` on `diff`, `view` and `compare` (and an `ignore` list on
  the MCP diff and compare tools) leaves volatile fields such as timestamps
  and request IDs out of the comparison. `*` matches any one segment.
- `diffkitsune view A --against B` writes the compare result as the same kind
  of self-contained HTML page.
- `diffkitsune export SESSION_ID` writes one session to a JSON file, and
  `diffkitsune import FILE [--as ID]` loads it, all or nothing, scrubbing the
  payloads again.
- `diffkitsune prune` deletes whole sessions by ID, by age (`--older-than 7d`)
  or beyond the newest N (`--keep 20`), then gives the space back.
  `--dry-run` shows what would go.
- A pytest plugin: the `diffkitsune_trace` fixture gives each test its own
  session, and a failing test's report ends with the `diffkitsune diff`
  command for it. `--diffkitsune-url` or the `diffkitsune_url` ini option
  picks the server.
- `@trace.step("name")` captures a function's return value after each call,
  credited to the file that defines the function. Works on `async def`
  functions too.
- `diffkitsune compare GOOD BAD` pairs the steps of two runs by name and
  occurrence and names the first step where their payloads differ. The MCP
  server gains a third read-only tool, `compare_sessions`.
- `diff --path`, `view --path` and the MCP `diff_session` `path` argument keep
  only the changes at or under a JSON Pointer, with `*` for any one segment.
- `diffkitsune sessions --changed POINTER --step STEP --name TEXT` finds the
  sessions where something changed, with the first matching change on each
  row. The MCP `list_sessions` tool takes the same filters.
- `capture(..., source_file=func)` accepts a function, method, class, module or
  callable object and records the file that defines it, so a loop that
  captures after each stage credits the right file.
- Four more examples: `examples/etl`, `examples/signup`, `examples/batch` and
  `examples/shipping` (the step decorator and the pytest plugin).
- `diffkitsune --version`.
- Performance budgets for 1,000 events of about 10 KB: capture under 10 ms per
  event; `diff`, `view`, `compare`, `view --against`, `export` and `import`
  under 2 seconds each.
- Tests for Unicode and JSON Pointer characters end to end, eight concurrent
  writers, and corrupt databases.
- Acceptance check 16: a built wheel installs in a clean virtual environment
  and finds the mutation. CI also builds the package and runs `twine check`.

### Security

- The server answers only requests whose `Host` header is `127.0.0.1`,
  `localhost` or `[::1]`. Before, a website could point its own domain at your
  machine and write fake events through your browser.
- The database file can be read and written only by its owner. An existing
  database is changed the next time the server starts.

### Changed

- A capture that gets no reply in time returns the error `no_reply` and warns
  that the snapshot may or may not be recorded. It used to say there was no
  server, even when the event had been saved.
- The first mutation ranks a changed array by the items that changed in it.
  A list that only lost an item no longer outranks a value that changed
  elsewhere in the same step, so the headline shows the changed value.
- Changed arrays are split by content when that needs fewer changes: a set or
  list that gains one item shows as one addition instead of every later index
  shifting. Fixed-shape arrays keep the index-by-index view.
- `diffkitsune up` on a file that is not a SQLite database exits with a
  one-line error instead of a traceback.
- The README is now a full user guide, and the contract describes 1.0 instead
  of the MVP.
- `diffkitsune up` on a port that is already taken exits with one line naming
  the port and pointing to `diffkitsune doctor`, instead of uvicorn's startup
  and shutdown log and an `[Errno 98]` message.
- The four MCP tools declare themselves read-only, idempotent and local
  (`readOnlyHint` and friends), so clients can tell they change nothing.
- DiffKitsune now needs `mcp` 1.21.1 or newer and `uvicorn` 0.31.1 or newer.
  Older `mcp` releases fail to import with current Pydantic, and `mcp` 1.21.1
  itself needs that `uvicorn`. CI tests the oldest allowed versions.
- Commands that only read (`sessions`, `diff`, `show`, `compare`, `export`,
  `view`, `doctor`, `mcp`) no longer create `~/.diffkitsune/`, and `sessions`
  and `diff` open the database read-only like the others.
- `requires-python` is now `>=3.12` with no upper bound, so pip on a newer
  Python than CI covers still installs DiffKitsune instead of refusing.
- Stopping `diffkitsune up` with Ctrl+C exits with code 0 and no traceback.
- Piping output into a reader that stops early, such as `head`, exits
  quietly instead of printing a `BrokenPipeError` traceback.

## 0.4.0 - 2026-12-15

### Added

- `diffkitsune view SESSION_ID` writes a self-contained, read-only HTML page
  of the diff: summary, first mutation, changed steps, and the full stored
  payload of each changed step folded underneath. No scripts, no network
  requests; every value is escaped. `--out` picks the path and `--force`
  allows overwriting.
- Acceptance check 15: the HTML page agrees with the CLI and holds no secret.

## 0.3.0 - 2026-12-15

### Added

- Values shaped like a JSON Web Token, AWS access key ID, PEM private key, or
  GitHub, Slack, Stripe or Google API token are redacted under any key. The
  whole string is replaced.
- `DIFFKITSUNE_REDACT_KEYS` adds key names to redact, read when the server
  starts.
- Acceptance check 14: secret-shaped values never reach the database, WAL,
  server log, CLI or MCP output.

## 0.2.0 - 2026-12-15

### Added

- `capture()` prints one line to standard error the first time a `Trace`
  cannot reach the server. Set `DIFFKITSUNE_QUIET=1` to turn it off.
- `capture()` accepts dataclasses, named tuples, objects with `model_dump()`
  (such as Pydantic models), dates and times, UUIDs, Decimals, paths, enums,
  tuples and sets, and converts them to JSON without modifying the original.
- `diffkitsune diff --verbose` lists every difference with full values.
- `scripts/acceptance.sh` runs the contract's acceptance scenario in a
  temporary folder.
- Tests run on Python 3.12, 3.13 and 3.14 in GitHub Actions.

### Changed

- The default `diff` view prints a summary line, the first mutation, and each
  changed step with only the fields and array items that changed. Colour is
  used in a terminal unless `NO_COLOR` is set.
- Within the first changed transition, a changed value is reported as the
  first mutation before a removed or added field.

## 0.1.0 - 2026-12-15

First release: the Python `Trace` SDK, the localhost ingestion server, secret
scrubbing, SQLite storage, adjacent-step diffs, the `up`, `sessions`, `diff`
and `mcp` commands, two read-only MCP tools, and the three-file checkout
example.
