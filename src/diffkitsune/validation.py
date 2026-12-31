"""Validation of incoming event requests against the Event Request Contract.

Error messages name the rule and the field only, never a submitted value.
"""

import json
from typing import Any

MAX_REQUEST_BYTES = 262_144

# String fields and their maximum lengths; all of them need at least 1 character.
_STRING_FIELDS = {
    "session_id": 128,
    "session_name": 100,
    "step": 100,
}
_SOURCE_FILE_MAX = 500
_SOURCE_LINE_MAX = 2**63 - 1  # the largest integer SQLite can store
REQUIRED_FIELDS = ("session_id", "session_name", "seq", "step", "payload")
ALLOWED_FIELDS = frozenset(REQUIRED_FIELDS) | {"source_file", "source_line"}


class ValidationError(ValueError):
    """A request that breaks the contract; `code` is the stable error name."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError("invalid_json", "request body contains a duplicate key")
        result[key] = value
    return result


def _reject_constant(name: str) -> Any:
    raise ValidationError("invalid_json", "NaN and Infinity are not valid JSON")


def parse_body(raw: bytes) -> Any:
    """Decode a request body as strict UTF-8 JSON.

    Duplicate keys at any depth, NaN and Infinity are rejected.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError("invalid_json", "request body must be UTF-8") from None
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except json.JSONDecodeError:
        raise ValidationError("invalid_json", "request body is not valid JSON") from None
    except RecursionError:
        raise ValidationError("invalid_json", "request body is nested too deeply") from None


def _check_string(body: dict[str, Any], field: str, max_length: int) -> None:
    value = body[field]
    if not isinstance(value, str):
        raise ValidationError(f"invalid_{field}", f"{field} must be a string")
    if not 1 <= len(value) <= max_length:
        raise ValidationError(
            f"invalid_{field}", f"{field} must be 1 to {max_length} characters"
        )


def validate_event(body: Any) -> dict[str, Any]:
    """Return the event as a plain dict, or raise ValidationError.

    Exactly the contract fields are accepted; source_file and
    source_line are optional and default to None.
    """
    if not isinstance(body, dict):
        raise ValidationError("invalid_request", "request body must be a JSON object")

    unknown = sorted(set(body) - ALLOWED_FIELDS)
    if unknown:
        raise ValidationError(
            "unknown_field", "unknown top-level field: " + ", ".join(unknown)
        )
    for field in REQUIRED_FIELDS:
        if field not in body:
            raise ValidationError(f"missing_{field}", f"{field} is required")

    for field, max_length in _STRING_FIELDS.items():
        _check_string(body, field, max_length)

    seq = body["seq"]
    if isinstance(seq, bool) or not isinstance(seq, int):
        raise ValidationError("invalid_seq", "seq must be an integer")
    if seq < 0:
        raise ValidationError("invalid_seq", "seq must be 0 or greater")

    source_file = body.get("source_file")
    if source_file is not None:
        if not isinstance(source_file, str):
            raise ValidationError(
                "invalid_source_file", "source_file must be a string or null"
            )
        if len(source_file) > _SOURCE_FILE_MAX:
            raise ValidationError(
                "invalid_source_file",
                f"source_file must be at most {_SOURCE_FILE_MAX} characters",
            )

    source_line = body.get("source_line")
    if source_line is not None and (
        isinstance(source_line, bool) or not isinstance(source_line, int)
        or not 1 <= source_line <= _SOURCE_LINE_MAX
    ):
        raise ValidationError(
            "invalid_source_line", "source_line must be a whole number of 1 or more, or null"
        )

    if not isinstance(body["payload"], dict):
        raise ValidationError("invalid_payload", "payload must be a JSON object")

    return {
        "session_id": body["session_id"],
        "session_name": body["session_name"],
        "seq": seq,
        "step": body["step"],
        "source_file": source_file,
        "source_line": source_line,
        "payload": body["payload"],
    }
