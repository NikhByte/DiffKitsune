"""`diffkitsune doctor`: check the local setup and say how to fix each problem.

Every check is read-only: the database is opened with mode=ro and never
created, and the server is only asked for /health.
"""

import json
import platform
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from diffkitsune import __version__, storage
from diffkitsune.scrub import SECRET_KEYS, parse_extra_keys

OK, INFO, WARN, FAIL = "ok", "info", "warn", "fail"
HEALTH_TIMEOUT = 0.5


def _check(level: str, name: str, message: str, fix: str | None = None) -> dict[str, Any]:
    return {"level": level, "name": name, "message": message, "fix": fix}


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def _database(db_path: Path, source: str) -> dict[str, Any]:
    where = f"{db_path} (from {source})"
    if not db_path.exists():
        return _check(INFO, "database", f"{where}: not created yet; the first snapshot creates it")
    try:
        with closing(storage.connect(db_path, read_only=True)) as connection:
            version = storage.schema_version(connection)
            if version > storage.SCHEMA_VERSION:
                return _check(FAIL, "database",
                              f"{where} has schema version {version}, newer than this DiffKitsune "
                              f"understands ({storage.SCHEMA_VERSION})",
                              "upgrade DiffKitsune: python -m pip install --upgrade diffkitsune")
            sessions, events = connection.execute(
                "SELECT COUNT(DISTINCT session_id), COUNT(*) FROM events"
            ).fetchone()
    except sqlite3.DatabaseError as error:
        reason = ("is not a SQLite database" if "not a database" in str(error)
                  else f"could not be read ({type(error).__name__})")
        return _check(FAIL, "database", f"{where} {reason}",
                      "move the file aside, or point --db or DIFFKITSUNE_DB at another file")
    schema = f"schema {version}" if version else "schema not recorded"
    if version < storage.SCHEMA_VERSION:
        schema += f" (upgraded to {storage.SCHEMA_VERSION} the next time DiffKitsune writes to it)"
    return _check(OK, "database",
                  f"{where}: {_count(sessions, 'session')}, {_count(events, 'event')}, {schema}")


def _server(port: int) -> dict[str, Any]:
    url = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url}/health", timeout=HEALTH_TIMEOUT) as response:
            reply = json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 503:
            return _check(WARN, "server", f"answering at {url}, but its database is unavailable",
                          "check the server's --db path and restart it")
        return _check(WARN, "server", f"something at {url} did not answer like DiffKitsune",
                      "stop that program, or run diffkitsune up --port N and Trace(name, url=...)")
    except (OSError, ValueError) as error:
        if isinstance(error, (TimeoutError, ValueError)) or "timed out" in str(error):
            return _check(WARN, "server", f"something at {url} did not answer like DiffKitsune",
                          "stop that program, or run diffkitsune up --port N and Trace(name, url=...)")
        return _check(INFO, "server", f"none at {url}; only Trace(name, url=...) needs one")
    if reply != {"status": "ok", "database": "ready"}:
        return _check(WARN, "server", f"something at {url} did not answer like DiffKitsune",
                      "stop that program, or run diffkitsune up --port N and Trace(name, url=...)")
    return _check(OK, "server", f"answering at {url}, database ready")


def run_checks(db_path: Path, db_source: str, port: int, env: Mapping[str, str]) -> list[dict[str, Any]]:
    """Run every check; each result has level, name, message and an optional fix."""
    extra = sorted(parse_extra_keys(env.get("DIFFKITSUNE_REDACT_KEYS")))
    redaction = (f"{len(SECRET_KEYS)} built-in keys, value patterns on, "
                 + (f"extra keys from DIFFKITSUNE_REDACT_KEYS: {', '.join(extra)}" if extra
                    else "no extra keys"))
    quiet = env.get("DIFFKITSUNE_QUIET", "") not in ("", "0")
    warning = ("off (DIFFKITSUNE_QUIET is set): snapshots that cannot be recorded are not reported" if quiet
               else "on: each Trace says once when it cannot record a snapshot")
    disabled = env.get("DIFFKITSUNE_DISABLED", "") not in ("", "0")
    recording = "off (DIFFKITSUNE_DISABLED is set): no snapshot is recorded" if disabled else "on"
    return [
        _database(db_path, db_source),
        _server(port),
        _check(INFO, "recording", recording),
        _check(INFO, "redaction", redaction),
        _check(INFO, "warning", warning),
    ]


def header() -> str:
    return f"diffkitsune {__version__} · Python {platform.python_version()}"
