"""Export one session to a JSON document and import it again.

Exported payloads are the scrubbed values already stored. Imported events go
through the same validation and scrubbing as captured ones.
"""

import json
import re
from typing import Any

from diffkitsune import __version__, storage
from diffkitsune.validation import MAX_REQUEST_BYTES, ValidationError, validate_event

FORMAT = "diffkitsune-session"
FORMAT_VERSION = 2  # 2 (1.1) added source_line; version 1 files can still be imported
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
_EVENT_FIELDS_V1 = ("seq", "step", "session_name", "source_file", "created_at_utc", "payload")
_EVENT_FIELDS = ("seq", "step", "session_name", "source_file", "source_line", "created_at_utc", "payload")
_FIELDS_BY_VERSION = {1: _EVENT_FIELDS_V1, 2: _EVENT_FIELDS}


class TransferError(ValueError):
    """A document that cannot be imported; nothing was stored."""


def export_session(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the export document for one session's events (in seq order)."""
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "exported_by": f"diffkitsune {__version__}",
        "session_id": events[0]["session_id"],
        "session_name": events[0]["session_name"],
        "events": [{field: event[field] for field in _EVENT_FIELDS} for event in events],
    }


def export_text(document: dict[str, Any]) -> str:
    """The document as JSON text: one top-level field per line and one event
    per line. Indenting whole payloads would force Python's slow pure-Python
    encoder, so each event is written compactly."""
    dump = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    fields = [f"  {dump(key)}: {dump(value)}" for key, value in document.items() if key != "events"]
    events = ",\n".join(f"    {dump(event)}" for event in document["events"])
    return "{\n" + ",\n".join(fields) + ',\n  "events": [\n' + events + "\n  ]\n}\n"


def _events_from(document: Any, session_id: str | None) -> list[dict[str, Any]]:
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise TransferError("not a DiffKitsune session export")
    version = document.get("format_version")
    if type(version) is not int or version not in _FIELDS_BY_VERSION:
        raise TransferError("unsupported format_version; this version reads 1 and 2")
    fields = _FIELDS_BY_VERSION[version]
    target = session_id if session_id is not None else document.get("session_id")
    raw_events = document.get("events")
    if not isinstance(raw_events, list) or not raw_events:
        raise TransferError("events must be a non-empty list")

    events, seen = [], set()
    for index, raw in enumerate(raw_events):
        where = f"event {index}"
        if not isinstance(raw, dict) or set(raw) - set(fields):
            raise TransferError(f"{where}: must be an object with only {', '.join(fields)}")
        body = {key: value for key, value in raw.items() if key != "created_at_utc"}
        body["session_id"] = target
        try:
            event = validate_event(body)
        except ValidationError as error:
            raise TransferError(f"{where}: {error.message}") from None
        try:
            size = len(storage.canonical_json(body).encode("utf-8"))
        except ValueError:
            raise TransferError(f"{where}: payload is not valid JSON") from None
        if size > MAX_REQUEST_BYTES:
            raise TransferError(f"{where}: larger than the {MAX_REQUEST_BYTES}-byte event limit")
        created = raw.get("created_at_utc")
        if not (isinstance(created, str) and _TIMESTAMP.fullmatch(created)):
            raise TransferError(f"{where}: created_at_utc must look like 2026-01-31T12:00:00.000Z")
        if event["seq"] in seen:
            raise TransferError(f"{where}: seq {event['seq']} appears twice")
        seen.add(event["seq"])
        event["created_at_utc"] = created
        events.append(event)
    return events


def import_session(
    db_path, document: Any, session_id: str | None = None, extra_keys: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """Store an exported session, all or nothing.

    Returns {"status", "session_id", "stored", "duplicates"} where status is
    "imported", "already_present" (every event was there already) or
    "conflict" (the session ID holds different events; nothing stored, and
    "seq" names the first clash). Raises TransferError for a bad document.
    """
    events = _events_from(document, session_id)
    storage.init_db(db_path)
    results = storage.insert_events(
        db_path, events, extra_keys, keep_created_at=True, stop_on_conflict=True
    )
    target = events[0]["session_id"]
    if results[-1]["status"] == storage.CONFLICT:
        return {"status": "conflict", "session_id": target, "seq": results[-1]["seq"]}
    stored = sum(result["status"] == storage.STORED for result in results)
    return {
        "status": "imported" if stored else "already_present",
        "session_id": target,
        "stored": stored,
        "duplicates": len(results) - stored,
    }
