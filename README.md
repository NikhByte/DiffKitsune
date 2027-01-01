# DiffKitsune

DiffKitsune is a local Python snapshot debugger for following structured data
across multiple files. You capture a payload at each named step of your
program; DiffKitsune stores the snapshots in order and tells you the first
step, field, source file and line where the data changed.

It answers one question:

> At which step did my data change, what changed, and which file produced that
> step?

The answer is available as terminal output, a static HTML page, and four
read-only MCP tools, so an AI coding agent can read the same stored evidence
you do instead of guessing from terminal logs.

[![One-minute tour: capture each step, see the first change, compare runs, and share the result](https://github.com/NikhByte/DiffKitsune/raw/main/docs/media/demo.gif)](https://github.com/NikhByte/DiffKitsune/blob/main/docs/media/demo.mp4)

[Watch the video](https://github.com/NikhByte/DiffKitsune/blob/main/docs/media/demo.mp4) (1 minute, no sound)

![diffkitsune diff in a terminal: the first mutation is step 1 to 2, billing_failed, in billing.py, where /user/role changed from "admin" to null](https://github.com/NikhByte/DiffKitsune/raw/main/docs/media/terminal-diff.png)

![The static HTML diff page for the same session, with the first mutation highlighted and the full payload available under each changed step](https://github.com/NikhByte/DiffKitsune/raw/main/docs/media/html-diff.png)

## Install

DiffKitsune needs Python 3.12 or newer on Linux.

```bash
python -m pip install diffkitsune
```

Or the latest development version from GitHub:

```bash
python -m pip install git+https://github.com/NikhByte/DiffKitsune.git
```

## Quick Start

Capture snapshots from your program:

```python
from diffkitsune import Trace

trace = Trace("checkout")
trace.capture("gateway_received", order)
trace.capture("auth_checked", order)
trace.capture("billing_done", order)
```

Run it, then find the first change:

```bash
diffkitsune sessions
diffkitsune diff SESSION_ID
```

```text
╭─ DIFFKITSUNE REPORT ───────────────────────────────────────────────────────────────╮
│ checkout  sess_2a8538a7637d40a894153c9ad4b33d44                                    │
│ 3 events · 1 step changed · 3 changes · no gaps                                    │
│ Run health: [████████░░] 77% Check  (-15 null drop, -8 removed)                    │
╰────────────────────────────────────────────────────────────────────────────────────╯

╭─ ▶ First mutation  seq 1 → 2  billing_failed  examples/checkout/billing.py:18 ─────╮
│     ~ /user/role      "admin" → null  (type changed)                               │
╰────────────────────────────────────────────────────────────────────────────────────╯

╭─ THINGS TO WORRY ABOUT ────────────────────────────────────────────────────────────╮
│ [HIGH] /user/role turned null at billing_failed (examples/checkout/billing.py:18), │
│        was "admin"                                                                 │
│ [WARN] /user/plan removed at billing_failed (examples/checkout/billing.py:18)      │
│                                                                                    │
│ What to check / fix:                                                               │
│   ▶ Inspect examples/checkout/billing.py:18 around step 'billing_failed' where     │
│     /user/role became null.                                                        │
│   ▶ Confirm /user/plan removal at step 'billing_failed'                            │
│     (examples/checkout/billing.py:18) is intentional.                              │
╰────────────────────────────────────────────────────────────────────────────────────╯

╭─ CHANGES BY STEP ──────────────────────────────────────────────────────────────────╮
│ 1 → 2  billing_failed  examples/checkout/billing.py:18                             │
│     ~ /user/role      "admin" → null  (type changed)                               │
│     − /user/plan      "pro"                                                        │
│     + /user/discount  0                                                            │
╰────────────────────────────────────────────────────────────────────────────────────╯

╭─ SHARE WITH CODING AGENT ──────────────────────────────────────────────────────────╮
│ Paste into your coding agent:                                                      │
│ Inspect DiffKitsune session sess_2a8538a7637d40a894153c9ad4b33d44. Use DiffKitsune │
│ MCP (diff_session / show_session), or if MCP is unavailable run: `diffkitsune diff │
│ sess_2a8538a7637d40a894153c9ad4b33d44 --json`. First change: /user/role at         │
│ 'billing_failed' (examples/checkout/billing.py:18). Explain if expected or a bug,  │
│ and propose the minimal fix.                                                       │
│                                                                                    │
│ Full raw values: diffkitsune diff sess_2a8538a7637d40a894153c9ad4b33d44 --verbose  │
╰────────────────────────────────────────────────────────────────────────────────────╯
```

A three-file example that produces exactly this lives in
[`examples/checkout`](https://github.com/NikhByte/DiffKitsune/tree/main/examples/checkout). From a clone of the
repository:

```bash
python examples/checkout/gateway.py
```

More examples, each with a bug to find:

| Example | Shows |
|---|---|
| [`examples/etl`](https://github.com/NikhByte/DiffKitsune/tree/main/examples/etl) | Following one field with `diff --path` |
| [`examples/signup`](https://github.com/NikhByte/DiffKitsune/tree/main/examples/signup) | `source_file=` naming the layer that did the work |
| [`examples/batch`](https://github.com/NikhByte/DiffKitsune/tree/main/examples/batch) | Finding one bad session among 40 with `sessions --changed` |
| [`examples/shipping`](https://github.com/NikhByte/DiffKitsune/tree/main/examples/shipping) | `@trace.step` on each stage, and the pytest plugin (`pytest examples/shipping`) |

## Capturing

`Trace(name)` starts one session with a random ID. Each `capture(step, payload)`
takes the next sequence number and records the calling file and line, so
snapshots are ordered by `seq`, never by arrival time. Pass `source_file=` to name the file
yourself, or pass the function that did the work and DiffKitsune records where
it is defined. This helps when one loop captures after each stage:

```python
for layer in middleware.LAYERS:
    request = layer(request)
    trace.capture(layer.__name__, request, source_file=layer)  # middleware.py
```

To capture what a function returns, decorate it. Each call then records one
snapshot, named after the step you give (or the function), credited to the file
that defines the function:

```python
@trace.step("priced")
def apply_discount(order: dict) -> dict:
    ...

@trace.step            # step name "load_order"
def load_order(order_id: str) -> Order:
    ...
```

A return value that is not a JSON object is recorded as `{"return": value}`.
The function's result and exceptions are never changed, nothing is captured
when it raises, and `async def` functions work too.

### In pytest

DiffKitsune ships a pytest plugin. Ask for the `diffkitsune_trace` fixture and
each test gets its own session, named after the test. When the test fails,
pytest prints the command to see what changed:

```python
def test_checkout(diffkitsune_trace):
    order = load_order("ord_1001")
    diffkitsune_trace.capture("loaded", order)
    order = apply_discount(order)
    diffkitsune_trace.capture("discounted", order)
    assert order["total"] == 90
```

```text
------------------------------ diffkitsune ------------------------------
2 snapshots recorded. See what changed:
  diffkitsune diff sess_…
```

With `DIFFKITSUNE_DB` set, the command includes `--db` and the path, so it works
in any shell. The fixture saves without a server. Point it at one with `--diffkitsune-url` or the `diffkitsune_url`
ini option. Tests that do not use the fixture are not affected.

![pytest in a terminal: a failing shipping test, followed by the diffkitsune diff command for its four snapshots](https://github.com/NikhByte/DiffKitsune/raw/main/docs/media/terminal-pytest.png)

### Results and errors

`capture()` never raises into your program. It returns a result whose `status`
is `stored`, `duplicate`, `conflict`, `rejected` or `unavailable`. If a snapshot
cannot be saved, because the database is locked, the disk is full or slow, or
the file is damaged, it returns `unavailable` within 0.25 seconds and prints one
line to standard error the first time:

```text
diffkitsune: could not save a snapshot of session sess_… to /home/me/.diffkitsune/diffkitsune.db: file is not a database. If this repeats, run: diffkitsune doctor
```

If the time runs out, the line says that the snapshot may or may not be
recorded. On a slow machine, pass a longer wait: `Trace("checkout", timeout=1)`.

Set `DIFFKITSUNE_QUIET=1` to turn these lines off.

Set `DIFFKITSUNE_DISABLED=1` to record nothing at all, for example when captures
stay in code you run every day. `capture()` then returns `unavailable` at once.

### Saving through a server

By default your program writes to the database itself, and several programs can
do so at once. To send snapshots through one local process instead, start
`diffkitsune up` and pass its address:

```python
trace = Trace("checkout", url="http://127.0.0.1:8420")
```

A `Trace` without a `url` never uses the server, even when one is running. The
server has its own `--db` and `DIFFKITSUNE_REDACT_KEYS`; a program that saves
directly reads `DIFFKITSUNE_DB` and `DIFFKITSUNE_REDACT_KEYS` from its own
environment.

The payload can be a `dict` or a common Python object. Dataclasses, named
tuples and objects with `model_dump()` (such as Pydantic models) become JSON
objects; dates and times become ISO 8601 strings; UUIDs, Decimals and paths
become strings; enums become their value; tuples and sets become arrays, with
sets sorted. Your object is never modified. Any other type is rejected with
`invalid_payload`, and the root must end up a JSON object; a whole request is
limited to 256 KiB.

```python
@dataclass
class Order:
    order_id: str
    placed: datetime

trace.capture("order_placed", Order("ord_1001", datetime.now()))
```

## Reading a Diff

`diffkitsune diff SESSION_ID` prints a summary with a run-health score, the
first mutation, what looks worrying, each step that changed with only the
fields that changed (`~` changed, `+` added, `−` removed), and a prompt to
paste into a coding agent. The score and the concerns follow fixed rules: a
sequence gap, a value that turned `null` in a field that never was `null`
before, a changed type, a removed field. Arrays show just the items that changed, such as
`/board/4 " " → "X"`; an item inserted into a list shows as one `+` line
rather than shifting every later index. Add `--verbose` for every difference with full before
and after values. Colour is used in a terminal unless `NO_COLOR` is set.

When every step changes the data on purpose, follow just the field you care
about with `--path`, a JSON Pointer where `*` matches any one segment:

```bash
diffkitsune diff SESSION_ID --path '/rows/*/amount'
```

![diffkitsune diff --path in a terminal: only the amount fields are listed](https://github.com/NikhByte/DiffKitsune/raw/main/docs/media/terminal-path.png)

Only changes at or under that path are shown, and the first mutation is the
first change to it. `view --path` and the MCP `diff_session` tool take the same
filter.

In a long session, look at one stretch with `--from-seq` and `--to-seq`
(either end can be left open); only events inside the range are compared:

```bash
diffkitsune diff SESSION_ID --from-seq 4000 --to-seq 4100
```

To read what was stored, `show` lists a session's steps, and with a `seq` it
prints that step's payload (or one value with `--path`):

```bash
diffkitsune show SESSION_ID            # seq, step, time and file of every event
diffkitsune show SESSION_ID 2 --path /user/role
```

For scripts and CI, `diff --json` and `compare --json` print the full result as
JSON, the same shape the MCP tools return.

With many sessions, find the ones where something changed:

```bash
diffkitsune sessions --changed /total --step discounted
diffkitsune sessions --name "order ord_0"
```

![diffkitsune sessions in a terminal: one order out of 40 matches, with a total of -14.0](https://github.com/NikhByte/DiffKitsune/raw/main/docs/media/terminal-sessions.png)

Each match shows the step, path and values of its first matching change. The
MCP `list_sessions` tool takes the same `changed`, `step` and `name` filters.

To read or share a diff in a browser, write it as one HTML page:

```bash
diffkitsune view SESSION_ID            # writes diffkitsune-SESSION_ID.html
diffkitsune view SESSION_ID --out diff.html --force
```

The page is self-contained and static: no scripts, nothing loaded from the
network, and every stored value shown as text. Under each changed step, the
full stored payload opens on click. An existing file is kept unless you pass
`--force`.

## Comparing Two Runs

When the same program works one time and fails the next, compare the runs:

```bash
diffkitsune compare GOOD_SESSION BAD_SESSION
```

Steps are paired by name and occurrence (the second `auth` step of one run
with the second `auth` step of the other), and the output names the first
step where the payloads differ, every pair that differs, and steps that only
one run has. `--path` limits the comparison to part of the payload.

Two runs rarely match exactly: timestamps and request IDs differ every time.
Leave them out with `--ignore`, once per field, so the first divergence is the
one that matters (`diff` and `view` take it too):

```bash
diffkitsune compare GOOD BAD --ignore /request_id --ignore '/items/*/updated_at'
```

For a page you can open in a browser or attach to a bug report, add
`--against` to `view`:

```bash
diffkitsune view GOOD_SESSION --against BAD_SESSION   # diffkitsune-GOOD-vs-BAD.html
```

## Redaction

Every payload is scrubbed before it is stored. A value is replaced with
`[REDACTED]` when its key is `authorization`, `api_key`, `apikey`, `token`,
`access_token`, `refresh_token`, `password`, `secret` or `client_secret` (any
case), or when the value is a string that starts with `Bearer ` or contains
the shape of a well-known secret: a JSON Web Token, an AWS access key ID, a
PEM private key, a GitHub, Slack, Stripe or Google API token. The whole string
is replaced, so a URL that carries a token is hidden too.

Add your own key names when you run your program, or `diffkitsune up` if you use
a server:

```bash
DIFFKITSUNE_REDACT_KEYS=ssn,session_cookie python app.py
```

Redaction is a safety net, not a guarantee: it does not find every possible
secret or personal detail.

## MCP Tools

`diffkitsune mcp` serves four read-only tools over stdio for an AI coding
agent: `list_sessions`, `diff_session`, `compare_sessions` and `show_session`,
which lists a session's steps or returns the redacted payload stored at one
step (optionally one path inside it). It opens the database read-only, never
starts the HTTP server, and keeps every response under 256 KiB.

### Connecting a client

Your MCP client starts the server itself; you only tell it the command. Many
clients read a JSON file like this one (add `"--db", "PATH"` before `"mcp"` if
you use a non-default database):

```json
{
  "mcpServers": {
    "diffkitsune": {
      "command": "diffkitsune",
      "args": ["mcp"]
    }
  }
}
```

1. Run your program, so there are snapshots to read.
2. The client starts `diffkitsune mcp` and offers its four tools to the model.
3. You ask a question. The model picks a tool, and the server answers from the
   stored snapshots.

### With a model

Ask in plain words, and the model narrows down the change one tool call at a
time:

![A model answers "Why did this checkout lose the user's role?" by calling list_sessions, diff_session and show_session](https://github.com/NikhByte/DiffKitsune/raw/main/docs/media/mcp.gif)

The tool calls and values are from a real run of `examples/checkout`, shortened
to the key fields. The question and answer are an illustration, and wording
varies by model.

| You ask | Tool the model can use |
|---|---|
| Which orders ended up with a changed total? | `list_sessions` with `changed` |
| Where did this value first change? | `diff_session` |
| Why did this run fail when the last one worked? | `compare_sessions` |
| What did the payload look like at step 2? | `show_session` |

## Sharing a Run

`export` writes one session to a JSON file, with the payloads as stored, so
secrets are already redacted. Someone else can `import` it and run `diff`,
`view` or `compare` on their own machine:

```console
$ diffkitsune export sess_… --out failing-checkout.json
$ diffkitsune import failing-checkout.json
Imported 3 events into sess_…. See it with: diffkitsune diff sess_…
```

Importing the same file twice changes nothing. If that session ID already holds
different events, nothing is imported; add `--as NEW_ID` to load it under
another ID. Imported payloads are scrubbed again on the way in.

Share an export rather than a copy of the `.db` file: the newest snapshots can
still be in the `-wal` file beside it.

An export from 1.1 needs DiffKitsune 1.1 to import; 1.1 also reads exports from
1.0.

## Cleaning Up

Sessions stay in the database until you delete them. `prune` deletes whole
sessions, by ID, by age, or everything but the newest few, and gives the space
back. Add `--dry-run` first to see what would go:

```console
$ diffkitsune prune --older-than 7d --dry-run
$ diffkitsune prune --older-than 7d --keep 20   # older than a week, and not among the newest 20
$ diffkitsune prune sess_… sess_…
```

Ages are written as `30m`, `12h`, `7d` or `4w` and count from each session's
latest event.

## Configuration

| Setting | How to set it | Default |
|---|---|---|
| Database | `--db PATH`, then `DIFFKITSUNE_DB` | `~/.diffkitsune/diffkitsune.db` |
| Server port | `diffkitsune up --port PORT` | `8420` (always on `127.0.0.1`) |
| Server for the SDK | `Trace(name, url=...)` | none, saves directly |
| Capture timeout | `Trace(name, timeout=...)` | `0.25` seconds |
| Extra keys to redact | `DIFFKITSUNE_REDACT_KEYS` | none |
| Warning about unsaved snapshots | `DIFFKITSUNE_QUIET=1` turns it off | on |
| Recording | `DIFFKITSUNE_DISABLED=1` turns it off | on |

`diffkitsune --version` prints the installed version, and `diffkitsune doctor`
checks the setup: which database is in use and whether it opens, whether a
server answers on the port, whether recording is on, and the redaction settings, with a fix for each
problem it finds.

## What DiffKitsune Does Not Do

DiffKitsune stays small on purpose. It has no served web UI, no AI analysis of
its own, no remote telemetry or authentication, no JavaScript SDK, no
background queues or replay, and no automatic retention. It runs on one
machine, stores to SQLite, and compares adjacent snapshots of one session.

The exact behaviour of every part is defined in
[`docs/CONTRACTS.md`](https://github.com/NikhByte/DiffKitsune/blob/main/docs/CONTRACTS.md), and the changes in each release are in
[`CHANGELOG.md`](https://github.com/NikhByte/DiffKitsune/blob/main/CHANGELOG.md).

## Development

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
```

`scripts/acceptance.sh` runs the full acceptance scenario from the contract:
it installs the package into a temporary virtual environment, starts a server
on a free port with a temporary database, and prints one PASS or FAIL line per
check. It never touches `~/.diffkitsune` or a server you already have running.

```bash
bash scripts/acceptance.sh
```

GitHub Actions runs the tests on Python 3.12, 3.13 and 3.14, the acceptance
script, and a package build check on every push to `main`, `develop` and
`feature/*` branches, and on every pull request.

## License

DiffKitsune is released under the [MIT License](https://github.com/NikhByte/DiffKitsune/blob/main/LICENSE).
