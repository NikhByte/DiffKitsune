# Security Policy

## Supported versions

Security fixes go into the latest release. Please check that the problem still
happens there before reporting it.

## Reporting a problem

Please do not describe a security problem in a public issue.

Report it privately through GitHub: open the repository's **Security** tab and
choose [**Report a vulnerability**](https://github.com/NikhByte/DiffKitsune/security/advisories/new).
If that button is not available, open an issue that says only that you have a
security report and would like a private way to send it.

Include the output of `diffkitsune doctor`, the steps to reproduce the problem,
and what someone could do with it. Remove real secrets and personal data first;
`doctor` prints your database path, which can contain your user name.

DiffKitsune is maintained by one person, so there is no guaranteed response
time.

## What DiffKitsune protects

- **Local only.** Snapshots go from your program straight into a file on your
  machine. The optional server listens on `127.0.0.1` and has no option to listen
  on another address. It accepts snapshots and answers a health check; it has no
  endpoint that returns stored data. Requests whose `Host` header names another
  machine are refused, so a website cannot write events through your browser.
- **Private database file.** The database can be read and written only by the
  user who created it. A database from an older version is changed to match when
  it is upgraded, or the next time `diffkitsune up` starts.
- **Redaction before storage.** Values under well-known secret keys, and strings
  shaped like common tokens and private keys, become `[REDACTED]` before
  anything is written. Imported sessions are scrubbed again.
- **Read-only MCP tools.** The MCP server opens the database read-only and has
  no tool that writes files, runs SQL or changes data.
- **Static HTML pages.** Pages written by `view` contain no scripts, load
  nothing from the network, and show every stored value as text.

## What it does not protect

- **Secrets it does not recognise.** Redaction is a safety net, not a guarantee.
  Add your own key names with `DIFFKITSUNE_REDACT_KEYS`, and avoid capturing
  data you would not want on disk.
- **The database file's contents.** It is not encrypted, so any program running
  as you, or an administrator, can read it.
- **Other programs on the same machine.** The server has no authentication, so
  any local program or user can send it snapshots.
- **Exports and HTML pages.** These contain the stored payloads. Read them
  before you share them.
- **What an AI agent does with the data.** An MCP client can read every stored
  session, and may send it to its model provider. Captured text can also contain
  instructions aimed at the agent; treat it as untrusted.

## What counts as a security problem

Reports about the protections above failing are welcome: for example, a listed
secret shape that reaches the database, a page that runs a script, or an MCP
tool that changes data. A secret format that is not on the
[documented list](https://github.com/NikhByte/DiffKitsune/blob/main/docs/CONTRACTS.md#secret-scrubbing-contract)
is a normal feature request, as long as the issue contains no real secret.
