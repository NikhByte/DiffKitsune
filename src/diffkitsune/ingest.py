"""The one way a captured event enters the database.

The HTTP server and a Trace that saves directly both hand the request body to
ingest(), so limits, validation and redaction cannot differ between them.
"""

import sqlite3
from pathlib import Path
from typing import Any

from diffkitsune import storage
from diffkitsune.validation import MAX_REQUEST_BYTES, ValidationError, parse_body, validate_event


def ingest(
    raw: bytes, db_path: str | Path, extra_keys: frozenset[str], wait: float | None = None
) -> dict[str, Any]:
    """Check, scrub and store one event given as a JSON request body.

    Without `wait` the database must already be set up, as the server does
    when it starts. With `wait`, the database is created or upgraded when it
    needs to be, and all waiting for other programs ends after that many
    seconds.

    Returns storage's result. Raises ValidationError when the event is
    rejected, and sqlite3.Error when the database cannot take it.
    """
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValidationError("payload_too_large", f"request exceeds {MAX_REQUEST_BYTES} bytes")
    event = validate_event(parse_body(raw))
    try:
        if wait is None:
            return storage.insert_event(db_path, event, extra_keys)
        return storage.insert_event_direct(db_path, event, extra_keys, wait)
    except sqlite3.Error:
        raise
    except Exception as error:
        # Scrubbing and hashing run before the write; if they fail, nothing is stored.
        raise ValidationError("scrub_failed", "payload could not be scrubbed safely") from error
